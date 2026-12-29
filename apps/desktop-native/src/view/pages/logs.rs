//! Logs page: the log tail with its filters, and a System tab (gateway status, build,
//! token usage). State and fetches live in `model/pages/logs.rs`.
//!
//! Controls sit in rows above the scroll region (`kit.rs`). A log line is cut to one
//! row so the columns of neighbouring lines stay aligned; Copy takes the lines in full.

use super::kit::notice;
use super::kit::{pad_to, Lay, Row};
use crate::model::pages::logs::{
    severity, Severity, State, Tab, Usage, COMPONENTS, DAYS, FILES, LEVELS, MAX_RENDERED, POLL_MS,
};
use crate::model::pages::messaging::{Gateway, Load};
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{age, button_width, fit, push_right};
use crate::view::ViewCtx;
use kernal_api::gfx::{Column, ColumnAlign, Frame, ScrollOptions, TextRole, TextStyle};
use serde_json::{json, Value};

const PAGE: Page = Page::Logs;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.logs;
    let mut head = Lay::new(ctx);
    f.space(28.0);
    f.centered_column(960.0, 36.0, |f| {
        f.sized_label("Notifications", 34.0, theme::display(state.theme));
        f.space(4.0);
        f.sized_label(
            "Gateway activity, diagnostic logs, and system health.",
            13.0,
            theme::muted(state.theme),
        );
        f.space(12.0);
        head.line(f, |f, row| tabs(f, state, ctx, row));
        if page.tab == Tab::Logs {
            filters(f, state, ctx, &mut head);
        }
    });
    head.commit(ctx);
    notice(f, state, ctx);
    match page.tab {
        Tab::Logs => {
            poll(state, ctx);
            let id = format!("logs.{}", page.jump);
            let view = ScrollOptions::fill(&id).stick_to_bottom(page.follow);
            f.scroll_with(&view, |f| {
                f.centered_column(960.0, 36.0, |f| lines(f, state));
            });
        }
        Tab::System => {
            let mut lay = Lay::new(ctx);
            let view = ScrollOptions::fill("logs.system");
            let region = f.tracked(|f| {
                f.scroll_with(&view, |f| {
                    f.centered_column(960.0, 36.0, |f| system(f, state, ctx, &mut lay));
                })
            });
            lay.commit_in(ctx, region.rect);
        }
    }
}

/// While following, ask the model for a fresh read on the window's clock.
fn poll(state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.logs;
    let due = ctx.elapsed_ms.saturating_sub(page.polled_at_ms) >= POLL_MS;
    if ctx.live && page.follow && !page.reading && state.connection.is_ready() && due {
        ctx.page_ui(PAGE, "poll", json!(ctx.elapsed_ms));
    }
}

fn tabs(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, row: &mut Row<'_>) {
    let page = &state.pages.logs;
    for (tab, slug, text) in [
        (Tab::Logs, "logs", "Logs"),
        (Tab::System, "system", "System"),
    ] {
        if page.tab == tab {
            f.styled_label(text, theme::strong());
        } else if row.button(f, format!("logs.tab.{slug}"), text) {
            ctx.page_ui(PAGE, "tab", json!(slug));
        }
    }
    let follow = if page.follow {
        "Follow: on"
    } else {
        "Follow: off"
    };
    let buttons: &[(&str, &str)] = match page.tab {
        Tab::Logs => &[
            ("logs.action.refresh", "Refresh"),
            ("logs.action.follow", follow),
            ("logs.action.copy", "Copy"),
        ],
        Tab::System => &[("logs.action.refresh", "Refresh")],
    };
    let width: f32 = buttons.iter().map(|b| button_width(f, b.1)).sum::<f32>()
        + theme::SPACING * (buttons.len() - 1) as f32;
    let (role, text) = summary(page);
    let room = f.available_width() - width - 40.0;
    f.status(&fit(f, &text, theme::TEXT_SIZE, room), role);
    push_right(f, width);
    if row.button(f, "logs.action.refresh", "Refresh") {
        ctx.page_ui(PAGE, "refresh", Value::Null);
    }
    if page.tab != Tab::Logs {
        return;
    }
    if row.button(f, "logs.action.follow", follow) {
        ctx.page_ui(PAGE, "follow", json!(!page.follow));
    }
    let visible = page.visible();
    if !visible.is_empty() && row.button(f, "logs.action.copy", "Copy") {
        f.copy_text(&visible.join("\n"));
        ctx.page_ui(PAGE, "copied", json!(visible.len()));
    }
}

