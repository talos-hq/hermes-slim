//! `--probe <TEXT>`: the chat loop without a window.
//!
//! Drives the real model and gateway worker: attach, create a session, submit TEXT,
//! print every action as one JSON line, exit 0 once the turn completes. This is the
//! fastest end-to-end proof of the client and what the UI tests build on.

use crate::gateway::{self, Config};
use crate::model::{update, Action, AppState, Command, Connection, Item};
use serde_json::json;
use std::time::{Duration, Instant};

pub struct Probe {
    pub text: String,
    pub timeout: Duration,
    /// Approval choice / clarify answer to give when the turn asks.
    pub answer: Option<String>,
}

fn line(value: &serde_json::Value) {
    println!("{value}");
}

pub fn run(config: Config, mut state: AppState, probe: &Probe) -> Result<(), String> {
    let link =
        gateway::start(config).map_err(|e| format!("could not start the gateway worker: {e}"))?;
    let started = Instant::now();
    let dispatch = |state: &mut AppState, action: Action| {
        for command in update(state, action) {
            line(&json!({ "ms": started.elapsed().as_millis() as u64, "command": command }));
            link.send(command);
        }
    };
    state.connection = Connection::Connecting {
        detail: String::new(),
    };
    link.send(Command::Connect);
    let (mut submitted, mut completed, mut answered) = (false, false, false);
    while !completed {
        let left = probe
            .timeout
            .checked_sub(started.elapsed())
            .ok_or_else(|| {
                format!(
                    "timed out after {} ms (connection: {:?})",
                    probe.timeout.as_millis(),
                    state.connection
                )
            })?;
        let action = match link.actions.recv_timeout(left) {
            Ok(action) => action,
            Err(_) => continue, // the deadline check above reports it
        };
        line(&json!({ "ms": started.elapsed().as_millis() as u64, "action": action }));
        if let Action::ConnectFailed { message, detail } = &action {
            return Err(format!("{message}\n{detail}"));
        }
        if let Action::SessionOpenFailed { message, .. } | Action::SubmitFailed { message, .. } =
            &action
        {
            return Err(message.clone());
        }
        let finished = matches!(&action, Action::Event { event } if event.kind == "message.complete" && Some(event.session_id.as_str()) == state.active_id());
        dispatch(&mut state, action);
        if state.connection.is_ready() && !submitted {
            submitted = true;
            dispatch(
                &mut state,
                Action::ComposerEdited {
                    text: probe.text.clone(),
                },
            );
            dispatch(&mut state, Action::Submit);
        }
        if let (Some(answer), Some(session), false) = (&probe.answer, &state.active, answered) {
            let reply = if session.approval.is_some() {
                Some(Action::ApprovalChoice {
                    choice: answer.clone(),
                })
            } else if session.clarify.is_some() {
                Some(Action::ClarifyAnswer {
                    answer: answer.clone(),
                })
            } else {
                None
            };
            if let Some(reply) = reply {
                answered = true;
                dispatch(&mut state, reply);
            }
        }
        completed = finished;
    }
    let reply = state.active.as_ref().and_then(|session| {
        session.items.iter().rev().find_map(|item| match item {
            Item::Assistant { text, .. } => Some(text.clone()),
            _ => None,
        })
    });
    line(&json!({
        "ms": started.elapsed().as_millis() as u64,
        "probe": "complete",
        "session_id": state.active_id(),
        "reply": reply,
        "items": state.active.as_ref().map(|s| s.items.len()),
    }));
    Ok(())
}
