//! Transcript rendering. The only module that knows how message text becomes widgets,
//! so it can be swapped for a markdown renderer when the facade grows one.
//!
//! Today: paragraphs are wrapped labels, `#` headings are strong labels, fenced code
//! blocks are `code_box`es, tool calls are cards.

use super::ViewCtx;
use crate::model::{ActiveSession, AppState, Item, ToolStatus};
use crate::theme;
use kernal_api::gfx::{Frame, TextRole};

/// The facade has no virtualized list: cap what is laid out per frame.
const MAX_ITEMS: usize = 300;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Block {
    Paragraph(String),
    Heading(String),
    Code(String),
}

/// Split assistant text into paragraphs, headings and fenced code blocks.
/// Markdown the facade cannot style, reduced to readable plain text: list markers
/// become bullets and emphasis markers are dropped.
pub fn plain(text: &str) -> String {
    let lines = text.lines().map(|line| {
        let body = line.trim_start();
        let indent = &line[..line.len() - body.len()];
        match body.strip_prefix("- ").or_else(|| body.strip_prefix("* ")) {
            Some(item) => format!("{indent}  •  {item}"),
            None => line.to_string(),
        }
    });
    lines
        .collect::<Vec<_>>()
        .join("\n")
        .replace("**", "")
        .replace("__", "")
}

pub fn blocks(text: &str) -> Vec<Block> {
    let mut out = Vec::new();
    let mut paragraph: Vec<&str> = Vec::new();
    let mut code: Option<Vec<&str>> = None;
    let flush = |paragraph: &mut Vec<&str>, out: &mut Vec<Block>| {
        if !paragraph.is_empty() {
            out.push(Block::Paragraph(paragraph.join("\n")));
            paragraph.clear();
        }
    };
    for line in text.lines() {
        let fence = line.trim_start().starts_with("```");
        match (&mut code, fence) {
            (Some(lines), true) => {
                out.push(Block::Code(lines.join("\n")));
                code = None;
            }
            (Some(lines), false) => lines.push(line),
            (None, true) => {
                flush(&mut paragraph, &mut out);
                code = Some(Vec::new());
            }
            (None, false) if line.trim().is_empty() => flush(&mut paragraph, &mut out),
            (None, false) if line.starts_with('#') => {
                flush(&mut paragraph, &mut out);
                out.push(Block::Heading(
                    line.trim_start_matches('#').trim().to_string(),
                ));
            }
            (None, false) => paragraph.push(line),
        }
    }
    flush(&mut paragraph, &mut out);
    if let Some(lines) = code {
        // An unterminated fence is a code block still streaming.
        out.push(Block::Code(lines.join("\n")));
    }
    out
}

pub fn render(f: &mut Frame<'_>, state: &AppState, session: &ActiveSession, ctx: &mut ViewCtx) {
    let muted = theme::muted(state.theme);
    if session.loading {
        f.space(24.0);
        f.status("Loading conversation…", TextRole::Accent);
        return;
    }
    let skipped = session.items.len().saturating_sub(MAX_ITEMS);
    if skipped > 0 {
        f.styled_label(&format!("{skipped} earlier messages are not shown."), muted);
    }
    for item in &session.items[skipped..] {
        match item {
            Item::User { text, pending, .. } => {
                f.space(4.0);
                f.card(|f| {
                    f.label(text);
                    if *pending {
                        f.styled_label("sending…", theme::muted_small(state.theme));
                    }
                });
            }
            Item::Assistant { text, .. } => assistant(f, text),
            Item::Tool {
                name,
                context,
                status,
                duration_s,
                ..
            } => {
                f.card(|f| {
                    let (role, verb) = match status {
                        ToolStatus::Generating => (TextRole::Accent, "preparing"),
                        ToolStatus::Running => (TextRole::Accent, "running"),
                        ToolStatus::Done => (TextRole::Success, "done"),
                        ToolStatus::Failed => (TextRole::Danger, "failed"),
                    };
                    let took = duration_s
                        .map(|s| format!(" · {s:.1}s"))
                        .unwrap_or_default();
                    f.horizontal(|f| {
                        f.status(name, role);
                        f.styled_label(&format!("{verb}{took}"), theme::muted_small(state.theme));
                    });
                    if !context.trim().is_empty() {
                        f.code_box(context.trim());
                    }
                });
            }
            Item::Notice { text, error } => {
                f.status(
                    text,
                    if *error {
                        TextRole::Danger
                    } else {
                        TextRole::Secondary
                    },
                );
            }
        }
    }
    if session.items.is_empty() && !session.running {
        f.space(24.0);
        f.styled_label("No messages yet. Say something to start.", muted);
    }
    // End anchor: a selectable row scrolls itself into view on the frame it becomes
    // selected, which is the facade's only way to follow the tail of a scroll region.
    let label = match (session.running, session.activity.trim()) {
        (false, _) => String::new(),
        (true, "") if session.stopping => "Stopping…".to_string(),
        (true, "") => "Responding…".to_string(),
        (true, activity) => activity.to_string(),
    };
    let _ = f.selectable_row(&label, ctx.anchor_on);
}

fn assistant(f: &mut Frame<'_>, text: &str) {
    f.horizontal(|f| {
        f.space(4.0);
        f.vertical(|f| {
            for block in blocks(text) {
                match block {
                    Block::Paragraph(text) => f.label(&plain(&text)),
                    Block::Heading(text) => f.styled_label(&text, theme::strong()),
                    Block::Code(code) => f.code_box(&code),
                }
            }
        });
    });
}
