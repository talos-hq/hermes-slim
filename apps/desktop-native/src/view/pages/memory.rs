//! Memory page: the provider, the entries of `MEMORY.md` / `USER.md`, and the open
//! entry's card (read, edit, delete). State and fetches live in `model/pages/memory.rs`.
//!
//! Same layout as the Messaging page (`kit.rs`): a status card, one scroll
//! region of fixed-height rows, and a bottom card whose text sits in a fixed-height
//! region so the page's geometry is known.

use super::kit::notice;
use super::kit::{Lay, Row};
use crate::model::pages::memory::{of_source, Confirm, Entry, Open, Source, State, Status};
use crate::model::pages::messaging::Load;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{button_width, fit, push_right};
use crate::view::ViewCtx;
use kernal_api::gfx::{
    ButtonKind, Edge, Frame, Icon, PaneOptions, RegionStyle, ScrollOptions, TextAreaOptions,
    TextRole,
};
use serde_json::{json, Value};

const PAGE: Page = Page::Memory;
/// Tallest the open entry's text region gets.
const BODY_H: f32 = 180.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.memory;
    let palette = theme::palette(state.theme);
    let empty_ready = page.entries.ready().is_some_and(Vec::is_empty) && page.confirm.is_none();
    if empty_ready {
        let mut head = Lay::new(ctx);
        super::top_controls(f, state);
        f.centered_column(1024.0, 20.0, |f| {
            f.horizontal(|f| {
                f.space(22.0);
                f.list(|f| {
                    f.list(|f| {
                        f.sized_label("Library", 38.0, theme::display(state.theme));
                        f.sized_label(
                            "Images, files and links your agents made or saved, all in one place.",
                            13.5,
                            theme::muted(state.theme),
                        );
                    });
                });
            });
            f.space(26.0);
            // Portal Library tabs (`All 0 | Images 0 | Files 0 | Links 0` at x=248..503) + 2px active bar + search (`x=921..1180`) + refresh (`x=1188..1225`).
            head.line(f, |f, row| {
                f.space(22.0);
                f.vertical(|f| {
                    f.horizontal(|f| {
                        f.sized_label("All", 13.5, theme::strong());
                        f.space(4.0);
                        f.sized_label("0", 11.5, theme::mono_muted(state.theme));
                    });
                    f.space(4.0);
                    f.region(
                        &RegionStyle::new()
                            .fill(palette.foreground)
                            .width(30.0)
                            .min_height(2.0),
                        |_| {},
                    );
                });
                for tab in ["Images", "Files", "Links"] {
                    f.space(20.0);
                    f.vertical(|f| {
                        f.horizontal(|f| {
                            f.sized_label(tab, 13.5, theme::muted(state.theme));
                            f.space(4.0);
                            f.sized_label("0", 11.5, theme::mono_muted(state.theme));
                        });
                        f.space(6.0);
                    });
                }

                let gap = (f.available_width() - 318.0).max(8.0);
                f.space(gap);
                let search_box = RegionStyle::new()
                    .fill(palette.pill)
                    .border(palette.border)
                    .corner_radius(6.0)
                    .padding_xy(10.0, 5.0)
                    .width(240.0);
                f.region(&search_box, |f| {
                    f.horizontal(|f| {
                        f.icon_color(Icon::Search, 14.0, palette.muted);
                        f.sized_label("Search library", 13.0, theme::muted(state.theme));
                    });
                });
                f.space(4.0);
                let refresh_btn = RegionStyle::new()
                    .fill(palette.pill)
                    .border(palette.border)
                    .corner_radius(6.0)
                    .padding_xy(9.0, 5.0);
                if row.track(f, "memory.action.refresh", |f| {
                    f.clickable_region(&refresh_btn, |f| {
                        f.sized_label("↻", 13.0, theme::muted(state.theme));
                    })
                }) {
                    ctx.page_ui(PAGE, "refresh", Value::Null);
                }
            });
            f.divider_line(palette.border);
            f.space(3.0);
            super::kit::state_card(
                f,
                state.theme,
                "Nothing here yet",
                "Images, files and links from your recent chats show up here.",
            );
        });
        head.commit(ctx);
        notice(f, state, ctx);
        return;
    }
    let mut head = Lay::new(ctx);
    super::top_controls(f, state);
    f.centered_column(1024.0, 20.0, |f| {
        f.sized_label("Library", 38.0, theme::display(state.theme));
        f.space(4.0);
        f.sized_label(
            "Images, files and links your agents made or saved, all in one place.",
            13.0,
            theme::muted(state.theme),
        );
        f.space(14.0);
        header(f, state, ctx, &mut head);
    });
    head.commit(ctx);
    notice(f, state, ctx);
    if page.open_entry().is_some() {
        f.pane(&PaneOptions::fit("memory.detail", Edge::Bottom), |f| {
            f.space(theme::SPACING);
            f.centered_column(965.0, 32.0, |f| detail(f, state, ctx));
        });
    }
    let mut lay = Lay::new(ctx);
    let region = f.tracked(|f| {
        f.scroll_with(&ScrollOptions::fill("memory"), |f| {
            f.centered_column(965.0, 32.0, |f| {
                entries(f, state, ctx, &mut lay);
                lay.space(f, 24.0);
            });
        })
    });
    lay.commit_in(ctx, region.rect);
}

