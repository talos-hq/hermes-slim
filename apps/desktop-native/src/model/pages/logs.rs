//! Logs page state: a log tail with file, level and component filters, and a System
//! tab with the gateway's status, build and token usage.
//!
//! `GET /api/logs?file=&lines=&level=&component=&search=` (at most 500 lines),
//! `GET /api/status`, `/api/health` and `/api/analytics/usage?days=`.

use super::messaging::{parse_gateway, Gateway, Load};
use super::{FetchError, Out, PageEnv, PageEvent};
use crate::model::Page;
use serde::{Deserialize, Serialize};
use serde_json::Value;

const PAGE: Page = Page::Logs;
/// What one read asks the gateway for (its own ceiling).
const FETCH_LINES: usize = 500;
/// Lines laid out per frame: the facade has no virtualized list.
pub const MAX_RENDERED: usize = 300;
/// Milliseconds between reads while following.
pub const POLL_MS: u64 = 2000;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Tab {
    #[default]
    Logs,
    System,
}

/// The log files the page offers (`hermes_cli.logs.LOG_FILES`).
pub const FILES: [&str; 3] = ["agent", "gateway", "errors"];
/// Minimum levels; `all` sends no level.
pub const LEVELS: [&str; 4] = ["all", "info", "warning", "error"];
/// Components (`hermes_logging.COMPONENT_PREFIXES`); `all` sends none.
pub const COMPONENTS: [&str; 7] = ["all", "agent", "tools", "gateway", "cli", "cron", "gui"];
/// Usage windows the gateway's own UI offers.
pub const DAYS: [u64; 3] = [7, 30, 90];

/// The server-side filters of one read.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Query {
    pub file: String,
    pub level: String,
    pub component: String,
}

impl Default for Query {
    fn default() -> Self {
        Self {
            file: "agent".into(),
            level: "all".into(),
            component: "all".into(),
        }
    }
}

impl Query {
    fn path(&self, search: &str) -> String {
        let mut path = format!("/api/logs?file={}&lines={FETCH_LINES}", self.file);
        if self.level != "all" {
            path.push_str(&format!("&level={}", self.level.to_uppercase()));
        }
        if self.component != "all" {
            path.push_str(&format!("&component={}", self.component));
        }
        let search = search.trim();
        if !search.is_empty() {
            path.push_str(&format!("&search={}", encode(search)));
        }
        path
    }
}

/// `text` as a query value.
fn encode(text: &str) -> String {
    text.bytes()
        .map(|byte| match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                char::from(byte).to_string()
            }
            _ => format!("%{byte:02X}"),
        })
        .collect()
}

/// How loud a log line is, read from its level column.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Severity {
    Debug,
    Info,
    Warning,
    Error,
    /// No level column: a traceback or a wrapped message.
    Plain,
}

/// `2026-12-24 17:55:09,446 INFO gateway.run: ...` -> `Info`.
pub fn severity(line: &str) -> Severity {
    match line.split_whitespace().nth(2) {
        Some("DEBUG") => Severity::Debug,
        Some("INFO") => Severity::Info,
        Some("WARNING") => Severity::Warning,
        Some("ERROR" | "CRITICAL") => Severity::Error,
        _ => Severity::Plain,
    }
}

/// One model's share of the usage window.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ModelUsage {
    pub model: String,
    pub input: u64,
    pub output: u64,
    pub sessions: u64,
    pub api_calls: u64,
    pub cost: f64,
}

/// `GET /api/analytics/usage`: totals of the window and the per-model rows.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Usage {
    pub period_days: u64,
    pub input: u64,
    pub output: u64,
    pub cache_read: u64,
    pub reasoning: u64,
    pub sessions: u64,
    pub api_calls: u64,
    pub estimated_cost: f64,
    pub actual_cost: f64,
    /// Days of the window with any activity.
    pub active_days: u64,
    pub models: Vec<ModelUsage>,
}

fn count(value: &Value) -> u64 {
    value.as_u64().unwrap_or(0)
}

