//! Boot screen: shown in the transcript area until the gateway is attached.

use super::widgets::card;
use super::ViewCtx;
use crate::model::{Action, AppState, Connection};
use crate::theme;
use kernal_api::gfx::{Frame, Icon, TextRole};

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, height: f32) {
    f.space((height * 0.22).max(0.0));
    match &state.connection {
        Connection::Failed { message, detail } => {
            card(f, state.theme, |f| {
                f.horizontal(|f| {
                    f.icon(Icon::Warning, 28.0, TextRole::Danger);
                    f.heading("Hermes could not start its gateway");
                });
                f.label(message);
                if !detail.trim().is_empty() {
                    f.code_box(detail.trim());
                }
                f.styled_label(
                    "Check `hermes gateway status`, then retry. Set HERMES_DESKTOP_HERMES if `hermes` is not on PATH.",
                    theme::muted(state.theme),
                );
                if ctx.track(f, "boot.retry", |f| f.primary_button("Retry")) {
                    ctx.emit(Action::RetryConnect);
                }
            });
        }
        Connection::Offline => {
            card(f, state.theme, |f| {
                f.heading("Not connected");
                f.styled_label(
                    "No Hermes gateway is attached to this window.",
                    theme::muted(state.theme),
                );
                if ctx.track(f, "boot.retry", |f| f.primary_button("Connect")) {
                    ctx.emit(Action::RetryConnect);
                }
            });
        }
        connection => {
            let detail = match connection {
                Connection::Connecting { detail } if !detail.is_empty() => detail.as_str(),
                Connection::Reconnecting { .. } => "Reconnecting to the gateway…",
                _ => "Attaching to the local gateway…",
            };
            card(f, state.theme, |f| {
                f.heading("Starting Hermes");
                f.status(detail, TextRole::Accent);
                f.styled_label(
                    "The first start can take a few seconds while the gateway boots.",
                    theme::muted(state.theme),
                );
            });
        }
    }
}
