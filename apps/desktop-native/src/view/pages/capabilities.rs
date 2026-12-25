//! Capabilities page: Skills | Toolsets | MCP servers. A searchable list with an enable
//! switch per row on the left, the selected row's details on the right. State and
//! fetches live in `model/pages/capabilities.rs`.
//!
//! The `kit` items at the bottom (page header, list geometry, state cards) are shared
//! with the cron and profiles pages, which use the same list | detail layout.

use super::page_frame;
use crate::model::pages::capabilities::{Item, State, Tab};
use crate::model::pages::Remote;
use crate::model::{AppState, Notice, Page, ThemeChoice};
use crate::theme;
use crate::view::widgets::{button_width, fit};
use crate::view::ViewCtx;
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
                [x, at.y, TAB_W, ROW_H],
            );
            if grid.cell(|f| f.selectable_row(&label, page.tab == tab)) && page.tab != tab {
                ctx.page_ui(PAGE, "tab", json!(tab.slug()));
            }
        }
    });
    if drawn.is_err() {
        f.label("Capabilities");
    }
    at.y += GRID_ROW_H;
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
        ctx.hit("capabilities.search", [x, at.y, FIELD_W, FIELD_H]);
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
            let y = at.y + BESIDE_INSET + GRID_ROW_H * index as f32;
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

// ---- kit: shared by the list | detail pages (capabilities, cron, profiles) ---------

/// Height of a plain button or selectable row.
pub(super) const ROW_H: f32 = crate::view::ROW_H;
/// Vertical pitch of a grid of one-line rows (row + grid spacing).
pub(super) const GRID_ROW_H: f32 = 26.0;
/// A grid drawn beside a taller column starts this far below the row's top.
pub(super) const BESIDE_INSET: f32 = 10.0;
/// Height of a single-line text field.
pub(super) const FIELD_H: f32 = 18.0;
/// Width of a single-line text field.
pub(super) const FIELD_W: f32 = 280.0;
/// A horizontal row holding a text field, with the spacing under it.
pub(super) const TOOLBAR_H: f32 = FIELD_H + theme::SPACING;
/// A one-line label with the spacing under it.
pub(super) const LINE_H: f32 = 17.0 + theme::SPACING;
/// A horizontal row of plain buttons, with the spacing under it.
pub(super) const BUTTON_ROW_H: f32 = ROW_H + theme::SPACING;
/// The heading line with the spacing under it (measured).
const HEADING_H: f32 = 29.0 + theme::SPACING;

/// Where the next widget of a page body starts, in window pixels. The facade reports
/// no widget rects, so a page advances this by the known height of what it draws.
#[derive(Clone, Copy, Debug)]
pub(super) struct Cursor {
    pub left: f32,
    pub y: f32,
    /// Bottom edge of the page's scroll region.
    pub bottom: f32,
}

impl Cursor {
    /// Height left under the cursor.
    pub fn rest(&self) -> f32 {
        (self.bottom - self.y).max(40.0)
    }

    /// One-line rows of a grid beside the detail column that fit under the cursor once
    /// `reserved` pixels are drawn.
    pub fn rows_that_fit(&self, reserved: f32) -> usize {
        (((self.rest() - reserved - BESIDE_INSET) / GRID_ROW_H).floor() as usize).max(3)
    }
}

/// Page title and one-line summary; returns the cursor below them.
pub(super) fn header(
    f: &mut Frame<'_>,
    ctx: &ViewCtx,
    choice: ThemeChoice,
    title: &str,
    summary: &str,
) -> Cursor {
    let left = ctx.right_edge() - f.available_width();
    // The scroll region ends one spacing above the body's bottom edge.
    let bottom = ctx.body_bottom() - theme::SPACING;
    let top = ctx.body_bottom() - ctx.main_scroll_h;
    f.space(12.0);
    f.heading(title);
    f.styled_label(summary, theme::muted(choice));
    f.space(8.0);
    Cursor {
        left,
        y: top + 12.0 + HEADING_H + LINE_H + 8.0,
        bottom,
    }
}

/// A page's own one-line message (the chat notice is not visible from a page).
pub(super) fn flash(
    f: &mut Frame<'_>,
    ctx: &mut ViewCtx,
    page: Page,
    flash: Option<&Notice>,
    at: &mut Cursor,
) {
    let Some(flash) = flash else {
        return;
    };
    let slug = super::slug(page);
    f.horizontal(|f| {
        let role = if flash.error {
            TextRole::Danger
        } else {
            TextRole::Success
        };
        let room = f.available_width() - button_width(f, "Dismiss") - 40.0;
        f.status(&fit(f, &flash.text, theme::TEXT_SIZE, room), role);
        let x = ctx.right_edge() - f.available_width();
        ctx.hit(
            format!("{slug}.action.dismiss"),
            [x, at.y + 1.0, button_width(f, "Dismiss"), ROW_H],
        );
        if f.button("Dismiss") {
            ctx.page_ui(page, "dismiss", json!(null));
        }
    });
    at.y += BUTTON_ROW_H;
}

/// The card a page shows instead of its list: not connected, failed, empty, unavailable.
pub(super) fn state_card(f: &mut Frame<'_>, choice: ThemeChoice, title: &str, text: &str) {
    f.card(|f| {
        f.styled_label(title, theme::strong());
        f.styled_label(text, theme::muted(choice));
    });
}

/// "Label  value" lines of a detail card.
pub(super) fn facts(f: &mut Frame<'_>, choice: ThemeChoice, facts: &[(String, String)]) {
    for (label, value) in facts {
        f.horizontal(|f| {
            f.styled_label(label, theme::muted(choice));
            f.label(value);
        });
    }
}
