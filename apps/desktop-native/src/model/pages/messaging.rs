//! Messaging page state: gateway status, messaging platforms and pairing requests.
//!
//! Reads `GET /api/status`, `/api/messaging/platforms` and `/api/pairing`; acts through
//! `POST /api/gateway/restart`, `/api/messaging/platforms/{id}/test`, `/api/pairing/approve`,
//! `/api/pairing/revoke` and `/api/pairing/clear-pending`. The backend has no per-request
//! deny: a pending request is refused by clearing the pending list.
//!
//! `Load`, `Gateway` and `parse_gateway` are also used by the Memory and Logs pages.

use super::{FetchError, HttpMethod, Out, PageEnv, PageEvent};
use crate::model::Page;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const PAGE: Page = Page::Messaging;

/// Loading state of one resource. Unlike `Remote`, a missing endpoint (HTTP 404) is its
/// own state, so an older gateway reads as "not available" instead of as an error.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", content = "value", rename_all = "snake_case")]
pub enum Load<T> {
    #[default]
    Idle,
    Loading,
    Ready(T),
    Unavailable,
    Failed(String),
}

impl<T> Load<T> {
    pub fn ready(&self) -> Option<&T> {
        match self {
            Load::Ready(value) => Some(value),
            _ => None,
        }
    }

    pub fn ready_mut(&mut self) -> Option<&mut T> {
        match self {
            Load::Ready(value) => Some(value),
            _ => None,
        }
    }

    /// Show a spinner only when there is nothing to keep on screen meanwhile.
    pub fn begin(&mut self) {
        if self.ready().is_none() {
            *self = Load::Loading;
        }
    }

    pub fn settle(result: Result<Value, FetchError>, parse: impl FnOnce(&Value) -> Option<T>) -> Self {
        match result {
            Ok(value) => parse(&value).map_or_else(
                || Load::Failed("The gateway sent an answer this app does not understand.".into()),
                Load::Ready,
            ),
            Err(error) if error.status == 404 => Load::Unavailable,
            Err(error) => Load::Failed(error.message),
        }
    }
}

/// `GET /api/status`, reduced to what the pages show.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Gateway {
    pub running: bool,
    /// `running`, `starting`, `draining`, `stopped`, ...
    pub state: String,
    pub version: String,
    pub release_date: String,
    /// When this gateway process booted (unix seconds), 0 when unknown.
    pub boot_at: f64,
    pub pid: u64,
    /// `single` or `multiplex`.
    pub mode: String,
    pub profiles: Vec<String>,
    pub active_sessions: u64,
    pub active_agents: u64,
    pub platforms_configured: u64,
    pub platforms_connected: u64,
    /// `ok`, `degraded`, ...
    pub overall: String,
    pub exit_reason: String,
    pub home: String,
    pub config_version: u64,
    pub latest_config_version: u64,
    /// Component name and status, in the gateway's order.
    pub components: Vec<(String, String)>,
    pub rss_mb: u64,
    pub memory_pressure: String,
    pub disk_free_mb: u64,
    pub disk_used_percent: f64,
}

fn text(value: &Value) -> String {
    value.as_str().unwrap_or_default().to_string()
}

