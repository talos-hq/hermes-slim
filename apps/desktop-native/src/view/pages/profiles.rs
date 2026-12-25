//! Profiles page: every profile on the left with this window's own marked; on the right
//! the selected profile's facts, the SOUL.md editor (own profile only) or the "New
//! profile" form. State and fetches live in `model/pages/profiles.rs`.
//!
//! A window cannot retarget itself and the gateway offers no switch a `native-http`
//! grant may use, so another profile is opened with its launch command, which the
//! action row copies.

use super::capabilities::{
    facts, flash, header, state_card, Cursor, BUTTON_ROW_H, FIELD_W, GRID_INSET, GRID_ROW_H,
    LINE_H, ROW_H,
};
use super::page_frame;
use crate::model::pages::profiles::{launch_command, Form, Profile, State};
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{button_width, fit};
use crate::view::{ViewCtx, CARD_PAD};
use kernal_api::gfx::{Column, ColumnAlign, Frame, ScrollOptions, TextRole, TextStyle};
use serde_json::{json, Value};

const PAGE: Page = Page::Profiles;
const NAME_W: f32 = 170.0;
const MODEL_W: f32 = 170.0;
const ROLE_W: f32 = 90.0;
const FORM_LABEL_W: f32 = 70.0;
const FORM_FIELD_W: f32 = 290.0;
/// Lines of the SOUL editor.
const SOUL_ROWS: usize = 14;
/// One "label value" row of a card with the spacing under it (a horizontal row is as
/// tall as a button).
const FACT_H: f32 = BUTTON_ROW_H;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.profiles;
    page_frame(f, state, ctx, |f, ctx| {
        let mut at = header(
            f,
            ctx,
            state.theme,
            "Profiles",
            "Separate homes for settings, memory, skills and sessions. A window serves one profile.",
        );
        let profiles = page.profiles.ready().map_or(&[][..], Vec::as_slice);
        let reserved = BUTTON_ROW_H
            + if page.flash.is_some() {
                BUTTON_ROW_H
            } else {
                0.0
            };
        // One grid row is the column header.
        let fit_rows = at.rows_that_fit(reserved).saturating_sub(1).max(3);
        let offset = page.offset.min(profiles.len().saturating_sub(1));
        toolbar(
            f,
            state,
            page,
            ctx,
            &mut at,
            (offset, fit_rows, profiles.len()),
        );
        flash(f, ctx, PAGE, page.flash.as_ref(), &mut at);
        if page.unavailable {
            state_card(
                f,
                state.theme,
                "Not available",
                "This gateway has no profile API (it answered 404). Use `hermes profile list` in a terminal.",
            );
            return;
        }
        match &page.profiles {
            Remote::Idle => state_card(
                f,
                state.theme,
                "Not connected",
                "Connect to a gateway to see its profiles.",
            ),
            Remote::Loading => f.status("Loading…", TextRole::Accent),
            Remote::Failed(message) => {
                state_card(f, state.theme, "Could not load the profiles", message);
            }
            Remote::Ready(_) if profiles.is_empty() && page.form.open => {
                side(f, state, page, ctx, &at);
            }
            Remote::Ready(_) if profiles.is_empty() => state_card(
                f,
                state.theme,
                "No profiles",
                "The gateway listed no profiles. Use New profile to create one.",
            ),
            Remote::Ready(_) => {
                let shown = &profiles[offset..(offset + fit_rows).min(profiles.len())];
                f.horizontal(|f| {
                    list(f, state, page, ctx, &at, shown);
                    f.vertical(|f| side(f, state, page, ctx, &at));
                });
            }
        }
    });
}

/// A plain button in a row at height `y`: `profiles.action.<id>`; true when clicked.
fn button(
    f: &mut Frame<'_>,
    ctx: &mut ViewCtx,
    y: f32,
    enabled: bool,
    text: &str,
    id: &str,
) -> bool {
    let x = ctx.right_edge() - f.available_width();
    if enabled {
        ctx.hit(
            format!("profiles.action.{id}"),
            [x, y, button_width(f, text), ROW_H],
        );
    }
    f.enabled(enabled, |f| f.button(text))
}

