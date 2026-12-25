//! The window frame: sidebar | main column, and the status footer.
//!
//! Layout notes (facade 0.1.50). `Frame::grid` is the only way to bound a width, but
//! its cells centre their content vertically on the row's previous height, so a tall
//! cell drifts down by half its height. The sidebar is therefore a one-column grid of
//! short rows (see `sidebar.rs`) and the main column is a plain vertical beside it
//! that takes the remaining width. Neither can measure its own height, so the shell
//! measures the whole body at the top level and feeds the main column's fixed part
//! back into the next frame's scroll-region height.

use super::{pages, sidebar, ViewCtx};
use crate::model::{Action, AppState, Connection, Page};
use crate::theme;
use kernal_api::gfx::{Frame, TextRole};

const FOOTER_H: f32 = 20.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let (width, height) = (f.available_width(), f.available_height());
    ctx.window = (
        width + 2.0 * super::PANEL_MARGIN,
        height + 2.0 * super::PANEL_MARGIN,
    );
    ctx.body_h = (height - FOOTER_H - theme::SPACING).max(120.0);
    ctx.main_w = (width - theme::SIDEBAR_WIDTH).max(200.0);
    let before = f.available_height();
    f.horizontal(|f| {
        sidebar::render(f, state, ctx);
        f.vertical(|f| {
            let page = pages::lookup(state.page);
            (page.render)(f, state, ctx);
        });
    });
    // The sidebar is sized to stay shorter than the body, so this is the main column's
    // real height: everything except the scroll region is its fixed part.
    let left = f.available_height();
    let previous = ctx.main_fixed_h;
    ctx.main_fixed_h = if left <= 0.5 {
        // The body overflowed the window, so its real height is unknown (available
        // height bottoms out at zero). Over-reserve; the next frame measures exactly.
        (previous + 200.0).min(ctx.body_h - 80.0)
    } else {
        (before - left - theme::SPACING - ctx.main_scroll_h).clamp(40.0, ctx.body_h)
    };
    ctx.unsettled = (ctx.main_fixed_h - previous).abs() > 0.5;
    let rest = f.available_height() - FOOTER_H;
    if rest > 0.0 {
        f.space(rest);
    }
    footer(f, state, ctx);
}

fn footer(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let muted = theme::muted_small(state.theme);
    f.horizontal(|f| {
        match &state.connection {
            Connection::Ready => f.status("Backend ready", TextRole::Success),
            Connection::Offline => f.status("Offline", TextRole::Secondary),
            Connection::Connecting { .. } => f.status("Connecting…", TextRole::Accent),
            Connection::Reconnecting { attempt, .. } => f.status(
                &format!("Reconnecting… (attempt {attempt})"),
                TextRole::Warning,
            ),
            Connection::Failed { .. } => f.status("Backend unavailable", TextRole::Danger),
        }
        let backend = &state.backend;
        if !backend.model.is_empty() {
            f.styled_label("·", muted);
            // The model label opens the picker.
            let x = ctx.right_edge() - f.available_width();
            let y = ctx.window.1 - super::PANEL_MARGIN - FOOTER_H;
            ctx.hit(
                "footer.model",
                [
                    x,
                    y,
                    super::widgets::button_width(f, &backend.model),
                    super::ROW_H,
                ],
            );
            if f.button(&backend.model) {
                ctx.emit(Action::Navigate { page: Page::Models });
            }
        }
        if !backend.cwd.is_empty() {
            f.styled_label("·", muted);
            f.styled_label(&backend.cwd, muted);
        }
        if let Some(session) = state.active.as_ref().filter(|s| s.usage.context_max > 0) {
            f.styled_label("·", muted);
            f.styled_label(
                &format!(
                    "context {} / {}",
                    session.usage.context_used, session.usage.context_max
                ),
                muted,
            );
        }
        let mut tail = String::new();
        if !state.profile.is_empty() {
            tail = format!("profile {}", state.profile);
        }
        if !backend.version.is_empty() {
            if !tail.is_empty() {
                tail.push_str(" · ");
            }
            tail.push_str(&format!("hermes {}", backend.version));
        }
        if !tail.is_empty() {
            let tail_w = f.text_width(&tail, theme::TEXT_SIZE * 0.75) + 4.0;
            super::widgets::push_right(f, tail_w);
            f.styled_label(&tail, muted);
        }
    });
}
