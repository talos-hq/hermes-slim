//! Transcript rendering: assistant text is the facade's markdown widget (which caches
//! parsed blocks and skips the ones scrolled out of view), tool calls are cards.

use super::widgets::{card, hint};
use super::ViewCtx;
use crate::model::{Action, ActiveSession, AppState, Item, ToolStatus};
use crate::theme;
use kernal_api::gfx::{ButtonKind, Frame, MarkdownOptions, TextRole};

/// The facade has no virtualized list: cap what is laid out per frame.
const MAX_ITEMS: usize = 300;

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
                f.region(&theme::bubble(state.theme), |f| {
                    f.label(text);
                    if *pending {
                        hint(f, state.theme, "sending…");
                    }
                });
            }
            Item::Assistant { text, streaming } => assistant(f, text, *streaming, ctx),
            Item::Tool {
                name,
                context,
                status,
                duration_s,
                ..
            } => {
                card(f, state.theme, |f| {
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
                        hint(f, state.theme, &format!("{verb}{took}"));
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
    let label = match (session.running, session.activity.trim()) {
        (false, _) => String::new(),
        (true, "") if session.stopping => "Stopping…".to_string(),
        (true, "") => "Responding…".to_string(),
        (true, activity) => activity.to_string(),
    };
    if !label.is_empty() {
        f.styled_label(&label, muted);
    }
}

fn assistant(f: &mut Frame<'_>, text: &str, streaming: bool, ctx: &mut ViewCtx) {
    f.horizontal(|f| {
        f.space(4.0);
        f.vertical(|f| {
            // A clicked link is reported, not opened: the model checks its scheme first.
            let output = f.markdown_with(text, &MarkdownOptions::new().streaming(streaming));
            if let Some(url) = output.link {
                ctx.emit(Action::OpenLink { url });
            }
            if !streaming && !text.trim().is_empty() && f.button_with("Copy", ButtonKind::Ghost) {
                f.copy_text(text);
            }
        });
    });
}