fn toolbar(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &mut Cursor,
    (offset, fit_rows, total): (usize, usize, usize),
) {
    let y = at.y;
    f.horizontal(|f| {
        if button(f, ctx, y, !page.form.open, "New profile", "new") {
            ctx.page_ui(PAGE, "new", Value::Null);
        }
        if button(f, ctx, y, true, "Refresh", "refresh") {
            ctx.page_ui(PAGE, "refresh", Value::Null);
        }
        if total > fit_rows {
            let last = (offset + fit_rows).min(total);
            let text = format!("{}–{last} of {total}", offset + 1);
            f.styled_label(&text, theme::muted(state.theme));
            if button(f, ctx, y, offset > 0, "Previous", "prev") {
                ctx.page_ui(PAGE, "scroll", json!(offset.saturating_sub(fit_rows)));
            }
            if button(f, ctx, y, last < total, "Next", "next") {
                ctx.page_ui(PAGE, "scroll", json!(offset + fit_rows));
            }
        }
    });
    at.y += BUTTON_ROW_H;
}

fn column(width: f32) -> Column {
    Column {
        width,
        align: ColumnAlign::Left,
    }
}

/// How a profile relates to this window and the CLI, for the list's last column.
fn role(page: &State, profile: &Profile) -> &'static str {
    if page.own.as_deref() == Some(profile.name.as_str()) {
        "this window"
    } else if page.sticky.as_deref() == Some(profile.name.as_str()) {
        "CLI default"
    } else {
        ""
    }
}

fn list(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &Cursor,
    shown: &[Profile],
) {
    let columns = [column(NAME_W), column(MODEL_W), column(ROLE_W)];
    let muted = theme::muted(state.theme);
    let own = TextStyle {
        color: Some(theme::palette(state.theme).primary),
        ..TextStyle::default()
    };
    let size = theme::TEXT_SIZE;
    let drawn = f.grid("profiles.list", &columns, |grid| {
        for title in ["Profile", "Model", ""] {
            grid.cell(|f| f.styled_label(title, theme::muted_small(state.theme)));
        }
        for (index, profile) in shown.iter().enumerate() {
            let y = at.y + GRID_INSET + GRID_ROW_H * (index + 1) as f32;
            ctx.hit(
                format!("profiles.row.{}", profile.name),
                [at.left, y, NAME_W, ROW_H],
            );
            let selected = page.selected.as_deref() == Some(profile.name.as_str());
            let clicked = grid.cell(|f| {
                let name = fit(f, &profile.name, size, NAME_W - 12.0);
                f.selectable_row(&name, selected)
            });
            if clicked && !selected {
                ctx.page_ui(PAGE, "select", json!(profile.name));
            }
            grid.cell(|f| f.styled_label(&fit(f, &profile.model, size, MODEL_W), muted));
            let role = role(page, profile);
            let style = if role == "this window" { own } else { muted };
            grid.cell(|f| f.styled_label(role, style));
        }
    });
    if drawn.is_err() {
        f.label("Profiles");
    }
}

/// The right column: an action row at the cursor's height, then the form or the profile.
fn side(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx, at: &Cursor) {
    let y = at.y;
    let profile = page.selected();
    let is_own = profile.is_some_and(|p| page.own.as_deref() == Some(p.name.as_str()));
    f.horizontal(|f| {
        if page.form.open {
            let saving = page.form.saving;
            let text = if saving {
                "Creating…"
            } else {
                "Create profile"
            };
            if button(f, ctx, y, !saving, text, "create") {
                ctx.page_ui(PAGE, "create", Value::Null);
            }
            if button(f, ctx, y, !saving, "Cancel", "cancel") {
                ctx.page_ui(PAGE, "cancel_new", Value::Null);
            }
        } else if let Some(profile) = profile {
            if button(f, ctx, y, true, "Copy launch command", "copy") {
                f.copy_text(&launch_command(&profile.name));
                ctx.page_ui(PAGE, "copied", json!(profile.name));
            }
            if is_own {
                let dirty = page.draft.is_some() && !page.saving;
                let text = if page.saving {
                    "Saving…"
                } else {
                    "Save SOUL"
                };
                if button(f, ctx, y, dirty, text, "save") {
                    ctx.page_ui(PAGE, "soul_save", Value::Null);
                }
                if button(f, ctx, y, dirty, "Revert", "revert") {
                    ctx.page_ui(PAGE, "soul_revert", Value::Null);
                }
            }
        } else {
            f.styled_label("Pick a profile.", theme::muted(state.theme));
        }
    });
    let height = (at.rest() - BUTTON_ROW_H).max(40.0);
    let view = ScrollOptions::new("profiles.side", height);
    let left = ctx.right_edge() - f.available_width();
    let top = y + BUTTON_ROW_H;
    let _ = f.scroll_with(&view, |f| {
        if page.form.open {
            form(f, state, &page.form, ctx, left, top);
        } else if let Some(profile) = profile {
            detail(f, state, page, profile, ctx, (left, top));
        }
    });
}

