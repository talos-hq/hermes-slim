//! Page registry and unified Portal page frame.
//!
//! Global navigation lives in the 200px left rail (`shell.rs`), so secondary pages render
//! cleanly inside the full floating workspace frame with a centered content column.

pub mod capabilities;
pub mod cron;
pub mod kit;
pub mod logs;
pub mod memory;
pub mod messaging;
pub mod models;
pub mod profiles;
pub mod settings;

use super::{chat, ViewCtx};
use crate::model::{AppState, Page};
use kernal_api::gfx::{Frame, ScrollOptions};

pub type Render = fn(&mut Frame<'_>, &AppState, &mut ViewCtx);

pub struct PageDef {
    pub page: Page,
    pub render: Render,
}

pub const PAGES: &[PageDef] = &[
    PageDef {
        page: Page::Chat,
        render: chat::render,
    },
    PageDef {
        page: Page::Capabilities,
        render: capabilities::render,
    },
    PageDef {
        page: Page::Messaging,
        render: messaging::render,
    },
    PageDef {
        page: Page::Cron,
        render: cron::render,
    },
    PageDef {
        page: Page::Models,
        render: models::render,
    },
    PageDef {
        page: Page::Memory,
        render: memory::render,
    },
    PageDef {
        page: Page::Profiles,
        render: profiles::render,
    },
    PageDef {
        page: Page::Logs,
        render: logs::render,
    },
    PageDef {
        page: Page::Settings,
        render: settings::render,
    },
];

/// Stable id of a page (its serde name), used in `--dump-state` hit ids.
pub fn slug(page: Page) -> String {
    serde_json::to_value(page)
        .ok()
        .and_then(|v| v.as_str().map(str::to_string))
        .unwrap_or_default()
}

pub fn lookup(page: Page) -> &'static PageDef {
    PAGES
        .iter()
        .find(|def| def.page == page)
        .unwrap_or(&PAGES[0])
}

/// Subtle right-aligned frameless window controls (`−`, `□`, `×`) at the top of secondary Portal pages.
pub fn top_controls(f: &mut Frame<'_>, state: &AppState) {
    let ctrl = crate::theme::muted(state.theme);
    f.space(5.0);
    f.horizontal(|f| {
        let gap = (f.available_width() - 116.0).max(0.0);
        if gap > 0.0 {
            f.space(gap);
        }
        f.sized_label("−", 13.0, ctrl);
        f.space(26.0);
        f.sized_label("□", 11.5, ctrl);
        f.space(26.0);
        f.sized_label("×", 13.0, ctrl);
    });
}

/// Standard Portal page chrome: full-width scroller with a centered content column
/// (`1024px` max width matching Electron `x=224..1249`) and exact Electron top offset (`H1 y=62..94`).
pub fn page_frame(
    f: &mut Frame<'_>,
    state: &AppState,
    ctx: &mut ViewCtx,
    body: impl FnOnce(&mut Frame<'_>, &mut ViewCtx),
) {
    let id = slug(state.page);
    ctx.scroll(f, &ScrollOptions::fill(&id), |f, ctx| {
        top_controls(f, state);
        f.centered_column(1024.0, 20.0, |f| {
            body(f, ctx);
            f.space(32.0);
        });
    });
}