pub fn parse_gateway(value: &Value) -> Option<Gateway> {
    let object = value.as_object()?;
    if !object.contains_key("gateway_running") && !object.contains_key("version") {
        return None;
    }
    let components = value["components"]
        .as_object()
        .map(|map| {
            map.iter()
                .map(|(name, component)| (name.clone(), text(&component["status"])))
                .collect()
        })
        .unwrap_or_default();
    let profiles = value["profiles"]
        .as_array()
        .map(|list| list.iter().map(text).collect())
        .unwrap_or_default();
    Some(Gateway {
        running: value["gateway_running"].as_bool().unwrap_or(false),
        state: text(&value["gateway_state"]),
        version: text(&value["version"]),
        release_date: text(&value["release_date"]),
        boot_at: value["memory"]["boot_id"]
            .as_str()
            .and_then(parse_iso)
            .unwrap_or(0.0),
        pid: value["gateway_pid"].as_u64().unwrap_or(0),
        mode: text(&value["gateway_mode"]),
        profiles,
        active_sessions: value["active_sessions"].as_u64().unwrap_or(0),
        active_agents: value["active_agents"].as_u64().unwrap_or(0),
        platforms_configured: value["components"]["platforms"]["configured"]
            .as_u64()
            .unwrap_or(0),
        platforms_connected: value["components"]["platforms"]["connected"]
            .as_u64()
            .unwrap_or(0),
        overall: text(&value["overall"]),
        exit_reason: text(&value["gateway_exit_reason"]),
        home: text(&value["hermes_home"]),
        config_version: value["config_version"].as_u64().unwrap_or(0),
        latest_config_version: value["latest_config_version"].as_u64().unwrap_or(0),
        components,
        rss_mb: value["memory"]["gateway_rss_mb"].as_u64().unwrap_or(0),
        memory_pressure: text(&value["memory"]["pressure"]),
        disk_free_mb: value["disk"]["free_mb"].as_u64().unwrap_or(0),
        disk_used_percent: value["disk"]["used_percent"].as_f64().unwrap_or(0.0),
    })
}

/// Unix seconds of an ISO-8601 instant such as `2026-12-25T01:55:00.702445+00:00`.
pub fn parse_iso(stamp: &str) -> Option<f64> {
    let (date, rest) = stamp.split_once('T')?;
    let mut ymd = date.split('-').map(str::parse::<i64>);
    let (year, month, day) = (ymd.next()?.ok()?, ymd.next()?.ok()?, ymd.next()?.ok()?);
    let (clock, offset) = match rest.rfind(['+', '-', 'Z']) {
        Some(at) => (&rest[..at], &rest[at..]),
        None => (rest, "Z"),
    };
    let mut hms = clock.split(':');
    let hour: f64 = hms.next()?.parse().ok()?;
    let minute: f64 = hms.next()?.parse().ok()?;
    let second: f64 = hms.next().unwrap_or("0").parse().ok()?;
    let offset_s = if offset == "Z" {
        0.0
    } else {
        let sign = if offset.starts_with('-') { -1.0 } else { 1.0 };
        let (h, m) = offset[1..].split_once(':')?;
        sign * (h.parse::<f64>().ok()? * 3600.0 + m.parse::<f64>().ok()? * 60.0)
    };
    // Days since 1970-01-01 of a proleptic Gregorian date (Howard Hinnant's algorithm).
    let y = if month <= 2 { year - 1 } else { year };
    let era = y.div_euclid(400);
    let yoe = y.rem_euclid(400);
    let doy = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146_097 + doe - 719_468;
    Some(days as f64 * 86_400.0 + hour * 3600.0 + minute * 60.0 + second - offset_s)
}

/// One setting a platform reads from the profile's `.env`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Field {
    pub key: String,
    pub required: bool,
    pub is_set: bool,
    pub prompt: String,
    pub advanced: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Platform {
    pub id: String,
    pub name: String,
    pub description: String,
    pub docs_url: String,
    pub enabled: bool,
    pub configured: bool,
    /// `connected`, `disabled`, `not_configured`, `pending_restart`, `gateway_stopped`, ...
    pub state: String,
    pub error: String,
    pub fields: Vec<Field>,
}

impl Platform {
    /// Enabled or at least partly set up: what the "Set up" filter keeps.
    pub fn is_active(&self) -> bool {
        self.enabled || self.configured || self.fields.iter().any(|field| field.is_set)
    }

    pub fn missing(&self) -> Vec<&str> {
        self.fields
            .iter()
            .filter(|field| field.required && !field.is_set)
            .map(|field| field.key.as_str())
            .collect()
    }
}

/// `GET /api/messaging/platforms`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Platforms {
    pub env_path: String,
    pub start_command: String,
    pub list: Vec<Platform>,
}

