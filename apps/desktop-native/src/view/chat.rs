//! Portal chat stage:
//! - 48px top tab bar (`Untitled chat` or active session title tab pill + right view icons)
//! - Landing: vertically centred hero (`Welcome to Hermes Agent` + subtitle + floating
//!   spectrum-edge composer pill directly underneath — NOT pinned to bottom!)
//! - Conversation: centered transcript reading column + bottom-docked composer pill.

use super::{boot, composer, nav, prompts, transcript, ViewCtx};
use crate::model::{Action, AppState, Connection};
use crate::theme;
use kernal_api::gfx::{Edge, Frame, PaneOptions, RegionStyle, ScrollOptions, TextRole};

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);

    // 48px top tab strip inside the chat stage.
    nav::chat_tabbar(f, state, ctx);

    let jump = state.scroll_epoch != ctx.seen_scroll_epoch;
    if jump {
        ctx.refocus_composer();
    }
    ctx.seen_scroll_epoch = state.scroll_epoch;

    let booting = !state.connection.is_ready() && state.active.is_none();
    let is_landing = !booting && state.active.is_none();

    if is_landing {
        // Landing: hero sits at exact Electron y=323..362 (`x=588..1224`, 638px col)
        // with the 56px floating composer pill directly beneath it (y=412..468).
        let height = f.available_height();
        let top_pad = (height * 0.35 - 2.0).clamp(40.0, 253.0);
        f.space(top_pad);
        f.centered_column(638.0, 20.0, |f| {
            f.sized_label("Welcome to Hermes Agent", 39.0, theme::display(state.theme));
            f.sized_label(
                "What would you like your agent to work on?",
                13.5,
                theme::muted(state.theme),
            );
            f.space(10.0);
            super::widgets::notice(f, state, ctx);
            composer::render(f, state, ctx);
        });
        return;
    }

    // Capture the real stage viewport width BEFORE entering ScrollArea so wide transcript items
    // can never inflate `available_width()` and push the reading column off the right edge.
    let stage_w = f.available_width();
    let max_fit = (stage_w - 32.0).max(240.0);
    let col_w = (stage_w - 102.0)
        .max((stage_w - 40.0).min(634.0))
        .clamp(240.0, max_fit.min(960.0));
    let composer_w = col_w.max(708.0).min((stage_w - 16.0).max(240.0));

    // Conversation or booting: composer docked cleanly at the bottom of the stage (y=692..748).
    let stage_fill = if state.theme == crate::model::ThemeChoice::Light {
        kernal_api::gfx::Color::rgb(0xf4, 0xf4, 0xf4)
    } else {
        palette.background
    };
    f.pane(
        &PaneOptions::fit("chat.bottom", Edge::Bottom)
            .fill(stage_fill)
            .padding(10.0),
        |f| {
            f.centered_column(composer_w, 2.0, |f| {
                bottom(f, state, ctx);
            });
        },
    );

    // The bottom pane measures its final height after the first pass. Keep the last reply visible when the viewport shrinks.
    let height = f.available_height();
    let jump = jump || (state.follow_tail && ctx.chat_height != height);
    ctx.chat_height = height;
    let view = ScrollOptions::fill("transcript")
        .stick_to_bottom(true)
        .scroll_to_bottom(jump);
    let scrolled = ctx.scroll(f, &view, |f, ctx| {
        let height = f.available_height();
        if booting {
            boot::render(f, state, ctx, height);
        } else if let Some(session) = &state.active {
            f.space(6.0);
            // Pin the inner scroll width to `stage_w` (captured outside ScrollArea) so
            // `centered_column` always centers against the viewport, never expanded content.
            f.region(&RegionStyle::new().width(stage_w).padding(0.0), |f| {
                f.centered_column(col_w, 20.0, |f| {
                    transcript::render(f, state, session, col_w, ctx);
                });
            });
        }
    });
    if !jump && !booting && state.active.is_some() && scrolled.at_bottom != state.follow_tail {
        ctx.emit(if scrolled.at_bottom {
            Action::JumpToLatest
        } else {
            Action::ScrolledUp
        });
    }
}

fn bottom(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    if let Connection::Reconnecting { reason, .. } = &state.connection {
        let text = if reason.is_empty() {
            "Connection lost. Reconnecting…".to_string()
        } else {
            format!("Connection lost ({reason}). Reconnecting…")
        };
        f.status(&text, TextRole::Warning);
    }
    super::widgets::notice(f, state, ctx);
    if let Some(session) = &state.active {
        prompts::render(f, state, session, ctx);
    }
    composer::render(f, state, ctx);
}
