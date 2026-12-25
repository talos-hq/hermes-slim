//! Settings page: appearance, a curated set of config keys, and provider API keys.
//! State and requests live in `model/pages/settings.rs`.

use super::page_frame;
use crate::model::pages::settings::{text_of, EnvVar, Field, Kind, State};
use crate::model::pages::Remote;
use crate::model::{Action, AppState, Page, ThemeChoice};
use crate::theme;
use crate::view::{FocusOwner, ViewCtx, CARD_PAD};
use kernal_api::gfx::{Frame, TextRole};
use serde_json::json;

const PAGE: Page = Page::Settings;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.settings;
    let muted = theme::muted(state.theme);
    page_frame(f, state, ctx, |f, ctx| {
        f.space(12.0);
        f.heading("Settings");
        save_bar(f, state, page, ctx);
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
        match (&page.config, &page.fields) {
            (Remote::Failed(message), _) | (_, Remote::Failed(message)) => {
                f.status(message, TextRole::Danger)
            }
            (Remote::Ready(_), Remote::Ready(fields)) => sections(f, state, page, fields, ctx),
            (Remote::Idle, _) => {
                f.styled_label("Connect to a gateway to edit its settings.", muted)
            }
            _ => f.status("Loading settings…", TextRole::Accent),
        }
        match &page.keys {
            Remote::Ready(keys) => api_keys(f, state, page, keys, ctx),
            Remote::Failed(message) => f.status(message, TextRole::Danger),
            Remote::Loading => f.status("Loading API keys…", TextRole::Accent),
            Remote::Idle => {}
        }
    });
}

fn save_bar(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx) {
    let row = ctx.mark(f, (0.0, 0.0));
    f.horizontal(|f| {
        let ready = page.dirty() && !page.saving && state.connection.is_ready();
        let from = ctx.mark_x(f, (0.0, 0.0), row);
        f.enabled(ready, |f| {
            if f.button("Save changes") {
                ctx.page_ui(PAGE, "save", json!(null));
            }
            if ready {
                ctx.hit_between("settings.save", from, ctx.mark_x(f, (0.0, 0.0), row));
            }
            if f.button("Revert") {
                ctx.page_ui(PAGE, "revert", json!(null));
            }
        });
        let note = match (page.saving, page.edits.len()) {
            (true, _) => "Saving…".to_string(),
            (false, 0) => {
                "Changes are written to config.yaml and apply to new sessions.".to_string()
            }
            (false, 1) => "1 unsaved change".to_string(),
            (false, n) => format!("{n} unsaved changes"),
        };
        f.styled_label(&note, theme::muted(state.theme));
    });
}

fn sections(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    fields: &[Field],
    ctx: &mut ViewCtx,
) {
    let mut section = "";
    let mut start = 0;
    for (index, field) in fields.iter().enumerate() {
        if field.section != section {
            if index > start {
                card(f, state, page, section, &fields[start..index], ctx);
            }
            (section, start) = (field.section.as_str(), index);
        }
    }
    if fields.len() > start {
        card(f, state, page, section, &fields[start..], ctx);
    }
}

fn card(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    title: &str,
    fields: &[Field],
    ctx: &mut ViewCtx,
) {
    f.card(|f| {
        f.styled_label(title, theme::strong());
        for field in fields {
            let value = page.value(&field.key);
            let edit = |ctx: &mut ViewCtx, value: serde_json::Value| {
                ctx.page_ui(PAGE, "edit", json!({ "key": field.key, "value": value }))
            };
            match field.kind {
                Kind::Boolean => {
                    let mut on = value.as_bool().unwrap_or(false);
                    if f.toggle(&mut on, &field.label) {
                        edit(ctx, json!(on));
                    }
                }
                Kind::Select => {
                    let row = ctx.mark(f, CARD_PAD);
                    f.horizontal(|f| {
                        f.label(&field.label);
                        let current = text_of(&value);
                        for option in &field.options {
                            let from = ctx.mark_x(f, CARD_PAD, row);
                            if f.radio(&current == option, option) && &current != option {
                                edit(ctx, json!(option));
                            }
                            let id = format!("settings.option.{}.{option}", field.key);
                            ctx.hit_between(id, from, ctx.mark_x(f, CARD_PAD, row));
                        }
                    });
                }
                Kind::String | Kind::Number => {
                    f.horizontal(|f| {
                        let mut text = text_of(&value);
                        if f.text_field(&mut text) {
                            edit(ctx, json!(text));
                        }
                        f.styled_label(&field.label, theme::muted(state.theme));
                    });
                }
            }
        }
    });
}