fn parse_platform(value: &Value) -> Option<Platform> {
    let fields = value["env_vars"]
        .as_array()
        .map(|list| {
            list.iter()
                .map(|field| Field {
                    key: text(&field["key"]),
                    required: field["required"].as_bool().unwrap_or(false),
                    is_set: field["is_set"].as_bool().unwrap_or(false),
                    prompt: field["prompt"]
                        .as_str()
                        .or(field["description"].as_str())
                        .unwrap_or_default()
                        .to_string(),
                    advanced: field["advanced"].as_bool().unwrap_or(false),
                })
                .collect()
        })
        .unwrap_or_default();
    Some(Platform {
        id: value["id"].as_str()?.to_string(),
        name: value["name"].as_str().unwrap_or(value["id"].as_str()?).to_string(),
        description: text(&value["description"]),
        docs_url: text(&value["docs_url"]),
        enabled: value["enabled"].as_bool().unwrap_or(false),
        configured: value["configured"].as_bool().unwrap_or(false),
        state: text(&value["state"]),
        error: text(&value["error_message"]),
        fields,
    })
}

fn parse_platforms(value: &Value) -> Option<Platforms> {
    Some(Platforms {
        env_path: text(&value["env_path"]),
        start_command: text(&value["gateway_start_command"]),
        list: value["platforms"]
            .as_array()?
            .iter()
            .filter_map(parse_platform)
            .collect(),
    })
}

/// Someone asking for access on a messaging platform.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct PairingRequest {
    pub platform: String,
    pub request_id: String,
    pub user_id: String,
    pub user_name: String,
    pub age_minutes: u64,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ApprovedUser {
    pub platform: String,
    pub user_id: String,
    pub user_name: String,
}

/// `GET /api/pairing`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Pairing {
    pub pending: Vec<PairingRequest>,
    pub approved: Vec<ApprovedUser>,
}

fn parse_pairing(value: &Value) -> Option<Pairing> {
    let pending = value["pending"]
        .as_array()?
        .iter()
        .map(|row| PairingRequest {
            platform: text(&row["platform"]),
            request_id: text(&row["request_id"]),
            user_id: text(&row["user_id"]),
            user_name: text(&row["user_name"]),
            age_minutes: row["age_minutes"].as_u64().unwrap_or(0),
        })
        .collect();
    let approved = value["approved"]
        .as_array()?
        .iter()
        .map(|row| ApprovedUser {
            platform: text(&row["platform"]),
            user_id: text(&row["user_id"]),
            user_name: text(&row["user_name"]),
        })
        .collect();
    Some(Pairing { pending, approved })
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Filter {
    #[default]
    All,
    /// Enabled or partly configured platforms only.
    Active,
}

/// The destructive action waiting for its inline confirmation.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Confirm {
    Restart,
    ClearPending,
    Revoke { platform: String, user_id: String },
}

/// Result of `POST /api/messaging/platforms/{id}/test` for the open platform.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Check {
    pub platform: String,
    pub running: bool,
    pub ok: bool,
    pub message: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    pub gateway: Load<Gateway>,
    pub platforms: Load<Platforms>,
    pub pairing: Load<Pairing>,
    /// Loads still on the wire (a refresh keeps the old data on screen).
    pub refreshing: u32,
    pub filter: Filter,
    /// The platform whose detail card is open.
    pub selected: Option<String>,
    pub check: Option<Check>,
    pub confirm: Option<Confirm>,
    /// A restart was accepted; cleared when the gateway answers a status read again.
    pub restarting: bool,
    pub query: String,
    /// Requests removed optimistically while their approval is on the wire: `(index, row)`.
    pub approving: Vec<(usize, PairingRequest)>,
    /// Approved users removed optimistically while their revoke is on the wire.
    pub revoking: Vec<(usize, ApprovedUser)>,
    /// The pending list as it was before an unanswered "deny all".
    pub clearing: Option<Vec<PairingRequest>>,
}

impl State {
    pub fn visible_platforms(&self) -> Vec<&Platform> {
        let Some(platforms) = self.platforms.ready() else {
            return Vec::new();
        };
        let needle = self.query.trim().to_lowercase();
        platforms
            .list
            .iter()
            .filter(|p| {
                needle.is_empty()
                    || p.name.to_lowercase().contains(&needle)
                    || p.id.to_lowercase().contains(&needle)
            })
            .filter(|platform| self.filter == Filter::All || platform.is_active())
            .collect()
    }
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => load(state, env, &mut out),
        PageEvent::Ui { name, value } => ui(state, &name, &value, env, &mut out),
        PageEvent::Fetched { tag, result } => fetched(state, &tag, result, &mut out),
    }
    out
}

