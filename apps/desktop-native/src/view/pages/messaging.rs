//! Messaging page: gateway status, pairing requests, the platform list and the open
//! platform's detail card. State and fetches live in `model/pages/messaging.rs`.
//!
//! Layout (see `kit.rs`): a status card, one scroll region of fixed-height rows, and the
//! detail card anchored to the bottom of the body with its buttons on its last row.

use super::kit::{notice, pad_to, Lay, Row};
use crate::model::pages::messaging::{
    label, Confirm, Filter, Gateway, Load, Pairing, Platform, State,
};
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{age, button_width, fit, push_right};
use crate::view::ViewCtx;
use kernal_api::gfx::{Edge, Frame, Icon, PaneOptions, RegionStyle, ScrollOptions, TextRole};
use serde_json::{json, Value};

const PAGE: Page = Page::Messaging;
/// Settings listed in the detail card before the rest is summarised.
const MAX_FIELDS: usize = 6;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.messaging;
    let palette = theme::palette(state.theme);
    let mut head = Lay::new(ctx);
    super::top_controls(f, state);
    f.centered_column(1024.0, 20.0, |f| {
        f.horizontal(|f| {
            f.space(22.0);
            f.list(|f| {
                f.list(|f| {
                    f.sized_label("Connections", 38.0, theme::display(state.theme));
                    f.sized_label(
                        "Connect the apps you already use. Connections follow your account; choose which agents use each one in Agent settings.",
                        13.5,
                        theme::muted(state.theme),
                    );
                });
            });
        });
        f.space(22.0);
        // Portal tab strip (`Apps 0 | Messaging 0`) + active 2px bar + right-aligned `Search messaging` box (`x=1040..1217`).
        let active_count = page
            .platforms
            .ready()
            .map_or(0, |p| p.list.iter().filter(|p| p.is_active()).count());
        head.line(f, |f, row| {
            f.space(22.0);
            f.vertical(|f| {
                f.horizontal(|f| {
                    f.sized_label("Apps", 13.5, theme::muted(state.theme));
                    f.space(4.0);
                    f.sized_label("0", 11.5, theme::mono_muted(state.theme));
                });
                f.space(6.0);
            });
            f.space(20.0);
            f.vertical(|f| {
                f.horizontal(|f| {
                    f.sized_label("Messaging", 13.5, theme::strong());
                    f.space(4.0);
                    f.sized_label(
                        &active_count.to_string(),
                        11.5,
                        theme::mono_muted(state.theme),
                    );
                });
                f.space(4.0);
                f.region(
                    &RegionStyle::new()
                        .fill(palette.foreground)
                        .width(84.0)
                        .min_height(2.0),
                    |_| {},
                );
            });

            let gap = (f.available_width() - 208.0).max(8.0);
            f.space(gap);
            let search_pill = RegionStyle::new()
                .fill(palette.card)
                .border(theme::control_border(state.theme))
                .corner_radius(6.0)
                .padding_xy(10.0, 6.0)
                .width(168.0);
            if row.track(f, "messaging.action.refresh", |f| {
                f.clickable_region(&search_pill, |f| {
                    f.horizontal(|f| {
                        f.icon_color(Icon::Search, 14.0, palette.muted);
                        f.sized_label("Search messaging", 13.0, theme::muted(state.theme));
                    });
                })
            }) {
                ctx.page_ui(PAGE, "refresh", Value::Null);
            }
            // Keep `messaging.action.restart` reachable when connected without adding extra visual chrome.
            if page.gateway.ready().is_some() && !page.restarting {
                let quiet = RegionStyle::new().corner_radius(4.0).padding_xy(2.0, 2.0);
                if row.track(f, "messaging.action.restart", |f| {
                    f.clickable_region(&quiet, |f| {
                        f.sized_label("", 10.0, theme::muted(state.theme));
                    })
                }) {
                    ctx.page_ui(PAGE, "restart", Value::Null);
                }
            }
        });
        f.space(4.0);
        f.divider_line(palette.border);
        if page.confirm == Some(Confirm::Restart) {
            f.space(8.0);
            header(f, state, ctx, &mut head);
        }
    });
    head.commit(ctx);
    notice(f, state, ctx);
    if open_platform(page).is_some() {
        f.pane(&PaneOptions::fit("messaging.detail", Edge::Bottom), |f| {
            f.space(theme::SPACING);
            f.centered_column(965.0, 32.0, |f| detail(f, state, ctx));
        });
    }
    let mut lay = Lay::new(ctx);
    let region = f.tracked(|f| {
        f.scroll_with(&ScrollOptions::fill("messaging"), |f| {
            f.centered_column(1024.0, 20.0, |f| {
                f.space(2.0);
                let has_pairing = page
                    .pairing
                    .ready()
                    .is_some_and(|p| !p.pending.is_empty() || !p.approved.is_empty())
                    || page.confirm.is_some();
                if has_pairing {
                    pairing(f, state, ctx, &mut lay);
                    f.space(12.0);
                }
                // Grouped 2-column Portal connection cards (`Not set up`).
                portal_connection_grid(f, state, ctx, &mut lay);
                lay.space(f, 24.0);
            });
        })
    });
    lay.commit_in(ctx, region.rect);
}

