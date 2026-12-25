//! The window frame: three panes. The sidebar is a resizable strip on the left with its
//! own fill and scroll, the status footer a strip along the bottom that is as tall as
//! its row, and the page takes what is left (its own scroll region fills it).

use super::{pages, sidebar, ViewCtx};
use crate::model::{Action, AppState, Connection, Page};
use crate::theme;
use kernal_api::gfx::{ButtonKind, Edge, Frame, PaneOptions, Rect, RegionStyle, TextRole};

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    if !ctx.focus_configured {
        // Several fields share the window: the view says which one gets the keyboard.
        f.set_auto_focus(false);
        ctx.focus_configured = true;
    }
    if state.page != Page::Chat {
        ctx.refocus_composer();
    }
    let palette = theme::palette(state.theme);
    let footer = PaneOptions::fit("footer", Edge::Bottom)
        .fill(palette.sidebar)
        .padding(6.0)
        .divider(true);
    f.pane(&footer, |f| self::footer(f, state, ctx));
    let side = PaneOptions::resizable(
        "sidebar",
        Edge::Left,
        theme::SIDEBAR_WIDTH,
        theme::SIDEBAR_WIDTH,
        theme::SIDEBAR_MAX_WIDTH,
    )
    .fill(palette.sidebar)
    .padding(theme::PAD)
    .divider(true);
    // A pane moves its parent's cursor, so it is the contents that are tracked, not the
    // pane (a tracked group is a layout of its own).
    let inside = f.pane(&side, |f| {
        f.tracked(|f| sidebar::render(f, state, ctx)).rect
    });
    ctx.sidebar = Rect {
        x: 0.0,
        y: 0.0,
        width: inside.x + inside.width + theme::PAD,
        height: inside.y + inside.height + theme::PAD,
    };
    f.region(&RegionStyle::new().padding(theme::PAD), |f| {
        let page = pages::lookup(state.page);
        (page.render)(f, state, ctx);
    });
}

fn footer(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let muted = theme::muted(state.theme);
    let size = theme::HINT_SIZE;
    f.horizontal(|f| {
        match &state.connection {
            Connection::Ready => f.status("Backend ready", TextRole::Success),
            Connection::Offline => f.status("Offline", TextRole::Secondary),
            Connection::Connecting { .. } => f.status("Connecting…", TextRole::Accent),
            Connection::Reconnecting { attempt, .. } => f.status(
                &format!("Reconnecting… (attempt {attempt})"),
                TextRole::Warning,
            ),
            Connection::Failed { .. } => f.status("Backend unavailable", TextRole::Danger),
        }
        let backend = &state.backend;
        f.sized_label("·", size, muted);
        // The model label opens the picker; before the gateway names a model it still
        // says where the picker is.
        let model = if backend.model.is_empty() {
            "Choose model"
        } else {
            backend.model.as_str()
        };
        if ctx.track(f, "footer.model", |f| {
            f.button_with(model, ButtonKind::Subtle)
        }) {
            ctx.emit(Action::Navigate { page: Page::Models });
        }
        if !backend.cwd.is_empty() {
            f.sized_label("·", size, muted);
            f.sized_label(&backend.cwd, size, muted);
        }
        if let Some(session) = state.active.as_ref().filter(|s| s.usage.context_max > 0) {
            f.sized_label("·", size, muted);
            f.sized_label(
                &format!(
                    "context {} / {}",
                    session.usage.context_used, session.usage.context_max
                ),
                size,
                muted,
            );
        }
        let mut tail = String::new();
        if !state.profile.is_empty() {
            tail = format!("profile {}", state.profile);
        }
        if !backend.version.is_empty() {
            if !tail.is_empty() {
                tail.push_str(" · ");
            }
            tail.push_str(&format!("hermes {}", backend.version));
        }
        if !tail.is_empty() {
            let tail_w = f.text_width(&tail, size) + 4.0;
            super::widgets::push_right(f, tail_w);
            f.sized_label(&tail, size, muted);
        }
    });
}
