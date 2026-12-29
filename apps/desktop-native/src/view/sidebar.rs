//! Docked 340px Portal Chats panel (rendered only on `Page::Chat`).
//!
//! Matches `apps/desktop/src/app/redesign/tokens/sidebar.css`:
//! - `Chats` 32px Oswald display title + Filter & Search icon buttons
//! - `New chat` 40px soft-pill button with `CTRL` `N` monospace keycaps
//! - `Agents ⌄` header with lavender count badge
//! - `• This device / Connected` machine card + blue-bordered `Hermes` agent card
//! - Rounded session rows (`Untitled chat` when on landing, or visible sessions)

use super::widgets::{age, input};
use super::{retained::Content, FocusOwner, ViewCtx};
use crate::model::{Action, AppState, Page, SessionRow};
use crate::theme;
use kernal_api::gfx::{Frame, Icon, RegionStyle, ScrollOptions, TextStyle};

const ROW_H: f32 = 40.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);

    f.tracked(|f| {
        ctx.retain(f, Content::Header(state.search_open), |f, ctx| {
            header(f, state, ctx)
        });
    });

    // Inline search field when search is active (keeps `sidebar.search` reachable).
    if state.search_open || !state.session_filter.is_empty() {
        f.space(8.0);
        search_field(f, state, ctx);
    }

    f.space(17.0);

    // `Agents ⌄` section header (y=161) + lavender count pill `1` + new chat icon.
    f.horizontal(|f| {
        f.space(4.0);
        f.sized_label("Agents", 12.5, theme::muted(state.theme));
        f.icon_color(Icon::ChevronDown, 12.0, palette.muted);
        let gap = (f.available_width() - 48.0).max(0.0);
        if gap > 0.0 {
            f.space(gap);
        }
        let badge = RegionStyle::new()
            .fill(palette.primary_soft)
            .corner_radius(10.0)
            .padding_xy(7.0, 2.0);
        f.region(&badge, |f| {
            f.sized_label("1", 11.5, theme::accent_strong(state.theme));
        });
        f.space(4.0);
        f.icon_color(Icon::Chat, 14.0, palette.muted);
    });

    f.space(7.0);

    // Machine group + Agent card container (`• This device` / `Connected` / `Hermes`).
    let visible = state.visible_sessions();
    let count_label = match visible.len() {
        0 => "No chats yet".to_string(),
        1 => "1 chat".to_string(),
        n => format!("{n} chats"),
    };
    let machine_fill = if state.theme == crate::model::ThemeChoice::Light {
        kernal_api::gfx::Color::rgb(0xf8, 0xf8, 0xf9)
    } else {
        palette.pill
    };
    let machine_card = RegionStyle::new()
        .fill(machine_fill)
        .corner_radius(12.0)
        .padding_xy(8.0, 6.0)
        .full_width(true);
    f.region(&machine_card, |f| {
        f.tracked(|f| {
            let content = Content::Agent(state.profile.clone(), visible.len());
            ctx.retain(f, content, |f, _| agent(f, state, &count_label));
        });
        // Session list rows (or `Untitled chat` active pill on landing).
        if visible.is_empty() && state.active.is_none() {
            let untitled = RegionStyle::new()
                .fill(palette.nav_active)
                .corner_radius(6.0)
                .padding_xy(12.0, 9.0)
                .full_width(true);
            f.region(&untitled, |f| {
                f.sized_label("Untitled chat", 13.0, theme::strong());
            });
        } else if !visible.is_empty() {
            // Keep the machine card tightly sized when only 1 session exists, and expand smoothly
            // to fill the full available sidebar height when many sessions exist (no dead bottom void).
            let list_h = if visible.len() <= 1 {
                ROW_H
            } else {
                let max_h = (f.available_height() - 16.0).max(ROW_H);
                (visible.len() as f32 * 48.0).clamp(ROW_H, max_h)
            };
            let view = ScrollOptions::new("sessions", list_h);
            if visible.len() > 16 {
                // Session cards are 20 points high with 8 points of padding on each side.
                // scroll_rows adds theme spacing between them.
                let first = ctx.order.len();
                let tracked = f.tracked(|f| {
                    f.scroll_rows(&view, 36., visible.len(), |f, index| {
                        session_row(f, state, ctx, visible[index]);
                    })
                });
                ctx.clip(first, tracked.rect);
                return;
            }
            ctx.scroll(f, &view, |f, ctx| {
                let labels = visible
                    .iter()
                    .map(|row| super::retained::SessionLabel {
                        id: row.session_id.clone(),
                        title: row.label().to_owned(),
                        stamp: age(state.now, row.last_active_at),
                        running: row.running,
                        selected: state.active_id() == Some(row.session_id.as_str()),
                    })
                    .collect();
                ctx.retain(f, Content::Sessions(labels), |f, ctx| {
                    for row in &visible {
                        session_row(f, state, ctx, row);
                    }
                });
            });
        }
    });
}