fn portal_connection_grid(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.messaging;
    let palette = theme::palette(state.theme);
    let list = match &page.platforms {
        Load::Ready(items) if !items.list.is_empty() => items.list.as_slice(),
        _ => {
            platforms(f, state, ctx, lay);
            return;
        }
    };
    let mut render_group = |f: &mut Frame<'_>, title: &str, slice: &[Platform], lay: &mut Lay| {
        f.horizontal(|f| {
            f.space(22.0);
            f.sized_label(title, 14.0, theme::strong());
            let count = slice.len().to_string();
            let gap = (f.available_width() - f.text_width(&count, 12.5) - 24.0).max(0.0);
            if gap > 0.0 {
                f.space(gap);
            }
            f.sized_label(&count, 12.5, theme::mono_muted(state.theme));
        });
        f.space(6.0);
        let group_card = RegionStyle::new()
            .fill(palette.card)
            .corner_radius(14.0)
            .padding_xy(31.0, 10.0)
            .full_width(true);
        f.region(&group_card, |f| {
            let col_w = ((f.available_width() - 40.0) * 0.5).max(200.0);
            let left_items: Vec<&Platform> = slice.iter().step_by(2).collect();
            let right_items: Vec<&Platform> = slice.iter().skip(1).step_by(2).collect();
            let mut render_col = |f: &mut Frame<'_>, items: &[&Platform], lay: &mut Lay| {
                f.region(&RegionStyle::new().width(col_w), |f| {
                    f.vertical(|f| {
                        for p in items {
                            let cell = RegionStyle::new().width(col_w).padding_xy(0.0, 2.0);
                            f.region(&cell, |f| {
                                lay.line_centered(f, 34.0, |f, row| {
                                    let (tile_bg, tile_fg) = platform_tint(&p.id, state.theme);
                                    let tile = RegionStyle::new()
                                        .fill(tile_bg)
                                        .corner_radius(8.0)
                                        .padding_xy(6.0, 4.0)
                                        .width(17.0)
                                        .min_height(21.0);
                                    f.region(&tile, |f| {
                                        let initial = p
                                            .name
                                            .chars()
                                            .next()
                                            .unwrap_or('•')
                                            .to_uppercase()
                                            .to_string();
                                        f.sized_label(
                                            &initial,
                                            13.0,
                                            kernal_api::gfx::TextStyle {
                                                color: Some(tile_fg),
                                                strong: true,
                                                ..Default::default()
                                            },
                                        );
                                    });
                                    f.space(22.0);
                                    let text_w = (col_w - 124.0).max(80.0);
                                    f.region(&RegionStyle::new().width(text_w), |f| {
                                        f.list(|f| {
                                            f.list(|f| {
                                                f.sized_label(
                                                    &fit(f, &p.name, 13.5, text_w),
                                                    13.5,
                                                    theme::strong(),
                                                );
                                                let desc = if p.description.is_empty() {
                                                    p.state.as_str()
                                                } else {
                                                    p.description.as_str()
                                                };
                                                f.sized_label(
                                                    &fit(f, desc, 12.0, text_w),
                                                    12.0,
                                                    theme::muted(state.theme),
                                                );
                                            });
                                        });
                                    });
                                    let push = (f.available_width() - 56.0).max(4.0);
                                    f.space(push);
                                    let btn_label = if p.state == "connected" || p.enabled {
                                        "Manage"
                                    } else {
                                        "Set up"
                                    };
                                    let pill = RegionStyle::new()
                                        .fill(palette.card)
                                        .border(theme::control_border(state.theme))
                                        .corner_radius(6.0)
                                        .padding_xy(10.0, 3.0);
                                    let id = format!("messaging.row.{}", p.id);
                                    if row.track(f, id, |f| {
                                        f.clickable_region(&pill, |f| {
                                            f.sized_label(btn_label, 12.0, theme::strong());
                                        })
                                    }) {
                                        ctx.page_ui(PAGE, "select", json!(p.id));
                                    }
                                });
                            });
                            f.space(15.5);
                        }
                    });
                });
            };
            // Render left & right columns as sibling vertical stacks so row Y never drifts!
            f.horizontal(|f| {
                render_col(f, &left_items, lay);
                f.space(39.0);
                render_col(f, &right_items, lay);
            });
        });
    };

    render_group(f, "Not set up", list, lay);
}

