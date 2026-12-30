//! Model tests: every chat-loop transition, driven by event sequences recorded from a
//! real gateway (`testdata/turn-*.jsonl`, captured against the mock model and pruned).
//! No I/O beyond `include_str!`, no rendering: the whole file runs in milliseconds.

use crate::gateway::protocol;
use crate::model::*;
use serde_json::json;

const TURN_TEXT: &str = include_str!("../testdata/turn-text.jsonl");
const TURN_APPROVAL: &str = include_str!("../testdata/turn-approval.jsonl");
const TURN_CLARIFY: &str = include_str!("../testdata/turn-clarify.jsonl");
const TURN_INTERRUPT: &str = include_str!("../testdata/turn-interrupt.jsonl");
const TURN_FAILURE: &str = include_str!("../testdata/turn-failure.jsonl");
const RESUME_APPROVAL: &str = include_str!("../testdata/resume-approval.json");

fn recorded(text: &str) -> Vec<GatewayEvent> {
    text.lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str(l).expect("recorded event"))
        .collect()
}

fn session_of(events: &[GatewayEvent]) -> String {
    events
        .iter()
        .find(|e| !e.session_id.is_empty())
        .expect("a session event")
        .session_id
        .clone()
}

fn ready() -> AppState {
    let mut state = AppState {
        id_seed: 7,
        ..AppState::default()
    };
    update(
        &mut state,
        Action::Connected {
            backend: Backend::default(),
        },
    );
    state
}

/// A connected app with `session_id` open and idle.
fn opened(session_id: &str) -> AppState {
    let mut state = ready();
    update(
        &mut state,
        Action::SelectSession {
            session_id: session_id.into(),
        },
    );
    let snapshot = Snapshot {
        session_id: session_id.into(),
        ..Snapshot::default()
    };
    update(
        &mut state,
        Action::SessionOpened {
            snapshot,
            created: false,
        },
    );
    state
}

/// Type `text`, submit it, and return the commands that produced.
fn type_and_send(state: &mut AppState, text: &str) -> Vec<Command> {
    update(state, Action::ComposerEdited { text: text.into() });
    update(state, Action::Submit)
}

/// Feed events until (and including) the first one of `kind`; returns the rest.
fn feed_until<'a>(
    state: &mut AppState,
    events: &'a [GatewayEvent],
    kind: &str,
) -> (&'a [GatewayEvent], Vec<Command>) {
    let stop = events
        .iter()
        .position(|e| e.kind == kind)
        .unwrap_or_else(|| panic!("no {kind} event recorded"));
    let mut commands = Vec::new();
    for event in &events[..=stop] {
        commands.extend(update(
            state,
            Action::Event {
                event: event.clone(),
            },
        ));
    }
    (&events[stop + 1..], commands)
}

fn feed(state: &mut AppState, events: &[GatewayEvent]) -> Vec<Command> {
    events
        .iter()
        .flat_map(|event| {
            update(
                state,
                Action::Event {
                    event: event.clone(),
                },
            )
        })
        .collect()
}

fn active(state: &AppState) -> &ActiveSession {
    state.active.as_ref().expect("an active session")
}

fn assistant_texts(state: &AppState) -> Vec<&str> {
    active(state)
        .items
        .iter()
        .filter_map(|item| match item {
            Item::Assistant { text, .. } => Some(text.as_str()),
            _ => None,
        })
        .collect()
}

// ---- connection -------------------------------------------------------------------

#[test]
fn connecting_then_connected_lists_sessions() {
    let mut state = AppState::default();
    assert!(update(
        &mut state,
        Action::Connecting {
            detail: "starting".into()
        }
    )
    .is_empty());
    assert_eq!(
        state.connection,
        Connection::Connecting {
            detail: "starting".into()
        }
    );
    assert!(!state.can_submit());
    let backend = Backend {
        url: "ws://127.0.0.1:1/api/ws".into(),
        ..Backend::default()
    };
    let commands = update(
        &mut state,
        Action::Connected {
            backend: backend.clone(),
        },
    );
    assert_eq!(commands, vec![Command::ListSessions]);
    assert!(state.connection.is_ready());
    assert_eq!(state.backend, backend);
}

#[test]
fn a_failed_attach_shows_the_boot_failure_and_retry_reconnects() {
    let mut state = AppState::default();
    update(
        &mut state,
        Action::ConnectFailed {
            message: "exited with 7".into(),
            detail: "trace".into(),
        },
    );
    assert_eq!(
        state.connection,
        Connection::Failed {
            message: "exited with 7".into(),
            detail: "trace".into()
        }
    );
    assert_eq!(
        update(&mut state, Action::RetryConnect),
        vec![Command::Connect]
    );
    assert!(matches!(state.connection, Connection::Connecting { .. }));
    // Retry is not a way to open a second connection while one is being made.
    assert!(update(&mut state, Action::RetryConnect).is_empty());
}

