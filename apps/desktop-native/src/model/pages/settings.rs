//! Settings page state: a curated set of config.yaml keys (`GET/PUT /api/config`,
//! typed by `GET /api/config/schema`) and provider API keys (`/api/env`).
//!
//! A secret the user types never enters this state: the view keeps it in a widget
//! buffer and it travels once, inside the `set_key` event, to the request body.

use super::{FetchError, HttpMethod, Out, PageEnv, PageEvent, Remote};
use crate::model::Page;
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

const PAGE: Page = Page::Settings;

/// The keys this page edits: (section, dotted config key, label).
pub const FIELDS: &[(&str, &str, &str)] = &[
    ("Model", "model", "Default model"),
    ("Model", "model_context_length", "Context window override (0 = auto)"),
    ("Chat", "display.personality", "Personality"),
    ("Chat", "display.streaming", "Stream replies as they are written"),
    ("Chat", "display.compact", "Compact transcript"),
    ("Chat", "agent.max_turns", "Maximum tool turns per reply"),
    ("Safety", "approvals.mode", "Dangerous command approval"),
    ("Safety", "approvals.timeout", "Approval timeout (seconds)"),
    ("Safety", "approvals.destructive_slash_confirm", "Confirm destructive slash commands"),
    ("Safety", "approvals.mcp_reload_confirm", "Confirm MCP reloads"),
];

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    #[default]
    String,
    Number,
    Boolean,
    Select,
}

/// A curated key as the schema describes it.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Field {
    pub section: String,
    pub key: String,
    pub label: String,
    pub kind: Kind,
    pub options: Vec<String>,
}

/// One provider credential from `/api/env`. `redacted` is the gateway's masked preview.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct EnvVar {
    pub key: String,
    pub provider: String,
    pub description: String,
    pub is_set: bool,
    pub redacted: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    pub config: Remote<Value>,
    pub fields: Remote<Vec<Field>>,
    pub keys: Remote<Vec<EnvVar>>,
    /// Unsaved edits by dotted key. Text fields hold text until Save parses them.
    pub edits: BTreeMap<String, Value>,
    pub saving: bool,
    /// The API key whose secret field is open.
    pub key_open: Option<String>,
    pub key_busy: bool,
    pub removing: Option<String>,
    /// What the API key list is narrowed to (provider or variable name).
    pub key_filter: String,
    pub query: String,
    pub keys_only: bool,
    pub dismissed: bool,
}

impl State {
    /// The value to show for `key`: the unsaved edit, else what the gateway has.
    pub fn value(&self, key: &str) -> Value {
        if let Some(edit) = self.edits.get(key) {
            return edit.clone();
        }
        let mut node = self.config.ready().unwrap_or(&Value::Null);
        for part in key.split('.') {
            node = &node[part];
        }
        node.clone()
    }

    pub fn dirty(&self) -> bool {
        !self.edits.is_empty()
    }
}

