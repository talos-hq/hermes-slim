//! The `gfx::App`: owns `AppState`, drains the gateway worker's actions each frame,
//! renders the view, and applies what the view emitted.

use crate::gateway::Link;
use crate::model::{update, Action, AppState, Command, ThemeChoice};
use crate::view::{shell, ViewCtx};
use crate::{shot, theme};
use kernal_api::gfx::{self, Event, Frame};
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// Debug / test hooks for a live window.
#[derive(Clone, Debug, Default)]
pub struct Hooks {
    pub exit_after_ms: Option<u64>,
    pub screenshot_after: Option<(u64, PathBuf)>,
    /// `--dump-state`: mirror the model (and widget rects) to this file.
    pub dump_state: Option<PathBuf>,
    /// `--control`: apply actions appended to this file.
    pub control: Option<PathBuf>,
    /// Logical window size asked for (reported in the dump).
    pub size: (f32, f32),
}

pub struct App {
    pub state: AppState,
    ctx: ViewCtx,
    link: Option<Link>,
    hooks: Hooks,
    started: Instant,
    applied_theme: ThemeChoice,
    screenshot_requested: bool,
    screenshot_done: bool,
    frames: u64,
    dump_seq: u64,
    dump_last: String,
    dump_at: Option<Instant>,
    control_offset: u64,
    /// The hit map of the frame before, to notice widgets that are still moving.
    layout_was_moving: bool,
    last_hits: std::collections::BTreeMap<String, [f32; 4]>,
    press: Press,
    /// A gateway update can reorder the sidebar between pointer down and up.
    pressed_chat: Option<String>,
}

/// The last primary-button press, for `--dump-state`: a test reads it to tell a click
/// that reached its widget from one that landed beside it.
#[derive(Clone, Debug, Default, PartialEq, serde::Serialize)]
struct Press {
    /// How many presses this window has seen.
    count: u64,
    /// The frame that received it.
    frame: u64,
    x: f32,
    y: f32,
    /// The clickable widgets under it in the frame that was on screen (a row and the
    /// button in it both count).
    widgets: Vec<String>,
}

impl App {
    /// An app that only renders `state` (fixtures, snapshots): no worker, no clock.
    pub fn offline(state: AppState, live: bool) -> Self {
        Self::build(state, None, Hooks::default(), live)
    }

    pub fn live(state: AppState, link: Link, hooks: Hooks) -> Self {
        Self::build(state, Some(link), hooks, true)
    }

    fn build(state: AppState, link: Option<Link>, hooks: Hooks, live: bool) -> Self {
        Self {
            applied_theme: state.theme,
            state,
            ctx: ViewCtx::new(live),
            link,
            hooks,
            started: Instant::now(),
            screenshot_requested: false,
            screenshot_done: false,
            frames: 0,
            dump_seq: 0,
            dump_last: String::new(),
            dump_at: None,
            control_offset: 0,
            layout_was_moving: false,
            last_hits: std::collections::BTreeMap::new(),
            press: Press::default(),
            pressed_chat: None,
        }
    }

    pub fn with_hooks(mut self, hooks: Hooks) -> Self {
        self.hooks = hooks;
        self
    }

    pub fn dispatch(&mut self, action: Action) {
        for command in update(&mut self.state, action) {
            self.run(command);
        }
    }

    fn run(&mut self, command: Command) {
        match &self.link {
            Some(link) => link.send(command),
            // Without a backend only "connect" has a visible answer.
            None if command == Command::Connect => {
                let message =
                    "This window was opened from a fixture; there is no gateway to connect to."
                        .to_string();
                self.dispatch(Action::ConnectFailed {
                    message,
                    detail: String::new(),
                });
            }
            None => {}
        }
    }

    fn drain_worker(&mut self) {
        let mut inbox = Vec::new();
        if let Some(link) = &self.link {
            while let Ok(action) = link.actions.try_recv() {
                inbox.push(action);
            }
        }
        for action in inbox {
            self.dispatch(action);
        }
    }

