//! `hermes-gateway-v1` wire shapes: JSON-RPC 2.0 framing and the translation of results
//! and events into model types. Hand-written, tolerant of missing and unknown fields.

use crate::model::{
    approval_from, clarify_from, Backend, GatewayEvent, Item, SessionRow, Snapshot, ToolStatus,
};
use serde_json::{json, Value};

pub const PROTOCOL: &str = "hermes-gateway-v1";
pub const CLIENT_NAME: &str = "hermes-desktop-native";
pub const METHOD_NOT_FOUND: i64 = -32601;

/// The `Sec-WebSocket-Protocol` value for a ticket.
pub fn subprotocols(ticket: &str) -> String {
    format!("{PROTOCOL}, hermes-gateway-ticket.{ticket}")
}

pub fn request(id: &str, method: &str, params: Value) -> String {
    json!({ "jsonrpc": "2.0", "id": id, "method": method, "params": params }).to_string()
}

pub fn response(id: &Value, result: Result<Value, (i64, String)>) -> String {
    match result {
        Ok(result) => json!({ "jsonrpc": "2.0", "id": id, "result": result }),
        Err((code, message)) => {
            json!({ "jsonrpc": "2.0", "id": id, "error": { "code": code, "message": message } })
        }
    }
    .to_string()
}

#[derive(Clone, Debug, PartialEq)]
pub struct RpcError {
    pub code: i64,
    pub message: String,
    /// `error.data.reason`, the gateway's machine-readable refusal.
    pub reason: String,
    pub data: Value,
}

impl RpcError {
    /// One line for the user. -32601 means the backend lacks the feature.
    pub fn describe(&self) -> String {
        if self.code == METHOD_NOT_FOUND {
            return "not available on this Hermes backend".into();
        }
        if !self.reason.is_empty() && self.reason != self.message {
            return format!("{} ({})", self.message, self.reason);
        }
        self.message.clone()
    }
}

/// One inbound frame, classified.
#[derive(Clone, Debug, PartialEq)]
pub enum Incoming {
    Response {
        id: String,
        result: Result<Value, RpcError>,
    },
    Event(GatewayEvent),
    /// A server->client request; `id` must be echoed back verbatim.
    ServerRequest {
        id: Value,
        method: String,
        params: Value,
    },
    Unknown,
}

fn id_text(id: &Value) -> String {
    id.as_str().map_or_else(|| id.to_string(), str::to_string)
}

pub fn parse(text: &str) -> Incoming {
    let Ok(mut frame) = serde_json::from_str::<Value>(text) else {
        return Incoming::Unknown;
    };
    let method = frame
        .get("method")
        .and_then(Value::as_str)
        .map(str::to_string);
    let id = frame.get("id").filter(|id| !id.is_null()).cloned();
    match (method, id) {
        (Some(method), None) if method == "event" => {
            let params = frame.get_mut("params").map(Value::take).unwrap_or_default();
            serde_json::from_value(params)
                .map_or(Incoming::Unknown, |event| Incoming::Event(prune(event)))
        }
        (Some(method), Some(id)) => {
            let params = frame.get_mut("params").map(Value::take).unwrap_or_default();
            Incoming::ServerRequest { id, method, params }
        }
        (None, Some(id)) => {
            let result = match frame.get("error") {
                Some(error) if !error.is_null() => {
                    let data = error.get("data").cloned().unwrap_or_default();
                    Err(RpcError {
                        code: error.get("code").and_then(Value::as_i64).unwrap_or(0),
                        message: error
                            .get("message")
                            .and_then(Value::as_str)
                            .unwrap_or("request failed")
                            .to_string(),
                        reason: data
                            .get("reason")
                            .and_then(Value::as_str)
                            .unwrap_or_default()
                            .to_string(),
                        data,
                    })
                }
                _ => Ok(frame.get_mut("result").map(Value::take).unwrap_or_default()),
            };
            Incoming::Response {
                id: id_text(&id),
                result,
            }
        }
        _ => Incoming::Unknown,
    }
}

/// Keep only what the model reads from the bulky info frames (system prompt, tool
/// inventories and skins ride on them and would be copied through every channel).
fn prune(mut event: GatewayEvent) -> GatewayEvent {
    match event.kind.as_str() {
        "session.info" => {
            let mut kept = serde_json::Map::new();
            for key in [
                "running",
                "revision",
                "title",
                "model",
                "execution_generation",
            ] {
                if let Some(value) = event.payload.get(key) {
                    kept.insert(key.to_string(), value.clone());
                }
            }
            event.payload = Value::Object(kept);
        }
        "gateway.ready" => event.payload = Value::Null,
        _ => {}
    }
    event
}

fn text(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_string()
}

fn number(value: &Value, key: &str) -> u64 {
    value.get(key).and_then(Value::as_u64).unwrap_or(0)
}

/// `runtime.describe` result (+ the attach endpoint) as footer facts.
pub fn backend(describe: &Value, url: &str) -> Backend {
    Backend {
        url: url.to_string(),
        profile_id: text(describe, "profile_id"),
        ..Backend::default()
    }
}