/// What a text shows for a config value.
pub fn text_of(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

fn parse_fields(schema: Value) -> Option<Vec<Field>> {
    let all = schema.get("fields")?.as_object()?;
    let field = |(section, key, label): &(&str, &str, &str)| {
        let spec = all.get(*key)?;
        let kind = match spec["type"].as_str()? {
            "string" => Kind::String,
            "number" => Kind::Number,
            "boolean" => Kind::Boolean,
            "select" => Kind::Select,
            _ => return None, // lists and anything newer are not editable here
        };
        let options = spec["options"].as_array().map(|o| o.iter().filter_map(Value::as_str).map(str::to_string).collect());
        Some(Field { section: section.to_string(), key: key.to_string(), label: label.to_string(), kind, options: options.unwrap_or_default() })
    };
    Some(FIELDS.iter().filter_map(field).collect())
}

fn parse_keys(env: Value) -> Option<Vec<EnvVar>> {
    let mut keys: Vec<EnvVar> = env.as_object()?.iter().filter_map(|(key, spec)| {
        let primary = spec["category"] == json!("provider") && spec["is_password"] == json!(true) && spec["provider_primary"] == json!(true);
        let is_set = spec["is_set"] == json!(true);
        (primary || (is_set && spec["is_password"] == json!(true))).then(|| EnvVar {
            key: key.clone(),
            provider: spec["provider_label"].as_str().filter(|l| !l.is_empty()).unwrap_or(key).to_string(),
            description: spec["description"].as_str().unwrap_or_default().to_string(),
            is_set,
            redacted: spec["redacted_value"].as_str().unwrap_or_default().to_string(),
        })
    }).collect();
    keys.sort_by(|a, b| b.is_set.cmp(&a.is_set).then_with(|| a.provider.to_lowercase().cmp(&b.provider.to_lowercase())));
    Some(keys)
}

/// The nested `config` body for the pending edits, with text parsed per field kind.
fn save_body(state: &State) -> Result<Value, String> {
    let fields = state.fields.ready().map(Vec::as_slice).unwrap_or_default();
    let mut root = Map::new();
    for (key, edit) in &state.edits {
        let field = fields.iter().find(|f| &f.key == key);
        let label = field.map_or(key.as_str(), |f| f.label.as_str());
        let value = match (field.map(|f| f.kind), edit) {
            (Some(Kind::Number), Value::String(text)) => {
                let number: f64 = text.trim().parse().map_err(|_| format!("{label}: \"{text}\" is not a number."))?;
                if number.fract() == 0.0 { json!(number as i64) } else { json!(number) }
            }
            (_, other) => other.clone(),
        };
        let mut node = &mut root;
        let mut parts = key.split('.').peekable();
        while let Some(part) = parts.next() {
            if parts.peek().is_none() {
                node.insert(part.to_string(), value);
                break;
            }
            let child = node.entry(part.to_string()).or_insert_with(|| json!({}));
            node = child.as_object_mut().ok_or_else(|| format!("{label}: conflicting edits."))?;
        }
    }
    Ok(json!({ "config": root }))
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => load(state, env, &mut out),
        PageEvent::Ui { name, value } => ui(state, env, &name, value, &mut out),
        PageEvent::Fetched { tag, result } => fetched(state, &tag, result, &mut out),
    }
    out
}

fn load(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected {
        return;
    }
    if !state.config.is_loading() && !state.saving {
        if state.config.ready().is_none() {
            state.config = Remote::Loading;
        }
        out.get(PAGE, "config", "/api/config");
    }
    if state.fields.ready().is_none() && !state.fields.is_loading() {
        state.fields = Remote::Loading;
        out.get(PAGE, "schema", "/api/config/schema");
    }
    load_keys(state, out);
}

fn load_keys(state: &mut State, out: &mut Out) {
    if !state.keys.is_loading() {
        if state.keys.ready().is_none() {
            state.keys = Remote::Loading;
        }
        out.get(PAGE, "env", "/api/env");
    }
}

fn ui(state: &mut State, env: &PageEnv, name: &str, value: Value, out: &mut Out) {
    let text = |value: &Value, field: &str| value[field].as_str().map(str::to_string);
    match name {
        "refresh" => load(state, env, out),
        "edit" if !state.saving => {
            if let Some(key) = text(&value, "key").filter(|key| FIELDS.iter().any(|f| f.1 == key)) {
                let edit = value["value"].clone();
                // Setting a key back to what is saved is not an edit.
                state.edits.remove(&key);
                if text_of(&state.value(&key)) != text_of(&edit) {
                    state.edits.insert(key, edit);
                }
            }
        }
        "revert" if !state.saving => state.edits.clear(),
        "save" if state.dirty() && !state.saving && env.connected => match save_body(state) {
            Ok(body) => {
                state.saving = true;
                out.http(PAGE, "save", HttpMethod::Put, "/api/config", Some(body));
            }
            Err(message) => out.notice(message, true),
        },
        "key_open" => {
            state.removing = None;
            state.key_open = text(&value, "key");
        }
        "cancel_remove" => state.removing = None,
        "key_close" => state.key_open = None,
        "search" => {
            state.query = value.as_str().unwrap_or_default().to_owned();
            state.keys_only = false;
        }
        "dismiss_banner" => state.dismissed = true,
        "keys_only" => {
            state.keys_only = !state.keys_only;
            state.query.clear();
            state.key_filter.clear();
            state.removing = None;
        }
        "key_filter" => state.key_filter = value.as_str().unwrap_or_default().to_string(),
        "set_key" if !state.key_busy && env.connected => {
            if let (Some(key), Some(secret)) = (text(&value, "key"), text(&value, "value").filter(|v| !v.trim().is_empty())) {
                state.key_busy = true;
                let body = json!({ "key": key, "value": secret.trim(), "provider_setup": true });
                out.http(PAGE, "key_saved", HttpMethod::Put, "/api/env", Some(body));
            }
        }
        "remove_key" if !state.key_busy && env.connected => {
            state.removing = text(&value, "key");
        }
        "confirm_remove" if !state.key_busy && env.connected => {
            if let Some(key) = state.removing.take() {
                state.key_busy = true;
                out.http(PAGE, "key_removed", HttpMethod::Delete, "/api/env", Some(json!({ "key": key })));
            }
        }
        _ => {}
    }
}