fn parse_usage(value: &Value) -> Option<Usage> {
    let totals = value["totals"].as_object()?;
    let total = |key: &str| totals.get(key).map_or(0, count);
    let cost = |key: &str| totals.get(key).and_then(Value::as_f64).unwrap_or(0.0);
    let models = value["by_model"]
        .as_array()
        .map(|rows| {
            rows.iter()
                .map(|row| ModelUsage {
                    model: row["model"].as_str().unwrap_or_default().to_string(),
                    input: count(&row["input_tokens"]),
                    output: count(&row["output_tokens"]),
                    sessions: count(&row["sessions"]),
                    api_calls: count(&row["api_calls"]),
                    cost: row["estimated_cost"].as_f64().unwrap_or(0.0),
                })
                .collect()
        })
        .unwrap_or_default();
    Some(Usage {
        period_days: count(&value["period_days"]),
        input: total("total_input"),
        output: total("total_output"),
        cache_read: total("total_cache_read"),
        reasoning: total("total_reasoning"),
        sessions: total("total_sessions"),
        api_calls: total("total_api_calls"),
        estimated_cost: cost("total_estimated_cost"),
        actual_cost: cost("total_actual_cost"),
        active_days: value["daily"].as_array().map_or(0, |days| days.len() as u64),
        models,
    })
}

/// `GET /api/health`: which build this gateway process booted from.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Build {
    pub display_version: String,
    pub commit: String,
}

fn parse_build(value: &Value) -> Option<Build> {
    Some(Build {
        display_version: value["displayVersion"]
            .as_str()
            .or(value["version"].as_str())?
            .to_string(),
        commit: value["commit"].as_str().unwrap_or_default().to_string(),
    })
}

fn parse_lines(value: &Value) -> Option<Vec<String>> {
    let lines = value["lines"].as_array()?;
    Some(
        lines
            .iter()
            .filter_map(Value::as_str)
            .map(|line| line.trim_end().to_string())
            .collect(),
    )
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    pub tab: Tab,
    /// The filters the buttons show.
    pub query: Query,
    /// The filters the lines on screen were read with (what a refused change returns to).
    pub applied: Query,
    /// Text filter: narrows the lines on screen at once and goes with the next read.
    pub search: String,
    pub lines: Load<Vec<String>>,
    /// A read is on the wire.
    pub reading: bool,
    /// Why the last read failed while older lines stay on screen.
    pub stale: Option<String>,
    /// Counts reads, so an answer to an older filter is dropped.
    pub read_seq: u64,
    /// Keep reading every `POLL_MS` and keep the view at the newest line.
    pub follow: bool,
    /// `elapsed_ms` of the last follow read.
    pub polled_at_ms: u64,
    /// Bumped when the view should start over at the newest line (follow switched on,
    /// another file): it is part of the scroll region's identity.
    pub jump: u64,
    pub gateway: Load<Gateway>,
    pub build: Load<Build>,
    pub usage: Load<Usage>,
    pub usage_days: u64,
    /// System reads still on the wire.
    pub refreshing: u32,
}

impl Default for State {
    fn default() -> Self {
        Self {
            tab: Tab::Logs,
            query: Query::default(),
            applied: Query::default(),
            search: String::new(),
            lines: Load::Idle,
            reading: false,
            stale: None,
            read_seq: 0,
            follow: true,
            polled_at_ms: 0,
            jump: 0,
            gateway: Load::Idle,
            build: Load::Idle,
            usage: Load::Idle,
            usage_days: 30,
            refreshing: 0,
        }
    }
}

impl State {
    /// The lines to draw: those matching the text filter, newest `MAX_RENDERED` of them.
    pub fn visible(&self) -> Vec<&str> {
        let Some(lines) = self.lines.ready() else {
            return Vec::new();
        };
        let needle = self.search.trim().to_lowercase();
        let matching: Vec<&str> = lines
            .iter()
            .map(String::as_str)
            .filter(|line| needle.is_empty() || line.to_lowercase().contains(&needle))
            .collect();
        let skip = matching.len().saturating_sub(MAX_RENDERED);
        matching[skip..].to_vec()
    }

    /// Lines read from the gateway, before the text filter.
    pub fn total(&self) -> usize {
        self.lines.ready().map_or(0, Vec::len)
    }
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => load_tab(state, env, &mut out),
        PageEvent::Ui { name, value } => ui(state, &name, &value, env, &mut out),
        PageEvent::Fetched { tag, result } => fetched(state, &tag, result, &mut out),
    }
    out
}

fn load_tab(state: &mut State, env: &PageEnv, out: &mut Out) {
    match state.tab {
        Tab::Logs => read(state, env, out),
        Tab::System => load_system(state, env, out),
    }
}

