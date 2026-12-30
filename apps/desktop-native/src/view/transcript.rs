//! Transcript rendering in Portal style:
//! - User messages: compact right-aligned soft-grey rounded bubbles (NOT full-width!)
//! - Assistant messages: clean left-aligned markdown directly on the stage
//! - Tool calls: sleek soft rounded cards with compact status line

use super::widgets::hint;
use super::ViewCtx;
use crate::model::{Action, ActiveSession, AppState, Item, ThemeChoice, ToolStatus};
use crate::theme;
use kernal_api::gfx::{Frame, MarkdownOptions, RegionStyle, TextRole};

const MAX_ITEMS: usize = 300;

/// One window of exact measurements. Avoid retaining a second copy of large
/// tool outputs or continuously cloning the active streaming answer.
#[derive(Default, Debug)]
pub(super) struct Rows {
    layout: (u32, u32, ThemeChoice),
    entries: Vec<Option<(Item, f32)>>,
}

impl Rows {
    fn prepare(&mut self, width: f32, scale: f32, theme: ThemeChoice, count: usize) {
        let layout = (width.to_bits(), scale.to_bits(), theme);
        if layout != self.layout {
            self.entries.clear();
            self.layout = layout;
        }
        self.entries.resize_with(count, || None);
    }

    fn height(&self, index: usize, item: &Item) -> Option<f32> {
        let (previous, height) = self.entries[index].as_ref()?;
        (previous == item).then_some(*height)
    }
}

fn cacheable(item: &Item) -> bool {
    let bytes = match item {
        Item::User { text, input_id, .. } => text.len() + input_id.len(),
        Item::Assistant {
            streaming: true, ..
        } => return false,
        Item::Assistant { text, .. } | Item::Notice { text, .. } => text.len(),
        Item::Tool {
            tool_id,
            name,
            context,
            ..
        } => tool_id.len() + name.len() + context.len(),
    };
    bytes <= 16 * 1024
}

pub fn render(
    f: &mut Frame<'_>,
    state: &AppState,
    session: &ActiveSession,
    col_w: f32,
    ctx: &mut ViewCtx,
) {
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
    let items = &session.items[skipped..];
    let virtualize = items.len() > 16;
    ctx.transcript.prepare(
        col_w,
        f.pixels_per_point(),
        state.theme,
        if virtualize { items.len() } else { 0 },
    );
    for (index, item) in items.iter().enumerate() {
        if virtualize {
            let previous = ctx.transcript.height(index, item);
            let height = f.virtual_row(previous, |f| {
                row(f, state, item, col_w, ctx, skipped + index)
            });
            match &mut ctx.transcript.entries[index] {
                Some((_, measured)) if previous.is_some() => *measured = height,
                entry => *entry = cacheable(item).then(|| (item.clone(), height)),
            }
        } else {
            row(f, state, item, col_w, ctx, skipped + index);
        }
        // Inter-row gaps belong to the parent layout. Measuring them inside
        // the row would count the theme spacing twice.
        match item {
            Item::User { .. } => f.space(21.0),
            Item::Assistant { .. } => f.space(10.0),
            Item::Tool { .. } => f.space(6.0),
            Item::Notice { .. } => {}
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

fn row(
    f: &mut Frame<'_>,
    state: &AppState,
    item: &Item,
    col_w: f32,
    ctx: &mut ViewCtx,
    index: usize,
) {
    let palette = theme::palette(state.theme);
    match item {
        Item::User { text, pending, .. } => {
            // Match Electron Portal (`max-width: min(100%, max(23.75rem, 60%))`) using the
            // bounded viewport column width so ScrollArea expansion can never push bubbles right.
            let max_bubble = (col_w * 0.593).max(376.0).min((col_w - 28.0).max(140.0));
            let longest_line = ctx.text.longest(f, text, theme::TEXT_SIZE);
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
        }
        Item::Assistant { text, streaming } => {
            assistant(f, text, *streaming, ctx, index);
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
                let max_name_w = (col_w - f.text_width(&suffix, theme::HINT_SIZE) - 72.0).max(80.0);
                let shown_name = ctx.text.fit(f, name, theme::TEXT_SIZE, max_name_w);
                f.horizontal(|f| {
                    f.status(&shown_name, role);
                    hint(f, state.theme, &suffix);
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

fn assistant(f: &mut Frame<'_>, text: &str, streaming: bool, ctx: &mut ViewCtx, index: usize) {
    f.vertical(|f| {
        let output = f.markdown_with(text, &MarkdownOptions::new().streaming(streaming));
        if let Some(url) = output.link {
            ctx.emit(Action::OpenLink { url });
        }
        if !streaming
            && !text.is_empty()
            && ctx.track(f, format!("answer.copy.{index}"), |f| {
                f.button_with("Copy answer", kernal_api::gfx::ButtonKind::Subtle)
            })
        {
            f.copy_text(text);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn row_measurements_require_identical_content_width_scale_and_theme() {
        let mut rows = Rows::default();
        let item = Item::Assistant {
            text: "Hi".into(),
            streaming: false,
        };
        rows.prepare(500., 1., ThemeChoice::Light, 1);
        rows.entries[0] = Some((item.clone(), 40.));
        rows.prepare(500., 1., ThemeChoice::Light, 2);
        assert_eq!(rows.height(0, &item), Some(40.));
        assert_eq!(
            rows.height(
                0,
                &Item::Assistant {
                    text: "Hi!".into(),
                    streaming: false
                }
            ),
            None
        );
        for (width, scale, theme) in [
            (501., 1., ThemeChoice::Light),
            (501., 1.5, ThemeChoice::Light),
            (501., 1.5, ThemeChoice::Dark),
        ] {
            rows.prepare(width, scale, theme, 1);
            assert_eq!(rows.height(0, &item), None);
            rows.entries[0] = Some((item.clone(), 40.));
        }
    }
}