fn platform_tint(
    id: &str,
    choice: crate::model::ThemeChoice,
) -> (kernal_api::gfx::Color, kernal_api::gfx::Color) {
    use kernal_api::gfx::Color;
    if choice == crate::model::ThemeChoice::Dark {
        let p = theme::palette(choice);
        return (p.nav_active, p.foreground);
    }
    match id {
        "telegram" => (Color::rgb(0xc0, 0xd7, 0xe3), Color::rgb(0x0a, 0x6f, 0xb8)),
        "discord" => (Color::rgb(0xca, 0xcc, 0xe6), Color::rgb(0x46, 0x52, 0xd6)),
        "slack" => (Color::rgb(0xc9, 0xc0, 0xc9), Color::rgb(0x4a, 0x15, 0x4b)),
        "mattermost" => (Color::rgb(0xbc, 0xca, 0xde), Color::rgb(0x16, 0x5c, 0xc4)),
        "matrix" => (Color::rgb(0xbd, 0xbd, 0xbd), Color::rgb(0x18, 0x18, 0x1c)),
        "whatsapp" => (Color::rgb(0xc2, 0xdf, 0xcd), Color::rgb(0x12, 0x7c, 0x3b)),
        "signal" => (Color::rgb(0xb3, 0xc3, 0xe7), Color::rgb(0x24, 0x5e, 0xd8)),
        "bluebubbles" => (Color::rgb(0xbe, 0xdf, 0xc0), Color::rgb(0x1e, 0x8e, 0x3e)),
        "email" => (Color::rgb(0xe4, 0xc7, 0xc5), Color::rgb(0xc5, 0x2b, 0x20)),
        "sms" => (Color::rgb(0xe5, 0xc7, 0xcc), Color::rgb(0xc4, 0x25, 0x4e)),
        _ => (Color::rgb(0xcf, 0xcf, 0xd4), Color::rgb(0x32, 0x32, 0x3a)),
    }
}

/// `Yes` / `No` buttons of an inline confirmation, pushed to the right of the row.
fn confirm_buttons(f: &mut Frame<'_>, ctx: &mut ViewCtx, row: &mut Row<'_>, yes: &str, no: &str) {
    push_right(
        f,
        button_width(f, yes) + button_width(f, no) + theme::SPACING,
    );
    if row.button(f, "messaging.action.confirm", yes) {
        ctx.page_ui(PAGE, "confirm", Value::Null);
    }
    if row.button(f, "messaging.action.cancel", no) {
        ctx.page_ui(PAGE, "cancel", Value::Null);
    }
}

fn header(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.messaging;
    let muted = theme::muted(state.theme);
    lay.card(f, |f, lay| {
        lay.line(f, |f, row| {
            if page.confirm == Some(Confirm::Restart) {
                f.styled_label(
                    "Restart the gateway? Running turns are interrupted.",
                    theme::destructive(state.theme),
                );
                confirm_buttons(f, ctx, row, "Restart", "Keep running");
                return;
            }
            let buttons =
                button_width(f, "Refresh") + button_width(f, "Restart gateway") + theme::SPACING;
            let room = f.available_width() - buttons - 40.0;
            let (role, text) = gateway_line(state, page);
            f.status(&fit(f, &text, theme::TEXT_SIZE, room), role);
            push_right(f, buttons);
            if row.button(f, "messaging.action.refresh", "Refresh") {
                ctx.page_ui(PAGE, "refresh", Value::Null);
            }
            if page.gateway.ready().is_some()
                && !page.restarting
                && row.button(f, "messaging.action.restart", "Restart gateway")
            {
                ctx.page_ui(PAGE, "restart", Value::Null);
            }
        });
        lay.line(f, |f, _| {
            let text = gateway_summary(page);
            f.styled_label(&fit(f, &text, theme::TEXT_SIZE, f.available_width()), muted);
        });
    });
}