fn read(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected {
        return;
    }
    state.lines.begin();
    state.reading = true;
    state.read_seq += 1;
    let path = state.query.path(&state.search);
    out.get(PAGE, &format!("logs:{}", state.read_seq), &path);
}

fn load_system(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected || state.refreshing > 0 {
        return;
    }
    state.gateway.begin();
    state.build.begin();
    state.refreshing = 2;
    out.get(PAGE, "status", "/api/status");
    out.get(PAGE, "health", "/api/health");
    load_usage(state, out);
}

fn load_usage(state: &mut State, out: &mut Out) {
    state.usage.begin();
    state.refreshing += 1;
    let path = format!("/api/analytics/usage?days={}", state.usage_days);
    out.get(PAGE, &format!("usage:{}", state.usage_days), &path);
}

/// `value` when it is one of `allowed`.
fn choice(value: &Value, allowed: &[&str]) -> Option<String> {
    let text = value.as_str()?;
    allowed.contains(&text).then(|| text.to_string())
}

fn ui(state: &mut State, name: &str, value: &Value, env: &PageEnv, out: &mut Out) {
    match name {
        "refresh" => load_tab(state, env, out),
        "tab" => {
            state.tab = serde_json::from_value(value.clone()).unwrap_or_default();
            let unread = match state.tab {
                Tab::Logs => state.lines == Load::Idle,
                Tab::System => state.gateway == Load::Idle,
            };
            if unread {
                load_tab(state, env, out);
            }
        }
        "file" | "level" | "component" => {
            let (slot, allowed): (&mut String, &[&str]) = match name {
                "file" => (&mut state.query.file, &FILES),
                "level" => (&mut state.query.level, &LEVELS),
                _ => (&mut state.query.component, &COMPONENTS),
            };
            if let Some(picked) = choice(value, allowed).filter(|picked| picked != slot) {
                *slot = picked;
                state.jump += 1;
                read(state, env, out);
            }
        }
        "search" => state.search = value.as_str().unwrap_or_default().to_string(),
        "follow" => {
            state.follow = value.as_bool().unwrap_or(!state.follow);
            if state.follow {
                state.jump += 1;
                read(state, env, out);
            }
        }
        "poll" => {
            let now = value.as_u64().unwrap_or(0);
            // `now` is the view's clock since launch, so it never runs backwards in one run.
            let due = now.saturating_sub(state.polled_at_ms) >= POLL_MS;
            if state.follow && state.tab == Tab::Logs && !state.reading && due {
                state.polled_at_ms = now;
                read(state, env, out);
            }
        }
        "days" => {
            let days = value.as_u64().filter(|days| DAYS.contains(days));
            if let Some(days) = days.filter(|days| *days != state.usage_days && env.connected) {
                state.usage_days = days;
                load_usage(state, out);
            }
        }
        "copied" => out.notice(
            format!("Copied {} log lines.", value.as_u64().unwrap_or(0)),
            false,
        ),
        _ => {}
    }
}

fn fetched(state: &mut State, tag: &str, result: Result<Value, FetchError>, out: &mut Out) {
    let (kind, key) = tag.split_once(':').unwrap_or((tag, ""));
    match kind {
        "logs" => {
            // Only the newest read counts: an answer to an older filter is dropped.
            if key.parse() == Ok(state.read_seq) {
                state.reading = false;
                lines_read(state, result, out);
            }
        }
        "status" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            state.gateway = Load::settle(result, parse_gateway);
        }
        "health" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            state.build = Load::settle(result, parse_build);
        }
        "usage" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            if key.parse() == Ok(state.usage_days) {
                state.usage = Load::settle(result, parse_usage);
            }
        }
        _ => {}
    }
}

fn lines_read(state: &mut State, result: Result<Value, FetchError>, out: &mut Out) {
    let changed = state.query != state.applied;
    match Load::settle(result, parse_lines) {
        Load::Ready(lines) => {
            state.lines = Load::Ready(lines);
            state.applied = state.query.clone();
            state.stale = None;
        }
        // Lines already on screen stay there; the failure is shown beside them.
        Load::Failed(message) if state.lines.ready().is_some() => {
            if changed {
                state.query = state.applied.clone();
                out.notice(format!("Could not apply the filter: {message}"), true);
            } else {
                state.stale = Some(message);
            }
        }
        other => state.lines = other,
    }
}

#[cfg(test)]
#[path = "logs_tests.rs"]
mod tests;