#[test]
fn a_dropped_socket_replays_from_the_last_sequence_on_reconnect() {
    let events = recorded(TURN_TEXT);
    let mut state = opened(&session_of(&events));
    update(
        &mut state,
        Action::SessionOpened {
            snapshot: Snapshot {
                session_id: session_of(&events),
                replay_epoch: events[1].replay_epoch.clone().unwrap(),
                ..Snapshot::default()
            },
            created: false,
        },
    );
    let (rest, _) = feed_until(&mut state, &events, "message.delta");
    let seen = active(&state).last_seq;
    update(
        &mut state,
        Action::Disconnected {
            reason: "reset".into(),
            attempt: 1,
        },
    );
    assert_eq!(
        state.connection,
        Connection::Reconnecting {
            attempt: 1,
            reason: "reset".into()
        }
    );
    assert!(!state.can_submit());
    // "Connecting" progress must not hide that this is a reconnect.
    update(
        &mut state,
        Action::Connecting {
            detail: "again".into(),
        },
    );
    assert!(matches!(state.connection, Connection::Reconnecting { .. }));

    let commands = update(
        &mut state,
        Action::Connected {
            backend: Backend::default(),
        },
    );
    assert_eq!(
        commands,
        vec![
            Command::ListSessions,
            Command::EventsSince {
                session_id: session_of(&events),
                last_sequence: seen,
                replay_epoch: active(&state).replay_epoch.clone()
            },
        ]
    );
    // The replay overlaps what was already applied: nothing is doubled.
    update(
        &mut state,
        Action::Replayed {
            session_id: session_of(&events),
            events: events.clone(),
        },
    );
    assert_eq!(
        assistant_texts(&state),
        ["Hello from the mock inference server! The full boot chain is working."]
    );
    assert!(!active(&state).running);
    let _ = rest;
}

#[test]
fn a_replay_gap_takes_a_fresh_snapshot() {
    let mut state = opened("s1");
    assert_eq!(
        update(
            &mut state,
            Action::SnapshotRequired {
                session_id: "s1".into()
            }
        ),
        vec![Command::ResumeSession {
            session_id: "s1".into()
        }]
    );
    assert!(update(
        &mut state,
        Action::SnapshotRequired {
            session_id: "other".into()
        }
    )
    .is_empty());
    let gap = GatewayEvent {
        kind: "session.replay_gap".into(),
        session_id: "s1".into(),
        ..GatewayEvent::default()
    };
    assert_eq!(
        update(&mut state, Action::Event { event: gap }),
        vec![Command::ResumeSession {
            session_id: "s1".into()
        }]
    );
}

// ---- sessions ---------------------------------------------------------------------

fn rows() -> Vec<SessionRow> {
    vec![
        SessionRow {
            session_id: "a".into(),
            title: "Alpha plan".into(),
            last_active_at: 100.0,
            ..SessionRow::default()
        },
        SessionRow {
            session_id: "b".into(),
            preview: "beta question".into(),
            last_active_at: 300.0,
            ..SessionRow::default()
        },
        SessionRow {
            session_id: "c".into(),
            title: "Gamma".into(),
            last_active_at: 200.0,
            pinned: true,
            ..SessionRow::default()
        },
    ]
}

#[test]
fn the_session_list_is_pinned_first_then_newest_and_filters_by_label() {
    let mut state = ready();
    update(&mut state, Action::SessionsLoaded { sessions: rows() });
    assert!(state.sessions_loaded);
    let order: Vec<&str> = state
        .visible_sessions()
        .iter()
        .map(|r| r.session_id.as_str())
        .collect();
    assert_eq!(order, ["c", "b", "a"]);
    update(&mut state, Action::OpenSearch);
    update(
        &mut state,
        Action::FilterEdited {
            text: "BETA".into(),
        },
    );
    assert_eq!(
        state
            .visible_sessions()
            .iter()
            .map(|r| r.label())
            .collect::<Vec<_>>(),
        ["beta question"]
    );
    update(&mut state, Action::CloseSearch);
    assert!(!state.search_open && state.visible_sessions().len() == 3);
}