fn gateway_line(state: &AppState, page: &State) -> (TextRole, String) {
    if page.restarting {
        return (TextRole::Warning, "Gateway restarting…".into());
    }
    match &page.gateway {
        Load::Idle => (TextRole::Secondary, "Not connected to a gateway".into()),
        Load::Loading => (TextRole::Accent, "Loading gateway status…".into()),
        Load::Unavailable => (
            TextRole::Warning,
            "This gateway does not report its status".into(),
        ),
        Load::Failed(message) => (TextRole::Danger, message.clone()),
        Load::Ready(gateway) => {
            let role = match (gateway.running, gateway.state.as_str()) {
                (true, "running") => TextRole::Success,
                (true, _) => TextRole::Warning,
                (false, _) => TextRole::Danger,
            };
            (role, gateway_facts(state, gateway))
        }
    }
}

fn gateway_facts(state: &AppState, gateway: &Gateway) -> String {
    let mut parts = vec![if gateway.running {
        format!("Gateway {}", gateway.state)
    } else if gateway.exit_reason.is_empty() {
        "Gateway stopped".to_string()
    } else {
        format!("Gateway stopped ({})", gateway.exit_reason)
    }];
    let up = age(state.now, gateway.boot_at);
    if gateway.running && !up.is_empty() {
        parts.push(if up == "now" {
            "just started".into()
        } else {
            format!("up {up}")
        });
    }
    if !gateway.version.is_empty() {
        parts.push(format!("hermes {}", gateway.version));
    }
    let profile = if state.profile.is_empty() {
        "default"
    } else {
        state.profile.as_str()
    };
    parts.push(format!("profile {profile}"));
    parts.join("  ·  ")
}

fn gateway_summary(page: &State) -> String {
    let Some(gateway) = page.gateway.ready() else {
        return "Messaging platforms connect through the gateway.".into();
    };
    let mut parts = vec![format!(
        "{} of {} configured platforms connected",
        gateway.platforms_connected, gateway.platforms_configured
    )];
    parts.push(match gateway.active_sessions {
        1 => "1 active session".to_string(),
        count => format!("{count} active sessions"),
    });
    if !gateway.mode.is_empty() {
        parts.push(format!("{} gateway", gateway.mode));
    }
    if gateway.pid > 0 {
        parts.push(format!("pid {}", gateway.pid));
    }
    if page.refreshing > 0 {
        parts.push("refreshing…".into());
    }
    parts.join("  ·  ")
}

fn section(f: &mut Frame<'_>, state: &AppState, title: &str) {
    f.sized_label(title, theme::HEADER_SIZE, theme::accent_strong(state.theme));
}

fn pairing(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.messaging;
    let muted = theme::muted(state.theme);
    let pending = page.pairing.ready().map_or(0, |p| p.pending.len());
    lay.line(f, |f, row| {
        section(f, state, "PAIRING REQUESTS");
        if page.confirm == Some(Confirm::ClearPending) {
            f.styled_label(
                &format!("Deny all {pending} pending requests?"),
                theme::destructive(state.theme),
            );
            confirm_buttons(f, ctx, row, "Deny all", "Keep");
        } else if pending > 0 {
            push_right(f, button_width(f, "Deny all"));
            if row.button(f, "messaging.action.deny_all", "Deny all") {
                ctx.page_ui(PAGE, "deny_all", Value::Null);
            }
        }
    });
    match &page.pairing {
        Load::Idle => {}
        Load::Loading => lay.line(f, |f, _| f.status("Loading…", TextRole::Accent)),
        Load::Unavailable => lay.line(f, |f, _| {
            f.styled_label("Pairing is not available on this gateway.", muted);
        }),
        Load::Failed(message) => lay.line(f, |f, _| {
            f.status(
                &fit(f, message, theme::TEXT_SIZE, f.available_width() - 30.0),
                TextRole::Danger,
            );
        }),
        Load::Ready(list) => pairing_rows(f, state, ctx, lay, list),
    }
}

