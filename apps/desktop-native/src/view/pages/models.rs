//! Models page: the model picker. State and requests live in `model/pages/models.rs`.

use super::page_frame;
use crate::model::pages::models::{Row, State, Target};
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{accent_section, card, hint, input_sized};
use crate::view::ViewCtx;
use kernal_api::gfx::{ButtonKind, Frame, TextRole};
use serde_json::json;

const PAGE: Page = Page::Models;
const FILTER_W: f32 = 280.0;
/// Width kept in front of a model row for the "current" marker.
const MARK_W: f32 = 70.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.models;
    let muted = theme::muted(state.theme);
    page_frame(f, state, ctx, |f, ctx| {
        f.sized_label("Models", 34.0, theme::display(state.theme));
        f.space(4.0);
        f.styled_label(&current_line(state, page), muted);
        f.space(14.0);
        f.horizontal(|f| {
            let mut filter = page.filter.clone();
            if ctx.track(f, "models.filter", |f| {
                input_sized(
                    f,
                    state.theme,
                    "models.filter",
                    FILTER_W,
                    &mut filter,
                    "Filter by model or provider",
                )
            }) {
                ctx.page_ui(PAGE, "filter", json!(filter));
            }
            if ctx.track(f, "models.refresh", |f| f.button("Refresh")) {
                ctx.page_ui(PAGE, "refresh", json!(null));
            }
        });
        selection(f, state, page, ctx);
        f.separator();
        match &page.options {
            Remote::Idle => f.styled_label("Connect to a gateway to list its models.", muted),
            Remote::Loading => f.status("Loading models…", TextRole::Accent),
            Remote::Failed(message) => f.status(message, TextRole::Danger),
            Remote::Ready(_) => list(f, state, page, ctx),
        }
    });
}

fn current_line(state: &AppState, page: &State) -> String {
    let default = page
        .info
        .ready()
        .and_then(|info| info["model"].as_str())
        .filter(|m| !m.is_empty());
    let session = page
        .options
        .ready()
        .map(|o| o.model.as_str())
        .filter(|m| !m.is_empty());
    match (state.active.is_some(), session, default) {
        (true, Some(session), Some(default)) if session != default => {
            format!("This session: {session}   ·   Default for new sessions: {default}")
        }
        (_, _, Some(default)) => format!("Default for new sessions: {default}"),
        (_, Some(session), None) => format!("Current model: {session}"),
        _ => "The model new turns run on.".to_string(),
    }
}

/// The picked model and what to do with it; or the gateway's "are you sure".
fn selection(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx) {
    if let Some(confirm) = &page.confirm {
        card(f, state.theme, |f| {
            f.status(&confirm.message, TextRole::Warning);
            f.horizontal(|f| {
                if ctx.track(f, "models.confirm", |f| f.primary_button("Switch anyway")) {
                    ctx.page_ui(PAGE, "confirm", json!(null));
                }
                if ctx.track(f, "models.confirm.cancel", |f| f.secondary_button("Cancel")) {
                    ctx.page_ui(PAGE, "cancel_confirm", json!(null));
                }
            });
        });
        return;
    }
    let Some(pick) = &page.selected else {
        f.styled_label("Pick a model below.", theme::muted(state.theme));
        return;
    };
    f.horizontal(|f| {
        f.styled_label(
            &format!("{}  ({})", pick.model, pick.provider),
            theme::strong(),
        );
        let idle = page.applying.is_none() && state.connection.is_ready();
        // One primary action: the session when there is one, else the default.
        let in_session = idle && state.active.is_some();
        let (session_kind, default_kind) = if state.active.is_some() {
            (ButtonKind::Primary, ButtonKind::Secondary)
        } else {
            (ButtonKind::Secondary, ButtonKind::Primary)
        };
        if ctx.track_if(f, in_session, "models.apply.session", |f| {
            f.enabled(in_session, |f| {
                f.button_with("Use in this session", session_kind)
            })
        }) {
            ctx.page_ui(PAGE, "apply", json!(Target::Session));
        }
        if ctx.track_if(f, idle, "models.apply.default", |f| {
            f.enabled(idle, |f| f.button_with("Set as default", default_kind))
        }) {
            ctx.page_ui(PAGE, "apply", json!(Target::Default));
        }
        if page.applying.is_some() {
            f.status("Switching…", TextRole::Accent);
        }
    });
}

fn list(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx) {
    let (rows, hidden) = page.rows();
    if rows.is_empty() {
        f.styled_label("No models match.", theme::muted(state.theme));
    }
    let configured = page.options.ready().map_or("", |o| o.provider.as_str());
    for row in rows {
        match row {
            Row::Provider(provider) => {
                f.space(6.0);
                f.horizontal(|f| {
                    accent_section(f, state.theme, &provider.name.to_uppercase());
                    if provider.slug == configured {
                        hint(f, state.theme, "configured provider");
                    }
                    if let Some(warning) = provider.warning.as_deref().filter(|w| !w.is_empty()) {
                        hint(f, state.theme, warning);
                    }
                });
            }
            Row::Model {
                provider,
                model,
                current,
            } => {
                let picked = page
                    .selected
                    .as_ref()
                    .is_some_and(|p| p.provider == provider.slug && p.model == model);
                let id = format!("models.row.{}.{model}", provider.slug);
                let clicked = f.horizontal(|f| {
                    // The current model carries a marker in its own column.
                    if current {
                        f.status("current", TextRole::Success);
                    } else {
                        f.space(MARK_W);
                    }
                    let free = page.applying.is_none() && page.confirm.is_none();
                    ctx.track_if(f, free, id, |f| {
                        f.enabled(free, |f| f.vertical(|f| f.selectable_row(model, picked)))
                    })
                });
                if clicked {
                    ctx.page_ui(
                        PAGE,
                        "select",
                        json!({ "provider": provider.slug, "model": model }),
                    );
                }
            }
        }
    }
    if hidden > 0 {
        f.styled_label(
            &format!("{hidden} more models; type in the filter to narrow the list."),
            theme::muted(state.theme),
        );
    }
}