#[test]
fn selecting_a_session_resumes_it_and_the_snapshot_fills_the_transcript() {
    let mut state = ready();
    update(&mut state, Action::SessionsLoaded { sessions: rows() });
    state.page = Page::Settings;
    let commands = update(
        &mut state,
        Action::SelectSession {
            session_id: "a".into(),
        },
    );
    assert_eq!(
        commands,
        vec![Command::ResumeSession {
            session_id: "a".into()
        }]
    );
    assert!(active(&state).loading && state.page == Page::Chat && !state.can_submit());
    assert_eq!(active(&state).title, "Alpha plan");
    // Selecting the open session again is not a second resume.
    assert!(update(
        &mut state,
        Action::SelectSession {
            session_id: "a".into()
        }
    )
    .is_empty());

    let mut snapshot = protocol::snapshot(&serde_json::from_str(RESUME_APPROVAL).unwrap());
    snapshot.session_id = "a".into();
    let epoch = state.scroll_epoch;
    update(
        &mut state,
        Action::SessionOpened {
            snapshot,
            created: false,
        },
    );
    let session = active(&state);
    assert!(!session.loading && !session.running);
    assert_eq!(
        (
            session.revision,
            session.execution_generation,
            session.last_seq
        ),
        (1, 1, 29)
    );
    assert_eq!(session.items.len(), 3);
    assert!(
        matches!(&session.items[1], Item::Tool { name, status: ToolStatus::Done, .. } if name == "terminal")
    );
    assert_eq!(
        session.title, "Alpha plan",
        "an untitled snapshot keeps the list's title"
    );
    assert_eq!(state.backend.model, "mock-model");
    assert!(
        state.scroll_epoch > epoch,
        "a loaded transcript jumps to its end"
    );
}

#[test]
fn a_snapshot_for_a_session_the_user_left_is_dropped() {
    let mut state = ready();
    update(
        &mut state,
        Action::SelectSession {
            session_id: "a".into(),
        },
    );
    update(
        &mut state,
        Action::SelectSession {
            session_id: "b".into(),
        },
    );
    update(
        &mut state,
        Action::SessionOpened {
            snapshot: Snapshot {
                session_id: "a".into(),
                ..Snapshot::default()
            },
            created: false,
        },
    );
    assert_eq!(state.active_id(), Some("b"));
    assert!(active(&state).loading);
}

#[test]
fn a_failed_resume_returns_to_the_landing_page_with_a_notice() {
    let mut state = ready();
    update(
        &mut state,
        Action::SelectSession {
            session_id: "a".into(),
        },
    );
    update(
        &mut state,
        Action::SessionOpenFailed {
            session_id: "a".into(),
            message: "Could not open the session: session_not_found".into(),
        },
    );
    assert!(state.active.is_none());
    assert!(state
        .notice
        .as_ref()
        .is_some_and(|n| n.error && n.text.contains("session_not_found")));
    update(&mut state, Action::DismissNotice);
    assert!(state.notice.is_none());
}

#[test]
fn rename_goes_through_session_mutate_with_the_known_revision() {
    let mut state = opened("a");
    update(&mut state, Action::SessionsLoaded { sessions: rows() });
    state.active.as_mut().unwrap().revision = 4;
    update(
        &mut state,
        Action::BeginRename {
            session_id: "a".into(),
        },
    );
    assert_eq!(state.rename.as_ref().unwrap().title, "Alpha plan");
    update(
        &mut state,
        Action::RenameEdited {
            title: "  Alpha v2 ".into(),
        },
    );
    let commands = update(&mut state, Action::CommitRename);
    let [Command::Mutate {
        session_id,
        expected_revision,
        operation,
        payload,
        ..
    }] = commands.as_slice()
    else {
        panic!("{commands:?}")
    };
    assert_eq!(
        (session_id.as_str(), *expected_revision, operation.as_str()),
        ("a", Some(4), "rename")
    );
    assert_eq!(payload, &json!({ "title": "Alpha v2" }));
    assert!(state.rename.is_none());

    update(
        &mut state,
        Action::Mutated {
            session_id: "a".into(),
            operation: "rename".into(),
            title: Some("Alpha v2".into()),
            revision: Some(5),
        },
    );
    assert_eq!(
        (active(&state).title.as_str(), active(&state).revision),
        ("Alpha v2", 5)
    );
    assert_eq!(state.sessions[0].title, "Alpha v2");
}

#[test]
fn an_empty_rename_or_a_cancel_sends_nothing() {
    let mut state = opened("a");
    update(
        &mut state,
        Action::BeginRename {
            session_id: "a".into(),
        },
    );
    update(
        &mut state,
        Action::RenameEdited {
            title: "   ".into(),
        },
    );
    assert!(update(&mut state, Action::CommitRename).is_empty());
    update(
        &mut state,
        Action::BeginRename {
            session_id: "a".into(),
        },
    );
    assert!(update(&mut state, Action::CancelRename).is_empty() && state.rename.is_none());
}

