//! Three-zone Portal shell frame:
//! 1. Left global navigation rail (`200px` on `#efeff1` canvas): brand header, primary
//!    destinations, bottom-pinned Notifications & Settings.
//! 2. Bottom floating status bar (`34px` on `#efeff1` canvas): right-aligned monospace chips.
//! 3. Floating rounded workspace frame (`15px` corners, 6px top/right gutter):
//!    - On `Page::Chat`: docked `340px` Chats panel + Chat stage.
//!    - On all secondary pages: full-width Portal page stage.

use super::{pages, retained::Content, sidebar, ViewCtx};
use crate::model::{Action, AppState, Connection, Page};
use crate::theme;
use kernal_api::gfx::{Edge, Frame, Icon, PaneOptions, Rect, RegionStyle};

const RAIL_NAV: &[(Page, Icon, &str)] = &[
    (Page::Chat, Icon::Chat, "Chats"),
    (Page::Profiles, Icon::Bot, "Agents"),
    (Page::Messaging, Icon::Link, "Connections"),
    (Page::Capabilities, Icon::Store, "Hermes Market"),
    (Page::Memory, Icon::Folder, "Library"),
    (Page::Cron, Icon::Clock, "Routines"),
];

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    if !ctx.focus_configured {
        f.install_fonts(Some(theme::FONT_BODY), Some(theme::FONT_DISPLAY));
        f.set_auto_focus(false);
        ctx.focus_configured = true;
        f.request_repaint();
        return;
    }
    if state.page != Page::Chat {
        ctx.refocus_composer();
    }
    let palette = theme::palette(state.theme);

    // 1. Left global navigation rail (200px, outer canvas fill).
    let rail = PaneOptions::fixed("global_rail", Edge::Left, theme::RAIL_WIDTH)
        .fill(palette.canvas)
        .padding(12.0);
    f.pane(&rail, |f| {
        ctx.retain(f, Content::Rail(state.page), |f, ctx| {
            global_rail(f, state, ctx)
        });
    });

    // 2. Bottom floating status bar (34px on outer canvas floor).
    let footer = PaneOptions::fixed("status_bar", Edge::Bottom, theme::STATUS_BAR_HEIGHT)
        .fill(palette.canvas)
        .padding(6.0);
    f.pane(&footer, |f| {
        let content = Content::Footer {
            cwd: state.backend.cwd.clone(),
            version: state.backend.version.clone(),
            connection: std::mem::discriminant(&state.connection),
        };
        ctx.retain(f, content, |f, ctx| status_bar(f, state, ctx));
    });

    // 3. 6px outer canvas gutters at top and right of the floating workspace frame.
    f.pane(
        &PaneOptions::fixed("frame_top_gap", Edge::Top, theme::FRAME_GAP).fill(palette.canvas),
        |_| {},
    );
    f.pane(
        &PaneOptions::fixed("frame_right_gap", Edge::Right, theme::FRAME_GAP).fill(palette.canvas),
        |_| {},
    );

    // 4. Floating rounded workspace frame (15px radius, 1px hairline, subtle drop shadow).
    let stage_fill = if state.page == Page::Chat
        && state.active.is_some()
        && state.theme == crate::model::ThemeChoice::Light
    {
        kernal_api::gfx::Color::rgb(0xf4, 0xf4, 0xf4)
    } else {
        palette.background
    };
    let frame_style = RegionStyle::new()
        .fill(stage_fill)
        .border(palette.border)
        .corner_radius(theme::FRAME_RADIUS)
        .padding(0.0)
        .full_width(true)
        .fill_height(true)
        .shadow(true);
    f.region(&frame_style, |f| {
        if state.page == Page::Chat {
            let dock = PaneOptions::resizable(
                "chats_dock",
                Edge::Left,
                theme::SIDEBAR_WIDTH,
                theme::SIDEBAR_MIN_WIDTH,
                theme::SIDEBAR_MAX_WIDTH,
            )
            .fill(palette.sidebar)
            .padding(18.0)
            .divider(true);
            let inside = f.pane(&dock, |f| {
                f.tracked(|f| sidebar::render(f, state, ctx)).rect
            });
            ctx.sidebar = Rect {
                x: theme::RAIL_WIDTH,
                y: theme::FRAME_GAP,
                width: inside.width + 40.0,
                height: inside.height + 40.0,
            };
        } else {
            ctx.sidebar = Rect {
                x: 0.0,
                y: 0.0,
                width: theme::RAIL_WIDTH,
                height: f.available_height(),
            };
        }
        let page = pages::lookup(state.page);
        (page.render)(f, state, ctx);
    });
}

fn global_rail(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);

    // Bottom-pinned destinations: Notifications (y=728) + Settings (y=746..784).
    let bottom = PaneOptions::fit("rail_bottom", Edge::Bottom)
        .fill(palette.canvas)
        .padding(0.0);
    f.pane(&bottom, |f| {
        f.list(|f| {
            rail_item(
                f,
                state,
                ctx,
                Page::Logs,
                Icon::Bell,
                "Notifications",
                Some("1"),
            );
            f.space(2.0);
            rail_item(f, state, ctx, Page::Settings, Icon::Gear, "Settings", None);
            f.space(1.0);
        });
    });

    // Top brand header aligned to Electron y=57 (x=18..38 winged mark, x=46..136 title, x=166..177 search).
    f.space(45.0);
    f.horizontal_centered(28.0, |f| {
        f.space(4.0);
        super::widgets::hermes_brand_mark(f);
        f.sized_label("Hermes Agent", 16.5, theme::display(state.theme));
        let gap = (f.available_width() - 20.0).max(0.0);
        if gap > 0.0 {
            f.space(gap);
        }
        f.icon_color(Icon::Search, 14.0, palette.muted);
    });
    f.space(8.0);

    // Primary navigation list (34px pitch: y=104, 138, 172, 206, 240, 274).
    f.list(|f| {
        for &(page, icon, label) in RAIL_NAV {
            rail_item(f, state, ctx, page, icon, label, None);
        }
    });
}

