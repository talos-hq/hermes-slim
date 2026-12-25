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

use crate::model::{Action, ThemeChoice};
use kernal_api::gfx::{Frame, Rect, ScrollOptions, Scrolled};

/// Frame-to-frame view bookkeeping that is not application state: scroll kicks, focus
/// hand-offs, widget rects and the secret buffer (which must never enter `AppState`).
#[derive(Debug)]
pub struct ViewCtx {
    /// A real window (timers, pulses) rather than an offscreen snapshot.
    pub live: bool,
    pub theme: ThemeChoice,
    pub seen_scroll_epoch: u64,
    /// Milliseconds since the app started (0 in snapshots).
    pub elapsed_ms: u64,
    /// The field that should hold the keyboard, and the one it was last handed to.
    focus_owner: FocusOwner,
    focus_given: Option<FocusOwner>,
    /// The window has been told that fields do not take focus by themselves.
    pub focus_configured: bool,
    /// Secret prompt input. Cleared the moment it is answered.
    pub secret: String,
    /// A session's secret prompt was on screen last frame.
    pub secret_prompt_open: bool,
    /// The Settings page's key field was open last frame.
    pub key_field_open: bool,
    pub actions: Vec<Action>,
    /// Where the sidebar pane was drawn (wheel events over it are not the transcript's).
    pub sidebar: Rect,
    /// Last pointer position.
    pub pointer: (f32, f32),
    /// Clickable rects `[x, y, w, h]` in window pixels, by stable id (`--dump-state`):
    /// what `Frame::tracked` reported for each widget this frame.
    pub hits: std::collections::BTreeMap<String, [f32; 4]>,
    /// This frame's hit ids in drawing order, so a scroll region can clip its own.
    order: Vec<String>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum FocusOwner {
    #[default]
    Composer,
    Search,
    Rename,
    Secret,
}

const NOWHERE: Rect = Rect {
    x: 0.0,
    y: 0.0,
    width: 0.0,
    height: 0.0,
};

impl ViewCtx {
    pub fn new(live: bool) -> Self {
        Self {
            live,
            theme: ThemeChoice::default(),
            seen_scroll_epoch: u64::MAX,
            elapsed_ms: 0,
            focus_owner: FocusOwner::Composer,
            focus_given: None,
            focus_configured: false,
            secret: String::new(),
            secret_prompt_open: false,
            key_field_open: false,
            actions: Vec::new(),
            sidebar: NOWHERE,
            pointer: (f32::MAX, f32::MAX),
            hits: std::collections::BTreeMap::new(),
            order: Vec::new(),
        }
    }

    /// Forget the last frame's rects before drawing the next.
    pub fn begin_frame(&mut self, theme: ThemeChoice) {
        self.theme = theme;
        self.hits.clear();
        self.order.clear();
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

    /// Record where a clickable widget was drawn, for `--dump-state`.
    pub fn hit(&mut self, id: impl Into<String>, rect: Rect) {
        let id = id.into();
        let rect = [rect.x, rect.y, rect.width, rect.height].map(|v| (v * 2.0).round() / 2.0);
        if rect[2] > 2.0 && rect[3] > 2.0 {
            self.order.push(id.clone());
            self.hits.insert(id, rect);
        }
    }

    /// Draw a clickable widget and record the rectangle it was given under `id`.
    pub fn track<R>(
        &mut self,
        f: &mut Frame<'_>,
        id: impl Into<String>,
        widget: impl FnOnce(&mut Frame<'_>) -> R,
    ) -> R {
        self.track_if(f, true, id, widget)
    }

    /// `track`, publishing the rect only while `clickable` (an id is in the dump only
    /// while its widget would answer a click).
    pub fn track_if<R>(
        &mut self,
        f: &mut Frame<'_>,
        clickable: bool,
        id: impl Into<String>,
        widget: impl FnOnce(&mut Frame<'_>) -> R,
    ) -> R {
        let tracked = f.tracked(widget);
        if clickable {
            self.hit(id, tracked.rect);
        }
        tracked.inner
    }

    /// A scroll region whose widgets may record hits: the part of a rect outside the
    /// region's viewport cannot be clicked, so it is cut off (and the id dropped when
    /// nothing is left).
    pub fn scroll<R>(
        &mut self,
        f: &mut Frame<'_>,
        options: &ScrollOptions<'_>,
        body: impl FnOnce(&mut Frame<'_>, &mut ViewCtx) -> R,
    ) -> Scrolled<R> {
        let first = self.order.len();
        let tracked = f.tracked(|f| f.scroll_with(options, |f| body(f, self)));
        self.clip(first, tracked.rect);
        tracked.inner
    }

    /// `scroll` over uniform rows (`Frame::scroll_rows`).
    pub fn scroll_rows(
        &mut self,
        f: &mut Frame<'_>,
        options: &ScrollOptions<'_>,
        row_height: f32,
        rows: usize,
        mut row: impl FnMut(&mut Frame<'_>, &mut ViewCtx, usize),
    ) -> Scrolled<()> {
        let first = self.order.len();
        let tracked =
            f.tracked(|f| f.scroll_rows(options, row_height, rows, |f, index| row(f, self, index)));
        self.clip(first, tracked.rect);
        tracked.inner
    }

    /// Record hits collected while a region was drawn, cut to its viewport `view`.
    pub fn hits_in(&mut self, view: Rect, hits: Vec<(String, Rect)>) {
        let first = self.order.len();
        for (id, rect) in hits {
            self.hit(id, rect);
        }
        self.clip(first, view);
    }

    fn clip(&mut self, first: usize, view: Rect) {
        let (right, bottom) = (view.x + view.width, view.y + view.height);
        for id in &self.order[first..] {
            let Some(rect) = self.hits.get_mut(id) else {
                continue;
            };
            let x = rect[0].max(view.x);
            let y = rect[1].max(view.y);
            let w = (rect[0] + rect[2]).min(right) - x;
            let h = (rect[1] + rect[3]).min(bottom) - y;
            if w > 4.0 && h > 4.0 {
                *rect = [x, y, w, h];
            } else {
                self.hits.remove(id);
            }
        }
    }

    /// `owner`'s field is on screen and wants the keyboard (call every frame it is).
    pub fn focus_open(&mut self, owner: FocusOwner) {
        self.focus_owner = owner;
    }

    /// `owner`'s field is gone: the keyboard goes back to the composer.
    pub fn focus_close(&mut self, owner: FocusOwner) {
        if self.focus_owner == owner && owner != FocusOwner::Composer {
            self.focus_owner = FocusOwner::Composer;
        }
    }

    /// Hand the keyboard to `owner`'s field once: call right before drawing it. Fields
    /// do not take focus by themselves (`Frame::set_auto_focus(false)`).
    pub fn focus_field(&mut self, f: &mut Frame<'_>, owner: FocusOwner) {
        if self.focus_owner == owner && self.focus_given != Some(owner) {
            self.focus_given = Some(owner);
            f.focus_next_field();
        }
    }

    /// The composer should take the keyboard again the next time it is drawn (a new
    /// session, a sent prompt, coming back from another page).
    pub fn refocus_composer(&mut self) {
        if self.focus_given == Some(FocusOwner::Composer) {
            self.focus_given = None;
        }
    }
}
