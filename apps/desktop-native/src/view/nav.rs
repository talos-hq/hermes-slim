//! Top bar of the main column: the current title (with session actions on the chat
//! page) on the left, the page buttons on the right.

use super::pages::{Placement, PAGES};
use super::widgets::{danger_button, fit, hint, push_right};
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, AppState, Page};
use crate::theme;
use kernal_api::gfx::{ButtonKind, Frame};

pub fn topbar(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let top: Vec<_> = PAGES
        .iter()
        .filter(|def| def.placement == Placement::TopBar)
        .collect();
    f.horizontal(|f| {
        let nav_w: f32 = top
            .iter()
            .map(|def| f.text_width(def.label, theme::TEXT_SIZE) + 8.0 + theme::SPACING)
            .sum::<f32>()
            + 8.0;
        let title_w = (f.available_width() - nav_w - 260.0).max(80.0);
        left(f, state, ctx, title_w);
        push_right(f, nav_w);
        for def in top {
            // The current page reads as a label so the row shows where you are.
            if state.page == def.page {
                f.styled_label(def.label, theme::strong());
                continue;
            }
            let id = format!("nav.{}", super::pages::slug(def.page));
            if ctx.track(f, id, |f| f.button_with(def.label, ButtonKind::Ghost)) {
                ctx.emit(Action::Navigate { page: def.page });
            }
        }
    });
    f.separator();
}

fn left(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, title_w: f32) {
    if state.page != Page::Chat {
        if ctx.track(f, "nav.chat", |f| {
            f.button_with("< Chat", ButtonKind::Subtle)
        }) {
            ctx.emit(Action::Navigate { page: Page::Chat });
        }
        f.styled_label(super::pages::lookup(state.page).label, theme::strong());
        return;
    }
    let Some(session) = state.active.as_ref() else {
        f.styled_label("NEW SESSION", theme::strong());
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
        "Untitled session"
    } else {
        session.title.trim()
    };
    let shown = fit(f, &title.to_uppercase(), theme::TEXT_SIZE, title_w);
    f.styled_label(&shown, theme::strong());
    if session.running {
        hint(f, state.theme, "running");
    }
    if !session.loading {
        if ctx.track(f, "session.rename", |f| {
            f.button_with("Rename", ButtonKind::Ghost)
        }) {
            ctx.emit(Action::BeginRename {
                session_id: id.clone(),
            });
        }
        if ctx.track(f, "session.delete", |f| {
            f.button_with("Delete", ButtonKind::Ghost)
        }) {
            ctx.emit(Action::RequestDelete {
                session_id: id.clone(),
            });
        }
    }
}