fn search_field(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    if state.search_open {
        ctx.focus_open(FocusOwner::Search);
    } else {
        ctx.focus_close(FocusOwner::Search);
    }
    let mut text = state.session_filter.clone();
    ctx.focus_field(f, FocusOwner::Search);
    let edited = ctx.track(f, "sidebar.search", |f| {
        input(f, state.theme, &mut text, "Search chats…")
    });
    if edited {
        if !state.search_open {
            ctx.emit(Action::OpenSearch);
        }
        ctx.emit(Action::FilterEdited { text });
    }
    if state.search_open
        && !state.session_filter.is_empty()
        && ctx.track(f, "sidebar.search.clear", |f| {
            f.selectable_row("Clear search", false)
        })
    {
        ctx.emit(Action::CloseSearch);
    }
}

fn session_row(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, row: &SessionRow) {
    let palette = theme::palette(state.theme);
    let selected = state.page == Page::Chat && state.active_id() == Some(row.session_id.as_str());
    let mut style = RegionStyle::new()
        .corner_radius(6.0)
        .padding_xy(12.0, 8.0)
        .full_width(true)
        .min_height(20.0);
    if selected {
        let sel_fill = if state.theme == crate::model::ThemeChoice::Light {
            kernal_api::gfx::Color::rgb(0xec, 0xec, 0xee)
        } else {
            palette.nav_active
        };
        style = style.fill(sel_fill);
    }
    let stamp = age(state.now, row.last_active_at);
    let marker = if row.running { "• " } else { "" };
    let id = format!("sidebar.session.{}", row.session_id);
    let stamp_width = f.text_width(&stamp, 11.5);
    let stamp_w = if stamp.is_empty() {
        0.
    } else {
        stamp_width + 12.
    };
    let clicked = f.tracked(|f| {
        f.clickable_region(&style, |f| {
            f.horizontal(|f| {
                let max_label_w = (f.available_width() - stamp_w - 8.0).max(40.0);
                let title = ctx
                    .text
                    .fit(f, &format!("{marker}{}", row.label()), 13.0, max_label_w);
                let ts = if selected {
                    theme::strong()
                } else {
                    TextStyle {
                        color: Some(palette.foreground),
                        ..Default::default()
                    }
                };
                f.sized_label(&title, 13.0, ts);
                if !stamp.is_empty() {
                    let gap = (f.available_width() - stamp_width - 2.0).max(0.0);
                    if gap > 0.0 {
                        f.space(gap);
                    }
                    f.sized_label(&stamp, 11.5, theme::muted(state.theme));
                }
            });
        })
    });
    ctx.hit(id, clicked.rect);
    if clicked.inner {
        ctx.emit(Action::SelectSession {
            session_id: row.session_id.clone(),
        });
    }
}