/// Height of the region showing `text`: its lines, between two rows and `BODY_H`.
fn body_height(text: &str) -> f32 {
    let lines = text.lines().map(|line| 1 + line.len() / 110).sum::<usize>();
    (lines as f32 * 17.0 + 24.0).clamp(58.0, BODY_H)
}

fn bytes(count: u64) -> String {
    match count {
        0..=1023 => format!("{count} B"),
        _ => format!("{:.1} KB", count as f64 / 1024.0),
    }
}

/// A right-aligned run of buttons: `(hit id, label, event, value)`.
fn buttons(
    f: &mut Frame<'_>,
    ctx: &mut ViewCtx,
    row: &mut Row<'_>,
    list: &[(&str, &str, &str, Value)],
) {
    let width: f32 = list.iter().map(|b| button_width(f, b.1)).sum();
    push_right(
        f,
        width + theme::SPACING * list.len().saturating_sub(1) as f32,
    );
    for (id, label, event, value) in list {
        if row.button(f, *id, label) {
            ctx.page_ui(PAGE, event, value.clone());
        }
    }
}

fn header(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.memory;
    let muted = theme::muted(state.theme);
    lay.card(f, |f, lay| {
        lay.line(f, |f, row| {
            if page.confirm == Some(Confirm::Reset) {
                f.styled_label(
                    "Erase stored memory? This cannot be undone.",
                    theme::destructive(state.theme),
                );
                let choices = [
                    (
                        "memory.action.reset_all",
                        "Everything",
                        "confirm_reset",
                        json!("all"),
                    ),
                    (
                        "memory.action.reset_memory",
                        "MEMORY.md",
                        "confirm_reset",
                        json!("memory"),
                    ),
                    (
                        "memory.action.reset_user",
                        "USER.md",
                        "confirm_reset",
                        json!("user"),
                    ),
                    ("memory.action.cancel", "Keep", "cancel", Value::Null),
                ];
                buttons(f, ctx, row, &choices);
                return;
            }
            let (role, text) = status_line(page);
            let mut list = vec![("memory.action.refresh", "Refresh", "refresh", Value::Null)];
            if page.status.ready().is_some() && !page.busy() {
                list.push(("memory.action.reset", "Reset", "reset", Value::Null));
            }
            let room = f.available_width() - 140.0;
            f.status(&fit(f, &text, theme::TEXT_SIZE, room), role);
            buttons(f, ctx, row, &list);
        });
        lay.line(f, |f, _| {
            let text = provider_line(page);
            f.styled_label(&fit(f, &text, theme::TEXT_SIZE, f.available_width()), muted);
        });
    });
}