fn form(f: &mut Frame<'_>, state: &AppState, form: &Form, ctx: &mut ViewCtx, left: f32, top: f32) {
    let muted = theme::muted(state.theme);
    f.card(|f| {
        f.styled_label("New profile", theme::strong());
        let columns = [column(FORM_LABEL_W), column(FORM_FIELD_W)];
        let field_x = left + CARD_PAD.0 + FORM_LABEL_W + theme::SPACING;
        ctx.hit(
            "profiles.form.name",
            [field_x, top + CARD_PAD.1 + LINE_H + GRID_INSET, FIELD_W, ROW_H],
        );
        let drawn = f.grid("profiles.form", &columns, |grid| {
            grid.cell(|f| f.styled_label("Name", muted));
            let mut name = form.name.clone();
            if grid.cell(|f| f.text_field(&mut name)) {
                ctx.page_ui(PAGE, "form_name", json!(name));
            }
        });
        if drawn.is_err() {
            f.label("New profile");
        }
        if let Some(error) = &form.error {
            f.styled_label(error, theme::destructive(state.theme));
        }
        f.styled_label(
            "Lowercase letters, numbers, '-' or '_'. The profile starts from the default settings with its own memory, skills and sessions; open it with `hermes desktop --profile <name>`.",
            theme::muted_small(state.theme),
        );
    });
}

fn detail(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    profile: &Profile,
    ctx: &mut ViewCtx,
    (left, top): (f32, f32),
) {
    let muted = theme::muted(state.theme);
    let is_own = page.own.as_deref() == Some(profile.name.as_str());
    let room = f.available_width() - 2.0 * CARD_PAD.0 - 110.0;
    let none = |text: &str| {
        if text.is_empty() {
            "-".to_string()
        } else {
            text.to_string()
        }
    };
    let model = match (profile.model.as_str(), profile.provider.as_str()) {
        ("", _) => "-".to_string(),
        (model, "") => model.to_string(),
        (model, provider) => format!("{model} · {provider}"),
    };
    let size = theme::TEXT_SIZE;
    // Every line is cut to one row, so the SOUL editor below starts at a known height.
    let lines = vec![
        ("Home".to_string(), fit(f, &none(&profile.path), size, room)),
        ("Model".to_string(), fit(f, &model, size, room)),
        ("Skills".to_string(), profile.skill_count.to_string()),
        (
            "Description".to_string(),
            fit(f, &none(&profile.description), size, room),
        ),
        ("Open with".to_string(), launch_command(&profile.name)),
    ];
    let card_h = 2.0 * CARD_PAD.1 + FACT_H * (lines.len() + 1) as f32 - theme::SPACING;
    f.card(|f| {
        f.horizontal(|f| {
            f.styled_label(&profile.name, theme::strong());
            if is_own {
                f.status("this window", TextRole::Success);
            } else if profile.gateway_running {
                f.status("served by this gateway", TextRole::Secondary);
            } else {
                f.status("not running", TextRole::Secondary);
            }
            if profile.is_default {
                f.styled_label("default profile", muted);
            }
        });
        facts(f, state.theme, &lines);
    });
    f.card(|f| {
        f.styled_label("SOUL.md", theme::strong());
        if !is_own {
            f.styled_label(
                "The agent's standing instructions. Only a window opened on this profile can read or edit them: use the launch command above.",
                muted,
            );
            return;
        }
        f.styled_label(
            "The agent's standing instructions. Saved changes reach new sessions.",
            muted,
        );
        match &page.soul {
            Remote::Idle | Remote::Loading => f.status("Loading…", TextRole::Accent),
            Remote::Failed(message) => f.status(message, TextRole::Danger),
            Remote::Ready(soul) => {
                // Two label lines head the card (measured: one pixel short of two lines).
                let area_y = top + card_h + theme::SPACING + CARD_PAD.1 + 2.0 * LINE_H - 1.0;
                let area_w = f.available_width();
                ctx.hit(
                    "profiles.soul",
                    [left + CARD_PAD.0, area_y, area_w, 120.0],
                );
                let mut text = page.soul_text().to_string();
                if f.text_area(&mut text, SOUL_ROWS) {
                    ctx.page_ui(PAGE, "soul_edit", json!(text));
                }
                if !soul.exists && page.draft.is_none() {
                    f.styled_label("This profile has no SOUL.md yet; saving creates it.", muted);
                }
            }
        }
    });
}
