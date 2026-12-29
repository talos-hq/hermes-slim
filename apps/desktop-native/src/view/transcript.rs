//! Transcript rendering in Portal style:
//! - User messages: compact right-aligned soft-grey rounded bubbles (NOT full-width!)
//! - Assistant messages: clean left-aligned markdown directly on the stage
//! - Tool calls: sleek soft rounded cards with compact status line

use super::widgets::{fit, hint};
use super::ViewCtx;
use crate::model::{Action, ActiveSession, AppState, Item, ToolStatus};
use crate::theme;
use kernal_api::gfx::{Frame, MarkdownOptions, RegionStyle, TextRole};

const MAX_ITEMS: usize = 300;

pub fn render(
    f: &mut Frame<'_>,
    state: &AppState,
    session: &ActiveSession,
    col_w: f32,
    ctx: &mut ViewCtx,
) {
    let muted = theme::muted(state.theme);
    let palette = theme::palette(state.theme);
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
                // Match Electron Portal (`max-width: min(100%, max(23.75rem, 60%))`) using the
                // bounded viewport column width so ScrollArea expansion can never push bubbles right.
                let max_bubble = (col_w * 0.593).max(376.0).min((col_w - 28.0).max(140.0));
                let longest_line = text
                    .lines()
                    .map(|line| f.text_width(line, theme::TEXT_SIZE))
                    .fold(0.0_f32, f32::max);
                let est = (longest_line + 28.0).clamp(140.0, max_bubble);
                let push = (col_w - est - 24.0).max(0.0);
                f.horizontal(|f| {
                    if push > 0.0 {
                        f.space(push);
                    }
                    f.region(&theme::bubble(state.theme, est), |f| {
                        f.vertical(|f| {
                            f.label(text);
                            if *pending {
                                hint(f, state.theme, "sending…");
                            }
                        });
                    });
                });
                f.space(21.0);
            }
            Item::Assistant { text, streaming } => {
                assistant(f, text, *streaming, ctx);
                f.space(10.0);
            }
            Item::Tool {
                name,
                context,
                status,
                duration_s,
                ..
            } => {
                let tool_card = RegionStyle::new()
                    .fill(palette.card)
                    .corner_radius(12.0)
                    .padding_xy(16.0, 14.0)
                    .width((col_w - 32.0).max(160.0));
                f.region(&tool_card, |f| {
                    let (role, verb) = match status {
                        ToolStatus::Generating => (TextRole::Accent, "preparing"),
                        ToolStatus::Running => (TextRole::Accent, "running"),
                        ToolStatus::Done => (TextRole::Success, "done"),
                        ToolStatus::Failed => (TextRole::Danger, "failed"),
                    };
                    let took = duration_s
                        .map(|s| format!(" · {s:.1}s"))
                        .unwrap_or_default();
                    let suffix = format!("{verb}{took}");
                    let max_name_w =
                        (col_w - f.text_width(&suffix, theme::HINT_SIZE) - 72.0).max(80.0);
                    let shown_name = fit(f, name, theme::TEXT_SIZE, max_name_w);
                    f.horizontal(|f| {
                        f.status(&shown_name, role);
                        hint(f, state.theme, &suffix);
                    });
                    if !context.trim().is_empty() {
                        f.code_box(context.trim());
                    }
                });
                f.space(6.0);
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
    f.vertical(|f| {
        let output = f.markdown_with(text, &MarkdownOptions::new().streaming(streaming));
        if let Some(url) = output.link {
            ctx.emit(Action::OpenLink { url });
        }
    });
}