fn fetched(state: &mut State, tag: &str, result: Result<Value, FetchError>, out: &mut Out) {
    match tag {
        "config" => state.config = Remote::settle(result, |value| value.is_object().then_some(value)),
        "schema" => state.fields = Remote::settle(result, parse_fields),
        "env" => state.keys = Remote::settle(result, parse_keys),
        "save" => {
            state.saving = false;
            match result {
                Ok(_) => {
                    state.edits.clear();
                    out.notice("Settings saved.", false);
                    out.get(PAGE, "config", "/api/config");
                }
                Err(error) => out.notice(format!("Could not save settings: {}", error.message), true),
            }
        }
        "key_saved" | "key_removed" => {
            state.key_busy = false;
            match result {
                Ok(_) => {
                    state.key_open = None;
                    out.notice(if tag == "key_saved" { "API key saved." } else { "API key removed." }, false);
                    load_keys(state, out);
                }
                Err(error) => out.notice(format!("Could not update the API key: {}", error.message), true),
            }
        }
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Fetch, Source};
    use super::*;
    use crate::model::Command;

    fn env() -> PageEnv {
        PageEnv { connected: true, session_id: None, profile_id: String::new() }
    }

    fn schema() -> Value {
        json!({ "fields": {
            "model": { "type": "string" },
            "approvals.mode": { "type": "select", "options": ["manual", "smart", "off"] },
            "approvals.timeout": { "type": "number" },
            "display.streaming": { "type": "boolean" },
            "approvals.deny": { "type": "list" },
        }, "category_order": [] })
    }

    fn config() -> Value {
        json!({ "model": "mock-model", "approvals": { "mode": "manual", "timeout": 60 }, "display": { "streaming": true } })
    }

    fn loaded() -> State {
        let mut state = State::default();
        let out = update(&mut state, PageEvent::Opened, &env());
        assert_eq!(out.commands.len(), 3, "config, schema and env are fetched together");
        for (tag, value) in [("config", config()), ("schema", schema()), ("env", json!({}))] {
            update(&mut state, PageEvent::Fetched { tag: tag.into(), result: Ok(value) }, &env());
        }
        state
    }

    fn ui(state: &mut State, name: &str, value: Value) -> Out {
        update(state, PageEvent::Ui { name: name.into(), value }, &env())
    }

    fn request(out: &Out) -> (HttpMethod, &str, Option<&Value>) {
        match out.commands.as_slice() {
            [Command::Fetch { fetch: Fetch { source: Source::Http { method, path, body }, .. } }, ..] => (*method, path.as_str(), body.as_ref()),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn only_curated_keys_the_schema_knows_and_can_type_become_fields() {
        let state = loaded();
        let keys: Vec<&str> = state.fields.ready().unwrap().iter().map(|f| f.key.as_str()).collect();
        assert_eq!(keys, ["model", "display.streaming", "approvals.mode", "approvals.timeout"]);
        assert_eq!(state.fields.ready().unwrap()[2].options, ["manual", "smart", "off"]);
        assert_eq!(state.value("approvals.timeout"), json!(60));
        assert_eq!(state.value("display.missing"), Value::Null);
    }

    #[test]
    fn edits_are_saved_as_one_nested_put_and_cleared_on_success() {
        let mut state = loaded();
        ui(&mut state, "edit", json!({ "key": "approvals.mode", "value": "smart" }));
        ui(&mut state, "edit", json!({ "key": "approvals.timeout", "value": "90" }));
        ui(&mut state, "edit", json!({ "key": "display.streaming", "value": false }));
        ui(&mut state, "edit", json!({ "key": "not.curated", "value": 1 }));
        assert_eq!(state.edits.len(), 3);
        assert_eq!(state.value("approvals.mode"), json!("smart"));

        let out = ui(&mut state, "save", Value::Null);
        let body = json!({ "config": { "approvals": { "mode": "smart", "timeout": 90 }, "display": { "streaming": false } } });
        assert_eq!(request(&out), (HttpMethod::Put, "/api/config", Some(&body)));
        let pending = state.edits.clone();
        ui(&mut state, "revert", Value::Null);
        assert_eq!(state.edits, pending);
        assert!(state.saving && ui(&mut state, "save", Value::Null).commands.is_empty());

        let out = update(&mut state, PageEvent::Fetched { tag: "save".into(), result: Ok(json!({ "ok": true })) }, &env());
        assert!(!state.dirty() && !state.saving);
        assert_eq!(out.notice.as_ref().unwrap().text, "Settings saved.");
        assert_eq!(request(&out).1, "/api/config", "the saved config is re-read");
    }

    #[test]
    fn an_edit_back_to_the_saved_value_is_dropped_and_bad_numbers_are_refused() {
        let mut state = loaded();
        ui(&mut state, "edit", json!({ "key": "model", "value": "other" }));
        ui(&mut state, "edit", json!({ "key": "model", "value": "mock-model" }));
        assert!(!state.dirty());
        ui(&mut state, "edit", json!({ "key": "approvals.timeout", "value": "soon" }));
        let out = ui(&mut state, "save", Value::Null);
        assert!(out.commands.is_empty() && out.notice.is_some_and(|n| n.error && n.text.contains("not a number")));
        ui(&mut state, "revert", Value::Null);
        assert!(!state.dirty());
    }

    #[test]
    fn a_failed_save_keeps_the_edits() {
        let mut state = loaded();
        ui(&mut state, "edit", json!({ "key": "model", "value": "other" }));
        ui(&mut state, "save", Value::Null);
        let result = Err(FetchError { status: 409, message: "managed install (HTTP 409)".into() });
        let out = update(&mut state, PageEvent::Fetched { tag: "save".into(), result }, &env());
        assert!(state.dirty() && !state.saving);
        assert!(out.notice.unwrap().text.contains("managed install"));
    }

    #[test]
    fn api_keys_list_set_first_and_a_new_key_is_sent_once_without_being_stored() {
        let mut state = loaded();
        let listing = json!({
            "OPENROUTER_API_KEY": { "category": "provider", "is_password": true, "provider_primary": true, "provider_label": "OpenRouter", "is_set": false },
            "ANTHROPIC_API_KEY": { "category": "provider", "is_password": true, "provider_primary": true, "provider_label": "Anthropic", "is_set": true, "redacted_value": "sk-...abcd" },
            "NOUS_BASE_URL": { "category": "provider", "is_password": false, "provider_primary": false, "is_set": false },
        });
        update(&mut state, PageEvent::Fetched { tag: "env".into(), result: Ok(listing) }, &env());
        let keys = state.keys.ready().unwrap();
        assert_eq!(keys.iter().map(|k| k.key.as_str()).collect::<Vec<_>>(), ["ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"]);
        assert_eq!(keys[0].redacted, "sk-...abcd");

        ui(&mut state, "key_open", json!({ "key": "OPENROUTER_API_KEY" }));
        assert!(ui(&mut state, "set_key", json!({ "key": "OPENROUTER_API_KEY", "value": "  " })).commands.is_empty());
        let out = ui(&mut state, "set_key", json!({ "key": "OPENROUTER_API_KEY", "value": " sk-live-123 " }));
        let body = json!({ "key": "OPENROUTER_API_KEY", "value": "sk-live-123", "provider_setup": true });
        assert_eq!(request(&out), (HttpMethod::Put, "/api/env", Some(&body)));
        assert!(!serde_json::to_string(&state).unwrap().contains("sk-live-123"));

        let out = update(&mut state, PageEvent::Fetched { tag: "key_saved".into(), result: Ok(json!({ "ok": true })) }, &env());
        assert_eq!((state.key_open.clone(), state.key_busy), (None, false));
        assert_eq!(request(&out).1, "/api/env");

        assert!(ui(
            &mut state,
            "remove_key",
            json!({ "key": "ANTHROPIC_API_KEY" })
        )
        .commands
        .is_empty());
        ui(&mut state, "cancel_remove", Value::Null);
        assert!(ui(&mut state, "confirm_remove", Value::Null)
            .commands
            .is_empty());
        ui(
            &mut state,
            "remove_key",
            json!({ "key": "ANTHROPIC_API_KEY" }),
        );
        let out = ui(&mut state, "confirm_remove", Value::Null);
        assert_eq!(request(&out), (HttpMethod::Delete, "/api/env", Some(&json!({ "key": "ANTHROPIC_API_KEY" }))));
    }
}
