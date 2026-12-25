//! The view: pure functions from `AppState` to widgets, emitting `Action`s.
//!
//! One module per surface. Nothing here mutates `AppState`; widget edits come back as
//! actions and are applied by `app.rs` after the frame.

pub mod boot;
pub mod chat;
pub mod composer;
pub mod nav;
pub mod pages;
pub mod prompts;
pub mod shell;
pub mod sidebar;
pub mod transcript;
pub mod widgets;

use crate::model::Action;
use kernal_api::gfx::Frame;

/// Margin the backend keeps around the window's content.
pub const PANEL_MARGIN: f32 = 8.0;
/// Height of a plain button / selectable row at the 13 px base size.
pub const ROW_H: f32 = 18.0;
/// Inner margin of `Frame::card` (x, y).
pub const CARD_PAD: (f32, f32) = (12.0, 10.0);
/// Height of `primary_button` / `secondary_button`.
pub const BIG_BUTTON_H: f32 = 32.0;

/// Gap the backend leaves between neighbouring widgets.
pub const ITEM_GAP: f32 = 8.0;

/// Where the layout cursor is inside a page's scroll region (`ViewCtx::mark`).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Mark {
    pub x: f32,
    pub y: f32,
}

/// Frame-to-frame view bookkeeping that is not application state: measured layout,
/// scroll kicks, focus hand-offs and the secret buffer (which must never enter `AppState`).
#[derive(Debug)]
pub struct ViewCtx {
    /// A real window (timers, pulses) rather than an offscreen snapshot.
    pub live: bool,
    /// Height available to the body (sidebar and main column) this frame.
    pub body_h: f32,
    /// Width of the main column this frame.
    pub main_w: f32,
    /// Measured height of everything in the main column except its scroll region.
    pub main_fixed_h: f32,
    /// Scroll-region height used this frame (for the measurement above).
    pub main_scroll_h: f32,
    /// The fixed-part estimate changed this frame: repaint at once.
    pub unsettled: bool,
    /// Composer card height last frame (its growth is predictable, so it is applied
    /// to the estimate immediately instead of costing an overflowing frame).
    pub composer_h: f32,
    pub seen_scroll_epoch: u64,
    /// Session-list lines scrolled past in the sidebar.
    pub sidebar_offset: usize,
    /// Last pointer x (to route wheel scrolling to the sidebar or the transcript).
    pub pointer_x: f32,
    /// Milliseconds since the app started (0 in snapshots).
    pub elapsed_ms: u64,
    /// Which focus-owning field was open last frame, to hand focus over on a change.
    pub focus_owner: FocusOwner,
    /// Secret prompt input. Cleared the moment it is answered.
    pub secret: String,
    pub actions: Vec<Action>,
    /// Logical window size, measured by the shell.
    pub window: (f32, f32),
    /// Top edge and height of the page scroll region this frame (`pages::page_frame`).
    pub page_top: f32,
    pub page_h: f32,
    /// How far each page was scrolled when it was last drawn, by page slug.
    pub page_offsets: std::collections::BTreeMap<String, f32>,
    /// The scroll offset of the page being drawn (last frame's, from `page_offsets`).
    pub page_offset: f32,
    /// Clickable rects `[x, y, w, h]` in window pixels, by stable id (`--dump-state`).
    pub hits: std::collections::BTreeMap<String, [f32; 4]>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum FocusOwner {
    #[default]
    Composer,
    Search,
    Rename,
    Secret,
}

impl ViewCtx {
    pub fn new(live: bool) -> Self {
        Self {
            live,
            body_h: 0.0,
            main_w: 0.0,
            main_fixed_h: 140.0,
            unsettled: true,
            composer_h: 0.0,
            main_scroll_h: 0.0,
            seen_scroll_epoch: u64::MAX,
            sidebar_offset: 0,
            pointer_x: f32::MAX,
            elapsed_ms: 0,
            focus_owner: FocusOwner::Composer,
            secret: String::new(),
            actions: Vec::new(),
            window: (0.0, 0.0),
            page_top: 0.0,
            page_h: 0.0,
            page_offsets: std::collections::BTreeMap::new(),
            page_offset: 0.0,
            hits: std::collections::BTreeMap::new(),
        }
    }

