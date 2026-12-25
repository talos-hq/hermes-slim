//! Sidebar: brand, New session, page rows, session search and the session list.
//!
//! A one-column grid of short rows (the grid is what bounds the width; see `shell.rs`).
//! The session list is windowed by hand: `ViewCtx::sidebar_offset` rows are skipped and
//! only the rows that fit are drawn, because a scroll region cannot live in a grid cell.

use super::pages::{Placement, PAGES};
use super::widgets::{age, fit};
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, AppState, Page, SessionRow};
use crate::theme;
use kernal_api::gfx::{Column, ColumnAlign, Frame, Grid};

/// Vertical pitch of one grid row (row height + grid spacing), measured.
pub const ROW_PITCH: f32 = 26.0;
pub const WIDTH: f32 = theme::SIDEBAR_WIDTH - 2.0 * theme::SPACING;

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

/// How many list lines exist (for scroll clamping).
pub fn line_count(state: &AppState) -> usize {
    lines(state).len()
}

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let columns = [Column {
        width: WIDTH,
        align: ColumnAlign::Left,
    }];
    let drawn = f.grid("sidebar", &columns, |grid| rows(grid, state, ctx));
    if drawn.is_err() {
        f.label("Hermes");
    }
}

fn rows(grid: &mut Grid<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let muted_small = theme::muted_small(state.theme);
    let mut used = 0usize;
    // Row `i` of the grid sits at a fixed pitch below the panel margin.
    let rect = |row: usize| {
        [
            super::PANEL_MARGIN,
            super::PANEL_MARGIN + 9.0 + ROW_PITCH * row as f32,
            WIDTH,
            super::ROW_H,
        ]
    };
    grid.cell(|f| {
        f.horizontal(|f| {
            f.styled_label("HERMES", theme::strong());
            if !state.profile.is_empty() {
                f.styled_label(&state.profile, theme::muted(state.theme));
            }
        });
    });
    used += 1;
    let landing = state.page == Page::Chat && state.active.is_none();
    ctx.hit("sidebar.new_session", rect(used));
    if grid.cell(|f| f.selectable_row("+  New session", landing)) {
        ctx.emit(Action::NewSession);
    }
    used += 1;
    for def in PAGES
        .iter()
        .filter(|def| def.placement == Placement::Sidebar)
    {
        ctx.hit(format!("nav.{}", super::pages::slug(def.page)), rect(used));
        if grid.cell(|f| f.selectable_row(def.label, state.page == def.page)) {
            ctx.emit(Action::Navigate { page: def.page });
        }
        used += 1;
    }
    if state.search_open {
        grid.cell(|f| {
            if ctx.focus_owner != FocusOwner::Search {
                f.clear_keyboard_focus();
                ctx.focus_owner = FocusOwner::Search;
            }
            let mut text = state.session_filter.clone();
            if f.text_field(&mut text) {
                ctx.emit(Action::FilterEdited { text });
            }
        });
        if grid.cell(|f| f.selectable_row("Clear search", false)) {
            ctx.emit(Action::CloseSearch);
        }
        used += 2;
    } else {
        let clicked = grid.cell(|f| {
            if ctx.focus_owner == FocusOwner::Search {
                f.clear_keyboard_focus();
                ctx.focus_owner = FocusOwner::Composer;
            }
            f.selectable_row("Search sessions…", false)
        });
        ctx.hit("sidebar.search", rect(used));
        if clicked {
            ctx.emit(Action::OpenSearch);
        }
        used += 1;
    }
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
        grid.cell(|f| f.styled_label("SESSIONS", muted_small));
        if !text.is_empty() {
            grid.cell(|f| f.styled_label(text, theme::muted(state.theme)));
        }
        return;
    }
    // Rows that fit under the header, leaving one pitch of slack so the sidebar never
    // becomes taller than the body (which would push the footer off the window).
    let fit_rows = (((ctx.body_h / ROW_PITCH).floor() as usize).saturating_sub(used + 1)).max(3);
    let overflow = all.len() > fit_rows;
    let window = if overflow { fit_rows - 1 } else { fit_rows };
    let max_offset = all.len().saturating_sub(window);
    ctx.sidebar_offset = ctx.sidebar_offset.min(max_offset);
    let offset = ctx.sidebar_offset;
    for (index, line) in all.iter().skip(offset).take(window).enumerate() {
        match line {
            Line::Header(name) => {
                let accent = matches!(*name, "PINNED" | "SESSIONS");
                let style = if accent {
                    theme::accent_small(state.theme)
                } else {
                    muted_small
                };
                grid.cell(|f| f.styled_label(name, style));
            }
            Line::Session(row) => {
                ctx.hit(
                    format!("sidebar.session.{}", row.session_id),
                    rect(used + index),
                );
                let clicked = grid.cell(|f| {
                    let stamp = age(state.now, row.last_active_at);
                    let marker = if row.running { "• " } else { "" };
                    let size = theme::TEXT_SIZE;
                    let reserved = f.text_width(&stamp, size) + f.text_width(marker, size) + 24.0;
                    let label = fit(f, row.label(), size, WIDTH - reserved);
                    // The row is one widget, so the age is pushed to the right edge with
                    // spaces (the facade has no per-row trailing column).
                    let gap = WIDTH - 12.0 - f.text_width(&format!("{marker}{label}{stamp}"), size);
                    let pad = (gap / f.text_width(" ", size).max(1.0)).floor().max(2.0) as usize;
                    let tail = if stamp.is_empty() {
                        String::new()
                    } else {
                        format!("{}{stamp}", " ".repeat(pad))
                    };
                    let selected = state.page == Page::Chat
                        && state.active_id() == Some(row.session_id.as_str());
                    f.selectable_row(&format!("{marker}{label}{tail}"), selected)
                });
                if clicked {
                    ctx.emit(Action::SelectSession {
                        session_id: row.session_id.clone(),
                    });
                }
            }
        }
    }
    if overflow {
        let (above, below) = (offset, all.len() - (offset + window).min(all.len()));
        let hint = match (above > 0, below > 0) {
            (true, true) => format!("↑ {above} more · ↓ {below} more"),
            (true, false) => format!("↑ {above} more"),
            _ => format!("↓ {below} more (scroll)"),
        };
        grid.cell(|f| f.styled_label(&hint, muted_small));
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