/// One line on what the tab is showing.
fn summary(page: &State) -> (TextRole, String) {
    if page.tab == Tab::System {
        return match page.refreshing {
            0 => (
                TextRole::Secondary,
                "Gateway status, build and token usage".into(),
            ),
            _ => (TextRole::Accent, "Reading…".into()),
        };
    }
    if let Some(message) = &page.stale {
        return (TextRole::Danger, format!("Not refreshed: {message}"));
    }
    let name = format!("{}.log", page.applied.file);
    let (total, shown) = (page.total(), page.visible().len());
    let mut text = match &page.lines {
        Load::Ready(_) if !page.search.trim().is_empty() => {
            format!("{name}  ·  {shown} of {total} lines match")
        }
        Load::Ready(_) if total > MAX_RENDERED => {
            format!("{name}  ·  newest {shown} of {total} lines")
        }
        Load::Ready(_) => format!("{name}  ·  {total} lines"),
        _ => name,
    };
    if page.reading {
        text.push_str("  ·  reading…");
    }
    let role = if page.follow && page.lines.ready().is_some() {
        TextRole::Success
    } else {
        TextRole::Secondary
    };
    (role, text)
}

/// A labelled run of choices; the current one reads as a label.
fn choices(
    f: &mut Frame<'_>,
    state: &AppState,
    ctx: &mut ViewCtx,
    row: &mut Row<'_>,
    (title, event, current): (&str, &str, &str),
    options: &[&str],
) {
    f.sized_label(title, theme::HEADER_SIZE, theme::accent_strong(state.theme));
    for option in options {
        if *option == current {
            f.styled_label(option, theme::strong());
        } else if row.button(f, format!("logs.filter.{event}.{option}"), option) {
            ctx.page_ui(PAGE, event, json!(option));
        }
    }
}

fn filters(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.logs;
    lay.line(f, |f, row| {
        choices(
            f,
            state,
            ctx,
            row,
            ("FILE", "file", &page.query.file),
            &FILES,
        );
        f.space(12.0);
        choices(
            f,
            state,
            ctx,
            row,
            ("LEVEL", "level", &page.query.level),
            &LEVELS,
        );
    });
    lay.line(f, |f, row| {
        let picked = ("COMPONENT", "component", page.query.component.as_str());
        choices(f, state, ctx, row, picked, &COMPONENTS);
        f.space(12.0);
        f.sized_label(
            "FILTER",
            theme::HEADER_SIZE,
            theme::accent_strong(state.theme),
        );
        let mut text = page.search.clone();
        if row.track(f, "logs.filter.text", |f| f.text_field(&mut text)) {
            ctx.page_ui(PAGE, "search", json!(text));
        }
        if !page.search.is_empty() && row.button(f, "logs.filter.clear", "Clear") {
            ctx.page_ui(PAGE, "search", json!(""));
        }
    });
}

