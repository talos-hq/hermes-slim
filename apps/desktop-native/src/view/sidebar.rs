//! Sidebar: brand, New session, page rows, session search and the session list.
//!
//! The pane is drawn by the shell; the session list is a `scroll_rows` region that fills
//! what the fixed rows above it leave, so it scrolls by itself and only the rows in view
//! are laid out.

use super::pages::{Placement, PAGES};
use super::widgets::{accent_section, age, fit, input, section};
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, AppState, Page, SessionRow};
use crate::theme;
use kernal_api::gfx::{Frame, ScrollOptions};

/// Height of one row of the session list (a selectable row at the body size).
const ROW_H: f32 = 20.0;

enum Line<'a> {
    Header(&'static str),
    Session(&'a SessionRow),
}

fn lines<'a>(state: &'a AppState) -> Vec<Line<'a>> {
    let mut out = Vec::new();
    let mut group = "";
    for row in state.visible_sessions() {
        let name = group_of(state.now, row);
        if name != group {
            out.push(Line::Header(name));
            group = name;
        }
        out.push(Line::Session(row));
    }
    out
}

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    f.horizontal(|f| {
        f.sized_label("HERMES", 14.0, theme::strong());
        if !state.profile.is_empty() {
            f.styled_label(&state.profile, theme::muted(state.theme));
        }
    });
    f.space(2.0);
    let landing = state.page == Page::Chat && state.active.is_none();
    if ctx.track(f, "sidebar.new_session", |f| {
        f.selectable_row("+  New session", landing)
    }) {
        ctx.emit(Action::NewSession);
    }
    for def in PAGES
        .iter()
        .filter(|def| def.placement == Placement::Sidebar)
    {
        let id = format!("nav.{}", super::pages::slug(def.page));
        if ctx.track(f, id, |f| {
            f.selectable_row(def.label, state.page == def.page)
        }) {
            ctx.emit(Action::Navigate { page: def.page });
        }
    }
    f.space(2.0);
    search(f, state, ctx);
    let all = lines(state);
    if all.is_empty() {
        let text = match (
            state.sessions_loaded,
            state.session_filter.trim().is_empty(),
        ) {
            (false, _) => "",
            (true, true) => "No sessions yet.",
            (true, false) => "No sessions match.",
        };
        section(f, state.theme, "SESSIONS");
        if !text.is_empty() {
            f.styled_label(text, theme::muted(state.theme));
        }
        return;
    }
    let view = ScrollOptions::fill("sessions");
    ctx.scroll_rows(f, &view, ROW_H, all.len(), |f, ctx, index| {
        match &all[index] {
            Line::Header(name) => {
                // Sit the smaller text on the row's lower half, like the rows' baseline.
                f.space(4.0);
                if matches!(*name, "PINNED" | "SESSIONS") {
                    accent_section(f, state.theme, name);
                } else {
                    section(f, state.theme, name);
                }
            }
            Line::Session(row) => session(f, state, ctx, row),
        }
    });
}

/// The search field is an input from the start: clicking it opens the search (and gives
/// it the keyboard), Clear closes it.
fn search(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    if state.search_open {
        ctx.focus_open(FocusOwner::Search);
    } else {
        ctx.focus_close(FocusOwner::Search);
    }
    let mut text = state.session_filter.clone();
    ctx.focus_field(f, FocusOwner::Search);
    let edited = ctx.track(f, "sidebar.search", |f| {
        input(f, state.theme, &mut text, "Search sessions…")
    });
    if edited {
        if !state.search_open {
            ctx.emit(Action::OpenSearch);
        }
        ctx.emit(Action::FilterEdited { text });
    }
    if state.search_open
        && ctx.track(f, "sidebar.search.clear", |f| {
            f.selectable_row("Clear search", false)
        })
    {
        ctx.emit(Action::CloseSearch);
    }
}

fn session(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, row: &SessionRow) {
    let width = f.available_width();
    let stamp = age(state.now, row.last_active_at);
    let marker = if row.running { "• " } else { "" };
    let size = theme::TEXT_SIZE;
    let reserved = f.text_width(&stamp, size) + f.text_width(marker, size) + 24.0;
    let label = fit(f, row.label(), size, width - reserved);
    // The row is one widget, so the age is pushed to the right edge with spaces (the
    // facade has no per-row trailing column).
    let gap = width - 12.0 - f.text_width(&format!("{marker}{label}{stamp}"), size);
    let pad = (gap / f.text_width(" ", size).max(1.0)).floor().max(2.0) as usize;
    let tail = if stamp.is_empty() {
        String::new()
    } else {
        format!("{}{stamp}", " ".repeat(pad))
    };
    let selected = state.page == Page::Chat && state.active_id() == Some(row.session_id.as_str());
    let id = format!("sidebar.session.{}", row.session_id);
    if ctx.track(f, id, |f| {
        f.selectable_row(&format!("{marker}{label}{tail}"), selected)
    }) {
        ctx.emit(Action::SelectSession {
            session_id: row.session_id.clone(),
        });
    }
}

fn group_of(now: f64, row: &SessionRow) -> &'static str {
    if row.pinned {
        return "PINNED";
    }
    if now <= 0.0 || row.last_active_at <= 0.0 {
        return "SESSIONS";
    }
    match (now - row.last_active_at).max(0.0) as u64 / 3600 {
        0..=23 => "TODAY",
        24..=47 => "YESTERDAY",
        48..=167 => "EARLIER THIS WEEK",
        _ => "OLDER",
    }
}
