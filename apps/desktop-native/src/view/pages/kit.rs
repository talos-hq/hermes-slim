//! Helpers shared by the pages: `Lay` (Messaging, Memory, Logs) and, further down, the
//! `Cursor` of the list | detail pages (Capabilities, Cron, Profiles).
//!
//! A page is `header rows / bottom card (a pane as tall as its content) / one scroll
//! region that fills the rest`. `Lay` draws rows and remembers the rectangle
//! `Frame::tracked` reported for each control in them, for `--dump-state`; the page
//! commits them as they are (header rows, the bottom card) or cut to the scroll region
//! they were drawn in.

use crate::model::{AppState, Notice, Page, ThemeChoice};
use crate::theme;
use crate::view::widgets::{button_width, fit};
use crate::view::ViewCtx;
use kernal_api::gfx::{ButtonKind, Frame, Rect, ScrollOptions, TextRole};
use serde_json::json;

/// Height of a plain button / selectable row at the 13 px base size.
pub const ROW_H: f32 = 18.0;

pub struct Lay {
    theme: ThemeChoice,
    hits: Vec<(String, Rect)>,
}

impl Lay {
    pub fn new(ctx: &ViewCtx) -> Self {
        Self {
            theme: ctx.theme,
            hits: Vec::new(),
        }
    }

    /// A horizontal row.
    pub fn line(&mut self, f: &mut Frame<'_>, body: impl FnOnce(&mut Frame<'_>, &mut Row<'_>)) {
        let mut row = Row { lay: self };
        f.horizontal(|f| body(f, &mut row));
    }

    /// A vertically centered horizontal row of at least `min_height` logical pixels.
    pub fn line_centered(
        &mut self,
        f: &mut Frame<'_>,
        min_height: f32,
        body: impl FnOnce(&mut Frame<'_>, &mut Row<'_>),
    ) {
        let mut row = Row { lay: self };
        f.horizontal_centered(min_height, |f| body(f, &mut row));
    }

    pub fn space(&mut self, f: &mut Frame<'_>, amount: f32) {
        f.space(amount);
    }

    pub fn card(&mut self, f: &mut Frame<'_>, body: impl FnOnce(&mut Frame<'_>, &mut Lay)) {
        crate::view::widgets::card(f, self.theme, |f| body(f, self));
    }

    /// Rows at list spacing (half the usual gap).
    pub fn list(&mut self, f: &mut Frame<'_>, body: impl FnOnce(&mut Frame<'_>, &mut Lay)) {
        f.list(|f| body(f, self));
    }

    /// A nested scroll region of fixed `height` for text of unknown length. With an
    /// `id` the whole region is a hit (a text area to click into).
    pub fn block(
        &mut self,
        f: &mut Frame<'_>,
        id: Option<&str>,
        height: f32,
        body: impl FnOnce(&mut Frame<'_>),
    ) {
        let name = id.unwrap_or("block");
        let tracked = f.tracked(|f| f.scroll_with(&ScrollOptions::new(name, height), body));
        if let Some(id) = id {
            self.hits.push((id.to_string(), tracked.rect));
        }
    }

    /// Draw a control outside a row and remember its rect.
    pub fn track<R>(
        &mut self,
        f: &mut Frame<'_>,
        id: impl Into<String>,
        widget: impl FnOnce(&mut Frame<'_>) -> R,
    ) -> R {
        let tracked = f.tracked(widget);
        self.hits.push((id.into(), tracked.rect));
        tracked.inner
    }

    /// Record the hits of rows drawn outside a scroll region.
    pub fn commit(self, ctx: &mut ViewCtx) {
        for (id, rect) in self.hits {
            ctx.hit(id, rect);
        }
    }

    /// Record the hits of rows drawn inside the scroll region whose viewport is `view`.
    pub fn commit_in(self, ctx: &mut ViewCtx, view: Rect) {
        ctx.hits_in(view, self.hits);
    }
}

pub struct Row<'a> {
    lay: &'a mut Lay,
}

impl Row<'_> {
    /// Draw a control and remember its rect.
    pub fn track<R>(
        &mut self,
        f: &mut Frame<'_>,
        id: impl Into<String>,
        widget: impl FnOnce(&mut Frame<'_>) -> R,
    ) -> R {
        self.lay.track(f, id, widget)
    }

    /// A plain button with a hit rect.
    pub fn button(&mut self, f: &mut Frame<'_>, id: impl Into<String>, label: &str) -> bool {
        self.track(f, id, |f| f.button(label))
    }

    /// A button of the given prominence with a hit rect.
    pub fn button_with(
        &mut self,
        f: &mut Frame<'_>,
        id: impl Into<String>,
        label: &str,
        kind: ButtonKind,
    ) -> bool {
        self.track(f, id, |f| f.button_with(label, kind))
    }

    /// A row-wide selectable entry with a hit rect.
    pub fn select(
        &mut self,
        f: &mut Frame<'_>,
        id: impl Into<String>,
        label: &str,
        selected: bool,
    ) -> bool {
        // A button centres its text in a horizontal layout; a vertical one aligns it left.
        self.track(f, id, |f| f.vertical(|f| f.selectable_row(label, selected)))
    }
}

