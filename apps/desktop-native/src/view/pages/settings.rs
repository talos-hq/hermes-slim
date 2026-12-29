//! Settings page: appearance, a curated set of config keys, and provider API keys.
//! State and requests live in `model/pages/settings.rs`.

use crate::model::pages::settings::{text_of, EnvVar, Field, Kind, State};
use crate::model::pages::Remote;
use crate::model::{Action, AppState, Page, ThemeChoice};
use crate::theme;
use crate::view::widgets::{card, hint, input_sized};
use crate::view::{FocusOwner, ViewCtx};
use kernal_api::gfx::{
    ButtonKind, Edge, Frame, Icon, PaneOptions, RegionStyle, ScrollOptions, TextRole,
};
use serde_json::json;

const PAGE: Page = Page::Settings;
const FIELD_W: f32 = 280.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.settings;
    let muted = theme::muted(state.theme);
    let palette = theme::palette(state.theme);
    if page.key_open.is_none() {
        if ctx.key_field_open {
            ctx.secret.clear();
        }
        ctx.focus_close(FocusOwner::Secret);
    }
    ctx.key_field_open = page.key_open.is_some();
    if let Some(key) = &page.key_open {
        f.pane(&PaneOptions::fit("settings.key", Edge::Bottom), |f| {
            f.space(theme::SPACING);
            f.centered_column(660.0, 24.0, |f| {
                card(f, state.theme, |f| key_editor(f, page, key, ctx));
            });
        });
    } else if page.dirty() || page.saving {
        f.pane(
            &PaneOptions::fit("settings.savebar", Edge::Bottom)
                .fill(palette.background)
                .padding(10.0),
            |f| {
                f.centered_column(629.0, 20.0, |f| {
                    save_bar(f, state, page, ctx);
                });
            },
        );
    }
    ctx.scroll(f, &ScrollOptions::fill("settings"), |f, ctx| {
        super::top_controls(f, state);
        f.centered_column(629.0, 20.0, |f| {
            // Portal Settings header row: 38px Oswald title + tight subtitle (`y=112`) + 288px search pill right.
            f.list(|f| {
                f.list(|f| {
                    f.horizontal(|f| {
                        f.space(18.0);
                        f.sized_label("Settings", 38.0, theme::display(state.theme));
                        let gap = (f.available_width() - 314.0).max(0.0);
                        if gap > 0.0 {
                            f.space(gap);
                        }
                        f.vertical(|f| {
                            f.space(12.0);
                            let search_pill = RegionStyle::new()
                                .fill(palette.card)
                                .border(theme::control_border(state.theme))
                                .corner_radius(6.0)
                                .padding_xy(10.0, 8.0)
                                .width(268.0);
                            f.region(&search_pill, |f| {
                                f.horizontal(|f| {
                                    f.icon_color(Icon::Search, 14.0, palette.muted);
                                    f.sized_label("Search settings…", 13.0, muted);
                                    let push = (f.available_width() - 40.0).max(0.0);
                                    if push > 0.0 {
                                        f.space(push);
                                    }
                                    f.sized_label("Ctrl K", 11.0, theme::mono_muted(state.theme));
                                });
                            });
                        });
                    });
                    f.horizontal(|f| {
                        f.space(18.0);
                        f.sized_label(
                            "How Hermes works for you, across every agent. Settings for a single agent live on that\nagent's page.",
                            13.5,
                            muted,
                        );
                    });
                });
            });
            f.space(30.0);

            // Lavender Portal info banner matching Electron Settings (`y=179..297`, `Got it` + `Go to agent settings`).
            let banner = RegionStyle::new()
                .fill(palette.primary_soft)
                .corner_radius(14.0)
                .padding_xy(20.0, 21.0)
                .full_width(true)
                .min_height(74.0);
            f.region(&banner, |f| {
                f.horizontal(|f| {
                    f.list(|f| {
                        f.list(|f| {
                            f.sized_label("These settings apply to every agent", 14.0, theme::strong());
                            f.sized_label(
                                "Each agent also has its own settings: its AI model, instructions,\ntools, and when it asks you first. Change those on the agent's\npage.",
                                12.5,
                                muted,
                            );
                        });
                    });
                    let gap = (f.available_width() - 190.0).max(8.0);
                    f.space(gap);
                    f.vertical(|f| {
                        f.space(25.0);
                        f.horizontal(|f| {
                            f.sized_label("Got it", 12.5, theme::strong());
                            f.space(8.0);
                            let agent_btn = RegionStyle::new()
                                .fill(palette.primary_soft)
                                .border(if state.theme == ThemeChoice::Dark {
                                    palette.border
                                } else {
                                    kernal_api::gfx::Color::rgb(0xb8, 0xb8, 0xc8)
                                })
                                .corner_radius(6.0)
                                .padding_xy(10.0, 5.0);
                            if f.clickable_region(&agent_btn, |f| {
                                f.sized_label("Go to agent settings", 12.0, theme::strong());
                            }) {
                                ctx.emit(Action::Navigate { page: Page::Profiles });
                            }
                        });
                    });
                });
            });
            f.space(31.0);

            // Section 1: Your account and data (`y=340`, card `y=389..593`).
            f.horizontal(|f| {
                f.space(18.0);
                f.list(|f| {
                    f.list(|f| {
                        f.sized_label("Your account and data", 14.0, theme::strong());
                        f.sized_label("Who is signed in, your plan, what you have used, and your past chats.", 13.0, muted);
                    });
                });
            });
            f.space(8.0);
            let group_card = RegionStyle::new()
                .fill(palette.card)
                .corner_radius(12.0)
                .padding_xy(18.0, 14.0)
                .full_width(true);
            f.region(&group_card, |f| {
                settings_nav_row(f, state.theme, Icon::Users, "Account & Plan", "Your Nous account, plan and billing");
                f.space(3.5);
                f.divider_line(palette.border);
                f.space(3.5);
                settings_nav_row(f, state.theme, Icon::Link, "Usage", "How much AI you have used, by model and by agent");
                f.space(3.5);
                f.divider_line(palette.border);
                f.space(3.5);
                settings_nav_row(f, state.theme, Icon::Archive, "Chats & History", "Archiving old chats, and where new chats start");
            });
            f.space(35.0);

            // Section 2: AI models (`y=637`, card `y=685..764`).
            f.horizontal(|f| {
                f.space(18.0);
                f.list(|f| {
                    f.list(|f| {
                        f.sized_label("AI models", 14.0, theme::strong());
                        f.sized_label("The accounts and keys this agent uses to reach AI models.", 13.0, muted);
                    });
                });
            });
            f.space(10.0);
            card(f, state.theme, |f| {
                let row = RegionStyle::new().full_width(true).padding_xy(2.0, 2.0);
                if f.clickable_region(&row, |f| {
                    settings_nav_row(f, state.theme, Icon::Bolt, "Providers & Keys", "Manage the accounts and API keys the active agent uses to access AI models.");
                }) {
                    ctx.emit(Action::Navigate { page: Page::Models });
                }
            });
            f.space(22.0);

            // Section 3: Appearance & live config controls (below the fold, scrollable for E2E & users).
            f.sized_label("Look and feel", 14.0, theme::strong());
            f.space(2.0);
            f.sized_label("Theme and display preferences.", 12.5, muted);
            f.space(10.0);
            card(f, state.theme, |f| {
                f.horizontal(|f| {
                    for (choice, slug, label) in [
                        (ThemeChoice::Light, "light", "Portal light"),
                        (ThemeChoice::Dark, "dark", "Portal dark"),
                    ] {
                        let id = format!("settings.theme.{slug}");
                        if ctx.track(f, id, |f| f.radio(state.theme == choice, label))
                            && state.theme != choice
                        {
                            ctx.emit(Action::ToggleTheme);
                        }
                    }
                });
            });
            f.space(16.0);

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
            f.space(16.0);
            match &page.keys {
                Remote::Ready(keys) => api_keys(f, state, page, keys, ctx),
                Remote::Failed(message) => f.status(message, TextRole::Danger),
                Remote::Loading => f.status("Loading API keys…", TextRole::Accent),
                Remote::Idle => {}
            }
            f.space(32.0);
        });
    });
}

