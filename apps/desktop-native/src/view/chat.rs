//! The chat page: top bar, transcript (or landing / boot screen), prompt cards, composer.
//!
//! The strip under the transcript (connection status, notice, prompt cards, composer) is
//! a pane as tall as its content; the transcript is a scroll region that fills the rest
//! and follows its tail until the user scrolls up.

use super::{boot, composer, nav, prompts, transcript, ViewCtx};
use crate::model::{Action, AppState, Connection};
use crate::theme;
use kernal_api::gfx::{Edge, Frame, PaneOptions, ScrollOptions, TextRole, TextStyle};

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    nav::topbar(f, state, ctx);
    let jump = state.scroll_epoch != ctx.seen_scroll_epoch;
    if jump {
        // A new session or a sent prompt: typing continues in the composer.
        ctx.refocus_composer();
    }
    ctx.seen_scroll_epoch = state.scroll_epoch;
    f.pane(&PaneOptions::fit("chat.bottom", Edge::Bottom), |f| {
        f.space(theme::SPACING);
        bottom(f, state, ctx);
    });
    let booting = !state.connection.is_ready() && state.active.is_none();
    let view = ScrollOptions::fill("transcript")
        .stick_to_bottom(true)
        .scroll_to_bottom(jump);
    let scrolled = ctx.scroll(f, &view, |f, ctx| {
        let height = f.available_height();
        if booting {
            boot::render(f, state, ctx, height);
        } else if let Some(session) = &state.active {
            transcript::render(f, state, session, ctx);
        } else {
            landing(f, state, height);
        }
    });
    // Scrolling back down to the end re-arms following (wheel-up releases it, in app.rs).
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

fn centered(f: &mut Frame<'_>, text: &str, size: f32, style: TextStyle) {
    f.horizontal(|f| {
        let pad = (f.available_width() - f.text_width(text, size)) / 2.0 - 8.0;
        if pad > 0.0 {
            f.space(pad);
        }
        f.sized_label(text, size, style);
    });
}

fn landing(f: &mut Frame<'_>, state: &AppState, height: f32) {
    f.space((height * 0.36).max(0.0));
    centered(f, "HERMES AGENT", 30.0, theme::strong());
    f.space(4.0);
    centered(
        f,
        "Ask a question, paste an error, or point me at a repo. I can read code, run tools, and help you ship.",
        theme::TEXT_SIZE,
        theme::muted(state.theme),
    );
}