    /// Note each primary press against the hit map of the frame that was on screen
    /// (call before that map is cleared for the next render).
    fn note_presses(&mut self, f: &Frame<'_>) {
        for event in f.events() {
            let Event::PointerButton {
                button: gfx::PointerButton::Primary,
                pressed: true,
                x,
                y,
                ..
            } = event
            else {
                continue;
            };
            let under = |rect: &&[f32; 4]| {
                *x >= rect[0] && *x < rect[0] + rect[2] && *y >= rect[1] && *y < rect[1] + rect[3]
            };
            self.pressed_chat = self.ctx.hits.iter().find_map(|(id, rect)| {
                let session_id = id.strip_prefix("sidebar.session.")?;
                under(&rect).then(|| session_id.to_owned())
            });
            if self.hooks.dump_state.is_none() {
                continue;
            }
            let widgets = self
                .ctx
                .hits
                .iter()
                .filter(|(_, rect)| under(rect))
                .map(|(id, _)| id.clone())
                .collect();
            self.press = Press {
                count: self.press.count + 1,
                frame: self.frames + 1,
                x: *x,
                y: *y,
                widgets,
            };
        }
    }

    /// `--control`: apply the complete JSON lines appended since the last frame.
    fn drain_control(&mut self) {
        let Some(path) = self.hooks.control.clone() else {
            return;
        };
        let Ok(bytes) = std::fs::read(&path) else {
            return;
        };
        let start = usize::try_from(self.control_offset)
            .unwrap_or(usize::MAX)
            .min(bytes.len());
        let Some(end) = bytes[start..]
            .iter()
            .rposition(|b| *b == b'\n')
            .map(|i| start + i + 1)
        else {
            return;
        };
        self.control_offset = end as u64;
        for line in String::from_utf8_lossy(&bytes[start..end])
            .lines()
            .filter(|l| !l.trim().is_empty())
        {
            match serde_json::from_str::<Action>(line) {
                Ok(action) => self.dispatch(action),
                Err(error) => eprintln!("hermes-desktop: --control line ignored ({error}): {line}"),
            }
        }
    }

    /// Write the dump once, for an offscreen render (`--fixture --screenshot --dump-state`).
    pub fn write_dump(&mut self, hooks: &Hooks) {
        self.hooks.dump_state.clone_from(&hooks.dump_state);
        self.hooks.size = hooks.size;
        self.dump_at = None;
        self.dump_state(false);
    }

    /// `--dump-state`: rewrite the file when the model or the hit map changed.
    fn dump_state(&mut self, moving: bool) {
        let Some(path) = self.hooks.dump_state.clone() else {
            return;
        };
        if self
            .dump_at
            .is_some_and(|at| at.elapsed() < Duration::from_millis(50))
        {
            return;
        }
        // A newly opened fit pane can move on the next layout pass. Keep
        // reporting the model, press receipts and all stable targets meanwhile.
        let stable;
        let hits = if moving {
            stable = self
                .ctx
                .hits
                .iter()
                .filter(|(name, rect)| self.last_hits.get(*name) == Some(*rect))
                .map(|(name, rect)| (name.clone(), *rect))
                .collect();
            &stable
        } else {
            &self.ctx.hits
        };
        let body = serde_json::json!({ "state": self.state, "hit": hits, "press": self.press })
            .to_string();
        if body == self.dump_last {
            return;
        }
        self.dump_seq += 1;
        let (width, height) = self.hooks.size;
        let document = serde_json::json!({
            "seq": self.dump_seq,
            "frame": self.frames,
            "window": { "width": width, "height": height, "scale": 1.0 },
            "state": self.state,
            "hit": hits,
            "hit_source": "tracked",
            "press": self.press,
        });
        let tmp = path.with_extension("tmp");
        let written =
            std::fs::write(&tmp, document.to_string()).and_then(|()| std::fs::rename(&tmp, &path));
        match written {
            Ok(()) => {
                self.dump_last = body;
                self.dump_at = Some(Instant::now());
            }
            Err(error) => eprintln!(
                "hermes-desktop: --dump-state {} failed: {error}",
                path.display()
            ),
        }
    }

    fn hooks(&mut self, f: &mut Frame<'_>) {
        let elapsed = self.ctx.elapsed_ms;
        let mut captured = None;
        for event in f.events() {
            if let Event::Screenshot {
                width,
                height,
                rgba,
            } = event
            {
                captured = Some((*width, *height, rgba.clone()));
            }
        }
        if let (Some((width, height, rgba)), Some((_, path))) =
            (captured, &self.hooks.screenshot_after)
        {
            match shot::write_png(path, width, height, &rgba) {
                Ok(()) => println!("screenshot {} {width}x{height}", path.display()),
                Err(error) => eprintln!(
                    "hermes-desktop: screenshot {} failed: {error}",
                    path.display()
                ),
            }
            self.screenshot_done = true;
        }
        if let Some((after, _)) = &self.hooks.screenshot_after {
            if elapsed >= *after && !self.screenshot_requested {
                self.screenshot_requested = true;
                f.request_screenshot();
            }
        }
        if crate::gateway::QUIT.load(std::sync::atomic::Ordering::SeqCst) {
            f.close();
        }
        if let Some(after) = self.hooks.exit_after_ms {
            let waiting_for_shot =
                self.screenshot_requested && !self.screenshot_done && elapsed < after + 3000;
            let shot_due = self
                .hooks
                .screenshot_after
                .as_ref()
                .is_some_and(|(at, _)| *at <= after)
                && !self.screenshot_requested;
            if elapsed >= after && !waiting_for_shot && !shot_due {
                f.close();
            }
        }
    }
}

