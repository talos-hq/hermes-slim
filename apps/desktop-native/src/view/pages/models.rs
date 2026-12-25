//! Models page: the model picker. State and requests live in `model/pages/models.rs`.

use super::page_frame;
use crate::model::pages::models::{Row, State, Target};
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::ViewCtx;
use kernal_api::gfx::{Frame, TextRole};
use serde_json::json;

const PAGE: Page = Page::Models;
/// These controls sit directly in the page, not in a card.
const NONE: (f32, f32) = (0.0, 0.0);

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.models;
    let muted = theme::muted(state.theme);
    page_frame(f, state, ctx, |f, ctx| {
        f.space(12.0);
        f.heading("Models");
        f.styled_label(&current_line(state, page), muted);
        f.space(4.0);
        let row = ctx.mark(f, NONE);
        f.horizontal(|f| {
            let mut filter = page.filter.clone();
            let from = ctx.mark_x(f, NONE, row);
            if f.text_field(&mut filter) {
                ctx.page_ui(PAGE, "filter", json!(filter));
            }
            let field_end = ctx.mark_x(f, NONE, row);
            ctx.hit_between("models.filter", from, field_end);
            if f.button("Refresh") {
                ctx.page_ui(PAGE, "refresh", json!(null));
            }
            ctx.hit_between("models.refresh", field_end, ctx.mark_x(f, NONE, row));
            f.styled_label(
                "Type to filter by model or provider.",
                theme::muted_small(state.theme),
            );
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
        f.card(|f| {
            f.status(&confirm.message, TextRole::Warning);
            f.horizontal(|f| {
                if f.primary_button("Switch anyway") {
                    ctx.page_ui(PAGE, "confirm", json!(null));
                }
                if f.secondary_button("Cancel") {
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
    let row = ctx.mark(f, NONE);
    f.horizontal(|f| {
        f.styled_label(
            &format!("{}  ({})", pick.model, pick.provider),
            theme::strong(),
        );
        let idle = page.applying.is_none() && state.connection.is_ready();
        let from = ctx.mark_x(f, NONE, row);
        f.enabled(idle && state.active.is_some(), |f| {
            if f.button("Use in this session") {
                ctx.page_ui(PAGE, "apply", json!(Target::Session));
            }
        });
        let middle = ctx.mark_x(f, NONE, row);
        if idle && state.active.is_some() {
            ctx.hit_between("models.apply.session", from, middle);
        }
        f.enabled(idle, |f| {
            if f.button("Set as default") {
                ctx.page_ui(PAGE, "apply", json!(Target::Default));
            }
        });
        if idle {
            ctx.hit_between("models.apply.default", middle, ctx.mark_x(f, NONE, row));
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
    for row in rows {
        match row {
            Row::Provider(provider) => {
                f.space(6.0);
                f.horizontal(|f| {
                    f.styled_label(
                        &provider.name.to_uppercase(),
                        theme::accent_small(state.theme),
                    );
                    if let Some(warning) = provider.warning.as_deref().filter(|w| !w.is_empty()) {
                        f.styled_label(warning, theme::muted_small(state.theme));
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
                let label = if current {
                    format!("{model}   (current)")
                } else {
                    model.to_string()
                };
                let from = ctx.mark(f, NONE);
                if f.selectable_row(&label, picked) {
                    ctx.page_ui(
                        PAGE,
                        "select",
                        json!({ "provider": provider.slug, "model": model }),
                    );
                }
                let id = format!("models.row.{}.{model}", provider.slug);
                ctx.hit_stacked(id, from, ctx.mark(f, NONE), ctx.right_edge());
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