/// Rows of a `session.list` result (`scope` live or stored).
pub fn session_rows(result: &Value) -> Vec<SessionRow> {
    let rows = result
        .get("sessions")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    rows.iter()
        .filter_map(|row| {
            let session_id = match text(row, "session_id") {
                id if id.is_empty() => text(row, "id"),
                id => id,
            };
            (!session_id.is_empty()).then(|| SessionRow {
                session_id,
                title: text(row, "title"),
                preview: text(row, "preview"),
                last_active_at: ["last_active_at", "started_at"]
                    .iter()
                    .find_map(|key| row.get(*key).and_then(Value::as_f64))
                    .unwrap_or(0.0),
                message_count: number(row, "message_count"),
                running: row.get("running").and_then(Value::as_bool).unwrap_or(false),
                pinned: row.get("pinned").and_then(Value::as_bool).unwrap_or(false),
            })
        })
        .collect()
}

/// Live rows first, then stored rows the live feed does not already carry.
pub fn merge_rows(live: Vec<SessionRow>, stored: Vec<SessionRow>) -> Vec<SessionRow> {
    let mut rows = live;
    for row in stored {
        if !rows.iter().any(|known| known.session_id == row.session_id) {
            rows.push(row);
        }
    }
    rows
}

/// A stored multipart `content` as display text (text parts joined, images as `[image]`).
fn content_text(content: &Value) -> String {
    match content {
        Value::String(text) => text.clone(),
        Value::Array(parts) => parts
            .iter()
            .filter_map(|part| match part {
                Value::String(text) => Some(text.clone()),
                part => part
                    .get("text")
                    .and_then(Value::as_str)
                    .map(str::to_string)
                    .or_else(|| {
                        part.get("type").and_then(Value::as_str).map(|kind| {
                            if kind.contains("image") {
                                "[image]".to_string()
                            } else {
                                format!("[{kind}]")
                            }
                        })
                    }),
            })
            .filter(|text| !text.is_empty())
            .collect::<Vec<_>>()
            .join("\n"),
        _ => String::new(),
    }
}

fn items(rows: &[Value]) -> Vec<Item> {
    let mut out = Vec::new();
    for row in rows {
        let body = match row.get("text") {
            Some(Value::String(text)) => text.clone(),
            _ => row.get("content").map(content_text).unwrap_or_default(),
        };
        match row.get("role").and_then(Value::as_str).unwrap_or_default() {
            "user" if !body.trim().is_empty() => out.push(Item::User {
                text: body,
                pending: false,
                input_id: String::new(),
            }),
            "assistant" if !body.trim().is_empty() => out.push(Item::Assistant {
                text: body,
                streaming: false,
            }),
            "tool" => {
                let name = match text(row, "name") {
                    name if name.is_empty() => text(row, "tool_name"),
                    name => name,
                };
                if !name.is_empty() {
                    out.push(Item::Tool {
                        tool_id: text(row, "tool_call_id"),
                        name,
                        context: text(row, "context"),
                        status: ToolStatus::Done,
                        duration_s: None,
                    });
                }
            }
            _ => {}
        }
    }
    out
}

/// A `session.create` / `session.resume` result as a model snapshot. Prefers the
/// gateway's display projection (`display_messages`) over the stored rows.
pub fn snapshot(result: &Value) -> Snapshot {
    let info = result.get("info").cloned().unwrap_or_default();
    let rows = ["display_messages", "messages"]
        .iter()
        .find_map(|key| result.get(*key).and_then(Value::as_array))
        .cloned()
        .unwrap_or_default();
    let generation = number(result, "execution_generation");
    let prompts = result
        .get("prompts")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let of_kind = |kind: &str| {
        prompts
            .iter()
            .find(|p| p.get("kind").and_then(Value::as_str) == Some(kind))
    };
    Snapshot {
        session_id: text(result, "session_id"),
        title: text(&info, "title"),
        model: text(&info, "model"),
        cwd: text(&info, "cwd"),
        revision: number(result, "revision"),
        execution_generation: generation,
        replay_epoch: text(result, "replay_epoch"),
        last_sequence: number(result, "last_sequence"),
        running: result
            .get("running")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        items: items(&rows),
        approval: of_kind("approval").map(|p| approval_from(p, generation, None)),
        clarify: of_kind("clarify").map(|p| clarify_from(p, generation, None)),
    }
}

/// Hermes version from a snapshot's `info`, when the gateway reports one.
pub fn version(result: &Value) -> String {
    result
        .get("info")
        .map(|info| text(info, "version"))
        .unwrap_or_default()
}