fn settings_nav_row(
    f: &mut Frame<'_>,
    choice: ThemeChoice,
    icon: Icon,
    title: &str,
    subtitle: &str,
) {
    let palette = theme::palette(choice);
    f.horizontal_centered(34.0, |f| {
        f.space(6.0);
        f.icon_color(icon, 16.0, palette.muted);
        f.space(4.0);
        f.list(|f| {
            f.list(|f| {
                f.sized_label(title, 13.5, theme::strong());
                f.sized_label(subtitle, 12.0, theme::muted(choice));
            });
        });
        let gap = (f.available_width() - 12.0).max(0.0);
        if gap > 0.0 {
            f.space(gap);
        }
        f.icon_color(Icon::ChevronRight, 13.0, palette.muted);
    });
}

fn save_bar(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    f.horizontal(|f| {
        let ready = page.dirty() && !page.saving && state.connection.is_ready();
        let save_pill = RegionStyle::new()
            .fill(palette.primary)
            .corner_radius(6.0)
            .padding_xy(14.0, 7.0);
        if ctx.track_if(f, ready, "settings.save", |f| {
            f.enabled(ready, |f| {
                f.clickable_region(&save_pill, |f| {
                    f.sized_label("Save changes", 13.0, theme::on_primary());
                })
            })
        }) {
            ctx.page_ui(PAGE, "save", json!(null));
        }
        if ctx.track_if(f, ready, "settings.revert", |f| {
            f.enabled(ready, |f| f.button_with("Revert", ButtonKind::Secondary))
        }) {
            ctx.page_ui(PAGE, "revert", json!(null));
        }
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
                section_card(f, state, page, section, &fields[start..index], ctx);
            }
            (section, start) = (field.section.as_str(), index);
        }
    }
    if fields.len() > start {
        section_card(f, state, page, section, &fields[start..], ctx);
    }
}