#[test]
fn delete_asks_first_then_mutates_with_revision_and_generation() {
    let mut state = opened("a");
    update(&mut state, Action::SessionsLoaded { sessions: rows() });
    {
        let session = state.active.as_mut().unwrap();
        (session.revision, session.execution_generation) = (2, 3);
    }
    assert!(update(
        &mut state,
        Action::RequestDelete {
            session_id: "a".into()
        }
    )
    .is_empty());
    assert_eq!(state.confirm_delete.as_deref(), Some("a"));
    assert!(update(&mut state, Action::CancelDelete).is_empty() && state.confirm_delete.is_none());

    update(
        &mut state,
        Action::RequestDelete {
            session_id: "a".into(),
        },
    );
    let commands = update(&mut state, Action::ConfirmDelete);
    let [Command::Mutate {
        operation,
        expected_revision,
        expected_generation,
        ..
    }] = commands.as_slice()
    else {
        panic!("{commands:?}")
    };
    assert_eq!(
        (operation.as_str(), *expected_revision, *expected_generation),
        ("delete", Some(2), Some(3))
    );
    assert_eq!(
        state.active_id(),
        Some("a"),
        "the session stays until the gateway confirms"
    );

    update(
        &mut state,
        Action::Mutated {
            session_id: "a".into(),
            operation: "delete".into(),
            title: None,
            revision: None,
        },
    );
    assert!(state.active.is_none());
    assert!(!state.sessions.iter().any(|row| row.session_id == "a"));
}

#[test]
fn a_rename_from_another_client_updates_the_list_and_the_open_session() {
    let events = recorded(TURN_APPROVAL);
    let id = session_of(&events);
    let mut state = opened(&id);
    update(
        &mut state,
        Action::SessionsLoaded {
            sessions: vec![SessionRow {
                session_id: id.clone(),
                ..SessionRow::default()
            }],
        },
    );
    feed(&mut state, &events);
    assert_eq!(active(&state).title, "Renamed by probe");
    assert_eq!(state.sessions[0].title, "Renamed by probe");
    assert_eq!(active(&state).revision, 2);
}

#[test]
fn sessions_changed_refreshes_the_list() {
    let events = recorded(TURN_TEXT);
    let mut state = opened(&session_of(&events));
    let changed = events
        .iter()
        .find(|e| e.kind == "sessions.changed")
        .expect("recorded")
        .clone();
    assert_eq!(
        update(&mut state, Action::Event { event: changed }),
        vec![Command::ListSessions]
    );
}

// ---- the chat loop ----------------------------------------------------------------

#[test]
fn the_first_prompt_creates_the_session_then_submits_it() {
    let mut state = ready();
    assert!(!state.can_submit(), "an empty composer sends nothing");
    assert!(update(&mut state, Action::Submit).is_empty());

    let commands = type_and_send(&mut state, "  hello there \n");
    let [Command::CreateSession { request_id }] = commands.as_slice() else {
        panic!("{commands:?}")
    };
    assert_eq!(request_id.len(), 36, "request ids are uuid-shaped");
    assert_eq!(state.pending_first_prompt.as_deref(), Some("hello there"));
    assert!(state.composer.is_empty() && state.active.is_none());
    assert!(
        !state.can_submit(),
        "nothing else is sent while the session is being created"
    );

    let snapshot = Snapshot {
        session_id: "new".into(),
        model: "mock-model".into(),
        ..Snapshot::default()
    };
    let commands = update(
        &mut state,
        Action::SessionOpened {
            snapshot,
            created: true,
        },
    );
    let [Command::Submit {
        session_id,
        input_id,
        text,
    }] = commands.as_slice()
    else {
        panic!("{commands:?}")
    };
    assert_eq!((session_id.as_str(), text.as_str()), ("new", "hello there"));
    assert_ne!(input_id, request_id);
    assert_eq!(
        active(&state).items,
        vec![Item::User {
            text: "hello there".into(),
            pending: true,
            input_id: input_id.clone()
        }]
    );
    assert_eq!(
        state.sessions.iter().map(|r| r.label()).collect::<Vec<_>>(),
        ["hello there"],
        "the new session is listed at once"
    );

    update(
        &mut state,
        Action::SubmitAccepted {
            input_id: input_id.clone(),
        },
    );
    assert!(matches!(
        &active(&state).items[0],
        Item::User { pending: false, .. }
    ));
}

#[test]
fn a_failed_create_gives_the_prompt_back() {
    let mut state = ready();
    type_and_send(&mut state, "hello");
    update(
        &mut state,
        Action::SessionOpenFailed {
            session_id: String::new(),
            message: "Could not create a session: busy".into(),
        },
    );
    assert_eq!(state.composer, "hello");
    assert!(
        state.pending_first_prompt.is_none() && state.active.is_none() && state.notice.is_some()
    );
}

#[test]
fn a_rejected_prompt_returns_to_the_composer() {
    let mut state = opened("s");
    let commands = type_and_send(&mut state, "do it");
    let [Command::Submit { input_id, .. }] = commands.as_slice() else {
        panic!("{commands:?}")
    };
    update(
        &mut state,
        Action::SubmitFailed {
            input_id: input_id.clone(),
            message: "session_busy".into(),
        },
    );
    assert!(active(&state).items.is_empty());
    assert_eq!(state.composer, "do it");
    assert!(state
        .notice
        .as_ref()
        .is_some_and(|n| n.error && n.text.contains("session_busy")));
}