fn api_keys(f: &mut Frame<'_>, state: &AppState, page: &State, keys: &[EnvVar], ctx: &mut ViewCtx) {
    let muted = theme::muted(state.theme);
    f.card(|f| {
        f.styled_label("API keys", theme::strong());
        f.styled_label(
            "Stored in the profile's .env file. A saved key is never shown again in full.",
            muted,
        );
        if page.key_open.is_none() && ctx.focus_owner == FocusOwner::Secret {
            ctx.secret.clear();
            ctx.focus_owner = FocusOwner::Composer;
        }
        for key in keys {
            let open = page.key_open.as_deref() == Some(key.key.as_str());
            let row = ctx.mark(f, CARD_PAD);
            f.horizontal(|f| {
                let role = if key.is_set {
                    TextRole::Success
                } else {
                    TextRole::Secondary
                };
                f.status(&key.provider, role);
                let detail = if key.is_set {
                    format!("{}  {}", key.key, key.redacted)
                } else {
                    key.key.clone()
                };
                f.styled_label(&detail, theme::muted_small(state.theme));
                f.enabled(!page.key_busy, |f| {
                    let from = ctx.mark_x(f, CARD_PAD, row);
                    if !open && f.button(if key.is_set { "Replace" } else { "Add key" }) {
                        ctx.secret.clear();
                        ctx.page_ui(PAGE, "key_open", json!({ "key": key.key }));
                    }
                    let middle = ctx.mark_x(f, CARD_PAD, row);
                    if key.is_set && !open && f.button("Remove") {
                        ctx.page_ui(PAGE, "remove_key", json!({ "key": key.key }));
                    }
                    if !page.key_busy && !open {
                        ctx.hit_between(format!("settings.key.open.{}", key.key), from, middle);
                        if key.is_set {
                            let end = ctx.mark_x(f, CARD_PAD, row);
                            ctx.hit_between(
                                format!("settings.key.remove.{}", key.key),
                                middle,
                                end,
                            );
                        }
                    }
                });
            });
            if open {
                if ctx.focus_owner != FocusOwner::Secret {
                    f.clear_keyboard_focus();
                    ctx.focus_owner = FocusOwner::Secret;
                }
                let input = f.secret_input_labelled(
                    &format!("New value for {}", key.key),
                    &mut ctx.secret,
                    false,
                );
                let row = ctx.mark(f, CARD_PAD);
                f.horizontal(|f| {
                    let filled = !ctx.secret.trim().is_empty() && !page.key_busy;
                    if filled {
                        let from = ctx.mark_x(f, CARD_PAD, row);
                        let width = super::super::widgets::button_width(f, "Save key");
                        ctx.hit_tall("settings.key.save", from, width);
                    }
                    if (f.enabled(filled, |f| f.primary_button("Save key"))
                        || (input.submitted && filled))
                        && filled
                    {
                        let value = std::mem::take(&mut ctx.secret);
                        ctx.page_ui(PAGE, "set_key", json!({ "key": key.key, "value": value }));
                    }
                    if f.secondary_button("Cancel") {
                        ctx.secret.clear();
                        ctx.page_ui(PAGE, "key_close", json!(null));
                    }
                });
            }
        }
        if keys.is_empty() {
            f.styled_label("The gateway reports no provider keys.", muted);
        }
    });
}
