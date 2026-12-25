//! The chat page: top bar, transcript (or landing / boot screen), prompt cards, composer.

use super::{boot, composer, nav, prompts, transcript, ViewCtx};
use crate::model::{Action, AppState, Connection};
use crate::theme;
use kernal_api::gfx::{Frame, ScrollOptions, TextRole, TextStyle};

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    nav::topbar(f, state, ctx);
    let composer_h = composer::card_height(&state.composer);
    if ctx.composer_h > 0.0 {
        ctx.main_fixed_h += composer_h - ctx.composer_h;
    }
    ctx.composer_h = composer_h;
    let height = (ctx.body_h - ctx.main_fixed_h).max(80.0);
    ctx.main_scroll_h = height;
    let booting = !state.connection.is_ready() && state.active.is_none();
    let jump = state.scroll_epoch != ctx.seen_scroll_epoch;
    ctx.seen_scroll_epoch = state.scroll_epoch;
    let view = ScrollOptions::new("transcript", height)
        .stick_to_bottom(true)
        .scroll_to_bottom(jump);
    let scrolled = f.scroll_with(&view, |f| {
        if booting {
            boot::render(f, state, ctx, height);
        } else if let Some(session) = &state.active {
            transcript::render(f, state, session);
        } else {
            landing(f, state, height);
        }
    });
    // Scrolling back down to the end re-arms following (wheel-up releases it, in app.rs).
    if scrolled.at_bottom && !state.follow_tail && !jump {
        ctx.emit(Action::JumpToLatest);
    }
    if let Connection::Reconnecting { reason, .. } = &state.connection {
        let text = if reason.is_empty() {
            "Connection lost. Reconnecting…".to_string()
        } else {
            format!("Connection lost ({reason}). Reconnecting…")
        };
        f.status(&text, TextRole::Warning);
    }
    if let Some(notice) = &state.notice {
        f.horizontal(|f| {
            f.status(
                &notice.text,
                if notice.error {
                    TextRole::Danger
                } else {
                    TextRole::Secondary
                },
            );
            if f.button("Dismiss") {
                ctx.emit(Action::DismissNotice);
            }
        });
    }
    if let Some(session) = &state.active {
        prompts::render(f, state, session, ctx);
    }
    composer::render(f, state, ctx);
}

fn centered(f: &mut Frame<'_>, text: &str, size: f32, style: Option<TextStyle>) {
    f.horizontal(|f| {
        let pad = (f.available_width() - f.text_width(text, size)) / 2.0 - 8.0;
        if pad > 0.0 {
            f.space(pad);
        }
        match style {
            Some(style) => f.styled_label(text, style),
            None => f.heading(text),
        }
    });
}

fn landing(f: &mut Frame<'_>, state: &AppState, height: f32) {
    f.space((height * 0.38).max(0.0));
    centered(f, "HERMES AGENT", theme::TEXT_SIZE * 1.5, None);
    centered(
        f,
        "Ask a question, paste an error, or point me at a repo. I can read code, run tools, and help you ship.",
        theme::TEXT_SIZE,
        Some(theme::muted(state.theme)),
    );
}
