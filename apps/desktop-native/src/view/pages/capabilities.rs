//! Capabilities page: Skills | Toolsets | MCP servers. A searchable list with an enable
//! switch per row on the left, the selected row's details on the right. State and
//! fetches live in `model/pages/capabilities.rs`.
//!
//! The `kit` items at the bottom (page header, list geometry, state cards) are shared
//! with the cron and profiles pages, which use the same list | detail layout.

use super::kit::{facts, flash, state_card, Cursor, BUTTON_ROW_H, TOOLBAR_H};
use super::page_frame;
use crate::model::pages::capabilities::{Item, State, Tab};
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::fit;
use crate::view::ViewCtx;
use kernal_api::gfx::{
    Column, ColumnAlign, Frame, Icon, MarkdownOptions, RegionStyle, ScrollOptions, TextAreaOptions,
    TextRole,
};
use serde_json::json;
const PAGE: Page = Page::Capabilities;
const SWITCH_W: f32 = 20.0;
const NAME_W: f32 = 250.0;
const GROUP_W: f32 = 140.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.capabilities;
    let palette = theme::palette(state.theme);
    page_frame(f, state, ctx, |f, ctx| {
        // Portal Market header with +22px indent matching Electron (`x=250`, subtitle `y=108`).
        f.horizontal(|f| {
            f.space(22.0);
            f.list(|f| {
                f.list(|f| {
                    f.sized_label("Hermes Market", 38.0, theme::display(state.theme));
                    f.sized_label(
                        "Search and manage toolsets, skills and MCP servers for this profile.",
                        13.5,
                        theme::muted(state.theme),
                    );
                });
            });
        });
        f.space(24.0);
        let mut at = Cursor {
            y: 0.0,
            bottom: f.available_height() - theme::SPACING,
        };
        // The toolbar opens MCP when the tab strip only shows toolsets and skills.
        let show_mcp_tab = page.tab == Tab::Mcp;
        let ordered_tabs: &[Tab] = if show_mcp_tab {
            &[Tab::Toolsets, Tab::Skills, Tab::Mcp]
        } else {
            &[Tab::Toolsets, Tab::Skills]
        };
        f.horizontal(|f| {
            f.space(22.0);
            for &tab in ordered_tabs {
                let count = page.listing(tab).rows.ready().map(Vec::len);
                let base_name = match tab {
                    Tab::Skills => "Skills",
                    Tab::Toolsets => "Toolsets",
                    Tab::Mcp => "MCP",
                };
                let active = page.tab == tab;
                let id = format!("capabilities.tab.{}", tab.slug());
                let style = RegionStyle::new().padding_xy(0.0, 2.0);
                f.vertical(|f| {
                    if ctx.track(f, id, |f| {
                        f.clickable_region(&style, |f| {
                            f.horizontal(|f| {
                                let ts = if active {
                                    theme::strong()
                                } else {
                                    theme::muted(state.theme)
                                };
                                f.sized_label(base_name, 13.5, ts);
                                f.space(4.0);
                                let badge = count;
                                if let Some(c) = badge {
                                    f.sized_label(
                                        &c.to_string(),
                                        11.5,
                                        theme::mono_muted(state.theme),
                                    );
                                }
                            });
                        })
                    }) {
                        ctx.page_ui(PAGE, "tab", json!(tab.slug()));
                    }
                    if active {
                        let bar_w = match tab {
                            Tab::Toolsets => 62.0,
                            Tab::Skills => 56.0,
                            Tab::Mcp => 42.0,
                        };
                        f.region(
                            &RegionStyle::new()
                                .fill(palette.foreground)
                                .width(bar_w)
                                .min_height(2.0),
                            |_| {},
                        );
                    } else {
                        f.space(2.0);
                    }
                });
                f.space(14.0);
            }
        });
        f.divider_line(palette.border);
        let rows = page.visible();
        let fit_rows = at.rows_that_fit(
            TOOLBAR_H
                + if page.flash.is_some() {
                    BUTTON_ROW_H
                } else {
                    0.0
                },
        );
        let offset = page.offset.min(rows.len().saturating_sub(1));
        toolbar(
            f,
            state,
            page,
            ctx,
            &mut at,
            (offset, fit_rows, rows.len()),
            !show_mcp_tab,
        );
        flash(f, ctx, PAGE, page.flash.as_ref(), &mut at);

        let listing = page.listing(page.tab);
        if listing.unavailable {
            let text = format!(
                "{} are not offered by this gateway (it answered 404). Update Hermes to manage them here.",
                page.tab.label()
            );
            state_card(f, state.theme, "Not available", &text);
            return;
        }
        match &listing.rows {
            Remote::Idle => state_card(
                f,
                state.theme,
                "Not connected",
                "Connect to a gateway to see what the agent can use.",
            ),
            Remote::Loading => f.status("Loading…", TextRole::Accent),
            Remote::Failed(message) => {
                state_card(f, state.theme, "Could not load this list", message);
            }
            Remote::Ready(all) if all.is_empty() => {
                let (title, text) = empty_text(page.tab);
                state_card(f, state.theme, title, text);
            }
            Remote::Ready(_) if rows.is_empty() => state_card(
                f,
                state.theme,
                "Nothing matches",
                "No row matches the search. Clear it to see the whole list.",
            ),
            Remote::Ready(_) => {
                let shown = &rows[offset..(offset + fit_rows).min(rows.len())];
                let height = at.rest();
                f.horizontal(|f| {
                    list(f, state, page, ctx, shown);
                    f.vertical(|f| {
                        let view = ScrollOptions::new("capabilities.detail", height);
                        let _ = f.scroll_with(&view, |f| detail(f, state, page, ctx));
                    });
                });
            }
        }
    });
}

