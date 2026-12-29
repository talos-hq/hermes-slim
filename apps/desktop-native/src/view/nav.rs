//! Portal chat top tab bar (`48px` tall, 1px bottom hairline):
//! - Left: active tab pill (`Untitled chat` or truncated session title) + inline
//!   rename/delete controls when an active session is open.
//! - Right: subtle view/sidebar icons matching Electron Portal.

use super::widgets::{danger_button, fit, hint};
use super::{retained::Content, FocusOwner, ViewCtx};
use crate::model::{Action, AppState};
use crate::theme;
use kernal_api::gfx::{ButtonKind, Edge, Frame, Icon, PaneOptions, RegionStyle};

/// 48px top tab bar for the Chat stage.
pub fn chat_tabbar(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    let bar = PaneOptions::fixed("chat_tabbar", Edge::Top, theme::TAB_BAR_HEIGHT)
        .fill(palette.canvas)
        .padding(0.0)
        .divider(true);
    f.pane(&bar, |f| {
        if state.rename.is_some() || state.confirm_delete.is_some() {
            ctx.invalidate_tab();
            tab_contents(f, state, ctx);
            return;
        }
        let tab = state.active.as_ref().map(|session| {
            (
                session.session_id.clone(),
                session.title.clone(),
                session.loading,
                session.running,
            )
        });
        ctx.retain(f, Content::Tab(tab), |f, ctx| tab_contents(f, state, ctx));
    });
}

fn tab_contents(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    let inner = RegionStyle::new().padding_xy(10.0, 8.0).full_width(true);
    f.region(&inner, |f| {
        f.horizontal(|f| {
            left_tab(f, state, ctx);
            let gap = (f.available_width() - 192.0).max(0.0);
            if gap > 0.0 {
                f.space(gap);
            }
            f.icon_color(Icon::PanelRight, 15.0, palette.muted);
            f.space(14.0);
            f.icon_color(Icon::ChevronDown, 12.0, palette.muted);
            f.space(24.0);
            let ctrl = theme::muted(state.theme);
            f.sized_label("−", 14.0, ctrl);
            f.space(24.0);
            f.sized_label("□", 12.5, ctrl);
            f.space(24.0);
            f.sized_label("×", 14.0, ctrl);
        });
    });
}

fn left_tab(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    let tab_pill = RegionStyle::new()
        .fill(palette.nav_active)
        .corner_radius(6.0)
        .padding_xy(12.0, 6.0)
        .width(142.0)
        .min_height(18.0);

    let Some(session) = state.active.as_ref() else {
        f.region(&tab_pill, |f| {
            f.sized_label("Untitled chat", 13.0, theme::strong());
        });
        return;
    };

    let id = &session.session_id;
    let renaming = state
        .rename
        .as_ref()
        .filter(|draft| draft.session_id == *id);
    if let Some(draft) = renaming {
        ctx.focus_open(FocusOwner::Rename);
        ctx.focus_field(f, FocusOwner::Rename);
        let mut title = draft.title.clone();
        if ctx.track(f, "session.rename.input", |f| f.text_field(&mut title)) {
            ctx.emit(Action::RenameEdited { title });
        }
        if ctx.track(f, "session.rename.save", |f| {
            f.button_with("Save", ButtonKind::Primary)
        }) {
            ctx.emit(Action::CommitRename);
        }
        if ctx.track(f, "session.rename.cancel", |f| f.button("Cancel")) {
            ctx.emit(Action::CancelRename);
        }
        return;
    }
    ctx.focus_close(FocusOwner::Rename);

    if state.confirm_delete.as_deref() == Some(id.as_str()) {
        f.styled_label(
            "Delete this session and its history?",
            theme::destructive(state.theme),
        );
        if ctx.track(f, "session.delete.confirm", |f| {
            danger_button(f, state.theme, "Delete")
        }) {
            ctx.emit(Action::ConfirmDelete);
        }
        if ctx.track(f, "session.delete.cancel", |f| f.button("Keep")) {
            ctx.emit(Action::CancelDelete);
        }
        return;
    }

    let title = if session.title.trim().is_empty() {
        "Untitled chat"
    } else {
        session.title.trim()
    };
    let shown = fit(f, title, 13.0, 148.0);
    // Clicking the active tab pill renames it; trailing subtle × deletes (matches Electron's clean tab pill).
    let tab_clicked = ctx.track(f, "session.rename", |f| {
        f.clickable_region(&tab_pill, |f| {
            f.sized_label(&shown, 13.0, theme::strong());
        })
    });
    if tab_clicked && !session.loading {
        ctx.emit(Action::BeginRename {
            session_id: id.clone(),
        });
    }
    if session.running {
        f.space(4.0);
        hint(f, state.theme, "running");
    }
    if !session.loading {
        let close_style = RegionStyle::new().corner_radius(4.0).padding_xy(4.0, 4.0);
        if ctx.track(f, "session.delete", |f| {
            f.clickable_region(&close_style, |f| {
                f.sized_label("", 11.0, theme::muted(state.theme));
            })
        }) {
            ctx.emit(Action::RequestDelete {
                session_id: id.clone(),
            });
        }
    }
}