fn status_line(page: &State) -> (TextRole, String) {
    match &page.status {
        Load::Idle => (TextRole::Secondary, "Not connected to a gateway".into()),
        Load::Loading => (TextRole::Accent, "Loading memory…".into()),
        Load::Unavailable => (
            TextRole::Warning,
            "This gateway does not report memory status".into(),
        ),
        Load::Failed(message) => (TextRole::Danger, message.clone()),
        Load::Ready(status) => {
            let mut parts = vec![if status.active.is_empty() {
                "Built-in memory".to_string()
            } else {
                format!("Memory provider {}", status.active)
            }];
            parts.push(format!("MEMORY.md {}", bytes(status.memory_bytes)));
            parts.push(format!("USER.md {}", bytes(status.user_bytes)));
            if let Some(entries) = page.entries.ready() {
                parts.push(match entries.len() {
                    1 => "1 entry".to_string(),
                    count => format!("{count} entries"),
                });
            }
            if page.refreshing > 0 {
                parts.push("refreshing…".into());
            }
            (TextRole::Success, parts.join("  ·  "))
        }
    }
}

fn provider_line(page: &State) -> String {
    let Some(Status {
        active, providers, ..
    }) = page.status.ready()
    else {
        return "The agent keeps what it learns in MEMORY.md and USER.md.".into();
    };
    if providers.is_empty() {
        return "No external memory provider is installed. The agent keeps what it learns in MEMORY.md and USER.md.".into();
    }
    let rows: Vec<String> = providers
        .iter()
        .map(|provider| {
            let state = match (
                provider.name == *active,
                provider.available,
                provider.configured,
            ) {
                (true, true, true) => "active",
                (true, _, _) => "active, not ready",
                (false, true, true) => "ready",
                (false, true, false) => "needs setup",
                (false, false, _) => "unavailable",
            };
            format!("{} ({state})", provider.name)
        })
        .collect();
    format!("Providers: {}", rows.join("  ·  "))
}

fn entries(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.memory;
    let muted = theme::muted(state.theme);
    let list = match &page.entries {
        Load::Ready(list) => list,
        Load::Idle => {
            return lay.line(f, |f, _| {
                f.styled_label("Connect to a gateway to see its memory.", muted);
            })
        }
        Load::Loading => return lay.line(f, |f, _| f.status("Loading entries…", TextRole::Accent)),
        Load::Unavailable => {
            return lay.line(f, |f, _| {
                f.styled_label(
                    "This gateway cannot list memory entries (no learning graph).",
                    muted,
                );
            })
        }
        Load::Failed(message) => {
            return lay.line(f, |f, _| {
                f.status(
                    &fit(f, message, theme::TEXT_SIZE, f.available_width() - 30.0),
                    TextRole::Danger,
                );
            })
        }
    };
    let sections = [
        (
            Source::Memory,
            "AGENT NOTES",
            "Nothing yet. The agent adds notes here as it learns about your projects.",
        ),
        (
            Source::Profile,
            "USER PROFILE",
            "Nothing yet. The agent records your preferences here.",
        ),
    ];
    for (source, title, empty) in sections {
        let count = of_source(list, source).count();
        lay.line(f, |f, _| {
            f.sized_label(title, theme::HEADER_SIZE, theme::accent_strong(state.theme));
            let text = format!("{}  ·  {count}", source.file());
            f.sized_label(&text, theme::HINT_SIZE, theme::muted(state.theme));
        });
        if count == 0 {
            lay.line(f, |f, _| f.styled_label(empty, muted));
        }
        lay.list(f, |f, lay| {
            for entry in of_source(list, source) {
                entry_row(f, ctx, lay, page, entry);
            }
        });
        lay.space(f, 4.0);
    }
    let external = page
        .status
        .ready()
        .map(|status| status.active.as_str())
        .unwrap_or_default();
    if !external.is_empty() {
        lay.line(f, |f, _| {
            let text =
                format!("What {external} stores lives in that service and is not listed here.");
            f.styled_label(&text, muted);
        });
    }
}