#[test]
fn a_recorded_text_turn_streams_into_one_assistant_message() {
    let events = recorded(TURN_TEXT);
    let mut state = opened(&session_of(&events));
    let commands = type_and_send(&mut state, "hello there");
    assert!(matches!(commands.as_slice(), [Command::Submit { text, .. }] if text == "hello there"));

    let (rest, _) = feed_until(&mut state, &events, "message.start");
    assert!(active(&state).running);
    assert!(
        matches!(&active(&state).items[0], Item::User { pending: false, .. }),
        "a started turn admits the prompt"
    );

    let (rest, _) = feed_until(&mut state, rest, "thinking.delta");
    assert!(
        !active(&state).activity.is_empty(),
        "thinking text is the activity line"
    );

    let (rest, _) = feed_until(&mut state, rest, "message.delta");
    assert_eq!(
        active(&state).items.last(),
        Some(&Item::Assistant {
            text: "Hello".into(),
            streaming: true
        })
    );
    let (rest, _) = feed_until(&mut state, rest, "message.delta");
    assert_eq!(assistant_texts(&state), ["Hello from"]);

    let (rest, _) = feed_until(&mut state, rest, "session.usage");
    assert_eq!(
        active(&state).usage,
        Usage {
            total_tokens: 30,
            context_used: 10,
            context_max: 64000
        }
    );

    feed(&mut state, rest);
    let session = active(&state);
    assert!(!session.running && session.activity.is_empty());
    assert_eq!(session.items.len(), 2);
    assert_eq!(
        session.items[1],
        Item::Assistant {
            text: "Hello from the mock inference server! The full boot chain is working.".into(),
            streaming: false
        }
    );
    assert_eq!((session.execution_generation, session.revision), (1, 1));
    assert_eq!(
        session.last_seq,
        events.iter().filter_map(|e| e.seq).max().unwrap()
    );
}

#[test]
fn events_for_another_session_do_not_touch_the_open_one() {
    let events = recorded(TURN_TEXT);
    let mut state = opened("somewhere-else");
    update(
        &mut state,
        Action::SessionsLoaded {
            sessions: vec![SessionRow {
                session_id: session_of(&events),
                ..SessionRow::default()
            }],
        },
    );
    let (rest, _) = feed_until(&mut state, &events, "message.start");
    assert!(active(&state).items.is_empty() && !active(&state).running);
    assert!(
        state.sessions[0].running,
        "the sidebar still shows that session working"
    );
    feed(&mut state, rest);
    assert!(!state.sessions[0].running);
}

#[test]
fn a_recorded_approval_turn_shows_the_card_and_answers_it() {
    let events = recorded(TURN_APPROVAL);
    let id = session_of(&events);
    let mut state = opened(&id);
    type_and_send(&mut state, "please E2E_APPROVAL_COMMAND_TRIGGER");

    let (rest, _) = feed_until(&mut state, &events, "tool.generating");
    assert!(
        matches!(active(&state).items.last(), Some(Item::Tool { status: ToolStatus::Generating, tool_id, .. }) if tool_id.is_empty())
    );
    let (rest, _) = feed_until(&mut state, rest, "tool.start");
    let tools = |state: &AppState| {
        active(state)
            .items
            .iter()
            .filter(|i| matches!(i, Item::Tool { .. }))
            .count()
    };
    assert_eq!(
        tools(&state),
        1,
        "tool.start fills the placeholder instead of adding a card"
    );
    assert!(
        matches!(active(&state).items.last(), Some(Item::Tool { status: ToolStatus::Running, context, tool_id, .. })
        if context == "rm -rf /scratch/hermes-e2e-approval-probe" || (context.starts_with("rm -rf ") && tool_id == "call_e2e_2_0"))
    );

    let (rest, _) = feed_until(&mut state, rest, "approval.request");
    let prompt = active(&state).approval.clone().expect("approval card");
    assert_eq!(prompt.choices, ["once", "deny", "session", "always"]);
    assert_eq!(
        (prompt.description.as_str(), prompt.execution_generation),
        ("delete in root path", 1)
    );
    assert!(prompt.command.starts_with("rm -rf "));

    let commands = update(
        &mut state,
        Action::ApprovalChoice {
            choice: "once".into(),
        },
    );
    assert_eq!(
        commands,
        vec![Command::ApprovalRespond {
            session_id: id.clone(),
            execution_generation: 1,
            prompt_id: prompt.prompt_id.clone(),
            choice: "once".into()
        }]
    );
    assert!(active(&state).approval.as_ref().unwrap().answering);
    assert!(
        update(
            &mut state,
            Action::ApprovalChoice {
                choice: "deny".into()
            }
        )
        .is_empty(),
        "one answer per prompt"
    );

    let (rest, _) = feed_until(&mut state, rest, "approval.settled");
    assert!(active(&state).approval.is_none());
    let (rest, _) = feed_until(&mut state, rest, "tool.complete");
    assert!(matches!(
        active(&state).items.last(),
        Some(Item::Tool {
            status: ToolStatus::Done,
            duration_s: Some(_),
            ..
        })
    ));

    feed(&mut state, rest);
    assert!(!active(&state).running);
    assert_eq!(tools(&state), 1);
    assert_eq!(
        assistant_texts(&state),
        ["Approved command finished. The approval flow is working."]
    );
}