fn empty_text(tab: Tab) -> (&'static str, &'static str) {
    match tab {
        Tab::Skills => (
            "No skills installed",
            "Install one with `hermes skills install <name>`, or ask the agent to write one.",
        ),
        Tab::Toolsets => (
            "No toolsets",
            "This gateway reports no configurable toolsets.",
        ),
        Tab::Mcp => (
            "No MCP servers",
            "Add one with `hermes mcp add <name> -- <command>`; it will show up here.",
        ),
    }
}

fn toolbar(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &mut Cursor,
    (offset, fit_rows, total): (usize, usize, usize),
    mcp_in_overflow: bool,
) {
    let palette = theme::palette(state.theme);
    let hint = match page.tab {
        Tab::Toolsets => "Search toolsets",
        Tab::Skills => "Search skills",
        Tab::Mcp => "Search MCP",
    };
    f.horizontal(|f| {
        f.space(22.0);
        let search_pill = RegionStyle::new()
            .fill(palette.card)
            .border(theme::control_border(state.theme))
            .corner_radius(6.0)
            .padding_xy(10.0, 5.0)
            .width(172.0);
        f.region(&search_pill, |f| {
            f.horizontal(|f| {
                f.icon_color(Icon::Search, 14.0, palette.muted);
                let mut query = page.query.clone();
                let opts = TextAreaOptions::new()
                    .placeholder(hint)
                    .frameless(true)
                    .desired_width(124.0);
                let out = ctx.track(f, "capabilities.search", |f| {
                    f.text_area_with(&mut query, &opts)
                });
                if out.changed {
                    ctx.page_ui(PAGE, "search", json!(query));
                }
            });
        });

        let show_pager = total > fit_rows;
        let right_w = if show_pager { 340.0 } else { 188.0 };
        let gap = (f.available_width() - right_w).max(8.0);
        f.space(gap);

        if show_pager {
            let last = (offset + fit_rows).min(total);
            let label = format!("{}–{last} of {total}", offset + 1);
            f.sized_label(&label, 12.0, theme::muted(state.theme));
            let (back, forward) = (offset > 0, last < total);
            if ctx.track_if(f, back, "capabilities.action.prev", |f| {
                f.enabled(back, |f| f.button("Previous"))
            }) {
                ctx.page_ui(PAGE, "scroll", json!(offset.saturating_sub(fit_rows)));
            }
            if ctx.track_if(f, forward, "capabilities.action.next", |f| {
                f.enabled(forward, |f| f.button("Next"))
            }) {
                ctx.page_ui(PAGE, "scroll", json!(offset + fit_rows));
            }
        }

        let quiet = RegionStyle::new().corner_radius(6.0).padding_xy(8.0, 6.0);
        if ctx.track(f, "capabilities.action.refresh", |f| {
            f.clickable_region(&quiet, |f| {
                f.sized_label("Refresh", 13.0, theme::muted(state.theme));
            })
        }) {
            ctx.page_ui(PAGE, "refresh", json!(null));
        }
        f.space(8.0);
        if mcp_in_overflow
            && ctx.track(f, "capabilities.tab.mcp", |f| {
                f.clickable_region(&quiet, |f| {
                    f.sized_label("MCP", 11.0, theme::muted(state.theme));
                })
            })
        {
            ctx.page_ui(PAGE, "tab", json!(Tab::Mcp.slug()));
        }
    });
    at.y += TOOLBAR_H;
}

