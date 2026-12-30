//! Memory page state: the memory provider, the built-in memory files and their entries.
//!
//! `GET /api/memory` gives the provider and the size of `MEMORY.md` / `USER.md`; it has
//! no entry contents. Those come from the learning graph, the only REST surface that
//! lists, reads, rewrites and deletes single entries: `GET /api/learning/graph`,
//! `GET|PUT|DELETE /api/learning/node`. `POST /api/memory/reset` erases whole files.
//! The reset names this window's profile (`?profile=<name>`, from `GET /api/profiles`):
//! a gateway that serves several profiles refuses an unnamed one.

use super::messaging::Load;
use super::profiles::{own_profile, parse_profiles};
use super::{encode_segment, FetchError, HttpMethod, Out, PageEnv, PageEvent};
use crate::model::Page;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const PAGE: Page = Page::Memory;

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Provider {
    pub name: String,
    pub description: String,
    pub available: bool,
    pub configured: bool,
}

/// `GET /api/memory`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Status {
    /// The external provider in use; empty means the built-in files only.
    pub active: String,
    pub providers: Vec<Provider>,
    /// Bytes in `MEMORY.md`.
    pub memory_bytes: u64,
    /// Bytes in `USER.md`.
    pub user_bytes: u64,
}

fn text(value: &Value) -> String {
    value.as_str().unwrap_or_default().to_string()
}

fn parse_status(value: &Value) -> Option<Status> {
    let files = value["builtin_files"].as_object()?;
    let providers = value["providers"]
        .as_array()
        .map(|list| {
            list.iter()
                .map(|row| Provider {
                    name: text(&row["name"]),
                    description: text(&row["description"]),
                    available: row["available"].as_bool().unwrap_or(false),
                    configured: row["configured"].as_bool().unwrap_or(false),
                })
                .collect()
        })
        .unwrap_or_default();
    Some(Status {
        active: text(&value["active"]),
        providers,
        memory_bytes: files.get("memory").and_then(Value::as_u64).unwrap_or(0),
        user_bytes: files.get("user").and_then(Value::as_u64).unwrap_or(0),
    })
}

/// Which built-in file an entry lives in.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Source {
    /// `MEMORY.md`: the agent's notes.
    #[default]
    Memory,
    /// `USER.md`: what it knows about the user.
    Profile,
}

impl Source {
    pub fn file(self) -> &'static str {
        match self {
            Source::Memory => "MEMORY.md",
            Source::Profile => "USER.md",
        }
    }
}

/// One memory entry, as the learning graph lists it.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Entry {
    /// `memory:<source>:<index>:<fingerprint>`; changes whenever the entry's text does.
    pub id: String,
    pub source: Source,
    pub title: String,
    /// The entry's text, cut by the gateway at 1,200 characters.
    pub preview: String,
}

impl Entry {
    /// The id without its fingerprint: stable across an edit (`memory.0`, `profile.3`).
    pub fn slot(&self) -> String {
        let mut parts = self.id.split(':').skip(1);
        format!(
            "{}.{}",
            parts.next().unwrap_or_default(),
            parts.next().unwrap_or_default()
        )
    }
}

fn parse_entries(value: &Value) -> Option<Vec<Entry>> {
    let cards = value["memory"].as_array();
    let entries = value["nodes"]
        .as_array()?
        .iter()
        .filter(|node| node["kind"] == "memory")
        .map(|node| {
            let id = text(&node["id"]);
            let fingerprint = id.rsplit(':').next().unwrap_or_default();
            let card = cards.and_then(|cards| {
                cards
                    .iter()
                    .find(|card| card["fingerprint"].as_str() == Some(fingerprint))
            });
            Entry {
                source: if node["memorySource"] == "profile" {
                    Source::Profile
                } else {
                    Source::Memory
                },
                title: text(&node["label"]),
                preview: card.map(|card| text(&card["body"])).unwrap_or_default(),
                id,
            }
        })
        .collect();
    Some(entries)
}

/// The entry shown in the detail card.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Open {
    pub id: String,
    /// The whole entry (`GET /api/learning/node`).
    pub content: Load<String>,
    /// The text being edited, when editing.
    pub draft: Option<String>,
    pub saving: bool,
}

/// What the reset confirmation erases.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ResetTarget {
    All,
    Memory,
    User,
}

impl ResetTarget {
    fn covers(self, source: Source) -> bool {
        match self {
            ResetTarget::All => true,
            ResetTarget::Memory => source == Source::Memory,
            ResetTarget::User => source == Source::Profile,
        }
    }
}