#[test]
fn a_refused_control_unlatches_its_buttons() {
    let events = recorded(TURN_APPROVAL);
    let mut state = opened(&session_of(&events));
    let (_, _) = feed_until(&mut state, &events, "approval.request");
    update(
        &mut state,
        Action::ApprovalChoice {
            choice: "once".into(),
        },
    );
    update(&mut state, Action::Stop);
    update(
        &mut state,
        Action::RpcFailed {
            context: "Approval".into(),
            message: "stale_generation".into(),
        },
    );
    assert!(!active(&state).approval.as_ref().unwrap().answering);
    assert!(!active(&state).stopping);
    assert_eq!(
        state.notice.as_ref().unwrap().text,
        "Approval: stale_generation"
    );
}

#[test]
fn a_recorded_clarify_turn_takes_a_choice_or_a_typed_answer() {
    let events = recorded(TURN_CLARIFY);
    let id = session_of(&events);
    let mut state = opened(&id);
    let (rest, _) = feed_until(&mut state, &events, "clarify.request");
    let prompt = active(&state).clarify.clone().expect("clarify card");
    assert_eq!(prompt.question, "Should the mock keep working?");
    assert_eq!(prompt.choices, ["Yes (Recommended)", "No"]);

    update(
        &mut state,
        Action::ClarifyDraft {
            text: "green".into(),
        },
    );
    assert_eq!(active(&state).clarify.as_ref().unwrap().draft, "green");
    assert!(
        update(
            &mut state,
            Action::ClarifyAnswer {
                answer: "  ".into()
            }
        )
        .is_empty(),
        "blank answers are not sent"
    );
    let commands = update(
        &mut state,
        Action::ClarifyAnswer {
            answer: "green".into(),
        },
    );
    assert_eq!(
        commands,
        vec![Command::ClarifyRespond {
            session_id: id,
            execution_generation: 1,
            prompt_id: prompt.prompt_id,
            answer: "green".into()
        }]
    );

    feed(&mut state, rest);
    assert!(active(&state).clarify.is_none() && !active(&state).running);
    assert_eq!(
        assistant_texts(&state),
        ["Clarify answered. The clarify flow is working."]
    );
}

#[test]
fn stop_interrupts_the_running_generation_once() {
    let events = recorded(TURN_INTERRUPT);
    let id = session_of(&events);
    let mut state = opened(&id);
    assert!(
        update(&mut state, Action::Stop).is_empty(),
        "nothing to stop while idle"
    );
    let (rest, _) = feed_until(&mut state, &events, "message.delta");
    assert_eq!(
        update(&mut state, Action::Stop),
        vec![Command::Interrupt {
            session_id: id,
            execution_generation: 1
        }]
    );
    assert!(active(&state).stopping);
    assert!(update(&mut state, Action::Stop).is_empty());

    feed(&mut state, rest);
    let session = active(&state);
    assert!(!session.running && !session.stopping);
    assert_eq!(
        assistant_texts(&state),
        ["slow-01 slow-02 slow-03"],
        "the partial reply is kept"
    );
    assert_eq!(
        session.items.last(),
        Some(&Item::Notice {
            text: "Stopped.".into(),
            error: false
        })
    );
}

#[test]
fn a_provider_failure_ends_the_turn_with_the_gateways_explanation() {
    let events = recorded(TURN_FAILURE);
    let mut state = opened(&session_of(&events));
    type_and_send(&mut state, "E2E_PROVIDER_FAILURE_TRIGGER");
    feed(&mut state, &events);
    let session = active(&state);
    assert!(!session.running);
    assert!(assistant_texts(&state).last().unwrap().contains("HTTP 401"));
    assert!(
        state.can_submit() || state.composer.is_empty(),
        "the composer is usable again"
    );
}

