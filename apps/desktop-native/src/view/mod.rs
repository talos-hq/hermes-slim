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
    /// The transcript's end anchor is selected this frame (scrolls it into view).
    pub anchor_on: bool,
    pub anchor_was_on: bool,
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
            main_fixed_h: 150.0,
            main_scroll_h: 0.0,
            anchor_on: false,
            anchor_was_on: false,
            seen_scroll_epoch: u64::MAX,
            sidebar_offset: 0,
            pointer_x: f32::MAX,
            elapsed_ms: 0,
            focus_owner: FocusOwner::Composer,
            secret: String::new(),
            actions: Vec::new(),
            hits: std::collections::BTreeMap::new(),
        }
    }

    pub fn emit(&mut self, action: Action) {
        self.actions.push(action);
    }
}
