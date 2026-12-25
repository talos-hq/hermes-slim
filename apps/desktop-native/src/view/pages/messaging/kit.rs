//! Layout bookkeeping shared by the Messaging, Memory and Logs pages.
//!
//! The facade reports no widget rectangles and a scroll region has no measurable
//! height, so these pages are built from rows of known height and `Lay` adds them up:
//! it knows where the next row starts and records a `--dump-state` hit rect for every
//! control it draws. Text of unknown height (wrapped prose, code boxes) may only follow
//! the last control of its region.
//!
//! A page is `header rows / one scroll region / bottom card`. Header rows are placed
//! from the top of the window and scroll rows from the region's top minus its offset.
//! The bottom card is made of plain rows too, so its height is known up front and the
//! scroll region takes exactly what is left of the body.

use crate::theme;
use crate::view::widgets::button_width;
use crate::view::{ViewCtx, CARD_PAD, PANEL_MARGIN, ROW_H};
use kernal_api::gfx::Frame;

/// Height of the top bar: its row, the separator and the spacing around it (measured).
pub const TOPBAR_H: f32 = ROW_H + theme::SPACING + 6.0 + theme::SPACING;
/// Height of a row holding a single-line text field (measured).
pub const FIELD_H: f32 = 20.0;
/// Width of `Frame::text_field` when the row has room for it.
pub const FIELD_W: f32 = 280.0;
/// The card's border is part of its size.
const CARD_EDGE: f32 = 1.0;
/// Spacing between rows inside `Frame::list`.
const LIST_SPACING: f32 = theme::SPACING / 2.0;

pub struct Lay {
    /// Top of the next row, in the coordinates the hits are recorded in.
    pub y: f32,
    /// Right edge of the content area (window x).
    right: f32,
    spacing: f32,
    hits: Vec<(String, [f32; 4])>,
}

impl Lay {
    /// Rows that start at window y `top` (header rows, or `0.0` for scroll content).
    pub fn new(ctx: &ViewCtx, top: f32) -> Self {
        Self {
            y: top,
            right: ctx.right_edge(),
            spacing: theme::SPACING,
            hits: Vec::new(),
        }
    }

    /// First row under the top bar.
    pub fn under_topbar(ctx: &ViewCtx) -> Self {
        Self::new(ctx, PANEL_MARGIN + TOPBAR_H)
    }

    /// A horizontal row `height` pixels tall.
    pub fn row(
        &mut self,
        f: &mut Frame<'_>,
        height: f32,
        body: impl FnOnce(&mut Frame<'_>, &mut Row<'_>),
    ) {
        let mut row = Row { lay: self, height };
        f.horizontal(|f| body(f, &mut row));
        self.y += height + self.spacing;
    }

    /// A plain 18 px row.
    pub fn line(&mut self, f: &mut Frame<'_>, body: impl FnOnce(&mut Frame<'_>, &mut Row<'_>)) {
        self.row(f, ROW_H, body);
    }

    pub fn space(&mut self, f: &mut Frame<'_>, amount: f32) {
        f.space(amount);
        self.y += amount;
    }

    pub fn card(&mut self, f: &mut Frame<'_>, body: impl FnOnce(&mut Frame<'_>, &mut Lay)) {
        let inset = (CARD_PAD.0 + CARD_EDGE, CARD_PAD.1 + CARD_EDGE);
        self.y += inset.1;
        self.right -= inset.0;
        f.card(|f| body(f, self));
        self.right += inset.0;
        self.y += inset.1;
    }

    /// Rows at list spacing (half the usual gap).
    pub fn list(&mut self, f: &mut Frame<'_>, body: impl FnOnce(&mut Frame<'_>, &mut Lay)) {
        let outer = std::mem::replace(&mut self.spacing, LIST_SPACING);
        f.list(|f| body(f, self));
        self.spacing = outer;
        self.y += outer - LIST_SPACING;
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
        if let Some(id) = id {
            let width = f.available_width();
            self.hits
                .push((id.to_string(), [self.right - width, self.y, width, height]));
        }
        f.scroll(height, body);
        self.y += height + self.spacing;
    }

    /// Record the hits of header rows as they are.
    pub fn commit(self, ctx: &mut ViewCtx) {
        for (id, rect) in self.hits {
            ctx.hit(id, rect);
        }
    }

    /// Record the hits of scroll content: `top` is the region's window y, `offset` how
    /// far it is scrolled. A control outside the viewport is not clickable, so it is left out.
    pub fn commit_scrolled(self, ctx: &mut ViewCtx, top: f32, offset: f32, height: f32) {
        for (id, mut rect) in self.hits {
            rect[1] += top - offset;
            if rect[1] >= top && rect[1] + rect[3] <= top + height {
                ctx.hit(id, rect);
            }
        }
    }
}

pub struct Row<'a> {
    lay: &'a mut Lay,
    height: f32,
}

impl Row<'_> {
    /// Record a control `width` x `height` at the row's current x, centred vertically.
    pub fn hit(&mut self, f: &Frame<'_>, id: impl Into<String>, width: f32, height: f32) {
        let x = self.lay.right - f.available_width();
        let y = self.lay.y + (self.height - height) / 2.0;
        self.lay.hits.push((id.into(), [x, y, width, height]));
    }

    /// A plain button with a hit rect.
    pub fn button(&mut self, f: &mut Frame<'_>, id: impl Into<String>, label: &str) -> bool {
        let width = button_width(f, label);
        self.hit(f, id, width, ROW_H);
        f.button(label)
    }

    /// A row-wide selectable entry with a hit rect.
    pub fn select(
        &mut self,
        f: &mut Frame<'_>,
        id: impl Into<String>,
        label: &str,
        selected: bool,
    ) -> bool {
        let width = f.available_width();
        self.hit(f, id, width, ROW_H);
        // A button centres its text in a horizontal layout; a vertical one aligns it left.
        f.vertical(|f| f.selectable_row(label, selected))
    }
}

/// Height of a card holding `lines` plain rows.
pub fn card_height(lines: usize) -> f32 {
    let rows = lines as f32 * ROW_H + lines.saturating_sub(1) as f32 * theme::SPACING;
    2.0 * (CARD_PAD.1 + CARD_EDGE) + rows
}

/// `text` followed by spaces until it is at least `width` wide (column alignment in a
/// single label; the facade has no tab stops).
pub fn pad_to(f: &Frame<'_>, text: &str, width: f32) -> String {
    let space = f.text_width(" ", theme::TEXT_SIZE).max(1.0);
    let missing = width - f.text_width(text, theme::TEXT_SIZE);
    let count = (missing / space).ceil().max(0.0) as usize;
    format!("{text}{}", " ".repeat(count))
}