fn entry_row(f: &mut Frame<'_>, ctx: &mut ViewCtx, lay: &mut Lay, page: &State, entry: &Entry) {
    lay.line(f, |f, row| {
        let selected = page.open.as_ref().is_some_and(|open| open.id == entry.id);
        let title = fit(
            f,
            &entry.title,
            theme::TEXT_SIZE,
            f.available_width() - 16.0,
        );
        let id = format!("memory.row.{}", entry.slot());
        if row.select(f, id, &title, selected) {
            ctx.page_ui(PAGE, "select", json!(entry.id));
        }
    });
}

fn detail(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.memory;
    let Some((open, entry)) = page.open_entry() else {
        return;
    };
    let muted = theme::muted(state.theme);
    let mut lay = Lay::new(ctx);
    lay.card(f, |f, lay| {
        lay.line(f, |f, _| {
            let room = f.available_width() - 120.0;
            f.styled_label(
                &fit(f, &entry.title, theme::TEXT_SIZE, room),
                theme::strong(),
            );
            f.styled_label(entry.source.file(), muted);
        });
        lay.line(f, |f, row| actions(f, state, ctx, row, open));
        match (&open.draft, &open.content) {
            (Some(draft), _) => {
                // The box is as tall as the draft (three to twelve rows), not the card.
                let mut text = draft.clone();
                let options = TextAreaOptions::new().rows(3, 12).monospace(true);
                let edited = lay.track(f, "memory.edit.input", |f| {
                    f.enabled(!open.saving, |f| f.text_area_with(&mut text, &options))
                });
                if edited.changed {
                    ctx.page_ui(PAGE, "draft", json!(text));
                }
            }
            (None, Load::Ready(content)) => {
                lay.block(f, None, body_height(content), |f| f.code_box(content))
            }
            (None, Load::Loading | Load::Idle) => {
                lay.block(f, None, body_height(&entry.preview) + 26.0, |f| {
                    f.status("Loading…", TextRole::Accent);
                    f.code_box(&entry.preview);
                })
            }
            (None, Load::Unavailable) => {
                lay.block(f, None, body_height(&entry.preview) + 26.0, |f| {
                    f.status(
                        "This entry changed on disk. Refresh to see the current list.",
                        TextRole::Warning,
                    );
                    f.code_box(&entry.preview);
                })
            }
            (None, Load::Failed(message)) => {
                lay.block(f, None, body_height(&entry.preview) + 26.0, |f| {
                    f.status(message, TextRole::Danger);
                    f.code_box(&entry.preview);
                })
            }
        }
    });
    lay.commit(ctx);
}

fn actions(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, row: &mut Row<'_>, open: &Open) {
    let page = &state.pages.memory;
    let click = |f: &mut Frame<'_>,
                 ctx: &mut ViewCtx,
                 row: &mut Row<'_>,
                 id: &str,
                 label: &str,
                 event: &str| {
        if row.button(f, id, label) {
            ctx.page_ui(PAGE, event, Value::Null);
        }
    };
    if page.confirm == Some(Confirm::Delete) {
        f.styled_label(
            "Delete this entry? This cannot be undone.",
            theme::destructive(state.theme),
        );
        click(
            f,
            ctx,
            row,
            "memory.action.confirm_delete",
            "Delete",
            "confirm_delete",
        );
        click(f, ctx, row, "memory.action.cancel", "Keep", "cancel");
        return;
    }
    if open.draft.is_some() {
        if open.saving {
            f.status("Saving…", TextRole::Accent);
            return;
        }
        if row.button_with(f, "memory.action.save", "Save", ButtonKind::Primary) {
            ctx.page_ui(PAGE, "save", Value::Null);
        }
        click(
            f,
            ctx,
            row,
            "memory.action.cancel_edit",
            "Cancel",
            "cancel_edit",
        );
        return;
    }
    if let Some(content) = open.content.ready() {
        if !page.busy() {
            click(f, ctx, row, "memory.action.edit", "Edit", "edit");
        }
        if row.button(f, "memory.action.copy", "Copy") {
            f.copy_text(content);
        }
    }
    if !page.busy() {
        click(f, ctx, row, "memory.action.delete", "Delete", "delete");
    }
    if row.button(f, "memory.action.close", "Close") {
        ctx.page_ui(PAGE, "select", json!(open.id));
    }
}
