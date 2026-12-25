//! Logs page transitions, driven by responses recorded from an isolated gateway after
//! one prompt round trip (`testdata/pages/logs-page/*.json`: `{request, status, body}`).

use super::*;
use crate::model::pages::messaging::tests::recorded;
use crate::model::pages::{Fetch, Source};
use crate::model::Command;
use serde_json::json;

macro_rules! rec {
    ($name:literal) => {
        recorded(include_str!(concat!(
            "../../../testdata/pages/logs-page/",
            $name,
            ".json"
        )))
    };
}

const ONLINE: PageEnv = PageEnv {
    connected: true,
    session_id: None,
    profile_id: String::new(),
};

fn ui(state: &mut State, name: &str, value: Value) -> Out {
    let name = name.to_string();
    update(state, PageEvent::Ui { name, value }, &ONLINE)
}

fn answer(state: &mut State, tag: &str, result: Result<Value, FetchError>) -> Out {
    let tag = tag.to_string();
    update(state, PageEvent::Fetched { tag, result }, &ONLINE)
}

/// `(tag, path)` of every GET in `out`, in order.
fn gets(out: &Out) -> Vec<(String, String)> {
    out.commands
        .iter()
        .filter_map(|command| match command {
            Command::Fetch {
                fetch:
                    Fetch {
                        tag,
                        source: Source::Http { path, .. },
                        ..
                    },
            } => Some((tag.clone(), path.clone())),
            _ => None,
        })
        .collect()
}

fn loaded() -> State {
    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "logs:1", rec!("logs-agent"));
    state
}

fn failure(status: u16, message: &str) -> Result<Value, FetchError> {
    Err(FetchError {
        status,
        message: message.to_string(),
    })
}

#[test]
fn opening_reads_the_agent_log_tail() {
    let mut state = State::default();
    let offline = PageEnv::default();
    assert!(update(&mut state, PageEvent::Opened, &offline).commands.is_empty());
    let out = update(&mut state, PageEvent::Opened, &ONLINE);
    assert_eq!(
        gets(&out),
        [("logs:1".to_string(), "/api/logs?file=agent&lines=500".to_string())]
    );
    assert!(state.lines == Load::Loading && state.reading);
    answer(&mut state, "logs:1", rec!("logs-agent"));
    assert!(!state.reading && state.total() == 83 && state.visible().len() == 83);
    let last = *state.visible().last().unwrap();
    assert!(last.contains("tui_gateway.ws") && !last.ends_with('\n'));
    assert!(state.visible().iter().any(|line| line.contains("conversation turn: session=")));
    let warnings = state.visible().into_iter().filter(|line| severity(line) == Severity::Warning);
    assert_eq!(warnings.count(), 4);
    assert_eq!(severity(state.visible()[0]), Severity::Info);
    assert_eq!(severity("Traceback (most recent call last):"), Severity::Plain);
    assert_eq!(severity("2026-12-24 17:55:09,446 CRITICAL x: y"), Severity::Error);
}

#[test]
fn an_empty_log_a_failure_and_a_missing_endpoint_are_three_different_states() {
    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "logs:1", Ok(json!({ "file": "agent", "lines": [] })));
    assert!(state.lines == Load::Ready(Vec::new()) && state.visible().is_empty());

    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "logs:1", failure(500, "Internal Server Error (HTTP 500)"));
    assert_eq!(state.lines, Load::Failed("Internal Server Error (HTTP 500)".into()));
    ui(&mut state, "refresh", Value::Null);
    answer(&mut state, "logs:2", failure(404, "No such API endpoint: /api/logs (HTTP 404)"));
    assert_eq!(state.lines, Load::Unavailable);
}

