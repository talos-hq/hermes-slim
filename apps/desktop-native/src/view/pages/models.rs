//! Models page: the current model. State and fetches live in `model/pages/models.rs`.

use super::page_frame;
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::ViewCtx;
use kernal_api::gfx::{Frame, TextRole};
use serde_json::json;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.models;
    page_frame(f, state, ctx, |f, ctx| {
        f.space(12.0);
        f.heading("Models");
        f.styled_label("The model new turns run on.", theme::muted(state.theme));
        f.space(8.0);
        match &page.info {
            Remote::Idle => f.styled_label(
                "Connect to a gateway to see its model.",
                theme::muted(state.theme),
            ),
            Remote::Loading => f.status("Loading…", TextRole::Accent),
            Remote::Failed(message) => f.status(message, TextRole::Danger),
            Remote::Ready(info) => f.card(|f| {
                f.styled_label(
                    info["model"].as_str().unwrap_or("(no model set)"),
                    theme::strong(),
                );
                if let Some(provider) = info["provider"].as_str() {
                    f.styled_label(provider, theme::muted(state.theme));
                }
            }),
        }
        f.space(8.0);
        if f.button("Refresh") {
            ctx.page_ui(Page::Models, "refresh", json!(null));
        }
    });
}
