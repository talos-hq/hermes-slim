//! Page registry. Adding a page is one `Page` variant, one file here and one table row;
//! the shell and both navs are driven from `PAGES`.

pub mod capabilities;
pub mod cron;
pub mod logs;
pub mod memory;
pub mod messaging;
pub mod models;
pub mod profiles;
pub mod settings;

use super::{chat, nav, ViewCtx};
use crate::model::{AppState, Page};
use crate::theme;
use kernal_api::gfx::{Frame, ScrollOptions};

/// Where a page's entry point is drawn.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Placement {
    /// A row under "New session" in the sidebar.
    Sidebar,
    /// A button at the right of the top bar.
    TopBar,
    /// Reached some other way (the chat page: New session / a session row).
    Hidden,
}

pub type Render = fn(&mut Frame<'_>, &AppState, &mut ViewCtx);

pub struct PageDef {
    pub page: Page,
    pub label: &'static str,
    pub placement: Placement,
    pub render: Render,
}

pub const PAGES: &[PageDef] = &[
    PageDef {
        page: Page::Chat,
        label: "Chat",
        placement: Placement::Hidden,
        render: chat::render,
    },
    PageDef {
        page: Page::Capabilities,
        label: "Capabilities",
        placement: Placement::Sidebar,
        render: capabilities::render,
    },
    PageDef {
        page: Page::Messaging,
        label: "Messaging",
        placement: Placement::Sidebar,
        render: messaging::render,
    },
    PageDef {
        page: Page::Cron,
        label: "Scheduled jobs",
        placement: Placement::Sidebar,
        render: cron::render,
    },
    PageDef {
        page: Page::Models,
        label: "Models",
        placement: Placement::TopBar,
        render: models::render,
    },
    PageDef {
        page: Page::Memory,
        label: "Memory",
        placement: Placement::TopBar,
        render: memory::render,
    },
    PageDef {
        page: Page::Profiles,
        label: "Profiles",
        placement: Placement::TopBar,
        render: profiles::render,
    },
    PageDef {
        page: Page::Logs,
        label: "Logs",
        placement: Placement::TopBar,
        render: logs::render,
    },
    PageDef {
        page: Page::Settings,
        label: "Settings",
        placement: Placement::TopBar,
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

/// Standard page chrome: the top bar, then `body` in the main column's scroll region.
/// Every page must draw exactly one such region so the shell can size the column.
pub fn page_frame(
    f: &mut Frame<'_>,
    state: &AppState,
    ctx: &mut ViewCtx,
    body: impl FnOnce(&mut Frame<'_>, &mut ViewCtx),
) {
    nav::topbar(f, state, ctx);
    let height = (ctx.body_h - ctx.main_fixed_h).max(80.0);
    ctx.main_scroll_h = height;
    ctx.page_h = height;
    ctx.page_top = ctx.body_bottom() - height;
    // One region per page: each keeps its own scroll position, and reports it so
    // the hit rects (`ViewCtx::mark`) follow the scrolling.
    let id = slug(state.page);
    ctx.page_offset = ctx.page_offsets.get(&id).copied().unwrap_or(0.0);
    let scrolled = f.scroll_with(&ScrollOptions::new(&id, height), |f| body(f, ctx));
    ctx.page_offsets.insert(id, scrolled.offset);
}

/// Placeholder body for a page nobody has built yet.
pub fn stub(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, title: &str, summary: &str) {
    page_frame(f, state, ctx, |f, _ctx| {
        f.space(12.0);
        f.heading(title);
        f.styled_label(summary, theme::muted(state.theme));
        f.space(8.0);
        f.card(|f| {
            f.styled_label("Not built yet", theme::strong());
            f.styled_label(
                "This page is a stub in the native desktop app. Use the Hermes CLI for now.",
                theme::muted(state.theme),
            );
        });
    });
}