fn load(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected || state.refreshing > 0 {
        return;
    }
    state.gateway.begin();
    state.platforms.begin();
    state.pairing.begin();
    state.refreshing = 3;
    out.get(PAGE, "status", "/api/status");
    out.get(PAGE, "platforms", "/api/messaging/platforms");
    out.get(PAGE, "pairing", "/api/pairing");
}

fn ui(state: &mut State, name: &str, value: &Value, env: &PageEnv, out: &mut Out) {
    match name {
        "refresh" => load(state, env, out),
        "search" => state.query = value.as_str().unwrap_or_default().to_owned(),
        "filter" => {
            state.filter = serde_json::from_value(value.clone()).unwrap_or_default();
        }
        "select" => {
            let id = value.as_str().unwrap_or_default().to_string();
            state.selected = (state.selected.as_deref() != Some(id.as_str())).then_some(id);
            state.check = None;
        }
        "check" => check(state, value, env, out),
        "restart" => state.confirm = Some(Confirm::Restart),
        "deny_all" => state.confirm = Some(Confirm::ClearPending),
        "revoke" => {
            state.confirm = Some(Confirm::Revoke {
                platform: text(&value["platform"]),
                user_id: text(&value["user_id"]),
            });
        }
        "cancel" => state.confirm = None,
        "confirm" => confirm(state, env, out),
        "approve" => approve(state, value, env, out),
        _ => {}
    }
}

fn check(state: &mut State, value: &Value, env: &PageEnv, out: &mut Out) {
    let Some(id) = value.as_str().filter(|_| env.connected) else {
        return;
    };
    state.check = Some(Check {
        platform: id.to_string(),
        running: true,
        ..Check::default()
    });
    let path = format!("/api/messaging/platforms/{id}/test");
    out.http(PAGE, &format!("check:{id}"), HttpMethod::Post, &path, None);
}

fn confirm(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected {
        return;
    }
    match state.confirm.take() {
        Some(Confirm::Restart) => {
            state.restarting = true;
            out.http(PAGE, "restart", HttpMethod::Post, "/api/gateway/restart", None);
        }
        Some(Confirm::ClearPending) => {
            if let Some(pairing) = state.pairing.ready_mut() {
                state.clearing = Some(std::mem::take(&mut pairing.pending));
                let path = "/api/pairing/clear-pending";
                out.http(PAGE, "clear", HttpMethod::Post, path, None);
            }
        }
        Some(Confirm::Revoke { platform, user_id }) => {
            let Some(pairing) = state.pairing.ready_mut() else {
                return;
            };
            let found = pairing
                .approved
                .iter()
                .position(|user| user.platform == platform && user.user_id == user_id);
            if let Some(index) = found {
                state.revoking.push((index, pairing.approved.remove(index)));
                let body = json!({ "platform": platform, "user_id": user_id });
                let tag = format!("revoke:{platform}:{user_id}");
                out.http(PAGE, &tag, HttpMethod::Post, "/api/pairing/revoke", Some(body));
            }
        }
        None => {}
    }
}

fn approve(state: &mut State, value: &Value, env: &PageEnv, out: &mut Out) {
    let request_id = value.as_str().unwrap_or_default();
    let Some(pairing) = state.pairing.ready_mut().filter(|_| env.connected) else {
        return;
    };
    let Some(index) = pairing
        .pending
        .iter()
        .position(|row| row.request_id == request_id)
    else {
        return;
    };
    let row = pairing.pending.remove(index);
    let body = json!({ "platform": row.platform, "request_id": row.request_id });
    let tag = format!("approve:{request_id}");
    state.approving.push((index, row));
    out.http(PAGE, &tag, HttpMethod::Post, "/api/pairing/approve", Some(body));
}

fn reload_pairing(state: &mut State, out: &mut Out) {
    state.refreshing += 1;
    out.get(PAGE, "pairing", "/api/pairing");
}