fn lines(f: &mut Frame<'_>, state: &AppState) {
    let page = &state.pages.logs;
    let muted = theme::muted(state.theme);
    match &page.lines {
        Load::Idle => f.styled_label("Connect to a gateway to read its logs.", muted),
        Load::Loading => f.status("Reading the log…", TextRole::Accent),
        Load::Unavailable => f.styled_label("This gateway does not serve its logs.", muted),
        Load::Failed(message) => f.status(message, TextRole::Danger),
        Load::Ready(all) if all.is_empty() => f.styled_label(
            &format!(
                "{}.log has no lines for this filter yet.",
                page.applied.file
            ),
            muted,
        ),
        Load::Ready(all) => {
            let visible = page.visible();
            if visible.is_empty() {
                let text = format!(
                    "None of the {} lines read contains “{}”. Refresh searches further back.",
                    all.len(),
                    page.search.trim()
                );
                f.styled_label(&text, muted);
            }
            f.list(|f| {
                for line in visible {
                    let style = match severity(line) {
                        Severity::Error => theme::destructive(state.theme),
                        Severity::Warning => TextStyle {
                            role: TextRole::Warning,
                            ..TextStyle::default()
                        },
                        Severity::Debug | Severity::Plain => muted,
                        Severity::Info => TextStyle::default(),
                    };
                    let shown = fit(f, line, theme::TEXT_SIZE, f.available_width() - 12.0);
                    f.styled_label(&shown, style);
                }
            });
        }
    }
}

fn thousands(value: u64) -> String {
    let digits = value.to_string();
    let mut out = String::new();
    for (index, digit) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index).is_multiple_of(3) {
            out.push(',');
        }
        out.push(digit);
    }
    out
}

/// A `name   value` row inside a card.
fn fact(f: &mut Frame<'_>, state: &AppState, lay: &mut Lay, name: &str, value: &str) {
    lay.line(f, |f, _| {
        f.styled_label(&pad_to(f, name, 130.0), theme::muted(state.theme));
        f.label(&fit(f, value, theme::TEXT_SIZE, f.available_width() - 8.0));
    });
}

fn system(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx, lay: &mut Lay) {
    let page = &state.pages.logs;
    lay.line(f, |f, _| {
        f.sized_label(
            "GATEWAY",
            theme::HEADER_SIZE,
            theme::accent_strong(state.theme),
        );
    });
    lay.card(f, |f, lay| match &page.gateway {
        Load::Ready(gateway) => gateway_facts(f, state, lay, gateway),
        other => lay.line(f, |f, _| placeholder(f, state, other, "status")),
    });
    lay.line(f, |f, row| {
        f.sized_label(
            "USAGE",
            theme::HEADER_SIZE,
            theme::accent_strong(state.theme),
        );
        for days in DAYS {
            let text = format!("{days} days");
            if page.usage_days == days {
                f.styled_label(&text, theme::strong());
            } else if row.button(f, format!("logs.filter.days.{days}"), &text) {
                ctx.page_ui(PAGE, "days", json!(days));
            }
        }
    });
    // Nothing clickable follows, so the table may take whatever height it needs.
    crate::view::widgets::card(f, state.theme, |f| match &page.usage {
        Load::Ready(usage) => usage_table(f, state, usage),
        other => placeholder(f, state, other, "usage"),
    });
}

fn placeholder<T>(f: &mut Frame<'_>, state: &AppState, load: &Load<T>, what: &str) {
    let muted = theme::muted(state.theme);
    match load {
        Load::Failed(message) => f.status(
            &fit(f, message, theme::TEXT_SIZE, f.available_width() - 30.0),
            TextRole::Danger,
        ),
        Load::Unavailable => {
            f.styled_label(&format!("This gateway does not report its {what}."), muted);
        }
        Load::Loading => f.status("Loading…", TextRole::Accent),
        Load::Idle | Load::Ready(_) => {
            f.styled_label(&format!("Connect to a gateway to see its {what}."), muted);
        }
    }
}