/// `text` followed by spaces until it is at least `width` wide (column alignment in a
/// single label; the facade has no tab stops).
pub fn pad_to(f: &Frame<'_>, text: &str, width: f32) -> String {
    let space = f.text_width(" ", theme::TEXT_SIZE).max(1.0);
    let missing = width - f.text_width(text, theme::TEXT_SIZE);
    let count = (missing / space).ceil().max(0.0) as usize;
    format!("{text}{}", " ".repeat(count))
}

/// The page's notice (action results), with its Dismiss button.
pub fn notice(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    crate::view::widgets::notice(f, state, ctx);
}

// ---- list | detail pages (capabilities, cron, profiles): a cursor advanced by hand ----

/// Vertical pitch of a grid of one-line rows (row + grid spacing).
pub const GRID_ROW_H: f32 = 26.0;
/// A grid's first row starts this far below the grid's top (measured).
pub const GRID_INSET: f32 = 9.0;
/// A horizontal row holding a text field, with the spacing under it.
pub const TOOLBAR_H: f32 = 19.0 + theme::SPACING;
/// A horizontal row of plain buttons, with the spacing under it.
pub const BUTTON_ROW_H: f32 = ROW_H + theme::SPACING;

/// The height a page body has left, as measured under its header and then counted
/// down by the rows the page draws: the list | detail pages size their paged lists and
/// the detail column's scroll region from it.
#[derive(Clone, Copy, Debug)]
pub struct Cursor {
    /// Height drawn since the measurement.
    pub y: f32,
    /// Height that was left at the measurement.
    pub bottom: f32,
}

impl Cursor {
    /// Height left under the cursor.
    pub fn rest(&self) -> f32 {
        (self.bottom - self.y).max(40.0)
    }

    /// One-line grid rows that fit under the cursor once `reserved` pixels are drawn.
    pub fn rows_that_fit(&self, reserved: f32) -> usize {
        (((self.rest() - reserved - GRID_INSET) / GRID_ROW_H).floor() as usize).max(3)
    }
}

/// Portal page title (40px condensed Oswald at y=62) and optional subtitle; returns cursor below.
pub fn header(f: &mut Frame<'_>, choice: ThemeChoice, title: &str, summary: &str) -> Cursor {
    f.sized_label(title, 38.0, theme::display(choice));
    if !summary.is_empty() {
        f.sized_label(summary, 13.5, theme::muted(choice));
    }
    f.space(10.0);
    Cursor {
        y: 0.0,
        bottom: f.available_height() - theme::SPACING,
    }
}

/// A page's own one-line message (the chat notice is not visible from a page).
pub fn flash(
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
        if ctx.track(f, format!("{slug}.action.dismiss"), |f| {
            f.button_with("Dismiss", ButtonKind::Ghost)
        }) {
            ctx.page_ui(page, "dismiss", json!(null));
        }
    });
    at.y += BUTTON_ROW_H;
}

/// Portal centered empty/state card (soft rounded `#ececef` block).
pub fn state_card(f: &mut Frame<'_>, choice: ThemeChoice, title: &str, text: &str) {
    crate::view::widgets::card(f, choice, |f| {
        f.space(4.0);
        f.centered_column(460.0, 12.0, |f| {
            f.horizontal(|f| {
                let w = f.text_width(title, 14.0);
                let pad = ((f.available_width() - w) * 0.5).max(0.0);
                if pad > 0.0 {
                    f.space(pad);
                }
                f.sized_label(title, 14.0, theme::strong());
            });
            f.space(2.0);
            f.horizontal(|f| {
                let w = f.text_width(text, 13.0).min(f.available_width());
                let pad = ((f.available_width() - w) * 0.5).max(0.0);
                if pad > 0.0 {
                    f.space(pad);
                }
                f.sized_label(text, 13.0, theme::muted(choice));
            });
        });
        f.space(4.0);
    });
}

/// "Label  value" lines of a detail card.
pub fn facts(f: &mut Frame<'_>, choice: ThemeChoice, facts: &[(String, String)]) {
    for (label, value) in facts {
        f.horizontal(|f| {
            f.styled_label(label, theme::muted(choice));
            f.label(value);
        });
    }
}
