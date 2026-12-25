//! Capabilities page: Skills | Toolsets | MCP servers. A searchable list with an enable
//! switch per row on the left, the selected row's details on the right. State and
//! fetches live in `model/pages/capabilities.rs`.
//!
//! The `kit` items at the bottom (page header, list geometry, state cards) are shared
//! with the cron and profiles pages, which use the same list | detail layout.

use super::kit::{
    facts, flash, header, state_card, Cursor, BUTTON_ROW_H, FIELD_W, GRID_INSET, GRID_ROW_H,
    SEARCH_FIELD_H, TOOLBAR_H,
};
use super::page_frame;
use crate::model::pages::capabilities::{Item, State, Tab};
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{button_width, fit};
use crate::view::{ViewCtx, ROW_H};
use kernal_api::gfx::{Column, ColumnAlign, Frame, MarkdownOptions, ScrollOptions, TextRole};
use serde_json::json;

const PAGE: Page = Page::Capabilities;
const SWITCH_W: f32 = 20.0;
const NAME_W: f32 = 250.0;
const GROUP_W: f32 = 140.0;
const TAB_W: f32 = 132.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.capabilities;
    page_frame(f, state, ctx, |f, ctx| {
        let mut at = header(
            f,
            ctx,
            state.theme,
            "Capabilities",
            "Skills, toolsets and MCP servers the agent can use. Changes apply to new sessions.",
        );
        tabs(f, page, ctx, &mut at);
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
        toolbar(f, state, page, ctx, &mut at, (offset, fit_rows, rows.len()));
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
                    list(f, state, page, ctx, &at, shown);
                    f.vertical(|f| {
                        let view = ScrollOptions::new("capabilities.detail", height);
                        let _ = f.scroll_with(&view, |f| detail(f, state, page));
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

fn tabs(f: &mut Frame<'_>, page: &State, ctx: &mut ViewCtx, at: &mut Cursor) {
    let columns = [Column {
        width: TAB_W,
        align: ColumnAlign::Left,
    }; 3];
    let drawn = f.grid("capabilities.tabs", &columns, |grid| {
        for (index, tab) in Tab::ALL.into_iter().enumerate() {
            let count = page.listing(tab).rows.ready().map(Vec::len);
            let label = match count {
                Some(count) => format!("{} ({count})", tab.label()),
                None => tab.label().to_string(),
            };
            let x = at.left + (TAB_W + theme::SPACING) * index as f32;
            ctx.hit(
                format!("capabilities.tab.{}", tab.slug()),
                [x, at.y + GRID_INSET, TAB_W, ROW_H],
            );
            if grid.cell(|f| f.selectable_row(&label, page.tab == tab)) && page.tab != tab {
                ctx.page_ui(PAGE, "tab", json!(tab.slug()));
            }
        }
    });
    if drawn.is_err() {
        f.label("Capabilities");
    }
    at.y += GRID_INSET + GRID_ROW_H;
}

fn toolbar(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &mut Cursor,
    (offset, fit_rows, total): (usize, usize, usize),
) {
    let y = at.y + 1.0;
    f.horizontal(|f| {
        f.styled_label("Search", theme::muted(state.theme));
        let x = ctx.right_edge() - f.available_width();
        ctx.hit("capabilities.search", [x, at.y, FIELD_W, SEARCH_FIELD_H]);
        let mut query = page.query.clone();
        if f.text_field(&mut query) {
            ctx.page_ui(PAGE, "search", json!(query));
        }
        let x = ctx.right_edge() - f.available_width();
        ctx.hit(
            "capabilities.action.refresh",
            [x, y, button_width(f, "Refresh"), ROW_H],
        );
        if f.button("Refresh") {
            ctx.page_ui(PAGE, "refresh", json!(null));
        }
        if total > fit_rows {
            let last = (offset + fit_rows).min(total);
            let label = format!("{}–{last} of {total}", offset + 1);
            f.styled_label(&label, theme::muted(state.theme));
            let (back, forward) = (offset > 0, last < total);
            let x = ctx.right_edge() - f.available_width();
            if back {
                ctx.hit(
                    "capabilities.action.prev",
                    [x, y, button_width(f, "Previous"), ROW_H],
                );
            }
            if f.enabled(back, |f| f.button("Previous")) {
                ctx.page_ui(PAGE, "scroll", json!(offset.saturating_sub(fit_rows)));
            }
            let x = ctx.right_edge() - f.available_width();
            if forward {
                ctx.hit(
                    "capabilities.action.next",
                    [x, y, button_width(f, "Next"), ROW_H],
                );
            }
            if f.enabled(forward, |f| f.button("Next")) {
                ctx.page_ui(PAGE, "scroll", json!(offset + fit_rows));
            }
        }
    });
    at.y += TOOLBAR_H;
}

fn list(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &Cursor,
    shown: &[&Item],
) {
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
        for (index, item) in shown.iter().enumerate() {
            let y = at.y + GRID_INSET + GRID_ROW_H * index as f32;
            let pending = listing.pending.contains(&item.id);
            if !pending {
                ctx.hit(
                    format!("capabilities.toggle.{}", item.id),
                    [at.left, y, SWITCH_W, ROW_H],
                );
            }
            let mut enabled = item.enabled;
            if grid.cell(|f| f.enabled(!pending, |f| f.toggle(&mut enabled, ""))) {
                ctx.page_ui(PAGE, "toggle", json!(item.id));
            }
            let name_x = at.left + SWITCH_W + theme::SPACING;
            ctx.hit(
                format!("capabilities.row.{}", item.id),
                [name_x, y, NAME_W, ROW_H],
            );
            let selected = listing.selected.as_deref() == Some(item.id.as_str());
            let clicked = grid.cell(|f| {
                let label = fit(f, &item.title, theme::TEXT_SIZE, NAME_W - 12.0);
                f.selectable_row(&label, selected)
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

fn detail(f: &mut Frame<'_>, state: &AppState, page: &State) {
    let muted = theme::muted(state.theme);
    let Some(item) = page.selected() else {
        f.card(|f| {
            f.styled_label("Nothing selected", theme::strong());
            f.styled_label(
                "Pick a row to see what it is and where it comes from.",
                muted,
            );
        });
        return;
    };
    f.card(|f| {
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
        Remote::Ready(doc) if doc.name == item.id => f.card(|f| {
            f.styled_label("SKILL.md", theme::strong());
            f.styled_label(&doc.path, theme::muted_small(state.theme));
            f.separator();
            let _ = f.markdown_with(&doc.content, &MarkdownOptions::new());
        }),
        Remote::Ready(_) => {}
    }
}