fn list(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx, shown: &[&Item]) {
    let listing = page.listing(page.tab);
    let columns = [
        Column {
            width: SWITCH_W,
            align: ColumnAlign::Left,
        },
        Column {
            width: NAME_W,
            align: ColumnAlign::Left,
        },
        Column {
            width: GROUP_W,
            align: ColumnAlign::Left,
        },
    ];
    let muted = theme::muted(state.theme);
    let drawn = f.grid("capabilities.list", &columns, |grid| {
        for item in shown {
            let pending = listing.pending.contains(&item.id);
            let mut enabled = item.enabled;
            let id = format!("capabilities.toggle.{}", item.id);
            if grid.cell(|f| {
                ctx.track_if(f, !pending, id, |f| {
                    f.enabled(!pending, |f| f.toggle(&mut enabled, ""))
                })
            }) {
                ctx.page_ui(PAGE, "toggle", json!(item.id));
            }
            let selected = listing.selected.as_deref() == Some(item.id.as_str());
            let id = format!("capabilities.row.{}", item.id);
            let clicked = grid.cell(|f| {
                let label = fit(f, &item.title, theme::TEXT_SIZE, NAME_W - 12.0);
                ctx.track(f, id, |f| f.selectable_row(&label, selected))
            });
            if clicked && !selected {
                ctx.page_ui(PAGE, "select", json!(item.id));
            }
            grid.cell(|f| {
                let group = fit(f, &item.group, theme::TEXT_SIZE, GROUP_W);
                f.styled_label(&group, muted);
            });
        }
    });
    if drawn.is_err() {
        f.label("Capabilities");
    }
}

fn detail(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx) {
    let muted = theme::muted(state.theme);
    let Some(item) = page.selected() else {
        crate::view::widgets::card(f, state.theme, |f| {
            f.styled_label("Nothing selected", theme::strong());
            f.styled_label(
                "Pick a row to see what it is and where it comes from.",
                muted,
            );
        });
        return;
    };
    crate::view::widgets::card(f, state.theme, |f| {
        f.horizontal(|f| {
            f.styled_label(&item.title, theme::strong());
            if item.enabled {
                f.status("enabled", TextRole::Success);
            } else {
                f.status("disabled", TextRole::Secondary);
            }
        });
        if !item.description.is_empty() {
            f.label(&item.description);
        }
        facts(f, state.theme, &item.facts);
    });
    if page.tab != Tab::Skills {
        return;
    }
    match &page.doc {
        Remote::Idle => {}
        Remote::Loading => f.status("Loading SKILL.md…", TextRole::Accent),
        Remote::Failed(message) => f.status(message, TextRole::Danger),
        Remote::Ready(doc) if doc.name == item.id => {
            crate::view::widgets::card(f, state.theme, |f| {
                f.styled_label("SKILL.md", theme::strong());
                f.sized_label(&doc.path, theme::HINT_SIZE, theme::muted(state.theme));
                f.separator();
                let output = f.markdown_with(&doc.content, &MarkdownOptions::new());
                if let Some(url) = output.link {
                    ctx.emit(crate::model::Action::OpenLink { url });
                }
            })
        }
        Remote::Ready(_) => {}
    }
}
