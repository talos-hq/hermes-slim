//! The gateway worker: one actor on its own thread and runtime.
//!
//! Everything arrives on one queue (`Msg`): commands from the UI, frames from the
//! socket reader, and reconnect timers. Requests are tracked by id and answered when
//! their response frame arrives, so nothing here blocks on the socket.

use super::attach::{self, Grant};
use super::protocol::{self, Incoming, RpcError};
use super::rest;
use super::{ActionSink, Config};
use crate::model::pages::{Fetch, FetchError, PageEvent, Source};
use crate::model::{Action, Command, Page, SessionRow};
use kernal_api::async_engine::{self, RecvTimeoutError, Task, UnboundedReceiver, UnboundedSender};
use kernal_api::http::websocket::{self, Message, WebSocketLimits, WebSocketSender};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::Arc;
use std::time::Duration;

const IDLE_WAIT: Duration = Duration::from_secs(3600);

/// Snapshots of long sessions are large; this is the facade's ceiling.
const LIMITS: WebSocketLimits = WebSocketLimits {
    max_message_bytes: 64 * 1024 * 1024,
    max_frame_bytes: 64 * 1024 * 1024,
};
const SESSION_PAGE: u64 = 200;
/// Consecutive failed reconnects before the boot screen takes over with Retry.
const MAX_RECONNECTS: u32 = 8;

pub(super) enum Msg {
    Command(Command),
    Frame { conn: u64, text: String },
    Closed { conn: u64, reason: String },
    Reconnect,
}

/// What an in-flight request was for.
enum Pending {
    Describe,
    Quiet,
    ListLive,
    ListStored {
        live: Vec<SessionRow>,
    },
    Create,
    Resume {
        session_id: String,
    },
    Submit {
        input_id: String,
    },
    Control {
        context: &'static str,
    },
    Prompt {
        prompt_id: String,
        context: &'static str,
    },
    /// Reads the revision a mutation needs but the model did not have.
    Revision {
        mutation: Mutation,
    },
    Mutate {
        mutation: Mutation,
        retried: bool,
    },
    EventsSince {
        session_id: String,
    },
    /// A page's RPC fetch.
    Fetch {
        page: Page,
        tag: String,
    },
}

#[derive(Clone)]
struct Mutation {
    session_id: String,
    request_id: String,
    expected_revision: Option<u64>,
    expected_generation: Option<u64>,
    operation: String,
    payload: Value,
    /// A page asked for this mutation: it gets the result (or the refusal) back.
    reply: Option<(Page, String)>,
}

struct Worker {
    config: Config,
    actions: ActionSink,
    inbox: UnboundedSender<Msg>,
    socket: Option<WebSocketSender>,
    reader: Option<Task<()>>,
    /// Bumped per connection so frames from a dead socket are ignored.
    conn: u64,
    url: String,
    next_id: u64,
    pending: HashMap<String, Pending>,
    /// Raw ids of open server->client requests, keyed by their text form.
    server_requests: HashMap<String, Value>,
    ever_connected: bool,
    attempt: u32,
    override_used: bool,
    tickets: Arc<rest::Tickets>,
}