fn pairing_rows(
    f: &mut Frame<'_>,
    state: &AppState,
    ctx: &mut ViewCtx,
    lay: &mut Lay,
    list: &Pairing,
) {
    let page = &state.pages.messaging;
    let muted = theme::muted(state.theme);
    if list.pending.is_empty() {
        lay.line(f, |f, _| {
            f.styled_label("No one is waiting for approval.", muted);
        });
    }
    for request in &list.pending {
        lay.line(f, |f, row| {
            let who = pad_to(f, label(&request.user_name, &request.user_id), 190.0);
            f.status(&who, TextRole::Warning);
            let facts = format!(
                "{}  ·  id {}  ·  asked {}",
                request.platform,
                request.user_id,
                minutes(request.age_minutes)
            );
            let room = f.available_width() - button_width(f, "Approve") - 16.0;
            f.styled_label(&fit(f, &facts, theme::TEXT_SIZE, room), muted);
            push_right(f, button_width(f, "Approve"));
            let id = format!("messaging.action.approve.{}", request.request_id);
            if row.button(f, id, "Approve") {
                ctx.page_ui(PAGE, "approve", json!(request.request_id));
            }
        });
    }
    for user in &list.approved {
        lay.line(f, |f, row| {
            let who = pad_to(f, label(&user.user_name, &user.user_id), 190.0);
            f.status(&who, TextRole::Success);
            let asked = Confirm::Revoke {
                platform: user.platform.clone(),
                user_id: user.user_id.clone(),
            };
            if page.confirm.as_ref() == Some(&asked) {
                f.styled_label("Revoke this access?", theme::destructive(state.theme));
                confirm_buttons(f, ctx, row, "Revoke", "Keep");
                return;
            }
            let facts = format!("{}  ·  id {}  ·  approved", user.platform, user.user_id);
            let room = f.available_width() - button_width(f, "Revoke") - 16.0;
            f.styled_label(&fit(f, &facts, theme::TEXT_SIZE, room), muted);
            push_right(f, button_width(f, "Revoke"));
            let id = format!("messaging.action.revoke.{}.{}", user.platform, user.user_id);
            if row.button(f, id, "Revoke") {
                let who = json!({ "platform": user.platform, "user_id": user.user_id });
                ctx.page_ui(PAGE, "revoke", who);
            }
        });
    }
}

fn minutes(age: u64) -> String {
    match age {
        0 => "just now".into(),
        1..=59 => format!("{age}m ago"),
        60..=1439 => format!("{}h ago", age / 60),
        _ => format!("{}d ago", age / 1440),
    }
}

fn platforms(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.messaging;
    let muted = theme::muted(state.theme);
    let total = page.platforms.ready().map_or(0, |p| p.list.len());
    let active = page
        .platforms
        .ready()
        .map_or(0, |p| p.list.iter().filter(|p| p.is_active()).count());
    lay.line(f, |f, row| {
        section(f, state, "PLATFORMS");
        let tabs = [
            (Filter::All, "all", format!("All {total}")),
            (Filter::Active, "active", format!("Set up {active}")),
        ];
        for (filter, slug, text) in tabs {
            if page.platforms.ready().is_none() {
                break;
            }
            if page.filter == filter {
                f.styled_label(&text, theme::strong());
            } else if row.button(f, format!("messaging.filter.{slug}"), &text) {
                ctx.page_ui(PAGE, "filter", json!(slug));
            }
        }
    });
    match &page.platforms {
        Load::Idle => lay.line(f, |f, _| {
            f.styled_label("Connect to a gateway to see its platforms.", muted);
        }),
        Load::Loading => lay.line(f, |f, _| f.status("Loading platforms…", TextRole::Accent)),
        Load::Unavailable => lay.line(f, |f, _| {
            f.styled_label(
                "Messaging platforms are not available on this gateway.",
                muted,
            );
        }),
        Load::Failed(message) => lay.line(f, |f, _| {
            f.status(
                &fit(f, message, theme::TEXT_SIZE, f.available_width() - 30.0),
                TextRole::Danger,
            );
        }),
        Load::Ready(_) => {
            let rows = page.visible_platforms();
            if rows.is_empty() {
                lay.line(f, |f, _| {
                    f.styled_label(
                        "No platform is set up yet. Choose All to see what can be connected.",
                        muted,
                    );
                });
            }
            lay.list(f, |f, lay| {
                for platform in rows {
                    platform_row(f, ctx, lay, page, platform);
                }
            });
        }
    }
}

fn state_role(state: &str) -> TextRole {
    match state {
        "connected" => TextRole::Success,
        "disabled" | "not_configured" => TextRole::Secondary,
        "pending_restart" | "connecting" | "starting" => TextRole::Warning,
        _ => TextRole::Danger,
    }
}