impl gfx::App for App {
    fn frame(&mut self, f: &mut Frame<'_>) {
        let live = self.ctx.live;
        if live {
            self.ctx.elapsed_ms =
                u64::try_from(self.started.elapsed().as_millis()).unwrap_or(u64::MAX);
            self.drain_worker();
            self.drain_control();
            // Minute resolution is all the sidebar ages need; fixtures keep their own `now`.
            if self.link.is_some() {
                let now = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map_or(0.0, |d| d.as_secs_f64());
                if (now - self.state.now).abs() >= 30.0 {
                    self.dispatch(Action::Tick { now });
                }
            }
        }
        if let Some(link) = &self.link {
            link.set_waker(|| f.waker());
        }
        self.note_presses(f);
        self.frames += 1;
        #[cfg(feature = "frame-bench")]
        if std::env::var("KERNAL_FRAME_BENCH").as_deref() == Ok("streaming_markdown") {
            if let Some(crate::model::Item::Assistant { text, .. }) =
                self.state.active.as_mut().and_then(|s| s.items.last_mut())
            {
                text.push_str(" token");
            }
        }
        self.ctx.begin_frame(self.state.theme);
        shell::render(f, &self.state, &mut self.ctx);
        let moving = live && self.ctx.hits != self.last_hits;
        if live {
            // Publish the model that produced these hit rectangles. A click
            // can replace the entire page before the next layout runs.
            // Fit panes need a second pass to place newly opened controls.
            // The immediate repaint below verifies their final coordinates.
            // Filter only the first moving frame. During sustained scrolling
            // consumers need current coordinates to stop at a visible row.
            self.dump_state(moving && !self.layout_was_moving);
            self.layout_was_moving = moving && self.ctx.actions.is_empty();
            if moving {
                self.last_hits.clone_from(&self.ctx.hits);
            }
            if !self.ctx.actions.is_empty() {
                f.request_repaint();
            }
        }
        for mut action in std::mem::take(&mut self.ctx.actions) {
            // egui still decides whether this was a click. A drag never
            // dispatches selection, and a removed session has no target.
            if let Action::SelectSession { session_id } = &mut action {
                if let Some(pressed) = self.pressed_chat.take() {
                    if !self
                        .state
                        .sessions
                        .iter()
                        .any(|row| row.session_id == pressed)
                    {
                        continue;
                    }
                    *session_id = pressed;
                }
            }
            self.dispatch(action);
        }
        if self.pressed_chat.is_some()
            && f.events().iter().any(|event| {
                matches!(
                    event,
                    Event::PointerLeft
                        | Event::PointerButton {
                            button: gfx::PointerButton::Primary,
                            pressed: false,
                            ..
                        }
                )
            })
        {
            self.pressed_chat = None;
        }
        if self.state.theme != self.applied_theme {
            self.applied_theme = self.state.theme;
            f.set_theme(theme::theme(self.state.theme));
        }
        if live {
            self.hooks(f);
            // Gateway actions wake the window themselves; the timer only serves the
            // file-based test hooks and the sidebar's clock.
            // The dump is written at most every 50 ms, so a frame inside that window
            // needs a later one to get its state out.
            let polled = self.hooks.control.is_some()
                || self.hooks.dump_state.is_some()
                || self.hooks.exit_after_ms.is_some()
                || self.hooks.screenshot_after.is_some();
            // A grid sizes its columns and a fit pane its height from the frame before, so
            // the first frame after a change can place widgets where the next one will
            // not. While clickable
            // widgets are still moving, draw again at once: otherwise the stale layout
            // stays up until the next event, and a click on it lands on nothing.
            let wait = if moving {
                0
            } else if polled {
                50
            } else {
                1000
            };
            f.request_repaint_after(Duration::from_millis(wait));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use kernal_api::gfx::{Harness, WindowOptions};

    #[test]
    fn dump_coordinates_and_session_come_from_the_same_frame() {
        let state: AppState =
            serde_json::from_str(include_str!("../fixtures/conversation.json")).unwrap();
        let options = WindowOptions::new("chat")
            .size(1280., 800.)
            .theme(theme::theme(state.theme));
        let mut h = Harness::new(&options).unwrap();
        let mut app = App::offline(state, true);
        h.run(&mut app, 5);
        let [x, y, w, height] = app.ctx.hits["sidebar.new_session"];
        let (x, y) = (x + w / 2., y + height / 2.);
        h.pointer_move(x, y);
        h.step(&mut app);
        h.pointer_button(gfx::PointerButton::Primary, true, x, y);
        h.step(&mut app);
        let dir = std::env::temp_dir().join(format!(
            "hermes-frame-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("frame.json");
        app.hooks.dump_state = Some(path.clone());
        h.pointer_button(gfx::PointerButton::Primary, false, x, y);
        h.step(&mut app);
        let release: serde_json::Value = serde_json::from_str(&app.dump_last).unwrap();
        app.dump_at = None;
        h.step(&mut app);
        let moving: serde_json::Value = serde_json::from_str(&app.dump_last).unwrap();
        app.dump_at = None;
        h.run(&mut app, 4);
        let next: serde_json::Value = serde_json::from_str(&app.dump_last).unwrap();
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(dir).unwrap();
        assert!(moving["hit"].get("composer.input").is_none());
        assert!(next["hit"]["composer.input"].is_array());
        assert!(next["state"]["active"].is_null());
        assert_ne!(
            release["hit"]["composer.input"],
            next["hit"]["composer.input"]
        );
        assert!(!release["state"]["active"].is_null());
    }

    #[test]
    fn dense_sidebar_scroll_keeps_the_clicked_session_id() {
        let mut state: AppState =
            serde_json::from_str(include_str!("../fixtures/conversation.json")).unwrap();
        let template = state.sessions[0].clone();
        state.sessions = (0..201)
            .map(|i| crate::model::SessionRow {
                title: format!("Session {i}"),
                session_id: i.to_string(),
                ..template.clone()
            })
            .collect();
        let options = WindowOptions::new("chat")
            .size(1280., 800.)
            .theme(theme::theme(state.theme));
        let mut harness = Harness::new(&options).unwrap();
        let mut app = App::offline(state, true);
        harness.run(&mut app, 3);
        harness.pointer_move(300., 500.);
        harness.step(&mut app);
        harness.scroll(0., -2200.);
        harness.run(&mut app, 32);
        let rows: Vec<_> = app
            .ctx
            .hits
            .iter()
            .filter_map(|(key, rect)| Some((key.strip_prefix("sidebar.session.")?, *rect)))
            .collect();
        assert!((5..=14).contains(&rows.len()));
        let (id, [x, y, w, h]) = rows[rows.len() / 2];
        let id = id.to_owned();
        assert!(id.parse::<usize>().unwrap() > 30);
        harness.click(&mut app, x + w / 2., y + h / 2.);
        assert_eq!(app.state.active_id(), Some(id.as_str()));
    }
    fn click_hit(h: &mut Harness, app: &mut App, id: &str) {
        h.run(app, 3);
        let [x, y, w, height] = *app
            .ctx
            .hits
            .get(id)
            .unwrap_or_else(|| panic!("missing {id}, got {:?}", app.ctx.hits.keys()));
        h.click(app, x + w / 2., y + height / 2.);
        h.run(app, 3);
    }

    fn conversation() -> (Harness, App) {
        let state: AppState =
            serde_json::from_str(include_str!("../fixtures/conversation-idle.json")).unwrap();
        let options = WindowOptions::new("click")
            .size(1280., 800.)
            .theme(theme::theme(state.theme));
        (Harness::new(&options).unwrap(), App::offline(state, true))
    }

    #[test]
    fn session_click_follows_the_pressed_chat_across_a_gateway_reorder() {
        let (mut h, mut app) = conversation();
        app.state.sessions.truncate(2);
        app.state.sessions[0].pinned = true;
        app.state.sessions[1].pinned = false;
        let target = app.state.sessions[0].session_id.clone();
        h.run(&mut app, 5);
        let [x, y, w, height] = app.ctx.hits[&format!("sidebar.session.{target}")];
        let (x, y) = (x + w / 2., y + height / 2.);
        h.pointer_move(x, y);
        h.step(&mut app);
        h.pointer_button(gfx::PointerButton::Primary, true, x, y);
        h.step(&mut app);
        app.state.sessions[0].pinned = false;
        app.state.sessions[1].pinned = true;
        h.run(&mut app, 2);
        h.pointer_button(gfx::PointerButton::Primary, false, x, y);
        h.run(&mut app, 2);
        assert_eq!(app.state.active_id(), Some(target.as_str()));
    }

    #[test]
    fn session_controls_keep_history_and_restore_keyboard() {
        let (mut h, mut app) = conversation();
        let before = app.state.sessions.clone();
        h.run(&mut app, 4);
        assert!(h.find_text("Delete").is_some());
        click_hit(&mut h, &mut app, "session.delete");
        click_hit(&mut h, &mut app, "session.delete.cancel");
        assert_eq!(app.state.sessions, before);
        click_hit(&mut h, &mut app, "sidebar.search.toggle");
        h.text("missing chat 875");
        h.run(&mut app, 3);
        assert!(h.find_text("No matching chats").is_some());
        click_hit(&mut h, &mut app, "sidebar.search.clear");
        h.text("hello");
        h.run(&mut app, 3);
        assert!(app.state.composer.contains("hello"));
        click_hit(&mut h, &mut app, "sidebar.search.toggle");
        h.text("again");
        h.run(&mut app, 3);
        assert_eq!(app.state.session_filter, "again");
    }

    #[test]
    fn navigation_search_routes_to_a_page_and_rename_releases_focus() {
        let (mut h, mut app) = conversation();
        click_hit(&mut h, &mut app, "nav.collapse");
        click_hit(&mut h, &mut app, "nav.expand");
        click_hit(&mut h, &mut app, "nav.search");
        h.text("models");
        h.run(&mut app, 4);
        assert!(!app.ctx.hits.contains_key("nav.profiles"));
        click_hit(&mut h, &mut app, "nav.models");
        assert_eq!(app.state.page, crate::model::Page::Models);
        click_hit(&mut h, &mut app, "nav.chat");
        click_hit(&mut h, &mut app, "session.rename");
        click_hit(&mut h, &mut app, "sidebar.new_session");
        assert!(app.state.active.is_none());
        let draft = app.state.composer.clone();
        h.text("fresh");
        h.run(&mut app, 3);
        assert_eq!(app.state.composer, format!("{draft}fresh"));
    }

    #[test]
    fn status_filters_and_disclosures_restore_the_same_sessions() {
        let (mut h, mut app) = conversation();
        app.state.sessions[0].running = true;
        app.state.sessions[1].running = false;
        let first = format!("sidebar.session.{}", app.state.sessions[0].session_id);
        let second = format!("sidebar.session.{}", app.state.sessions[1].session_id);
        click_hit(&mut h, &mut app, "sidebar.filter");
        click_hit(&mut h, &mut app, "sidebar.filter.Working");
        assert!(app.ctx.hits.contains_key(&first));
        assert!(!app.ctx.hits.contains_key(&second));
        click_hit(&mut h, &mut app, "sidebar.filter.Idle");
        assert!(!app.ctx.hits.contains_key(&first));
        assert!(app.ctx.hits.contains_key(&second));
        click_hit(&mut h, &mut app, "sidebar.filter");
        assert!(app.ctx.hits.contains_key(&second));
        for id in ["sidebar.chats", "sidebar.device", "sidebar.agents"] {
            click_hit(&mut h, &mut app, id);
            assert!(!app.ctx.hits.contains_key(&first));
            click_hit(&mut h, &mut app, id);
            assert!(app.ctx.hits.contains_key(&first));
        }
    }

    #[test]
    fn idle_scroll_reveals_jump_and_copy_preserves_markdown() {
        let (mut h, mut app) = conversation();
        let text = "A full reply\n\n```rust\nlet n = 42;\n```";
        let session = app.state.active.as_mut().unwrap();
        session.items = vec![
            crate::model::Item::Assistant {
                text: text.into(),
                streaming: false
            };
            40
        ];
        h.run(&mut app, 35);
        click_hit(&mut h, &mut app, "answer.copy.39");
        assert_eq!(h.clipboard(), Some(text));
        h.pointer_move(850., 410.);
        h.step(&mut app);
        h.scroll(0., 1100.);
        h.run(&mut app, 20);
        click_hit(&mut h, &mut app, "composer.jump");
        h.run(&mut app, 35);
        assert!(app.state.follow_tail);
        assert!(!app.ctx.hits.contains_key("composer.jump"));
        assert!(app.ctx.hits.contains_key("answer.copy.39"));
    }
}
