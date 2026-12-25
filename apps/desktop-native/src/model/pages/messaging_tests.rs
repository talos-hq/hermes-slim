//! Messaging page transitions, driven by responses recorded from an isolated gateway
//! (`testdata/pages/messaging/*.json`: `{request, status, body}`).

use super::*;
use crate::model::pages::{Fetch, Source};
use crate::model::Command;

/// A recording as the worker would deliver it: the body, or the REST helper's error.
pub(crate) fn recorded(text: &str) -> Result<Value, FetchError> {
    let file: Value = serde_json::from_str(text).unwrap();
    let status = file["status"].as_u64().unwrap() as u16;
    if (200..300).contains(&status) {
        Ok(file["body"].clone())
    } else {
        Err(FetchError {
            status,
            message: format!("{} (HTTP {status})", file["body"]["detail"].as_str().unwrap()),
        })
    }
}

macro_rules! rec {
    ($name:literal) => {
        recorded(include_str!(concat!(
            "../../../testdata/pages/messaging/",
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

/// `(method, path, body)` of every HTTP fetch in `out`, in order.
fn requests(out: &Out) -> Vec<(HttpMethod, String, Option<Value>)> {
    out.commands
        .iter()
        .filter_map(|command| match command {
            Command::Fetch {
                fetch:
                    Fetch {
                        source: Source::Http { method, path, body },
                        ..
                    },
            } => Some((*method, path.clone(), body.clone())),
            _ => None,
        })
        .collect()
}

fn loaded() -> State {
    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "status", rec!("status"));
    answer(&mut state, "platforms", rec!("platforms"));
    answer(&mut state, "pairing", rec!("pairing"));
    state
}

fn failure(status: u16, message: &str) -> Result<Value, FetchError> {
    Err(FetchError {
        status,
        message: message.to_string(),
    })
}

#[test]
fn opening_loads_status_platforms_and_pairing() {
    let mut state = State::default();
    let offline = PageEnv::default();
    assert!(update(&mut state, PageEvent::Opened, &offline).commands.is_empty());
    assert_eq!(state.gateway, Load::Idle);

    let out = update(&mut state, PageEvent::Opened, &ONLINE);
    let paths: Vec<_> = requests(&out).into_iter().map(|r| r.1).collect();
    assert_eq!(paths, ["/api/status", "/api/messaging/platforms", "/api/pairing"]);
    assert!(state.gateway == Load::Loading && state.refreshing == 3);
    // A second open while loading asks for nothing.
    assert!(update(&mut state, PageEvent::Opened, &ONLINE).commands.is_empty());

    answer(&mut state, "status", rec!("status"));
    answer(&mut state, "platforms", rec!("platforms"));
    answer(&mut state, "pairing", rec!("pairing"));
    assert_eq!(state.refreshing, 0);
    let gateway = state.gateway.ready().unwrap();
    assert!(gateway.running && gateway.state == "running" && gateway.version == "0.22.6");
    assert!((gateway.boot_at - 1_798_163_700.702).abs() < 0.01 && gateway.pid > 0);
    assert_eq!(gateway.profiles, ["default"]);
    let platforms = state.platforms.ready().unwrap();
    assert_eq!(platforms.list.len(), 25);
    let telegram = &platforms.list[0];
    assert!(telegram.id == "telegram" && telegram.state == "disabled" && !telegram.is_active());
    assert_eq!(telegram.missing(), ["TELEGRAM_BOT_TOKEN"]);
    assert!(telegram.docs_url.starts_with("https://"));
    let pending = &state.pairing.ready().unwrap().pending;
    assert_eq!(pending.len(), 2);
    assert!(pending[0].platform == "telegram" && pending[0].user_name == "Alice Example");
}

#[test]
fn a_refresh_keeps_the_data_on_screen_and_an_empty_install_is_ready_but_empty() {
    let mut state = loaded();
    let out = ui(&mut state, "refresh", Value::Null);
    assert_eq!(requests(&out).len(), 3);
    assert!(state.gateway.ready().is_some() && state.refreshing == 3);
    answer(&mut state, "pairing", rec!("pairing-empty"));
    let pairing = state.pairing.ready().unwrap();
    assert!(pairing.pending.is_empty() && pairing.approved.is_empty());

    assert_eq!(state.visible_platforms().len(), 25);
    ui(&mut state, "filter", json!("active"));
    assert!(state.filter == Filter::Active && state.visible_platforms().is_empty());
    ui(&mut state, "filter", json!("all"));
    assert_eq!(state.visible_platforms().len(), 25);
}

#[test]
fn a_failed_load_shows_the_reason_and_a_missing_endpoint_reads_as_unavailable() {
    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "status", failure(500, "boom (HTTP 500)"));
    answer(&mut state, "platforms", rec!("missing"));
    answer(&mut state, "pairing", Ok(json!({ "unexpected": true })));
    assert_eq!(state.gateway, Load::Failed("boom (HTTP 500)".into()));
    assert_eq!(state.platforms, Load::Unavailable);
    assert!(matches!(state.pairing, Load::Failed(_)));
    assert!(state.refreshing == 0 && state.visible_platforms().is_empty());
}

#[test]
fn selecting_a_platform_opens_its_detail_and_check_reports_the_gateways_verdict() {
    let mut state = loaded();
    ui(&mut state, "select", json!("telegram"));
    assert_eq!(state.selected.as_deref(), Some("telegram"));
    let out = ui(&mut state, "check", json!("telegram"));
    assert_eq!(
        requests(&out),
        [(HttpMethod::Post, "/api/messaging/platforms/telegram/test".to_string(), None)]
    );
    assert!(state.check.as_ref().unwrap().running);
    answer(&mut state, "check:telegram", rec!("test-telegram"));
    let check = state.check.clone().unwrap();
    assert!(!check.running && !check.ok && check.message.starts_with("Telegram is disabled"));

    ui(&mut state, "check", json!("telegram"));
    answer(&mut state, "check:telegram", failure(0, "Could not reach the gateway"));
    assert_eq!(state.check.as_ref().unwrap().message, "Could not reach the gateway");
    // Clicking the open row closes it and drops the verdict.
    ui(&mut state, "select", json!("telegram"));
    assert!(state.selected.is_none() && state.check.is_none());
}

#[test]
fn approving_removes_the_request_at_once_and_reloads_on_success() {
    let mut state = loaded();
    let request_id = state.pairing.ready().unwrap().pending[0].request_id.clone();
    let out = ui(&mut state, "approve", json!(request_id));
    let body = json!({ "platform": "telegram", "request_id": request_id });
    assert_eq!(
        requests(&out),
        [(HttpMethod::Post, "/api/pairing/approve".to_string(), Some(body))]
    );
    assert_eq!(state.pairing.ready().unwrap().pending.len(), 1);
    // A list read that predates the approval must not bring the request back.
    answer(&mut state, "pairing", rec!("pairing"));
    assert_eq!(state.pairing.ready().unwrap().pending.len(), 1);

    let out = answer(&mut state, &format!("approve:{request_id}"), rec!("pairing-approve"));
    assert!(!out.notice.as_ref().unwrap().error);
    assert_eq!(requests(&out)[0].1, "/api/pairing");
    answer(&mut state, "pairing", rec!("pairing-after-approve"));
    let pairing = state.pairing.ready().unwrap();
    assert!(pairing.pending.len() == 1 && pairing.pending[0].platform == "discord");
    assert_eq!(pairing.approved[0].user_name, "Alice Example");
    assert!(state.approving.is_empty() && state.refreshing == 0);
}

#[test]
fn a_refused_approval_puts_the_request_back_where_it_was() {
    let mut state = loaded();
    let before = state.pairing.clone();
    let request_id = before.ready().unwrap().pending[0].request_id.clone();
    ui(&mut state, "approve", json!(request_id));
    let out = answer(
        &mut state,
        &format!("approve:{request_id}"),
        rec!("pairing-approve-missing"),
    );
    let notice = out.notice.unwrap();
    assert!(notice.error && notice.text.contains("not found or expired"));
    assert!(state.pairing == before && state.approving.is_empty() && out.commands.is_empty());
    // An unknown id sends nothing.
    assert!(ui(&mut state, "approve", json!("nope")).commands.is_empty());
}

#[test]
fn deny_all_asks_first_then_clears_and_rolls_back_on_failure() {
    let mut state = loaded();
    assert!(ui(&mut state, "deny_all", Value::Null).commands.is_empty());
    assert_eq!(state.confirm, Some(Confirm::ClearPending));
    ui(&mut state, "cancel", Value::Null);
    assert!(state.confirm.is_none() && state.pairing.ready().unwrap().pending.len() == 2);

    ui(&mut state, "deny_all", Value::Null);
    let out = ui(&mut state, "confirm", Value::Null);
    assert_eq!(
        requests(&out),
        [(HttpMethod::Post, "/api/pairing/clear-pending".to_string(), None)]
    );
    assert!(state.pairing.ready().unwrap().pending.is_empty() && state.confirm.is_none());
    let out = answer(&mut state, "clear", failure(500, "disk full (HTTP 500)"));
    assert!(out.notice.unwrap().error);
    assert_eq!(state.pairing.ready().unwrap().pending.len(), 2);

    ui(&mut state, "deny_all", Value::Null);
    ui(&mut state, "confirm", Value::Null);
    let out = answer(&mut state, "clear", rec!("pairing-clear"));
    assert_eq!(out.notice.as_ref().unwrap().text, "Denied 1 pending pairing request(s).");
    assert_eq!(requests(&out)[0].1, "/api/pairing");
    answer(&mut state, "pairing", rec!("pairing-empty"));
    assert!(state.pairing.ready().unwrap().pending.is_empty() && state.clearing.is_none());
}

#[test]
fn revoking_an_approved_user_is_confirmed_and_rolls_back_on_failure() {
    let mut state = loaded();
    answer(&mut state, "pairing", rec!("pairing-after-approve"));
    let who = json!({ "platform": "telegram", "user_id": "424242" });
    assert!(ui(&mut state, "revoke", who.clone()).commands.is_empty());
    let out = ui(&mut state, "confirm", Value::Null);
    assert_eq!(
        requests(&out),
        [(HttpMethod::Post, "/api/pairing/revoke".to_string(), Some(who.clone()))]
    );
    assert!(state.pairing.ready().unwrap().approved.is_empty());
    let out = answer(&mut state, "revoke:telegram:424242", rec!("pairing-revoke-missing"));
    assert!(out.notice.unwrap().error);
    assert_eq!(state.pairing.ready().unwrap().approved.len(), 1);

    ui(&mut state, "revoke", who);
    ui(&mut state, "confirm", Value::Null);
    let out = answer(&mut state, "revoke:telegram:424242", rec!("pairing-revoke"));
    assert!(!out.notice.as_ref().unwrap().error && requests(&out)[0].1 == "/api/pairing");
    assert!(state.pairing.ready().unwrap().approved.is_empty() && state.revoking.is_empty());
}

#[test]
fn restart_needs_a_confirmation_and_reports_how_it_went() {
    let mut state = loaded();
    assert!(ui(&mut state, "restart", Value::Null).commands.is_empty());
    assert_eq!(state.confirm, Some(Confirm::Restart));
    ui(&mut state, "cancel", Value::Null);
    assert!(ui(&mut state, "confirm", Value::Null).commands.is_empty());

    ui(&mut state, "restart", Value::Null);
    let out = ui(&mut state, "confirm", Value::Null);
    assert_eq!(
        requests(&out),
        [(HttpMethod::Post, "/api/gateway/restart".to_string(), None)]
    );
    assert!(state.restarting && state.confirm.is_none());
    let out = answer(&mut state, "restart", failure(500, "Failed to restart gateway (HTTP 500)"));
    assert!(out.notice.unwrap().error && !state.restarting);

    ui(&mut state, "restart", Value::Null);
    ui(&mut state, "confirm", Value::Null);
    let out = answer(&mut state, "restart", rec!("gateway-restart"));
    assert!(!out.notice.unwrap().error && state.restarting);
    // The gateway is back: the reconnect reopens the page and the status read clears the flag.
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "status", rec!("status"));
    assert!(!state.restarting);
}

#[test]
fn iso_instants_become_unix_seconds() {
    assert!((parse_iso("2026-12-25T01:55:00.702445+00:00").unwrap() - 1_798_163_700.702_445).abs() < 1e-3);
    assert_eq!(parse_iso("2024-02-29T23:59:59-08:00"), Some(1_709_279_999.0));
    assert_eq!(parse_iso("1970-01-01T00:00:00Z"), Some(0.0));
    assert_eq!(parse_iso("yesterday"), None);
}
