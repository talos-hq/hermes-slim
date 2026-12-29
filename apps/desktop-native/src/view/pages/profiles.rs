//! Profiles page: every profile on the left with this window's own marked; on the right
//! the selected profile's facts, the SOUL.md editor (own profile only) or the "New
//! profile" form. State and fetches live in `model/pages/profiles.rs`.
//!
//! A window cannot retarget itself and the gateway offers no switch a `native-http`
//! grant may use, so another profile is opened with its launch command, which the
//! action row copies.

use super::kit::{facts, flash, state_card, Cursor, BUTTON_ROW_H};
use super::page_frame;
use crate::model::pages::profiles::{launch_command, Form, Profile, State};
use crate::model::pages::Remote;
use crate::model::{Action, AppState, Page};
use crate::theme;
use crate::view::widgets::{fit, section};
use crate::view::ViewCtx;
use kernal_api::gfx::{
    ButtonKind, Column, ColumnAlign, Frame, Icon, RegionStyle, ScrollOptions, TextRole, TextStyle,
};
use serde_json::{json, Value};

const PAGE: Page = Page::Profiles;
const NAME_W: f32 = 170.0;
const MODEL_W: f32 = 170.0;
const ROLE_W: f32 = 90.0;
const FORM_LABEL_W: f32 = 70.0;
const FORM_FIELD_W: f32 = 290.0;
/// Lines of the SOUL editor.
const SOUL_ROWS: usize = 14;
pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.profiles;
    let palette = theme::palette(state.theme);
    page_frame(f, state, ctx, |f, ctx| {
        let profiles = page.profiles.ready().map_or(&[][..], Vec::as_slice);
        // Portal Agents header row: 38px Oswald `Agents` (`x=248`) + 3 right buttons (`x=722..1225`).
        f.list(|f| {
            f.list(|f| {
                f.horizontal(|f| {
                    f.space(22.0);
                    f.sized_label("Agents", 38.0, theme::display(state.theme));
                    let gap = (f.available_width() - 520.0).max(8.0);
                    f.space(gap);
                    f.vertical(|f| {
                        f.space(10.0);
                        f.horizontal(|f| {
                            let pill = |w: f32| {
                                RegionStyle::new()
                                    .fill(palette.pill)
                                    .border(theme::control_border(state.theme))
                                    .corner_radius(6.0)
                                    .padding_xy(12.0, 7.0)
                                    .width(w)
                            };
                            if f.clickable_region(&pill(110.0), |f| {
                                f.horizontal(|f| {
                                    f.icon_color(Icon::Folder, 13.0, palette.foreground);
                                    f.sized_label("Add section", 12.5, theme::strong());
                                });
                            }) {
                                ctx.page_ui(PAGE, "refresh", Value::Null);
                            }
                            f.space(4.0);
                            f.region(&pill(183.0), |f| {
                                f.horizontal(|f| {
                                    f.sized_label("↓", 13.0, theme::strong());
                                    f.sized_label("Import agent from file…", 12.5, theme::strong());
                                });
                            });
                            f.space(4.0);
                            let can_new = !page.form.open;
                            if ctx.track_if(f, can_new, "profiles.action.new", |f| {
                                f.enabled(can_new, |f| {
                                    f.clickable_region(&pill(116.0), |f| {
                                        f.horizontal(|f| {
                                            f.icon_color(Icon::Plus, 13.0, palette.foreground);
                                            f.sized_label("Create agent", 12.5, theme::strong());
                                        });
                                    })
                                })
                            }) {
                                ctx.page_ui(PAGE, "new", Value::Null);
                            }
                        });
                    });
                });
                f.horizontal(|f| {
                    f.space(22.0);
                    f.sized_label(
                        "Every agent on this device and the machines you connect. Open one to see and change its settings.",
                        13.5,
                        theme::muted(state.theme),
                    );
                });
            });
        });
        f.space(18.0);

        let mut at = Cursor {
            y: 0.0,
            bottom: f.available_height() - theme::SPACING,
        };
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
            Remote::Ready(_) if page.form.open => {
                side(f, state, page, ctx, &at);
            }
            Remote::Ready(_) if profiles.is_empty() => state_card(
                f,
                state.theme,
                "No agents",
                "No agents listed yet. Use Create agent to add one.",
            ),
            Remote::Ready(_)
                if profiles.len() == 1
                    && page.selected.as_deref() == Some(profiles[0].name.as_str())
                    && page.draft.is_none() =>
            {
                // Exact Electron Portal single-agent resting view (`Your agents` card + `All agents` card).
                let p = &profiles[0];
                f.horizontal(|f| {
                    f.space(22.0);
                    f.sized_label("Your agents", 14.0, theme::strong());
                    let gap = (f.available_width() - 28.0).max(0.0);
                    if gap > 0.0 {
                        f.space(gap);
                    }
                    f.sized_label("1", 12.0, theme::mono_muted(state.theme));
                });
                f.space(6.0);
                let agent_card = RegionStyle::new()
                    .fill(palette.card)
                    .corner_radius(12.0)
                    .padding_xy(20.0, 16.0)
                    .full_width(true)
                    .min_height(54.0);
                f.region(&agent_card, |f| {
                    let row_style = RegionStyle::new().full_width(true).padding_xy(4.0, 4.0);
                    let id = format!("profiles.row.{}", p.name);
                    let display_name = if p.name == "default" {
                        "Hermes"
                    } else {
                        p.name.as_str()
                    };
                    if ctx.track(f, id, |f| {
                        f.clickable_region(&row_style, |f| {
                            f.horizontal_centered(38.0, |f| {
                                crate::view::widgets::hermes_avatar(f, 36.0);
                                f.space(2.0);
                                f.list(|f| {
                                    f.list(|f| {
                                        f.sized_label(display_name, 14.0, theme::strong());
                                        f.sized_label(
                                            "Default · This device",
                                            12.0,
                                            theme::muted(state.theme),
                                        );
                                    });
                                });
                                let gap = (f.available_width() - 546.0).max(16.0);
                                f.space(gap);
                                f.icon_color(Icon::ChevronRight, 13.0, palette.muted);
                            });
                        })
                    }) {
                        ctx.page_ui(PAGE, "select", json!(p.name));
                    }
                });
                f.space(26.0);
                f.horizontal(|f| {
                    f.space(22.0);
                    f.sized_label("All agents", 14.0, theme::strong());
                });
                f.space(6.0);
                let shared_card = RegionStyle::new()
                    .fill(palette.card)
                    .corner_radius(12.0)
                    .padding_xy(20.0, 14.0)
                    .full_width(true)
                    .min_height(46.0);
                f.region(&shared_card, |f| {
                    f.horizontal_centered(36.0, |f| {
                        f.list(|f| {
                            f.list(|f| {
                                f.sized_label("AI accounts & keys", 14.0, theme::strong());
                                f.sized_label(
                                    "Shared by all your agents. Managed in Settings.",
                                    12.5,
                                    theme::muted(state.theme),
                                );
                            });
                        });
                        let gap = (f.available_width() - 120.0).max(8.0);
                        f.space(gap);
                        let link_style = RegionStyle::new().corner_radius(4.0).padding_xy(6.0, 6.0);
                        if f.clickable_region(&link_style, |f| {
                            f.sized_label(
                                "Open in Settings",
                                13.0,
                                theme::accent_strong(state.theme),
                            );
                        }) {
                            ctx.emit(Action::Navigate {
                                page: Page::Settings,
                            });
                        }
                    });
                });
            }
            Remote::Ready(_) => {
                let reserved = BUTTON_ROW_H
                    + if page.flash.is_some() {
                        BUTTON_ROW_H
                    } else {
                        0.0
                    };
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
                let shown = &profiles[offset..(offset + fit_rows).min(profiles.len())];
                f.horizontal(|f| {
                    list(f, state, page, ctx, shown);
                    f.vertical(|f| side(f, state, page, ctx, &at));
                });
            }
        }
    });
}