/// The destructive action waiting for its inline confirmation.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Confirm {
    /// Erase memory files; the confirmation picks which.
    Reset,
    /// Delete the open entry.
    Delete,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    pub status: Load<Status>,
    pub entries: Load<Vec<Entry>>,
    pub query: String,
    /// Loads still on the wire (a refresh keeps the old data on screen).
    pub refreshing: u32,
    pub open: Option<Open>,
    pub confirm: Option<Confirm>,
    /// Entry removed optimistically while its delete is on the wire: `(index, entry)`.
    pub deleting: Option<(usize, Entry)>,
    /// The entries as they were before an unanswered reset.
    pub resetting: Option<Vec<Entry>>,
    /// After a save the entry gets a new id: reopen whatever sits in this slot.
    pub reopen: Option<String>,
    /// This window's profile name, once known. A gateway that serves several profiles
    /// refuses a reset that does not name one (HTTP 400).
    pub profile: Option<String>,
}

impl State {
    pub fn entry(&self, id: &str) -> Option<&Entry> {
        self.entries.ready()?.iter().find(|entry| entry.id == id)
    }

    pub fn open_entry(&self) -> Option<(&Open, &Entry)> {
        let open = self.open.as_ref()?;
        Some((open, self.entry(&open.id)?))
    }

    /// A write is on the wire: further writes wait for it.
    pub fn busy(&self) -> bool {
        self.deleting.is_some()
            || self.resetting.is_some()
            || self.open.as_ref().is_some_and(|open| open.saving)
    }
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => {
            load(state, env, &mut out);
            if env.connected && state.profile.is_none() {
                out.get(PAGE, "profiles", "/api/profiles");
            }
        }
        PageEvent::Ui { name, value } => ui(state, &name, &value, env, &mut out),
        PageEvent::Fetched { tag, result } => fetched(state, &tag, result, env, &mut out),
    }
    out
}

fn load(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected || state.refreshing > 0 {
        return;
    }
    state.status.begin();
    state.entries.begin();
    reload(state, out);
}

fn reload(state: &mut State, out: &mut Out) {
    state.refreshing += 2;
    out.get(PAGE, "status", "/api/memory");
    out.get(PAGE, "entries", "/api/learning/graph");
}

/// `id` as a query value.
fn query(id: &str) -> String {
    id.bytes()
        .map(|byte| match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                char::from(byte).to_string()
            }
            _ => format!("%{byte:02X}"),
        })
        .collect()
}

fn open(state: &mut State, id: &str, out: &mut Out) {
    state.open = Some(Open {
        id: id.to_string(),
        content: Load::Loading,
        ..Open::default()
    });
    let path = format!("/api/learning/node?id={}", query(id));
    out.get(PAGE, &format!("node:{id}"), &path);
}

fn ui(state: &mut State, name: &str, value: &Value, env: &PageEnv, out: &mut Out) {
    if state.open.as_ref().is_some_and(|open| open.saving) {
        return;
    }
    match name {
        "search" => state.query = text(value),
        "refresh" => load(state, env, out),
        "select" => {
            let id = value.as_str().unwrap_or_default();
            state.confirm = None;
            if state.open.as_ref().is_some_and(|open| open.id == id) {
                state.open = None;
            } else if env.connected && state.entry(id).is_some() {
                open(state, id, out);
            }
        }
        "edit" => {
            if let Some(open) = state.open.as_mut() {
                open.draft = open.content.ready().cloned();
            }
        }
        "draft" => {
            if let Some(draft) = state.open.as_mut().and_then(|open| open.draft.as_mut()) {
                *draft = text(value);
            }
        }
        "cancel_edit" => {
            if let Some(open) = state.open.as_mut().filter(|open| !open.saving) {
                open.draft = None;
            }
        }
        "save" => save(state, env, out),
        "delete" => state.confirm = Some(Confirm::Delete),
        "reset" => state.confirm = Some(Confirm::Reset),
        "cancel" => state.confirm = None,
        "confirm_delete" => delete(state, env, out),
        "confirm_reset" => reset(state, value, env, out),
        _ => {}
    }
}

fn save(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected || state.busy() {
        return;
    }
    let Some(open) = state.open.as_mut() else {
        return;
    };
    let Some(draft) = open.draft.as_deref() else {
        return;
    };
    if draft.trim().is_empty() {
        out.notice("An entry cannot be empty. Use Delete to remove it.", true);
        return;
    }
    open.saving = true;
    let body = json!({ "id": open.id, "content": draft });
    out.http(PAGE, "save", HttpMethod::Put, "/api/learning/node", Some(body));
}

fn delete(state: &mut State, env: &PageEnv, out: &mut Out) {
    if state.confirm.take() != Some(Confirm::Delete) || !env.connected || state.busy() {
        return;
    }
    let Some(id) = state.open.as_ref().map(|open| open.id.clone()) else {
        return;
    };
    let Some(entries) = state.entries.ready_mut() else {
        return;
    };
    let Some(index) = entries.iter().position(|entry| entry.id == id) else {
        return;
    };
    state.deleting = Some((index, entries.remove(index)));
    state.open = None;
    let body = json!({ "id": id });
    out.http(PAGE, "delete", HttpMethod::Delete, "/api/learning/node", Some(body));
}