#[test]
fn level_file_and_component_filters_reread_with_the_gateways_parameters() {
    let mut state = loaded();
    let out = ui(&mut state, "level", json!("warning"));
    assert_eq!(gets(&out)[0].1, "/api/logs?file=agent&lines=500&level=WARNING");
    // The old lines stay on screen while the read is on the wire.
    assert!(state.reading && state.total() == 83);
    answer(&mut state, "logs:2", rec!("logs-agent-warning"));
    assert_eq!(state.total(), 4);
    assert!(state.visible().iter().all(|line| severity(line) == Severity::Warning));
    assert_eq!(state.applied.level, "warning");

    let out = ui(&mut state, "component", json!("gateway"));
    assert_eq!(
        gets(&out)[0].1,
        "/api/logs?file=agent&lines=500&level=WARNING&component=gateway"
    );
    ui(&mut state, "level", json!("all"));
    // The answer to the superseded read is dropped; the newest one lands.
    answer(&mut state, "logs:3", rec!("logs-agent-warning"));
    assert!(state.reading && state.total() == 4);
    answer(&mut state, "logs:4", rec!("logs-agent-component"));
    assert!(!state.reading && state.total() == 21);
    assert!(state.visible().iter().all(|line| line.contains(" gateway.")));

    let out = ui(&mut state, "file", json!("errors"));
    assert_eq!(gets(&out)[0].1, "/api/logs?file=errors&lines=500&component=gateway");
    // Picking the current value, or one the gateway does not have, reads nothing.
    assert!(ui(&mut state, "file", json!("errors")).commands.is_empty());
    assert!(ui(&mut state, "file", json!("../etc/passwd")).commands.is_empty());
    assert_eq!(state.query.file, "errors");
}

#[test]
fn a_refused_filter_goes_back_to_the_one_on_screen() {
    let mut state = loaded();
    ui(&mut state, "component", json!("gui"));
    let out = answer(&mut state, "logs:2", rec!("logs-bad-component"));
    let notice = out.notice.unwrap();
    assert!(notice.error && notice.text.contains("Unknown component"));
    assert!(state.query == Query::default() && state.total() == 83 && state.stale.is_none());

    // A failed re-read of the same filter keeps the lines and says so.
    ui(&mut state, "refresh", Value::Null);
    let out = answer(&mut state, "logs:3", failure(0, "Could not reach the gateway"));
    assert!(out.notice.is_none() && state.total() == 83);
    assert_eq!(state.stale.as_deref(), Some("Could not reach the gateway"));
    ui(&mut state, "refresh", Value::Null);
    answer(&mut state, "logs:4", rec!("logs-agent"));
    assert!(state.stale.is_none());
}

#[test]
fn the_text_filter_narrows_at_once_and_goes_with_the_next_read() {
    let mut state = loaded();
    assert!(ui(&mut state, "search", json!("SESSION")).commands.is_empty());
    let narrowed = state.visible().len();
    assert!(narrowed > 0 && narrowed < 83, "{narrowed}");
    assert!(state.visible().iter().all(|line| line.to_lowercase().contains("session")));
    assert_eq!(state.total(), 83);

    ui(&mut state, "search", json!("no such text anywhere"));
    assert!(state.visible().is_empty());
    ui(&mut state, "search", json!("api call #1"));
    let out = ui(&mut state, "refresh", Value::Null);
    assert_eq!(
        gets(&out)[0].1,
        "/api/logs?file=agent&lines=500&search=api%20call%20%231"
    );
    ui(&mut state, "search", json!("session"));
    answer(&mut state, "logs:2", rec!("logs-agent-search"));
    assert_eq!((state.total(), state.visible().len()), (6, 6));
}

#[test]
fn only_the_newest_lines_are_drawn() {
    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    let lines: Vec<String> = (0..450).map(|n| format!("line {n}")).collect();
    answer(&mut state, "logs:1", Ok(json!({ "file": "agent", "lines": lines })));
    let visible = state.visible();
    assert_eq!(state.total(), 450);
    assert_eq!(visible.len(), MAX_RENDERED);
    assert_eq!((visible[0], visible[MAX_RENDERED - 1]), ("line 150", "line 449"));
}