fn rail_item(
    f: &mut Frame<'_>,
    state: &AppState,
    ctx: &mut ViewCtx,
    page: Page,
    icon: Icon,
    label: &str,
    badge: Option<&str>,
) {
    let palette = theme::palette(state.theme);
    let active = state.page == page;
    let mut style = RegionStyle::new()
        .corner_radius(6.0)
        .padding_xy(8.0, 5.0)
        .full_width(true)
        .min_height(20.0);
    if active {
        style = style.fill(palette.nav_active);
    }
    let id = format!("nav.{}", super::pages::slug(page));
    let clicked = ctx.track(f, id, |f| {
        f.clickable_region(&style, |f| {
            f.horizontal(|f| {
                let icon_col = if active {
                    palette.foreground
                } else {
                    palette.muted
                };
                f.icon_color(icon, 15.0, icon_col);
                f.space(1.0);
                let text_style = if active {
                    theme::strong()
                } else {
                    kernal_api::gfx::TextStyle {
                        color: Some(palette.muted),
                        ..Default::default()
                    }
                };
                f.sized_label(label, 13.5, text_style);
                if let Some(count) = badge {
                    let gap = (f.available_width() - 8.0).max(0.0);
                    if gap > 0.0 {
                        f.space(gap);
                    }
                    f.sized_label(count, 11.5, theme::muted(state.theme));
                }
            });
        })
    });
    if clicked {
        ctx.emit(Action::Navigate { page });
    }
}

fn status_bar(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    let mono = theme::mono_muted(state.theme);
    let sz = 11.5;
    let backend = &state.backend;

    let cwd_label = if backend.cwd.is_empty() {
        "Home".to_string()
    } else {
        backend
            .cwd
            .rsplit('/')
            .find(|s| !s.is_empty())
            .unwrap_or("Home")
            .to_string()
    };
    let model_label = "Off".to_string();
    let ver_label = if backend.version.is_empty() {
        "v0.22.6".to_string()
    } else if backend.version.starts_with('v') {
        backend.version.clone()
    } else {
        format!("v{}", backend.version)
    };
    let conn_note = match &state.connection {
        Connection::Connecting { .. } => Some("Connecting…"),
        Connection::Reconnecting { .. } => Some("Reconnecting…"),
        Connection::Failed { .. } => Some("Offline"),
        _ => None,
    };

    f.horizontal(|f| {
        if let Some(note) = conn_note {
            f.space(theme::RAIL_WIDTH);
            f.sized_label(note, sz, mono);
        }
        // Right-align Portal status chips cleanly along the bottom-right floor matching Electron (`x=912..1270`).
        let est_w = f.text_width(&cwd_label, sz)
            + f.text_width(&model_label, sz)
            + f.text_width("Workflow", sz)
            + f.text_width(&ver_label, sz)
            + 188.0;
        let push = (f.available_width() - est_w).max(0.0);
        if push > 0.0 {
            f.space(push);
        }

        let chip_pill = RegionStyle::new()
            .fill(if state.theme == crate::model::ThemeChoice::Light {
                kernal_api::gfx::Color::rgb(0xe7, 0xe7, 0xea)
            } else {
                palette.card
            })
            .corner_radius(5.0)
            .padding_xy(6.0, 2.0);

        // Workspace chip
        f.region(&chip_pill, |f| {
            f.horizontal(|f| {
                f.icon_color(Icon::Home, 12.0, palette.muted);
                f.sized_label(&cwd_label, sz, mono);
            });
        });
        f.space(4.0);

        // Model / Heart chip (keeps `footer.model` clickable hit ID for E2E & user!)
        if ctx.track(f, "footer.model", |f| {
            f.clickable_region(&chip_pill, |f| {
                f.horizontal(|f| {
                    f.icon_color(Icon::Heart, 12.0, palette.muted);
                    f.sized_label(&model_label, sz, mono);
                });
            })
        }) {
            ctx.emit(Action::Navigate { page: Page::Models });
        }
        f.space(4.0);

        // Workflow chip
        f.region(&chip_pill, |f| {
            f.horizontal(|f| {
                f.icon_color(Icon::CheckSquare, 12.0, palette.muted);
                f.sized_label("Workflow", sz, mono);
            });
        });
        f.space(4.0);

        // Version chip
        f.region(&chip_pill, |f| {
            f.horizontal(|f| {
                f.icon_color(Icon::Hash, 12.0, palette.muted);
                f.sized_label(&ver_label, sz, mono);
            });
        });
        f.space(6.0);

        // Collapse bar icon
        f.icon_color(Icon::CollapseBar, 13.0, palette.muted);
    });
}