fn reset(state: &mut State, value: &Value, env: &PageEnv, out: &mut Out) {
    if state.confirm.take() != Some(Confirm::Reset) || !env.connected || state.busy() {
        return;
    }
    let Ok(target) = serde_json::from_value::<ResetTarget>(value.clone()) else {
        return;
    };
    let Some(entries) = state.entries.ready_mut() else {
        return;
    };
    state.resetting = Some(entries.clone());
    entries.retain(|entry| !target.covers(entry.source));
    state.open = None;
    let body = json!({ "target": target });
    let path = match &state.profile {
        Some(profile) => format!("/api/memory/reset?profile={}", encode_segment(profile)),
        None => "/api/memory/reset".to_string(),
    };
    out.http(PAGE, "reset", HttpMethod::Post, &path, Some(body));
}

fn fetched(
    state: &mut State,
    tag: &str,
    result: Result<Value, FetchError>,
    env: &PageEnv,
    out: &mut Out,
) {
    let (kind, key) = tag.split_once(':').unwrap_or((tag, ""));
    match kind {
        "profiles" => {
            state.profile = result
                .ok()
                .and_then(|value| parse_profiles(&value))
                .and_then(|profiles| own_profile(&profiles, &env.profile_id));
        }
        "status" => {
            state.refreshing = state.refreshing.saturating_sub(1);
            state.status = Load::settle(result, parse_status);
        }
        "entries" => entries_loaded(state, result, out),
        "node" => {
            if let Some(open) = state.open.as_mut().filter(|open| open.id == key) {
                open.content = Load::settle(result, |value| value["content"].as_str().map(str::to_string));
            }
        }
        "save" => saved(state, result, out),
        "delete" => deleted(state, result, out),
        "reset" => reset_done(state, result, out),
        _ => {}
    }
}

fn entries_loaded(state: &mut State, result: Result<Value, FetchError>, out: &mut Out) {
    state.refreshing = state.refreshing.saturating_sub(1);
    // An answer that predates an optimistic change still on the wire would undo it.
    if state.busy() {
        return;
    }
    state.entries = Load::settle(result, parse_entries);
    let slot = state.reopen.take();
    let wanted = slot.and_then(|slot| {
        let entries = state.entries.ready()?;
        Some(entries.iter().find(|entry| entry.slot() == slot)?.id.clone())
    });
    if let Some(id) = wanted {
        open(state, &id, out);
    } else if state.open.as_ref().is_some_and(|open| state.entry(&open.id).is_none()) {
        // The open entry is gone (edited or removed elsewhere).
        state.open = None;
    }
}

fn saved(state: &mut State, result: Result<Value, FetchError>, out: &mut Out) {
    let Some(open) = state.open.as_mut().filter(|open| open.saving) else {
        return;
    };
    open.saving = false;
    match result {
        Ok(_) => {
            let id = open.id.clone();
            state.reopen = state.entry(&id).map(Entry::slot);
            state.open = None;
            out.notice("Memory entry saved.", false);
            reload(state, out);
        }
        // The draft stays so nothing typed is lost.
        Err(error) => out.notice(format!("Save failed: {}", error.message), true),
    }
}

fn deleted(state: &mut State, result: Result<Value, FetchError>, out: &mut Out) {
    let Some((index, entry)) = state.deleting.take() else {
        return;
    };
    match result {
        Ok(_) => {
            out.notice(format!("Deleted the entry from {}.", entry.source.file()), false);
            reload(state, out);
        }
        Err(error) => {
            if let Some(entries) = state.entries.ready_mut() {
                entries.insert(index.min(entries.len()), entry);
            }
            out.notice(format!("Delete failed: {}", error.message), true);
        }
    }
}

fn reset_done(state: &mut State, result: Result<Value, FetchError>, out: &mut Out) {
    let Some(before) = state.resetting.take() else {
        return;
    };
    match result {
        Ok(value) => {
            let files: Vec<&str> = value["deleted"]
                .as_array()
                .map(|list| list.iter().filter_map(Value::as_str).collect())
                .unwrap_or_default();
            out.notice(
                if files.is_empty() {
                    "Nothing to erase: the memory files were already empty.".to_string()
                } else {
                    format!("Erased {}.", files.join(" and "))
                },
                false,
            );
            reload(state, out);
        }
        Err(error) => {
            if let Some(entries) = state.entries.ready_mut() {
                *entries = before;
            }
            out.notice(format!("Reset failed: {}", error.message), true);
        }
    }
}

/// Entries of one file, in file order.
pub fn of_source(entries: &[Entry], source: Source) -> impl Iterator<Item = &Entry> {
    entries.iter().filter(move |entry| entry.source == source)
}

#[cfg(test)]
#[path = "memory_tests.rs"]
mod tests;
