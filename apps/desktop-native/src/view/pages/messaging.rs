//! Messaging page: gateway status, pairing requests, the platform list and the open
//! platform's detail card. State and fetches live in `model/pages/messaging.rs`.
//!
//! Layout (see `kit.rs`): a status card, one scroll region of fixed-height rows, and the
//! detail card anchored to the bottom of the body with its buttons on its last row.

pub mod kit;

use crate::model::pages::messaging::{
    label, Confirm, Filter, Gateway, Load, Pairing, Platform, State,
};
use crate::model::{Action, AppState, Page};
use crate::theme;
use crate::view::widgets::{age, button_width, fit, push_right};
use crate::view::{nav, ViewCtx};
use kernal_api::gfx::{Frame, ScrollOptions, TextRole};
use kit::{card_height, pad_to, Lay, Row};
use serde_json::{json, Value};

const PAGE: Page = Page::Messaging;
/// Settings listed in the detail card before the rest is summarised.
const MAX_FIELDS: usize = 6;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    nav::topbar(f, state, ctx);
    let mut head = Lay::under_topbar(ctx);
    header(f, state, ctx, &mut head);
    notice(f, state, ctx, &mut head, "messaging");
    let top = head.y;
    head.commit(ctx);
    // Every row has a known height, so the scroll region is sized exactly instead of
    // through the shell's one-frame-late measurement.
    let lines = detail_lines(&state.pages.messaging);
    let below = if lines > 0 {
        card_height(lines) + theme::SPACING
    } else {
        0.0
    };
    let height = (ctx.body_bottom() - top - below).max(80.0);
    ctx.main_scroll_h = height;
    let mut lay = Lay::new(ctx, 0.0);
    let scrolled = f.scroll_with(&ScrollOptions::new("messaging", height), |f| {
        pairing(f, state, ctx, &mut lay);
        lay.space(f, 4.0);
        platforms(f, state, ctx, &mut lay);
    });
    lay.commit_scrolled(ctx, top, scrolled.offset, height);
    detail(f, state, ctx, top + height + theme::SPACING);
}

/// The app-wide notice (action results), with its Dismiss button. Shared by the pages
/// built on `kit`.
pub fn notice(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay, page: &str) {
    let Some(notice) = &state.notice else {
        return;
    };
    lay.line(f, |f, row| {
        let role = if notice.error {
            TextRole::Danger
        } else {
            TextRole::Success
        };
        let room = f.available_width() - button_width(f, "Dismiss") - 40.0;
        f.status(&fit(f, &notice.text, theme::TEXT_SIZE, room), role);
        if row.button(f, format!("{page}.notice.dismiss"), "Dismiss") {
            ctx.emit(Action::DismissNotice);
        }
    });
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
    f.styled_label(title, theme::accent_small(state.theme));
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
        let name = pad_to(f, &platform.name, 150.0);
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

/// Rows of the detail card, so the scroll region above can be sized before it is drawn.
fn detail_lines(page: &State) -> usize {
    let Some((platform, _)) = open_platform(page) else {
        return 0;
    };
    let fields = platform.fields.len();
    let checked = page
        .check
        .as_ref()
        .is_some_and(|c| c.platform == platform.id);
    4 + usize::from(!platform.error.is_empty())
        + fields.min(MAX_FIELDS)
        + usize::from(fields > MAX_FIELDS)
        + usize::from(!platform.docs_url.is_empty())
        + usize::from(checked)
}

fn detail(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, top: f32) {
    let page = &state.pages.messaging;
    let Some((platform, env_path)) = open_platform(page) else {
        return;
    };
    let muted = theme::muted(state.theme);
    let one_line =
        |f: &Frame<'_>, text: &str| fit(f, text, theme::TEXT_SIZE, f.available_width() - 30.0);
    let mut lay = Lay::new(ctx, top);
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