#[test]
fn message_complete_error_and_a_running_tool_are_closed_out() {
    let mut state = opened("s");
    let event = |kind: &str, seq: u64, payload: serde_json::Value| Action::Event {
        event: GatewayEvent {
            kind: kind.into(),
            session_id: "s".into(),
            seq: Some(seq),
            execution_generation: Some(1),
            payload,
            ..GatewayEvent::default()
        },
    };
    update(&mut state, event("message.start", 1, json!({})));
    update(
        &mut state,
        event("message.interim", 2, json!({ "text": "Checking." })),
    );
    update(
        &mut state,
        event(
            "tool.start",
            3,
            json!({ "tool_id": "t1", "name": "terminal", "context": "ls" }),
        ),
    );
    update(
        &mut state,
        event(
            "message.complete",
            4,
            json!({ "text": "", "status": "error", "error": { "message": "model unavailable" } }),
        ),
    );
    let session = active(&state);
    assert_eq!(
        session.items,
        vec![
            Item::Assistant {
                text: "Checking.".into(),
                streaming: false
            },
            Item::Tool {
                tool_id: "t1".into(),
                name: "terminal".into(),
                context: "ls".into(),
                status: ToolStatus::Failed,
                duration_s: None
            },
            Item::Notice {
                text: "model unavailable".into(),
                error: true
            },
        ]
    );
    assert!(!session.running);
}

#[test]
fn server_requests_are_answered_or_refused() {
    let mut state = opened("s");
    // Capabilities this client does not implement are refused with -32601.
    let commands = update(
        &mut state,
        Action::ServerRequest {
            request_id: "r1".into(),
            method: "preview.read".into(),
            params: json!({ "session_id": "s" }),
        },
    );
    assert!(
        matches!(commands.as_slice(), [Command::RespondServerRequest { request_id, result: Err((-32601, _)) }] if request_id == "r1")
    );

    // sudo/secret: the typed value goes straight to the wire, never into AppState.
    assert!(update(
        &mut state,
        Action::ServerRequest {
            request_id: "r2".into(),
            method: "sudo".into(),
            params: json!({ "session_id": "s" })
        }
    )
    .is_empty());
    assert_eq!(
        active(&state).secret.as_ref().unwrap().prompt,
        "Password for sudo"
    );
    let commands = update(
        &mut state,
        Action::SecretAnswer {
            value: Some("hunter2".into()),
        },
    );
    assert_eq!(
        commands,
        vec![Command::RespondServerRequest {
            request_id: "r2".into(),
            result: Ok(json!({ "value": "hunter2" }))
        }]
    );
    assert!(active(&state).secret.is_none());
    assert!(!serde_json::to_string(&state).unwrap().contains("hunter2"));

    update(
        &mut state,
        Action::ServerRequest {
            request_id: "r3".into(),
            method: "secret".into(),
            params: json!({ "prompt": "API key" }),
        },
    );
    assert!(update(
        &mut state,
        Action::SecretAnswer {
            value: Some(String::new())
        }
    )
    .is_empty());
    assert!(active(&state).secret.is_some());
    let commands = update(&mut state, Action::SecretAnswer { value: None });
    assert!(matches!(
        commands.as_slice(),
        [Command::RespondServerRequest { result: Err(_), .. }]
    ));

    // The older server-request form of an approval answers on the request id.
    update(
        &mut state,
        Action::ServerRequest {
            request_id: "r4".into(),
            method: "approval".into(),
            params: json!({ "command": "ls", "choices": ["once", "deny"] }),
        },
    );
    let commands = update(
        &mut state,
        Action::ApprovalChoice {
            choice: "deny".into(),
        },
    );
    assert_eq!(
        commands,
        vec![Command::RespondServerRequest {
            request_id: "r4".into(),
            result: Ok(json!({ "choice": "deny" }))
        }]
    );
}

// ---- view-facing state ------------------------------------------------------------

#[test]
fn scrolling_up_releases_the_tail_and_sending_takes_it_back() {
    let mut state = opened("s");
    update(&mut state, Action::ScrolledUp);
    assert!(!state.follow_tail);
    let epoch = state.scroll_epoch;
    type_and_send(&mut state, "next");
    assert!(state.follow_tail && state.scroll_epoch > epoch);
    update(&mut state, Action::ScrolledUp);
    update(&mut state, Action::JumpToLatest);
    assert!(state.follow_tail);
}

#[test]
fn navigation_new_session_theme_and_clock() {
    let mut state = opened("s");
    update(&mut state, Action::Navigate { page: Page::Models });
    assert_eq!(state.page, Page::Models);
    update(&mut state, Action::NewSession);
    assert!(state.page == Page::Chat && state.active.is_none());
    update(&mut state, Action::ToggleTheme);
    assert_eq!(state.theme, ThemeChoice::Dark);
    update(&mut state, Action::Tick { now: 42.0 });
    assert_eq!(state.now, 42.0);
    update(
        &mut state,
        Action::BackendVersion {
            version: "0.22.6".into(),
        },
    );
    assert_eq!(state.backend.version, "0.22.6");
}

#[test]
fn ids_are_unique_per_seed_and_counter() {
    let mut a = AppState {
        id_seed: 1,
        ..AppState::default()
    };
    let mut b = AppState {
        id_seed: 2,
        ..AppState::default()
    };
    let (first, second, other) = (a.next_id(), a.next_id(), b.next_id());
    assert!(first != second && first != other);
    assert!(first.split('-').map(str::len).eq([8, 4, 4, 4, 12]));
}