pub(super) async fn run(
    config: Config,
    actions: ActionSink,
    inbox: UnboundedSender<Msg>,
    mut rx: UnboundedReceiver<Msg>,
) {
    let tickets = Arc::new(rest::Tickets::new(config.clone()));
    let mut worker = Worker {
        config,
        actions,
        inbox,
        socket: None,
        reader: None,
        conn: 0,
        url: String::new(),
        next_id: 0,
        pending: HashMap::new(),
        server_requests: HashMap::new(),
        ever_connected: false,
        attempt: 0,
        override_used: false,
        tickets,
    };
    loop {
        // An idle wait is not an error: the worker lives as long as the window does.
        let msg = match rx.recv_within(IDLE_WAIT).await {
            Ok(msg) => msg,
            Err(RecvTimeoutError::TimedOut) => continue,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        match msg {
            Msg::Command(Command::Connect) => {
                worker.attempt = 0;
                worker.connect().await;
            }
            Msg::Command(command) => worker.command(command).await,
            Msg::Frame { conn, text } if conn == worker.conn => worker.frame(&text).await,
            Msg::Closed { conn, reason } if conn == worker.conn => worker.closed(reason),
            Msg::Reconnect if worker.socket.is_none() => worker.connect().await,
            Msg::Frame { .. } | Msg::Closed { .. } | Msg::Reconnect => {}
        }
    }
}

/// Only a rename is fenced by revision alone; every other mutation also names the
/// execution generation it was decided against.
fn needs_generation(operation: &str) -> bool {
    operation != "rename"
}

fn fetched(page: Page, tag: String, result: Result<serde_json::Value, FetchError>) -> Action {
    Action::Page {
        page,
        event: PageEvent::Fetched { tag, result },
    }
}

impl Worker {
    fn emit(&self, action: Action) {
        // The UI is gone when this fails; the worker thread ends with the process.
        self.actions.send(action);
    }

    async fn grant(&mut self) -> Result<(String, String), attach::AttachError> {
        if !self.override_used {
            if let (Some(url), Some(ticket)) = (
                self.config.gateway_url.clone(),
                self.config.gateway_ticket.clone(),
            ) {
                self.override_used = true; // tickets are single-use: later connects go through attach
                return Ok((url, ticket));
            }
        }
        let (config, recover) = (self.config.clone(), self.ever_connected);
        let grant: Grant = async_engine::launch_blocking(move || attach::attach(&config, recover))
            .await
            .map_err(|error| attach::AttachError {
                message: format!("gateway attach task failed: {error}"),
                detail: String::new(),
            })??;
        Ok((
            grant.url.unwrap_or_default(),
            grant.ticket.unwrap_or_default(),
        ))
    }

    async fn connect(&mut self) {
        self.socket = None;
        self.reader = None;
        self.conn += 1;
        let detail = if self.ever_connected {
            "Reconnecting to the gateway…"
        } else {
            "Starting the Hermes gateway…"
        };
        self.emit(Action::Connecting {
            detail: detail.into(),
        });
        let (url, ticket) = match self.grant().await {
            Ok(grant) => grant,
            Err(error) => return self.connect_failed(error.message, error.detail),
        };
        self.emit(Action::Connecting {
            detail: format!("Connecting to {url}…"),
        });
        let protocols = protocol::subprotocols(&ticket);
        let headers = [("Sec-WebSocket-Protocol", protocols.as_str())];
        let socket = match async_engine::timeout(
            Duration::from_secs(20),
            websocket::connect(&url, &headers, LIMITS),
        )
        .await
        {
            Ok(Ok(socket)) => socket,
            Ok(Err(error)) => {
                return self.connect_failed(format!("Could not open {url}: {error}"), String::new())
            }
            Err(_) => {
                return self.connect_failed(format!("Timed out opening {url}"), String::new())
            }
        };
        let (sender, mut receiver) = socket.split();
        let (conn, inbox) = (self.conn, self.inbox.clone());
        self.reader = Some(async_engine::launch(async move {
            let reason = loop {
                match receiver.receive().await {
                    Ok(Some(Message::Text(text))) => {
                        if inbox.send(Msg::Frame { conn, text }).is_err() {
                            return;
                        }
                    }
                    Ok(Some(Message::Close)) | Ok(None) => {
                        break "the gateway closed the connection".to_string()
                    }
                    Ok(Some(_)) => {}
                    Err(error) => break error.to_string(),
                }
            };
            let _ = inbox.send(Msg::Closed { conn, reason });
        }));
        self.socket = Some(sender);
        self.url = url;
        self.request("runtime.describe", json!({}), Pending::Describe)
            .await;
        self.request(
            "client.capabilities",
            json!({ "server_requests": true }),
            Pending::Quiet,
        )
        .await;
    }

    fn connect_failed(&mut self, message: String, detail: String) {
        if self.ever_connected && self.attempt < MAX_RECONNECTS {
            self.schedule_reconnect(message);
        } else {
            self.emit(Action::ConnectFailed { message, detail });
        }
    }

    fn schedule_reconnect(&mut self, reason: String) {
        self.attempt += 1;
        self.emit(Action::Disconnected {
            reason,
            attempt: self.attempt,
        });
        let delay = Duration::from_millis(500u64.saturating_mul(1 << self.attempt.min(4)));
        let inbox = self.inbox.clone();
        async_engine::launch(async move {
            async_engine::sleep(delay).await;
            let _ = inbox.send(Msg::Reconnect);
        })
        .detach();
    }

    fn closed(&mut self, reason: String) {
        self.socket = None;
        self.reader = None;
        self.server_requests.clear();
        // Nothing in flight will be answered on this socket.
        for (_, pending) in std::mem::take(&mut self.pending) {
            match pending {
                Pending::Submit { input_id } => self.emit(Action::SubmitFailed {
                    input_id,
                    message: "the connection dropped".into(),
                }),
                Pending::Create => self.emit(Action::SessionOpenFailed {
                    session_id: String::new(),
                    message: "The connection dropped before the session was created.".into(),
                }),
                _ => {}
            }
        }
        if self.ever_connected {
            self.schedule_reconnect(reason);
        } else {
            self.emit(Action::ConnectFailed {
                message: format!("The gateway connection closed: {reason}"),
                detail: String::new(),
            });
        }
    }

    async fn send_text(&mut self, text: String) -> bool {
        let Some(socket) = self.socket.as_mut() else {
            return false;
        };
        match socket.send(Message::Text(text)).await {
            Ok(()) => true,
            Err(error) => {
                let _ = self.inbox.send(Msg::Closed {
                    conn: self.conn,
                    reason: error.to_string(),
                });
                false
            }
        }
    }

    async fn request(&mut self, method: &str, params: Value, pending: Pending) {
        self.next_id += 1;
        let id = format!("c{}", self.next_id);
        if self.send_text(protocol::request(&id, method, params)).await {
            self.pending.insert(id, pending);
        } else {
            self.fail(
                pending,
                &RpcError {
                    code: 0,
                    message: "not connected to the gateway".into(),
                    reason: String::new(),
                    data: Value::Null,
                },
            );
        }
    }

    /// A page's data request. REST runs on the blocking pool and answers by itself;
    /// an RPC answers through the pending table like every other request.
    async fn fetch(&mut self, fetch: Fetch) {
        let Fetch { page, tag, source } = fetch;
        match source {
            Source::Rpc { method, params } => {
                self.request(&method, params, Pending::Fetch { page, tag })
                    .await
            }
            Source::Mutate {
                session_id,
                operation,
                payload,
            } => {
                self.next_id += 1;
                let nanos = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map_or(0, |d| d.as_nanos());
                let request_id = format!("native-{nanos:x}-{}", self.next_id);
                let reply = Some((page, tag));
                let mutation = Mutation {
                    session_id,
                    request_id,
                    expected_revision: None,
                    expected_generation: None,
                    operation,
                    payload,
                    reply,
                };
                self.start_mutation(mutation).await;
            }
            Source::Http { method, path, body } => {
                let Some(authority) = rest::authority(&self.url) else {
                    let error = FetchError {
                        status: 0,
                        message: "Not connected to a local gateway.".into(),
                    };
                    self.emit(fetched(page, tag, Err(error)));
                    return;
                };
                let (tickets, actions) = (Arc::clone(&self.tickets), self.actions.clone());
                async_engine::launch_blocking(move || {
                    let result = rest::call(&tickets, &authority, method, &path, body.as_ref());
                    actions.send(fetched(page, tag, result));
                })
                .detach();
            }
        }
    }

    async fn command(&mut self, command: Command) {
        match command {
            Command::Connect => {}
            Command::OpenUri { uri } => {
                let actions = self.actions.clone();
                async_engine::launch(async move {
                    if let Err(error) = kernal_api::app_catalog::open_uri(&uri).await {
                        actions.send(Action::LinkFailed {
                            url: uri,
                            message: format!("{error:?}"),
                        });
                    }
                })
                .detach();
            }
            Command::ListSessions => {
                self.request(
                    "session.list",
                    json!({ "limit": SESSION_PAGE, "picker": true }),
                    Pending::ListLive,
                )
                .await
            }
            Command::CreateSession { request_id } => {
                let mut params = json!({
                    "request_id": request_id,
                    "source": "gui",
                    "client": { "name": protocol::CLIENT_NAME, "version": env!("CARGO_PKG_VERSION") },
                });
                if let Some(cwd) = std::env::var("HERMES_DESKTOP_CWD")
                    .ok()
                    .filter(|cwd| !cwd.is_empty())
                {
                    params["cwd"] = json!(cwd);
                }
                self.request("session.create", params, Pending::Create)
                    .await;
            }
            Command::ResumeSession { session_id } => {
                let params = json!({ "session_id": session_id, "display_projection": true });
                self.request("session.resume", params, Pending::Resume { session_id })
                    .await;
            }
            Command::Submit {
                session_id,
                input_id,
                text,
            } => {
                let params =
                    json!({ "session_id": session_id, "input_id": input_id, "text": text });
                self.request("prompt.submit", params, Pending::Submit { input_id })
                    .await;
            }
            Command::Interrupt {
                session_id,
                execution_generation,
            } => {
                let params = json!({ "session_id": session_id, "execution_generation": execution_generation });
                self.request(
                    "session.interrupt",
                    params,
                    Pending::Control { context: "Stop" },
                )
                .await;
            }
            Command::ApprovalRespond {
                session_id,
                execution_generation,
                prompt_id,
                choice,
            } => {
                let params = json!({ "session_id": session_id, "execution_generation": execution_generation, "prompt_id": prompt_id, "choice": choice });
                self.request(
                    "approval.respond",
                    params,
                    Pending::Prompt {
                        prompt_id,
                        context: "Approval",
                    },
                )
                .await;
            }
            Command::ClarifyRespond {
                session_id,
                execution_generation,
                prompt_id,
                answer,
            } => {
                let params = json!({ "session_id": session_id, "execution_generation": execution_generation, "prompt_id": prompt_id, "answer": answer });
                self.request(
                    "clarify.respond",
                    params,
                    Pending::Prompt {
                        prompt_id,
                        context: "Answer",
                    },
                )
                .await;
            }
            Command::Mutate {
                session_id,
                request_id,
                expected_revision,
                expected_generation,
                operation,
                payload,
            } => {
                let mutation = Mutation {
                    session_id,
                    request_id,
                    expected_revision,
                    expected_generation,
                    operation,
                    payload,
                    reply: None,
                };
                self.start_mutation(mutation).await;
            }
            Command::EventsSince {
                session_id,
                last_sequence,
                replay_epoch,
            } => {
                let params = json!({ "session_id": session_id, "last_sequence": last_sequence, "replay_epoch": replay_epoch });
                self.request(
                    "session.events.since",
                    params,
                    Pending::EventsSince { session_id },
                )
                .await;
            }
            Command::Fetch { fetch } => self.fetch(fetch).await,
            Command::RespondServerRequest { request_id, result } => {
                if let Some(id) = self.server_requests.remove(&request_id) {
                    self.send_text(protocol::response(&id, result)).await;
                }
            }
        }
    }

    /// Send a mutation, first reading the revision/generation fence it lacks.
    async fn start_mutation(&mut self, mutation: Mutation) {
        let fenced = mutation.expected_revision.is_some()
            && (!needs_generation(&mutation.operation) || mutation.expected_generation.is_some());
        if fenced {
            self.mutate(mutation, false).await;
        } else {
            let params = json!({ "session_id": mutation.session_id });
            self.request("session.info", params, Pending::Revision { mutation })
                .await;
        }
    }

    async fn mutate(&mut self, mutation: Mutation, retried: bool) {
        let mut params = json!({
            "session_id": mutation.session_id,
            "request_id": mutation.request_id,
            "expected_revision": mutation.expected_revision.unwrap_or(0),
            "operation": mutation.operation,
            "payload": mutation.payload,
        });
        if let Some(generation) = mutation
            .expected_generation
            .filter(|_| needs_generation(&mutation.operation))
        {
            params["expected_generation"] = json!(generation);
        }
        self.request(
            "session.mutate",
            params,
            Pending::Mutate { mutation, retried },
        )
        .await;
    }

    async fn frame(&mut self, text: &str) {
        match protocol::parse(text) {
            Incoming::Event(event) => self.emit(Action::Event { event }),
            Incoming::ServerRequest { id, method, params } => {
                let request_id = id.as_str().map_or_else(|| id.to_string(), str::to_string);
                self.server_requests.insert(request_id.clone(), id);
                self.emit(Action::ServerRequest {
                    request_id,
                    method,
                    params,
                });
            }
            Incoming::Response { id, result } => {
                if let Some(pending) = self.pending.remove(&id) {
                    match result {
                        Ok(result) => self.succeed(pending, result).await,
                        Err(error) => self.failed(pending, error).await,
                    }
                }
            }
            Incoming::Unknown => {}
        }
    }

    async fn succeed(&mut self, pending: Pending, result: Value) {
        match pending {
            Pending::Describe => {
                self.ever_connected = true;
                self.attempt = 0;
                self.emit(Action::Connected {
                    backend: protocol::backend(&result, &self.url),
                });
            }
            Pending::Quiet | Pending::Control { .. } => {}
            Pending::ListLive => {
                let live = protocol::session_rows(&result);
                let params = json!({ "scope": "stored", "picker": true, "limit": SESSION_PAGE });
                self.request("session.list", params, Pending::ListStored { live })
                    .await;
            }
            Pending::ListStored { live } => {
                self.emit(Action::SessionsLoaded {
                    sessions: protocol::merge_rows(live, protocol::session_rows(&result)),
                });
            }
            Pending::Create | Pending::Resume { .. } => {
                let created = matches!(pending, Pending::Create);
                let version = protocol::version(&result);
                if !version.is_empty() {
                    self.emit(Action::BackendVersion { version });
                }
                self.emit(Action::SessionOpened {
                    snapshot: protocol::snapshot(&result),
                    created,
                });
            }
            Pending::Submit { input_id } => self.emit(Action::SubmitAccepted { input_id }),
            Pending::Prompt { prompt_id, .. } => self.emit(Action::PromptSettled { prompt_id }),
            Pending::Revision { mut mutation } => {
                mutation.expected_revision =
                    Some(result.get("revision").and_then(Value::as_u64).unwrap_or(0));
                mutation.expected_generation = Some(
                    result
                        .get("execution_generation")
                        .and_then(Value::as_u64)
                        .unwrap_or(0),
                );
                self.mutate(mutation, false).await;
            }
            Pending::Mutate { mutation, .. } => {
                let revision = result.get("revision").and_then(Value::as_u64);
                let title = result
                    .get("title")
                    .and_then(Value::as_str)
                    .map(str::to_string);
                let (session_id, operation) = (mutation.session_id, mutation.operation);
                self.emit(Action::Mutated {
                    session_id,
                    operation,
                    title,
                    revision,
                });
                if let Some((page, tag)) = mutation.reply {
                    self.emit(fetched(page, tag, Ok(result)));
                }
            }
            Pending::Fetch { page, tag } => self.emit(fetched(page, tag, Ok(result))),
            Pending::EventsSince { session_id } => match protocol::replay(&result) {
                Some(events) => self.emit(Action::Replayed { session_id, events }),
                None => self.emit(Action::SnapshotRequired { session_id }),
            },
        }
    }

    async fn failed(&mut self, pending: Pending, error: RpcError) {
        match pending {
            // The refusal carries the fresh revision: retry the compare-and-set once.
            Pending::Mutate {
                mut mutation,
                retried: false,
            } if matches!(
                error.reason.as_str(),
                "revision_conflict" | "stale_generation"
            ) =>
            {
                match error.data.get("revision").and_then(Value::as_u64) {
                    Some(revision) => {
                        mutation.expected_revision = Some(revision);
                        if let Some(generation) = error
                            .data
                            .get("execution_generation")
                            .and_then(Value::as_u64)
                        {
                            mutation.expected_generation = Some(generation);
                        }
                        self.mutate(mutation, true).await;
                    }
                    None => self.fail(
                        Pending::Mutate {
                            mutation,
                            retried: true,
                        },
                        &error,
                    ),
                }
            }
            // A listing the backend lacks is an empty listing, not an error.
            Pending::ListStored { live } if error.code == protocol::METHOD_NOT_FOUND => {
                self.emit(Action::SessionsLoaded { sessions: live });
            }
            pending => self.fail(pending, &error),
        }
    }

    fn fail(&self, pending: Pending, error: &RpcError) {
        let message = error.describe();
        let rpc_failed = |context: &str| Action::RpcFailed {
            context: context.to_string(),
            message: message.clone(),
        };
        self.emit(match pending {
            Pending::Quiet => return,
            Pending::Describe => Action::ConnectFailed {
                message: format!("The gateway refused runtime.describe: {message}"),
                detail: String::new(),
            },
            Pending::ListLive | Pending::ListStored { .. } => rpc_failed("Could not list sessions"),
            Pending::Create => Action::SessionOpenFailed {
                session_id: String::new(),
                message: format!("Could not create a session: {message}"),
            },
            Pending::Resume { session_id } => Action::SessionOpenFailed {
                session_id,
                message: format!("Could not open the session: {message}"),
            },
            Pending::Submit { input_id } => Action::SubmitFailed {
                input_id,
                message: message.clone(),
            },
            Pending::Control { context } | Pending::Prompt { context, .. } => rpc_failed(context),
            Pending::Revision { mutation } | Pending::Mutate { mutation, .. } => {
                match mutation.reply {
                    Some((page, tag)) => fetched(page, tag, Err(FetchError { status: 0, message })),
                    None => rpc_failed(&format!("Could not {} the session", mutation.operation)),
                }
            }
            Pending::Fetch { page, tag } => {
                fetched(page, tag, Err(FetchError { status: 0, message }))
            }
            Pending::EventsSince { session_id } => Action::SnapshotRequired { session_id },
        });
    }
}
