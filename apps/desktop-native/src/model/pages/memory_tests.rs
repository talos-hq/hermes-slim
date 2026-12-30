//! Memory page transitions, driven by responses recorded from an isolated gateway
//! (`testdata/pages/memory/*.json`: `{request, status, body}`).

use super::*;
use crate::model::pages::messaging::tests::recorded;
use crate::model::pages::{Fetch, Source as Via};
use crate::model::Command;

macro_rules! rec {
    ($name:literal) => {
        recorded(include_str!(concat!(
            "../../../testdata/pages/memory/",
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
const FIRST: &str = "memory:memory:0:255faf32c96d";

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
                        source: Via::Http { method, path, body },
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
    answer(&mut state, "status", rec!("memory"));
    answer(&mut state, "entries", rec!("learning-graph"));
    state
}

/// `loaded()` with the first entry open and its content read.
fn opened() -> State {
    let mut state = loaded();
    ui(&mut state, "select", json!(FIRST));
    answer(&mut state, &format!("node:{FIRST}"), rec!("node-detail"));
    state
}

fn titles(state: &State) -> Vec<&str> {
    let entries = state.entries.ready().unwrap();
    entries.iter().map(|entry| entry.title.as_str()).collect()
}

#[test]
fn opening_loads_the_provider_and_the_entries_of_both_files() {
    let mut state = State::default();
    let offline = PageEnv::default();
    assert!(update(&mut state, PageEvent::Opened, &offline).commands.is_empty());
    let out = update(&mut state, PageEvent::Opened, &ONLINE);
    let paths: Vec<_> = requests(&out).into_iter().map(|r| r.1).collect();
    assert_eq!(
        paths,
        ["/api/memory", "/api/learning/graph", "/api/profiles"]
    );
    assert!(state.status == Load::Loading && state.entries == Load::Loading);

    answer(&mut state, "status", rec!("memory"));
    answer(&mut state, "entries", rec!("learning-graph"));
    let status = state.status.ready().unwrap();
    assert!(status.active.is_empty() && status.providers.is_empty());
    assert_eq!((status.memory_bytes, status.user_bytes), (234, 74));
    let entries = state.entries.ready().unwrap();
    assert_eq!(entries.len(), 5);
    assert_eq!(of_source(entries, Source::Memory).count(), 3);
    assert_eq!(of_source(entries, Source::Profile).count(), 2);
    assert_eq!((entries[1].title.as_str(), entries[1].slot().as_str()), ("Deploy notes", "memory.1"));
    assert!(entries[1].preview.starts_with("# Deploy notes\nThe staging gateway"));
    assert_eq!(entries[3].slot(), "profile.3");
    assert_eq!(state.refreshing, 0);
}

#[test]
fn an_empty_store_a_failure_and_a_missing_endpoint_are_three_different_states() {
    let mut state = State::default();
    update(&mut state, PageEvent::Opened, &ONLINE);
    answer(&mut state, "status", rec!("memory-empty"));
    answer(&mut state, "entries", rec!("learning-graph-empty"));
    assert_eq!(state.status.ready().unwrap().memory_bytes, 0);
    assert_eq!(state.entries, Load::Ready(Vec::new()));

    let out = ui(&mut state, "refresh", Value::Null);
    assert_eq!(requests(&out).len(), 2);
    let missing = FetchError {
        status: 404,
        message: "No such API endpoint: /api/learning/graph (HTTP 404)".into(),
    };
    answer(&mut state, "entries", Err(missing));
    let broken = FetchError {
        status: 500,
        message: "Failed to build learning graph (HTTP 500)".into(),
    };
    answer(&mut state, "status", Err(broken));
    assert_eq!(state.entries, Load::Unavailable);
    assert_eq!(state.status, Load::Failed("Failed to build learning graph (HTTP 500)".into()));
}

#[test]
fn selecting_an_entry_reads_its_whole_text_and_selecting_it_again_closes_it() {
    let mut state = loaded();
    let out = ui(&mut state, "select", json!(FIRST));
    assert_eq!(
        requests(&out),
        [(HttpMethod::Get, "/api/learning/node?id=memory%3Amemory%3A0%3A255faf32c96d".to_string(), None)]
    );
    assert_eq!(state.open.as_ref().unwrap().content, Load::Loading);
    answer(&mut state, &format!("node:{FIRST}"), rec!("node-detail"));
    let (open, entry) = state.open_entry().unwrap();
    assert_eq!(
        open.content.ready().map(String::as_str),
        Some("Project uses soldr for every Rust command; never bare cargo.")
    );
    assert_eq!(entry.source, Source::Memory);
    // An answer for an entry that is no longer open is dropped; an unknown id opens nothing.
    ui(&mut state, "select", json!(FIRST));
    assert!(state.open.is_none());
    answer(&mut state, &format!("node:{FIRST}"), rec!("node-detail"));
    assert!(state.open.is_none() && ui(&mut state, "select", json!("memory:memory:9:x")).commands.is_empty());
    // A stale id (the file changed underneath) reads as gone, not as a crash.
    ui(&mut state, "select", json!(FIRST));
    answer(&mut state, &format!("node:{FIRST}"), rec!("node-detail-missing"));
    assert_eq!(state.open.as_ref().unwrap().content, Load::Unavailable);
}

#[test]
fn saving_an_edit_writes_it_and_reopens_the_entry_under_its_new_id() {
    let mut state = opened();
    ui(&mut state, "edit", Value::Null);
    assert_eq!(
        state.open.as_ref().unwrap().draft.as_deref(),
        Some("Project uses soldr for every Rust command; never bare cargo.")
    );
    let edited = "Project uses soldr for every Rust command (edited).";
    ui(&mut state, "draft", json!(edited));
    let out = ui(&mut state, "save", Value::Null);
    let body = json!({ "id": FIRST, "content": edited });
    assert_eq!(
        requests(&out),
        [(HttpMethod::Put, "/api/learning/node".to_string(), Some(body))]
    );
    assert!(state.open.as_ref().unwrap().saving && state.busy());
    ui(&mut state, "select", json!(FIRST));
    assert!(state.open.as_ref().unwrap().saving);
    // A second Save while the first is on the wire sends nothing.
    assert!(ui(&mut state, "save", Value::Null).commands.is_empty());

    let out = answer(&mut state, "save", rec!("node-edit"));
    assert!(!out.notice.as_ref().unwrap().error && requests(&out).len() == 2);
    answer(&mut state, "status", rec!("memory"));
    let out = answer(&mut state, "entries", rec!("learning-graph-after-edit"));
    assert_eq!(titles(&state)[0], edited);
    let reopened = state.open.as_ref().unwrap();
    assert!(reopened.id == "memory:memory:0:c973e0584e5a" && reopened.draft.is_none());
    assert!(requests(&out)[0].1.ends_with("c973e0584e5a"));
}

#[test]
fn a_refused_save_keeps_the_draft_and_an_empty_one_is_never_sent() {
    let mut state = opened();
    ui(&mut state, "edit", Value::Null);
    ui(&mut state, "draft", json!("  \n"));
    let out = ui(&mut state, "save", Value::Null);
    assert!(out.commands.is_empty() && out.notice.unwrap().error);

    ui(&mut state, "draft", json!("again"));
    ui(&mut state, "save", Value::Null);
    let out = answer(&mut state, "save", rec!("node-edit-stale"));
    let notice = out.notice.unwrap();
    assert!(notice.error && notice.text.contains("stale"));
    let open = state.open.as_ref().unwrap();
    assert!(!open.saving && open.draft.as_deref() == Some("again") && out.commands.is_empty());
    assert_eq!(titles(&state)[0], "Project uses soldr for every Rust command; never bare cargo.");
    ui(&mut state, "cancel_edit", Value::Null);
    assert!(state.open.as_ref().unwrap().draft.is_none());
}

#[test]
fn deleting_an_entry_is_confirmed_removed_at_once_and_restored_when_refused() {
    let mut state = opened();
    ui(&mut state, "delete", Value::Null);
    assert_eq!(state.confirm, Some(Confirm::Delete));
    ui(&mut state, "cancel", Value::Null);
    assert!(ui(&mut state, "confirm_delete", Value::Null).commands.is_empty());
    assert_eq!(titles(&state).len(), 5);

    ui(&mut state, "delete", Value::Null);
    let out = ui(&mut state, "confirm_delete", Value::Null);
    assert_eq!(
        requests(&out),
        [(HttpMethod::Delete, "/api/learning/node".to_string(), Some(json!({ "id": FIRST })))]
    );
    assert!(titles(&state).len() == 4 && state.open.is_none());
    // A list read that predates the delete must not bring the entry back.
    answer(&mut state, "entries", rec!("learning-graph"));
    assert_eq!(titles(&state).len(), 4);
    let out = answer(&mut state, "delete", rec!("node-delete-stale"));
    assert!(out.notice.unwrap().error && state.deleting.is_none());
    assert_eq!(state.entries.ready().unwrap()[0].id, FIRST);

    ui(&mut state, "select", json!(FIRST));
    ui(&mut state, "delete", Value::Null);
    ui(&mut state, "confirm_delete", Value::Null);
    let out = answer(&mut state, "delete", rec!("node-delete"));
    assert_eq!(out.notice.as_ref().unwrap().text, "Deleted the entry from MEMORY.md.");
    assert_eq!(requests(&out).len(), 2);
}

#[test]
fn reset_is_confirmed_per_target_and_rolls_back_when_refused() {
    let mut state = opened();
    // Without the confirmation nothing is sent.
    assert!(ui(&mut state, "confirm_reset", json!("all")).commands.is_empty());
    ui(&mut state, "reset", Value::Null);
    assert_eq!(state.confirm, Some(Confirm::Reset));
    let out = ui(&mut state, "confirm_reset", json!("user"));
    assert_eq!(
        requests(&out),
        [(HttpMethod::Post, "/api/memory/reset".to_string(), Some(json!({ "target": "user" })))]
    );
    assert!(titles(&state).len() == 3 && state.open.is_none() && state.confirm.is_none());
    let out = answer(&mut state, "reset", rec!("memory-reset-bad"));
    assert!(out.notice.unwrap().error);
    assert_eq!(titles(&state).len(), 5);

    ui(&mut state, "reset", Value::Null);
    ui(&mut state, "confirm_reset", json!("user"));
    let out = answer(&mut state, "reset", rec!("memory-reset-user"));
    assert_eq!(out.notice.as_ref().unwrap().text, "Erased USER.md.");
    assert_eq!(requests(&out).len(), 2);
    answer(&mut state, "status", rec!("memory-after-reset"));
    assert_eq!(state.status.ready().unwrap().user_bytes, 0);

    ui(&mut state, "reset", Value::Null);
    ui(&mut state, "confirm_reset", json!("all"));
    assert!(titles(&state).is_empty());
    let out = answer(&mut state, "reset", rec!("memory-reset-all"));
    assert_eq!(out.notice.unwrap().text, "Erased MEMORY.md.");
    // A target the gateway does not know is not sent.
    ui(&mut state, "reset", Value::Null);
    assert!(ui(&mut state, "confirm_reset", json!("everything")).commands.is_empty());
}

#[test]
fn a_reset_names_this_windows_profile_once_it_is_known() {
    // A gateway serving several profiles answers an unnamed reset with HTTP 400.
    let env = PageEnv {
        connected: true,
        session_id: None,
        profile_id: "/srv/hermes-e2e/state".into(),
    };
    let profiles: Value =
        serde_json::from_str(include_str!("../../../testdata/pages/profiles.json")).unwrap();
    let mut state = loaded();
    let tag = "profiles".to_string();
    let result = Ok(profiles);
    update(&mut state, PageEvent::Fetched { tag, result }, &env);
    let profile = state.profile.clone().expect("the own profile resolves");

    ui(&mut state, "reset", Value::Null);
    let out = ui(&mut state, "confirm_reset", json!("all"));
    let paths: Vec<_> = requests(&out).into_iter().map(|r| r.1).collect();
    assert_eq!(paths, [format!("/api/memory/reset?profile={profile}")]);
}