fn fetched(state: &mut State, tag: &str, result: Result<Value, FetchError>, out: &mut Out) {
    let (kind, key) = tag.split_once(':').unwrap_or((tag, ""));
    match kind {
        "status" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            state.gateway = Load::settle(result, parse_gateway);
            if state.gateway.ready().is_some() {
                state.restarting = false;
            }
        }
        "platforms" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            state.platforms = Load::settle(result, parse_platforms);
        }
        "pairing" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            // An answer that predates an optimistic change still on the wire would undo it.
            if state.approving.is_empty() && state.revoking.is_empty() && state.clearing.is_none() {
                state.pairing = Load::settle(result, parse_pairing);
            }
        }
        "restart" => match result {
            Ok(_) => out.notice("Gateway restart started. This window reconnects by itself.", false),
            Err(error) => {
                state.restarting = false;
                out.notice(format!("Restart failed: {}", error.message), true);
            }
        },
        "check" => checked(state, key, result),
        "approve" => approved(state, key, result, out),
        "revoke" => revoked(state, key, result, out),
        "clear" => cleared(state, result, out),
        _ => {}
    }
}

fn checked(state: &mut State, platform: &str, result: Result<Value, FetchError>) {
    let Some(check) = state.check.as_mut().filter(|c| c.platform == platform) else {
        return;
    };
    check.running = false;
    match result {
        Ok(value) => {
            check.ok = value["ok"].as_bool().unwrap_or(false);
            check.message = text(&value["message"]);
        }
        Err(error) => {
            check.ok = false;
            check.message = error.message;
        }
    }
}

fn approved(state: &mut State, request_id: &str, result: Result<Value, FetchError>, out: &mut Out) {
    let Some(at) = state
        .approving
        .iter()
        .position(|(_, row)| row.request_id == request_id)
    else {
        return;
    };
    let (index, row) = state.approving.remove(at);
    let Some(pairing) = state.pairing.ready_mut() else {
        return;
    };
    match result {
        Ok(_) => {
            out.notice(format!("Approved {} on {}.", label(&row.user_name, &row.user_id), row.platform), false);
            pairing.approved.push(ApprovedUser {
                platform: row.platform,
                user_id: row.user_id,
                user_name: row.user_name,
            });
            reload_pairing(state, out);
        }
        Err(error) => {
            let index = index.min(pairing.pending.len());
            pairing.pending.insert(index, row);
            out.notice(format!("Approve failed: {}", error.message), true);
        }
    }
}

fn revoked(state: &mut State, key: &str, result: Result<Value, FetchError>, out: &mut Out) {
    let Some(at) = state
        .revoking
        .iter()
        .position(|(_, user)| format!("{}:{}", user.platform, user.user_id) == key)
    else {
        return;
    };
    let (index, user) = state.revoking.remove(at);
    match result {
        Ok(_) => {
            out.notice(format!("Revoked {} on {}.", label(&user.user_name, &user.user_id), user.platform), false);
            reload_pairing(state, out);
        }
        Err(error) => {
            if let Some(pairing) = state.pairing.ready_mut() {
                let index = index.min(pairing.approved.len());
                pairing.approved.insert(index, user);
            }
            out.notice(format!("Revoke failed: {}", error.message), true);
        }
    }
}

fn cleared(state: &mut State, result: Result<Value, FetchError>, out: &mut Out) {
    let Some(before) = state.clearing.take() else {
        return;
    };
    match result {
        Ok(value) => {
            let count = value["cleared"].as_u64().unwrap_or(before.len() as u64);
            out.notice(format!("Denied {count} pending pairing request(s)."), false);
            reload_pairing(state, out);
        }
        Err(error) => {
            if let Some(pairing) = state.pairing.ready_mut() {
                pairing.pending = before;
            }
            out.notice(format!("Deny failed: {}", error.message), true);
        }
    }
}

/// A person's display name, falling back to the platform user id.
pub fn label<'a>(name: &'a str, id: &'a str) -> &'a str {
    if name.trim().is_empty() {
        id
    } else {
        name
    }
}

#[cfg(test)]
#[path = "messaging_tests.rs"]
pub(crate) mod tests;