fn header(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    // Header: `Chats` 30px display title (y≈34) + compact square Filter / Search icon buttons.
    f.space(4.0);
    f.horizontal(|f| {
        f.space(4.0);
        f.sized_label("Chats", 30.0, theme::display(state.theme));
        let gap = (f.available_width() - 68.0).max(0.0);
        if gap > 0.0 {
            f.space(gap);
        }
        let icon_btn = RegionStyle::new()
            .fill(palette.pill)
            .corner_radius(6.0)
            .padding_xy(7.0, 6.0);
        f.vertical(|f| {
            f.space(6.0);
            f.horizontal(|f| {
                f.region(&icon_btn, |f| {
                    f.icon_color(Icon::Filter, 15.0, palette.muted);
                });
                f.space(4.0);
                let search_clicked = ctx.track(f, "sidebar.search.toggle", |f| {
                    f.clickable_region(&icon_btn, |f| {
                        f.icon_color(Icon::Search, 15.0, palette.muted);
                    })
                });
                if search_clicked {
                    if state.search_open {
                        ctx.emit(Action::CloseSearch);
                    } else {
                        ctx.emit(Action::OpenSearch);
                    }
                }
            });
        });
    });

    f.space(13.0);

    // `New chat` 40px pill button (y=97..137) with right-aligned `CTRL` `N` keycaps.
    let new_chat_style = RegionStyle::new()
        .fill(palette.pill)
        .corner_radius(6.0)
        .padding_xy(12.0, 9.0)
        .full_width(true)
        .min_height(20.0);
    let new_clicked = ctx.track(f, "sidebar.new_session", |f| {
        f.clickable_region(&new_chat_style, |f| {
            f.horizontal(|f| {
                f.icon_color(Icon::Chat, 15.0, palette.foreground);
                f.space(4.0);
                f.sized_label(
                    "New chat",
                    13.5,
                    TextStyle {
                        color: Some(palette.foreground),
                        strong: true,
                        ..Default::default()
                    },
                );
                let gap = (f.available_width() - 66.0).max(0.0);
                if gap > 0.0 {
                    f.space(gap);
                }
                let keycap = RegionStyle::new()
                    .fill(palette.nav_active)
                    .corner_radius(3.0)
                    .padding_xy(5.0, 2.0);
                f.region(&keycap, |f| {
                    f.sized_label("CTRL", 10.5, theme::mono_muted(state.theme));
                });
                f.space(3.0);
                f.region(&keycap, |f| {
                    f.sized_label("N", 10.5, theme::mono_muted(state.theme));
                });
            });
        })
    });
    if new_clicked {
        ctx.emit(Action::NewSession);
    }
}

fn agent(f: &mut Frame<'_>, state: &AppState, count_label: &str) {
    let palette = theme::palette(state.theme);
    f.horizontal(|f| {
        f.space(4.0);
        f.sized_label("•", 14.0, theme::success_text(state.theme));
        f.sized_label("This device", 12.5, theme::strong());
        let gap = (f.available_width() - 102.0).max(0.0);
        if gap > 0.0 {
            f.space(gap);
        }
        f.sized_label("Connected", 12.0, theme::success_text(state.theme));
        f.space(4.0);
        f.icon_color(Icon::Plus, 12.0, palette.muted);
        f.icon_color(Icon::ChevronDown, 12.0, palette.muted);
    });
    f.space(4.0);

    // Active Agent card with 1px royal-blue accent outline & soft lavender diagonal wash matching Electron.
    let agent_card_light = RegionStyle::new()
        .border(palette.primary)
        .border_width(1.0)
        .corner_radius(9.0)
        .padding_xy(10.0, 10.5)
        .full_width(true)
        .min_height(36.0);
    let agent_card_dark = agent_card_light.fill(palette.surface);
    let render_agent_body = |f: &mut Frame<'_>| {
        f.horizontal_centered(34.0, |f| {
            super::widgets::hermes_avatar(f, 32.0);
            f.list(|f| {
                f.list(|f| {
                    let name = if state.profile.is_empty() || state.profile == "default" {
                        "Hermes"
                    } else {
                        state.profile.as_str()
                    };
                    f.sized_label(name, 13.5, theme::strong());
                    f.sized_label(count_label, 11.5, theme::muted(state.theme));
                });
            });
            let gap = (f.available_width() - 16.0).max(0.0);
            if gap > 0.0 {
                f.space(gap);
            }
            f.icon_color(Icon::ChevronDown, 13.0, palette.muted);
        });
    };
    if state.theme == crate::model::ThemeChoice::Light {
        let (bg_size, bg_rgba) = super::widgets::agent_card_bg_data();
        f.image_region(
            "portal.agent.card.bg",
            bg_size,
            bg_rgba,
            &agent_card_light,
            render_agent_body,
        );
    } else {
        f.region(&agent_card_dark, render_agent_body);
    }
}