const PLAIN: ButtonKind = ButtonKind::Standard;

/// A button published as `profiles.action.<id>` while it is enabled; true when clicked.
fn button(
    f: &mut Frame<'_>,
    ctx: &mut ViewCtx,
    kind: ButtonKind,
    enabled: bool,
    text: &str,
    id: &str,
) -> bool {
    ctx.track_if(f, enabled, format!("profiles.action.{id}"), |f| {
        f.enabled(enabled, |f| f.button_with(text, kind))
    })
}

fn toolbar(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &mut Cursor,
    (offset, fit_rows, total): (usize, usize, usize),
) {
    f.horizontal(|f| {
        if button(f, ctx, PLAIN, !page.form.open, "New profile", "new") {
            ctx.page_ui(PAGE, "new", Value::Null);
        }
        if button(f, ctx, PLAIN, true, "Refresh", "refresh") {
            ctx.page_ui(PAGE, "refresh", Value::Null);
        }
        if total > fit_rows {
            let last = (offset + fit_rows).min(total);
            let text = format!("{}–{last} of {total}", offset + 1);
            f.styled_label(&text, theme::muted(state.theme));
            if button(f, ctx, PLAIN, offset > 0, "Previous", "prev") {
                ctx.page_ui(PAGE, "scroll", json!(offset.saturating_sub(fit_rows)));
            }
            if button(f, ctx, PLAIN, last < total, "Next", "next") {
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

fn list(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx, shown: &[Profile]) {
    let columns = [column(NAME_W), column(MODEL_W), column(ROLE_W)];
    let muted = theme::muted(state.theme);
    let own = TextStyle {
        color: Some(theme::palette(state.theme).primary),
        ..TextStyle::default()
    };
    let size = theme::TEXT_SIZE;
    let drawn = f.grid("profiles.list", &columns, |grid| {
        for title in ["Profile", "Model", ""] {
            grid.cell(|f| section(f, state.theme, title));
        }
        for profile in shown {
            let selected = page.selected.as_deref() == Some(profile.name.as_str());
            let id = format!("profiles.row.{}", profile.name);
            let clicked = grid.cell(|f| {
                let name = fit(f, &profile.name, size, NAME_W - 12.0);
                ctx.track(f, id, |f| f.selectable_row(&name, selected))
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
            if button(f, ctx, ButtonKind::Primary, !saving, text, "create") {
                ctx.page_ui(PAGE, "create", Value::Null);
            }
            if button(f, ctx, PLAIN, !saving, "Cancel", "cancel") {
                ctx.page_ui(PAGE, "cancel_new", Value::Null);
            }
        } else if let Some(profile) = profile {
            if button(f, ctx, PLAIN, true, "Copy launch command", "copy") {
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
                if button(f, ctx, ButtonKind::Primary, dirty, text, "save") {
                    ctx.page_ui(PAGE, "soul_save", Value::Null);
                }
                if button(f, ctx, PLAIN, dirty, "Revert", "revert") {
                    ctx.page_ui(PAGE, "soul_revert", Value::Null);
                }
            }
        } else {
            f.styled_label("Pick a profile.", theme::muted(state.theme));
        }
    });
    let height = (at.rest() - BUTTON_ROW_H).max(420.0);
    let view = ScrollOptions::new("profiles.side", height);
    ctx.scroll(f, &view, |f, ctx| {
        if page.form.open {
            form(f, state, &page.form, ctx);
        } else if let Some(profile) = profile {
            detail(f, state, page, profile, ctx);
        }
    });
}

fn form(f: &mut Frame<'_>, state: &AppState, form: &Form, ctx: &mut ViewCtx) {
    let muted = theme::muted(state.theme);
    crate::view::widgets::card(f, state.theme, |f| {
        f.styled_label("New profile", theme::strong());
        let columns = [column(FORM_LABEL_W), column(FORM_FIELD_W)];
        let drawn = f.grid("profiles.form", &columns, |grid| {
            grid.cell(|f| f.styled_label("Name", muted));
            let mut name = form.name.clone();
            if grid.cell(|f| ctx.track(f, "profiles.form.name", |f| f.text_field(&mut name))) {
                ctx.page_ui(PAGE, "form_name", json!(name));
            }
        });
        if drawn.is_err() {
            f.label("New profile");
        }
        if let Some(error) = &form.error {
            f.styled_label(error, theme::destructive(state.theme));
        }
        f.sized_label("Lowercase letters, numbers, '-' or '_'. The profile starts from the default settings with its own memory, skills and sessions; open it with `hermes desktop --profile <name>`.", theme::HINT_SIZE, theme::muted(state.theme));
    });
}

fn detail(f: &mut Frame<'_>, state: &AppState, page: &State, profile: &Profile, ctx: &mut ViewCtx) {
    let muted = theme::muted(state.theme);
    let is_own = page.own.as_deref() == Some(profile.name.as_str());
    let room = f.available_width() - 130.0;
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
    crate::view::widgets::card(f, state.theme, |f| {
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
    crate::view::widgets::card(f, state.theme, |f| {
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
                let mut text = page.soul_text().to_string();
                if ctx.track(f, "profiles.soul", |f| f.text_area(&mut text, SOUL_ROWS)) {
                    ctx.page_ui(PAGE, "soul_edit", json!(text));
                }
                if !soul.exists && page.draft.is_none() {
                    f.styled_label("This profile has no SOUL.md yet; saving creates it.", muted);
                }
            }
        }
    });
}