/// Events of a `session.events.since` result; `None` when a fresh snapshot is required.
pub fn replay(result: &Value) -> Option<Vec<GatewayEvent>> {
    if result
        .get("snapshot_required")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return None;
    }
    let frames = result
        .get("events")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    Some(
        frames
            .into_iter()
            .filter_map(|frame| serde_json::from_value(frame).ok())
            .map(prune)
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frames_are_classified_by_method_and_id() {
        let event = parse(
            r#"{"jsonrpc":"2.0","method":"event","params":{"type":"message.delta","session_id":"s","payload":{"text":"hi"},"seq":7,"replay_epoch":"e","execution_generation":1,"future":true}}"#,
        );
        let Incoming::Event(event) = event else {
            panic!("event")
        };
        assert_eq!(
            (event.kind.as_str(), event.seq, event.execution_generation),
            ("message.delta", Some(7), Some(1))
        );

        let ok = parse(r#"{"jsonrpc":"2.0","id":"c1","result":{"x":1}}"#);
        assert_eq!(
            ok,
            Incoming::Response {
                id: "c1".into(),
                result: Ok(json!({"x":1}))
            }
        );

        let Incoming::Response {
            result: Err(error), ..
        } = parse(
            r#"{"jsonrpc":"2.0","id":"c2","error":{"code":4001,"message":"invalid_params","data":{"reason":"revision_conflict","revision":4}}}"#,
        )
        else {
            panic!("error")
        };
        assert_eq!(
            (
                error.code,
                error.reason.as_str(),
                error.data["revision"].as_u64()
            ),
            (4001, "revision_conflict", Some(4))
        );

        let request = parse(
            r#"{"jsonrpc":"2.0","id":"srv-1","method":"sudo","params":{"prompt":"Password"}}"#,
        );
        assert!(matches!(request, Incoming::ServerRequest { ref method, .. } if method == "sudo"));
        assert_eq!(parse("not json"), Incoming::Unknown);
    }

    #[test]
    fn unknown_methods_read_as_feature_unavailable() {
        let Incoming::Response {
            result: Err(error), ..
        } = parse(
            r#"{"jsonrpc":"2.0","id":"c3","error":{"code":-32601,"message":"unknown method: x"}}"#,
        )
        else {
            panic!("error")
        };
        assert_eq!(error.describe(), "not available on this Hermes backend");
    }

    #[test]
    fn a_resume_result_prefers_the_display_projection() {
        let result = json!({
            "session_id": "s1", "revision": 1, "execution_generation": 1, "replay_epoch": "e", "last_sequence": 29, "running": false,
            "messages": [{"role": "user", "content": "raw"}],
            "display_messages": [
                {"role": "user", "text": "please run it", "row_id": 3},
                {"role": "tool", "name": "terminal", "context": "rm -rf /scratch/x", "tool_call_id": "call_1"},
                {"role": "assistant", "text": "Done.", "row_id": 6}
            ],
            "prompts": [{"kind": "approval", "prompt_id": "p1", "command": "rm -rf /scratch/x", "choices": ["once", "deny"]}],
            "info": {"title": null, "model": "mock-model", "cwd": "/work", "version": "0.22.6"}
        });
        let snapshot = snapshot(&result);
        assert_eq!(snapshot.items.len(), 3);
        assert!(
            matches!(&snapshot.items[1], Item::Tool { name, status: ToolStatus::Done, .. } if name == "terminal")
        );
        assert_eq!(
            (
                snapshot.last_sequence,
                snapshot.model.as_str(),
                snapshot.title.as_str()
            ),
            (29, "mock-model", "")
        );
        assert_eq!(snapshot.approval.expect("approval").prompt_id, "p1");
        assert_eq!(version(&result), "0.22.6");
    }

    #[test]
    fn stored_rows_fall_back_to_content_parts() {
        let result = json!({"session_id": "s", "messages": [
            {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url"}]},
            {"role": "assistant", "content": ""}
        ]});
        assert_eq!(
            snapshot(&result).items,
            vec![Item::User {
                text: "look\n[image]".into(),
                pending: false,
                input_id: String::new()
            }]
        );
    }

    #[test]
    fn live_and_stored_lists_merge_without_duplicates() {
        let live = session_rows(
            &json!({"sessions": [{"session_id": "a", "title": "", "preview": "hello", "last_active_at": 5.0, "running": true}]}),
        );
        let stored = session_rows(
            &json!({"sessions": [{"id": "a"}, {"id": "b", "title": "Old", "started_at": 2.0}, {"title": "no id"}]}),
        );
        let rows = merge_rows(live, stored);
        assert_eq!(
            rows.iter()
                .map(|r| r.session_id.as_str())
                .collect::<Vec<_>>(),
            ["a", "b"]
        );
        assert_eq!(
            (rows[0].label(), rows[0].running, rows[1].last_active_at),
            ("hello", true, 2.0)
        );
    }

    #[test]
    fn replay_reports_a_required_snapshot() {
        assert!(replay(&json!({"events": [], "snapshot_required": true})).is_none());
        let events = replay(&json!({"events": [{"type": "message.start", "session_id": "s", "seq": 2, "payload": {}}]})).expect("events");
        assert_eq!(events[0].seq, Some(2));
    }
}