    pub fn emit(&mut self, action: Action) {
        self.actions.push(action);
    }

    /// Report a widget on `page` to that page's `update` (`PageEvent::Ui`).
    pub fn page_ui(&mut self, page: crate::model::Page, name: &str, value: serde_json::Value) {
        let event = crate::model::pages::PageEvent::Ui {
            name: name.to_string(),
            value,
        };
        self.emit(Action::Page { page, event });
    }

    /// Record where a clickable widget is, for `--dump-state`. The facade reports no
    /// widget rects, so these are derived from the layout's known geometry.
    pub fn hit(&mut self, id: impl Into<String>, rect: [f32; 4]) {
        self.hits
            .insert(id.into(), rect.map(|v| (v * 2.0).round() / 2.0));
    }

    /// The layout cursor inside the page scroll region, in window pixels. The facade
    /// reports no widget rects, but the space left in a layout says where its cursor is:
    /// `inset` is the padding of the card the cursor is in (`CARD_PAD`), else zero.
    /// The backend stops counting once the cursor is a region's height into the content,
    /// so anything further down has no position (`y` is NaN) and gets no rect.
    pub fn mark(&self, f: &Frame<'_>, inset: (f32, f32)) -> Mark {
        let left = f.available_height();
        let y = if left > 0.0 {
            self.page_top + self.page_h - inset.1 - left - self.page_offset
        } else {
            f32::NAN
        };
        Mark {
            x: self.right_edge() - inset.0 - f.available_width(),
            y,
        }
    }

    /// The cursor inside a horizontal row that started at `row`: a row only knows its own
    /// height, so the vertical position comes from the mark taken before the row.
    pub fn mark_x(&self, f: &Frame<'_>, inset: (f32, f32), row: Mark) -> Mark {
        Mark {
            x: self.right_edge() - inset.0 - f.available_width(),
            y: row.y,
        }
    }

    /// Record the widget laid out in a horizontal row between `from` and `to`.
    pub fn hit_between(&mut self, id: impl Into<String>, from: Mark, to: Mark) {
        self.hit_on_page(id, [from.x, from.y, to.x - from.x - ITEM_GAP, ROW_H]);
    }

    /// Record a full-width widget (a list row) stacked between `from` and `to`.
    pub fn hit_stacked(&mut self, id: impl Into<String>, from: Mark, to: Mark, right: f32) {
        self.hit_on_page(
            id,
            [from.x, from.y, right - from.x, to.y - from.y - ITEM_GAP],
        );
    }

    /// Record a `primary_button` / `secondary_button` of `width` starting at `from`.
    pub fn hit_tall(&mut self, id: impl Into<String>, from: Mark, width: f32) {
        self.hit_on_page(id, [from.x, from.y, width, BIG_BUTTON_H]);
    }

    /// Keep a page rect only while all of it is inside the visible scroll region
    /// (every comparison is false for a NaN position).
    fn hit_on_page(&mut self, id: impl Into<String>, rect: [f32; 4]) {
        let shown = rect[1] >= self.page_top && rect[1] + rect[3] <= self.page_top + self.page_h;
        if rect[2] > 2.0 && rect[3] > 2.0 && shown {
            self.hit(id, rect);
        }
    }

    /// Right edge of the window's content area.
    pub fn right_edge(&self) -> f32 {
        self.window.0 - PANEL_MARGIN
    }

    /// Bottom edge of the body (the main column is anchored to it).
    pub fn body_bottom(&self) -> f32 {
        PANEL_MARGIN + self.body_h
    }
}
