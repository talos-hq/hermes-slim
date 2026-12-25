//! Settings page. Mostly a stub: only the appearance choice is wired.

use super::page_frame;
use crate::model::{Action, AppState, ThemeChoice};
use crate::theme;
use crate::view::ViewCtx;
use kernal_api::gfx::Frame;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    page_frame(f, state, ctx, |f, ctx| {
        f.space(12.0);
        f.heading("Settings");
        f.styled_label(
            "Appearance and application preferences.",
            theme::muted(state.theme),
        );
        f.space(8.0);
        f.card(|f| {
            f.styled_label("Appearance", theme::strong());
            f.horizontal(|f| {
                for (choice, label) in [
                    (ThemeChoice::Dark, "Classic dark"),
                    (ThemeChoice::Light, "Classic light"),
                ] {
                    if f.radio(state.theme == choice, label) && state.theme != choice {
                        ctx.emit(Action::ToggleTheme);
                    }
                }
            });
        });
        f.card(|f| {
            f.styled_label("Everything else", theme::strong());
            f.styled_label(
                "Not built yet. Edit config.yaml or use `hermes config` for now.",
                theme::muted(state.theme),
            );
        });
    });
}