#[test]
fn following_polls_on_the_views_clock_and_stops_when_switched_off() {
    let mut state = loaded();
    assert!(state.follow);
    assert!(ui(&mut state, "poll", json!(POLL_MS - 1)).commands.is_empty());
    let out = ui(&mut state, "poll", json!(POLL_MS));
    assert_eq!(gets(&out)[0].0, "logs:2");
    // No second read while one is on the wire, nor before the interval has passed again.
    assert!(ui(&mut state, "poll", json!(POLL_MS * 3)).commands.is_empty());
    answer(&mut state, "logs:2", rec!("logs-agent"));
    assert!(ui(&mut state, "poll", json!(POLL_MS + 10)).commands.is_empty());
    assert_eq!(ui(&mut state, "poll", json!(POLL_MS * 2)).commands.len(), 1);
    answer(&mut state, "logs:3", rec!("logs-agent"));

    assert!(ui(&mut state, "follow", json!(false)).commands.is_empty());
    assert!(!state.follow && ui(&mut state, "poll", json!(POLL_MS * 9)).commands.is_empty());
    // Switching it back on reads at once.
    assert_eq!(ui(&mut state, "follow", json!(true)).commands.len(), 1);
}

#[test]
fn the_system_tab_loads_status_build_and_usage_once() {
    let mut state = loaded();
    let out = ui(&mut state, "tab", json!("system"));
    let paths: Vec<_> = gets(&out).into_iter().map(|get| get.1).collect();
    assert_eq!(paths, ["/api/status", "/api/health", "/api/analytics/usage?days=30"]);
    assert!(state.gateway == Load::Loading && state.refreshing == 3);
    // Polling belongs to the Logs tab.
    assert!(ui(&mut state, "poll", json!(POLL_MS * 5)).commands.is_empty());

    let status = recorded(include_str!("../../../testdata/pages/messaging/status.json"));
    answer(&mut state, "status", status);
    answer(&mut state, "health", rec!("health"));
    answer(&mut state, "usage:30", rec!("usage"));
    assert_eq!(state.refreshing, 0);
    let gateway = state.gateway.ready().unwrap();
    assert!(gateway.overall == "ok" && gateway.rss_mb == 241 && gateway.latest_config_version == 57);
    assert!(gateway.components.contains(&("storage".to_string(), "ok".to_string())));
    let build = state.build.ready().unwrap();
    assert!(build.display_version == "0.22.6+23822" && build.commit.len() == 40);
    let usage = state.usage.ready().unwrap();
    assert_eq!((usage.input, usage.output, usage.sessions, usage.api_calls), (10, 20, 1, 1));
    assert_eq!(usage.models[0].model, "mock-model");
    assert_eq!((usage.period_days, usage.active_days), (30, 1));

    // Back and forth does not re-read what is already there.
    assert!(ui(&mut state, "tab", json!("logs")).commands.is_empty());
    assert!(ui(&mut state, "tab", json!("system")).commands.is_empty());
}

#[test]
fn the_usage_window_rereads_and_an_empty_window_is_all_zeroes() {
    let mut state = loaded();
    ui(&mut state, "tab", json!("system"));
    answer(&mut state, "usage:30", rec!("usage"));
    let out = ui(&mut state, "days", json!(7));
    assert_eq!(gets(&out), [("usage:7".to_string(), "/api/analytics/usage?days=7".to_string())]);
    // An answer for the window that is no longer selected is dropped.
    answer(&mut state, "usage:30", rec!("usage-empty"));
    assert_eq!(state.usage.ready().unwrap().input, 10);
    answer(&mut state, "usage:7", rec!("usage-7"));
    let usage = state.usage.ready().unwrap();
    assert!(usage.period_days == 7 && usage.input == 0 && usage.models.is_empty());
    assert!(ui(&mut state, "days", json!(45)).commands.is_empty() && state.usage_days == 7);

    ui(&mut state, "days", json!(90));
    answer(&mut state, "usage:90", failure(503, "session store is corrupt (HTTP 503)"));
    assert_eq!(state.usage, Load::Failed("session store is corrupt (HTTP 503)".into()));
    answer(&mut state, "status", failure(404, "No such API endpoint: /api/status (HTTP 404)"));
    assert_eq!(state.gateway, Load::Unavailable);
}
