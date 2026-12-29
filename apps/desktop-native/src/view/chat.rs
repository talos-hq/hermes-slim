//! Portal chat stage:
//! - 48px top tab bar (`Untitled chat` or active session title tab pill + right view icons)
//! - Landing: vertically centred hero (`Welcome to Hermes Agent` + subtitle + floating
//!   spectrum-edge composer pill directly underneath — NOT pinned to bottom!)
//! - Conversation: centered transcript reading column + bottom-docked composer pill.

use super::{boot, composer, nav, prompts, transcript, ViewCtx};
use crate::model::{Action, AppState, Connection};
use crate::theme;
use kernal_api::gfx::{Edge, Frame, PaneOptions, ScrollOptions, TextRole};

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
            f.centered_column(708.0, 2.0, |f| {
                bottom(f, state, ctx);
            });
        },
    );

    let view = ScrollOptions::fill("transcript")
        .stick_to_bottom(true)
        .scroll_to_bottom(jump);
    let scrolled = ctx.scroll(f, &view, |f, ctx| {
        let height = f.available_height();
        if booting {
            boot::render(f, state, ctx, height);
        } else if let Some(session) = &state.active {
            f.space(6.0);
            f.centered_column(634.0, 20.0, |f| {
                transcript::render(f, state, session, ctx);
            });
        }
    });
    if scrolled.at_bottom && !state.follow_tail && !jump {
        ctx.emit(Action::JumpToLatest);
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