#[test]
fn every_fixture_loads_and_round_trips() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("fixtures");
    let mut seen = 0;
    for entry in std::fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        if path.extension().is_some_and(|e| e == "json") {
            let state: AppState = serde_json::from_slice(&std::fs::read(&path).unwrap())
                .unwrap_or_else(|e| panic!("{}: {e}", path.display()));
            let again: AppState =
                serde_json::from_str(&serde_json::to_string(&state).unwrap()).unwrap();
            assert_eq!(state, again, "{}", path.display());
            seen += 1;
        }
    }
    assert!(seen >= 6);
}

// ---- pages ------------------------------------------------------------------------

#[test]
fn opening_a_page_fetches_its_data_and_the_answer_settles_it() {
    use crate::model::pages::{Fetch, FetchError, HttpMethod, PageEvent, Remote, Source};
    let mut state = AppState::default();
    assert!(
        update(&mut state, Action::Navigate { page: Page::Models }).is_empty(),
        "nothing is fetched while offline"
    );
    assert_eq!(state.pages.models.info, Remote::Idle);

    // Connecting with the page open loads it.
    let commands = update(
        &mut state,
        Action::Connected {
            backend: Backend::default(),
        },
    );
    let source = Source::Http {
        method: HttpMethod::Get,
        path: "/api/model/info".into(),
        body: None,
    };
    let fetch = Fetch {
        page: Page::Models,
        tag: "info".into(),
        source,
    };
    assert_eq!(
        commands[..2],
        [Command::ListSessions, Command::Fetch { fetch }]
    );
    assert!(state.pages.models.info.is_loading());

    let answer = |result| Action::Page {
        page: Page::Models,
        event: PageEvent::Fetched {
            tag: "info".into(),
            result,
        },
    };
    update(
        &mut state,
        answer(Err(FetchError {
            status: 401,
            message: "bad ticket (HTTP 401)".into(),
        })),
    );
    assert_eq!(
        state.pages.models.info,
        Remote::Failed("bad ticket (HTTP 401)".into())
    );
    update(
        &mut state,
        answer(Ok(json!({ "model": "mock-model", "provider": "custom" }))),
    );
    assert_eq!(
        state.pages.models.info.ready().unwrap()["model"],
        "mock-model"
    );
}

#[test]
fn a_page_can_change_the_footer_model_and_raise_a_notice() {
    use crate::model::pages::PageEvent;
    let mut state = opened("s");
    let page = |event| Action::Page {
        page: Page::Models,
        event,
    };
    let ui = |name: &str, value| PageEvent::Ui {
        name: name.into(),
        value,
    };
    update(
        &mut state,
        page(ui(
            "select",
            json!({ "provider": "custom", "model": "mock-2" }),
        )),
    );
    assert_eq!(
        update(&mut state, page(ui("apply", json!("session")))).len(),
        1
    );
    update(
        &mut state,
        page(PageEvent::Fetched {
            tag: "set_session".into(),
            result: Ok(json!({ "key": "model" })),
        }),
    );
    assert_eq!(state.backend.model, "mock-2");
    assert!(state.notice.as_ref().is_some_and(|n| !n.error));
}

#[test]
fn page_actions_have_a_flat_wire_shape_for_the_control_file() {
    let action: Action = serde_json::from_value(
        json!({ "action": "page", "page": "models", "event": "ui", "name": "refresh" }),
    )
    .unwrap();
    let event = crate::model::pages::PageEvent::Ui {
        name: "refresh".into(),
        value: json!(null),
    };
    assert_eq!(
        action,
        Action::Page {
            page: Page::Models,
            event
        }
    );
}

#[test]
fn a_notice_stays_on_the_page_that_raised_it() {
    let mut state = ready();
    state.page = Page::Memory;
    state.notice = Some(Notice {
        text: "Erased MEMORY.md and USER.md.".into(),
        error: false,
    });
    update(&mut state, Action::Navigate { page: Page::Memory });
    assert!(state.notice.is_some(), "re-opening the same page keeps it");
    update(&mut state, Action::Navigate { page: Page::Logs });
    assert_eq!(state.notice, None, "another page does not show it");
}

#[test]
fn a_clicked_link_opens_only_web_and_mail_targets() {
    let mut state = ready();
    let url = "https://example.com/docs".to_string();
    let out = update(&mut state, Action::OpenLink { url: url.clone() });
    assert_eq!(out, [Command::OpenUri { uri: url }]);
    assert!(state.notice.as_ref().is_some_and(|n| !n.error));
    for refused in ["file:///etc/passwd", "javascript:alert(1)", "https://a\nb"] {
        let out = update(
            &mut state,
            Action::OpenLink {
                url: refused.into(),
            },
        );
        assert!(out.is_empty(), "{refused}");
        assert!(state.notice.as_ref().is_some_and(|n| n.error), "{refused}");
    }
}