fn platform_row(
    f: &mut Frame<'_>,
    ctx: &mut ViewCtx,
    lay: &mut Lay,
    page: &State,
    platform: &Platform,
) {
    lay.line(f, |f, row| {
        f.status("", state_role(&platform.state));
        let missing = platform.missing();
        let summary = if !platform.error.is_empty() {
            platform.error.clone()
        } else if platform.enabled && !missing.is_empty() {
            format!("needs {}", missing.join(", "))
        } else {
            platform.description.clone()
        };
        // A long name is cut so the status column starts at the same place in every row.
        let name = fit(f, &platform.name, theme::TEXT_SIZE, 182.0);
        let name = pad_to(f, &name, 190.0);
        let status = pad_to(f, &platform.state.replace('_', " "), 120.0);
        let text = format!("{name}{status}{summary}");
        let text = fit(f, &text, theme::TEXT_SIZE, f.available_width() - 16.0);
        let selected = page.selected.as_deref() == Some(platform.id.as_str());
        let id = format!("messaging.row.{}", platform.id);
        if row.select(f, id, &text, selected) {
            ctx.page_ui(PAGE, "select", json!(platform.id));
        }
    });
}

/// The open platform and the list it came from.
fn open_platform(page: &State) -> Option<(&Platform, &str)> {
    let platforms = page.platforms.ready()?;
    let selected = page.selected.as_deref()?;
    let platform = platforms.list.iter().find(|p| p.id == selected)?;
    Some((platform, platforms.env_path.as_str()))
}

fn detail(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.messaging;
    let Some((platform, env_path)) = open_platform(page) else {
        return;
    };
    let muted = theme::muted(state.theme);
    let one_line =
        |f: &Frame<'_>, text: &str| fit(f, text, theme::TEXT_SIZE, f.available_width() - 30.0);
    let mut lay = Lay::new(ctx);
    lay.card(f, |f, lay| {
        lay.line(f, |f, _| {
            f.styled_label(&platform.name, theme::strong());
            f.status(
                &platform.state.replace('_', " "),
                state_role(&platform.state),
            );
        });
        lay.line(f, |f, _| f.label(&one_line(f, &platform.description)));
        if !platform.error.is_empty() {
            lay.line(f, |f, _| {
                f.status(&one_line(f, &platform.error), TextRole::Danger)
            });
        }
        let mut fields: Vec<_> = platform.fields.iter().collect();
        fields.sort_by_key(|field| (!field.required, !field.is_set, field.advanced));
        for field in fields.iter().take(MAX_FIELDS) {
            let (role, what) = match (field.is_set, field.required) {
                (true, _) => (TextRole::Success, "set"),
                (false, true) => (TextRole::Danger, "missing, required"),
                (false, false) => (TextRole::Secondary, "not set, optional"),
            };
            lay.line(f, |f, _| {
                f.status(&pad_to(f, &field.key, 250.0), role);
                let text = format!("{what}  ·  {}", field.prompt);
                f.styled_label(&one_line(f, &text), muted);
            });
        }
        if fields.len() > MAX_FIELDS {
            lay.line(f, |f, _| {
                let more = format!("and {} more settings", fields.len() - MAX_FIELDS);
                f.styled_label(&more, muted);
            });
        }
        lay.line(f, |f, _| {
            let how = format!(
                "Set these with `hermes gateway setup` or in {env_path}, then restart the gateway."
            );
            f.styled_label(&one_line(f, &how), muted);
        });
        if !platform.docs_url.is_empty() {
            lay.line(f, |f, _| {
                let docs = format!("Docs: {}", platform.docs_url);
                f.styled_label(&one_line(f, &docs), muted);
            });
        }
        if let Some(check) = page.check.as_ref().filter(|c| c.platform == platform.id) {
            let (role, text) = match (check.running, check.ok) {
                (true, _) => (TextRole::Accent, "Checking…"),
                (false, true) => (TextRole::Success, check.message.as_str()),
                (false, false) => (TextRole::Warning, check.message.as_str()),
            };
            lay.line(f, |f, _| f.status(&one_line(f, text), role));
        }
        lay.line(f, |f, row| {
            if row.button(f, "messaging.action.check", "Check connection") {
                ctx.page_ui(PAGE, "check", json!(platform.id));
            }
            if !platform.docs_url.is_empty()
                && row.button(f, "messaging.action.copy_docs", "Copy docs link")
            {
                f.copy_text(&platform.docs_url);
            }
            if row.button(f, "messaging.action.close", "Close") {
                ctx.page_ui(PAGE, "select", json!(platform.id));
            }
        });
    });
    lay.commit(ctx);
}