fn section_card(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    title: &str,
    fields: &[Field],
    ctx: &mut ViewCtx,
) {
    card(f, state.theme, |f| {
        f.styled_label(title, theme::strong());
        for field in fields {
            let value = page.value(&field.key);
            let edit = |ctx: &mut ViewCtx, value: serde_json::Value| {
                ctx.page_ui(PAGE, "edit", json!({ "key": field.key, "value": value }))
            };
            match field.kind {
                Kind::Boolean => {
                    let mut on = value.as_bool().unwrap_or(false);
                    let id = format!("settings.toggle.{}", field.key);
                    if ctx.track(f, id, |f| f.toggle(&mut on, &field.label)) {
                        edit(ctx, json!(on));
                    }
                }
                Kind::Select => {
                    f.horizontal(|f| {
                        f.label(&field.label);
                        let current = text_of(&value);
                        for option in &field.options {
                            let id = format!("settings.option.{}.{option}", field.key);
                            if ctx.track(f, id, |f| f.radio(&current == option, option))
                                && &current != option
                            {
                                edit(ctx, json!(option));
                            }
                        }
                    });
                }
                Kind::String | Kind::Number => {
                    f.horizontal(|f| {
                        let mut text = text_of(&value);
                        let id = format!("settings.field.{}", field.key);
                        // An unset value shows that it is unset instead of an empty box.
                        if ctx.track(f, id.clone(), |f| {
                            input_sized(
                                f,
                                state.theme,
                                &id,
                                FIELD_W,
                                &mut text,
                                "not set (default)",
                            )
                        }) {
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
    card(f, state.theme, |f| {
        f.styled_label("API keys", theme::strong());
        f.styled_label(
            "Stored in the profile's .env file. A saved key is never shown again in full.",
            muted,
        );
        let needle = page.key_filter.trim().to_lowercase();
        let shown: Vec<&EnvVar> = keys
            .iter()
            .filter(|key| {
                needle.is_empty()
                    || key.key.to_lowercase().contains(&needle)
                    || key.provider.to_lowercase().contains(&needle)
                    // The key being edited stays on screen whatever the filter says.
                    || page.key_open.as_deref() == Some(key.key.as_str())
            })
            .collect();
        f.horizontal(|f| {
            let mut filter = page.key_filter.clone();
            if ctx.track(f, "settings.key.filter", |f| {
                input_sized(
                    f,
                    state.theme,
                    "settings.key.filter",
                    FIELD_W,
                    &mut filter,
                    "Filter by provider or variable",
                )
            }) {
                ctx.page_ui(PAGE, "key_filter", json!(filter));
            }
            let set = keys.iter().filter(|key| key.is_set).count();
            hint(
                f,
                state.theme,
                &format!("{} of {} shown · {set} set", shown.len(), keys.len()),
            );
        });
        for key in shown {
            key_row(f, state, page, key, ctx);
        }
        if keys.is_empty() {
            f.styled_label("The gateway reports no provider keys.", muted);
        }
    });
}

fn key_row(f: &mut Frame<'_>, state: &AppState, page: &State, key: &EnvVar, ctx: &mut ViewCtx) {
    let open = page.key_open.as_deref() == Some(key.key.as_str());
    let free = !page.key_busy && !open;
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
        hint(f, state.theme, &detail);
        f.enabled(!page.key_busy, |f| {
            let label = if key.is_set { "Replace" } else { "Add key" };
            let id = format!("settings.key.open.{}", key.key);
            if !open && ctx.track_if(f, free, id, |f| f.button(label)) {
                ctx.secret.clear();
                ctx.page_ui(PAGE, "key_open", json!({ "key": key.key }));
            }
            let id = format!("settings.key.remove.{}", key.key);
            if key.is_set
                && !open
                && ctx.track_if(f, free, id, |f| f.button_with("Remove", ButtonKind::Ghost))
            {
                ctx.page_ui(PAGE, "remove_key", json!({ "key": key.key }));
            }
        });
    });
}

/// The secret field of the key being added or replaced.
fn key_editor(f: &mut Frame<'_>, page: &State, key: &str, ctx: &mut ViewCtx) {
    ctx.focus_open(FocusOwner::Secret);
    let label = format!("New value for {key}");
    f.styled_label(&label, theme::strong());
    ctx.focus_field(f, FocusOwner::Secret);
    let tracked = f.tracked(|f| f.secret_input_labelled(&label, &mut ctx.secret, false));
    ctx.hit("settings.key.input", tracked.rect);
    let input = tracked.inner;
    f.horizontal(|f| {
        let filled = !ctx.secret.trim().is_empty() && !page.key_busy;
        let save = ctx.track_if(f, filled, "settings.key.save", |f| {
            f.enabled(filled, |f| f.primary_button("Save key"))
        });
        if (save || input.submitted) && filled {
            let value = std::mem::take(&mut ctx.secret);
            ctx.page_ui(PAGE, "set_key", json!({ "key": key, "value": value }));
        }
        if ctx.track(f, "settings.key.cancel", |f| f.secondary_button("Cancel")) {
            ctx.secret.clear();
            ctx.page_ui(PAGE, "key_close", json!(null));
        }
    });
}