fn gateway_facts(f: &mut Frame<'_>, state: &AppState, lay: &mut Lay, gateway: &Gateway) {
    let page = &state.pages.logs;
    let up = age(state.now, gateway.boot_at);
    let mut running = if gateway.running {
        format!("{}, overall {}", gateway.state, gateway.overall)
    } else {
        format!("stopped {}", gateway.exit_reason)
    };
    if gateway.running && !up.is_empty() && up != "now" {
        running.push_str(&format!(", up {up}"));
    }
    fact(f, state, lay, "State", &running);
    let mut version = format!("hermes {}", gateway.version);
    if let Some(build) = page.build.ready() {
        if build.display_version != gateway.version {
            version.push_str(&format!(" ({})", build.display_version));
        }
    }
    if !gateway.release_date.is_empty() {
        version.push_str(&format!(", released {}", gateway.release_date));
    }
    fact(f, state, lay, "Version", &version);
    let commit = match &page.build {
        Load::Ready(build) if !build.commit.is_empty() => build.commit.clone(),
        Load::Ready(_) => "not a git checkout".to_string(),
        Load::Loading => "loading…".to_string(),
        _ => "unknown".to_string(),
    };
    fact(f, state, lay, "Commit", &commit);
    let config = if gateway.config_version < gateway.latest_config_version {
        format!(
            "version {} (latest is {}; run `hermes setup` to migrate)",
            gateway.config_version, gateway.latest_config_version
        )
    } else {
        format!("version {}, up to date", gateway.config_version)
    };
    fact(f, state, lay, "Config", &config);
    let process = format!(
        "pid {}, {} gateway, {} MB resident, memory pressure {}",
        gateway.pid, gateway.mode, gateway.rss_mb, gateway.memory_pressure
    );
    fact(f, state, lay, "Process", &process);
    let activity = format!(
        "sessions active {}, agents running {}, platforms connected {} of {}",
        gateway.active_sessions,
        gateway.active_agents,
        gateway.platforms_connected,
        gateway.platforms_configured
    );
    fact(f, state, lay, "Activity", &activity);
    let disk = format!(
        "{:.1} GB free, {:.0}% used",
        gateway.disk_free_mb as f64 / 1024.0,
        gateway.disk_used_percent
    );
    fact(f, state, lay, "Disk", &disk);
    let components: Vec<String> = gateway
        .components
        .iter()
        .map(|(name, status)| format!("{name} {status}"))
        .collect();
    fact(f, state, lay, "Components", &components.join("  ·  "));
    fact(f, state, lay, "Home", &gateway.home);
}

fn usage_table(f: &mut Frame<'_>, state: &AppState, usage: &Usage) {
    let muted = theme::muted(state.theme);
    let number = |width| Column {
        width,
        align: ColumnAlign::Right,
    };
    let columns = [
        Column {
            width: 300.0,
            align: ColumnAlign::Left,
        },
        number(80.0),
        number(80.0),
        number(110.0),
        number(110.0),
        number(100.0),
    ];
    let drawn = f.grid("logs.usage", &columns, |grid| {
        for title in [
            "Model",
            "Sessions",
            "API calls",
            "Input tokens",
            "Output tokens",
            "Est. cost",
        ] {
            grid.cell(|f| f.styled_label(title, muted));
        }
        let mut row = |name: &str, cells: [String; 5], strong: bool| {
            let style = if strong {
                theme::strong()
            } else {
                TextStyle::default()
            };
            grid.cell(|f| f.styled_label(&fit(f, name, theme::TEXT_SIZE, 296.0), style));
            for cell in cells {
                grid.cell(|f| f.styled_label(&cell, style));
            }
        };
        for model in &usage.models {
            let cells = [
                thousands(model.sessions),
                thousands(model.api_calls),
                thousands(model.input),
                thousands(model.output),
                format!("${:.2}", model.cost),
            ];
            row(&model.model, cells, false);
        }
        let totals = [
            thousands(usage.sessions),
            thousands(usage.api_calls),
            thousands(usage.input),
            thousands(usage.output),
            format!("${:.2}", usage.estimated_cost),
        ];
        row("Total", totals, true);
    });
    if drawn.is_err() {
        f.status("The usage table could not be laid out.", TextRole::Danger);
    }
    let extra = format!(
        "Last {} days, {} with activity  ·  cache read {} tokens  ·  reasoning {} tokens  ·  billed ${:.2}",
        usage.period_days,
        usage.active_days,
        thousands(usage.cache_read),
        thousands(usage.reasoning),
        usage.actual_cost
    );
    f.styled_label(&extra, muted);
    if usage.models.is_empty() {
        f.styled_label("No model calls in this window.", muted);
    }
}
