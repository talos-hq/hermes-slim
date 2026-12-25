//! Top bar of the main column: the current title (with session actions on the chat
//! page) on the left, the page buttons on the right.

use super::pages::{Placement, PAGES};
use super::widgets::{button_width, fit, push_right};
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, AppState, Page};
use crate::theme;
use kernal_api::gfx::Frame;

pub fn topbar(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let top: Vec<_> = PAGES
        .iter()
        .filter(|def| def.placement == Placement::TopBar)
        .collect();
    f.horizontal(|f| {
        let nav_w: f32 = top
            .iter()
            .map(|def| button_width(f, def.label) + theme::SPACING)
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
            let x = ctx.right_edge() - f.available_width();
            let rect = [
                x,
                super::PANEL_MARGIN,
                button_width(f, def.label),
                super::ROW_H,
            ];
            ctx.hit(format!("nav.{}", super::pages::slug(def.page)), rect);
            if f.button(def.label) {
                ctx.emit(Action::Navigate { page: def.page });
            }
        }
    });
    f.separator();
}

fn left(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, title_w: f32) {
    if state.page != Page::Chat {
        let rect = [
            ctx.right_edge() - f.available_width(),
            super::PANEL_MARGIN,
            button_width(f, "< Chat"),
            super::ROW_H,
        ];
        ctx.hit("nav.chat", rect);
        if f.button("< Chat") {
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
        if ctx.focus_owner != FocusOwner::Rename {
            f.clear_keyboard_focus();
            ctx.focus_owner = FocusOwner::Rename;
        }
        let mut title = draft.title.clone();
        if f.text_field(&mut title) {
            ctx.emit(Action::RenameEdited { title });
        }
        if f.button("Save") {
            ctx.emit(Action::CommitRename);
        }
        if f.button("Cancel") {
            ctx.emit(Action::CancelRename);
        }
        return;
    }
    if ctx.focus_owner == FocusOwner::Rename {
        f.clear_keyboard_focus();
        ctx.focus_owner = FocusOwner::Composer;
    }
    if state.confirm_delete.as_deref() == Some(id.as_str()) {
        f.styled_label(
            "Delete this session and its history?",
            theme::destructive(state.theme),
        );
        if f.button("Delete") {
            ctx.emit(Action::ConfirmDelete);
        }
        if f.button("Keep") {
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
        f.styled_label("running", theme::muted_small(state.theme));
    }
    if !session.loading {
        if f.button("Rename") {
            ctx.emit(Action::BeginRename {
                session_id: id.clone(),
            });
        }
        if f.button("Delete") {
            ctx.emit(Action::RequestDelete {
                session_id: id.clone(),
            });
        }
    }
}
