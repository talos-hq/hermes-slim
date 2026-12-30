//! Pure application state: `AppState` + `Action` -> `update` -> `Command`s.
//!
//! No I/O, no clock, no randomness: the view renders only what is in `AppState`, so any
//! screen can be loaded from a fixture JSON (`--fixture`) and every transition is unit
//! tested from recorded gateway event sequences (`tests.rs`).

pub mod pages;

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Top-level surfaces. `view::pages::PAGES` maps each one to its renderer.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Page {
    #[default]
    Chat,
    Settings,
    Models,
    Capabilities,
    Cron,
    Profiles,
    Messaging,
    Memory,
    Logs,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ThemeChoice {
    Dark,
    #[default]
    Light,
}

/// Where the gateway connection stands.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum Connection {
    /// No backend wanted (fixtures that only show a screen).
    #[default]
    Offline,
    Connecting {
        #[serde(default)]
        detail: String,
    },
    Ready,
    /// The socket dropped; the worker is retrying.
    Reconnecting {
        #[serde(default)]
        attempt: u32,
        #[serde(default)]
        reason: String,
    },
    /// Attach failed and nothing is retrying; the boot screen offers Retry.
    Failed {
        message: String,
        #[serde(default)]
        detail: String,
    },
}

impl Connection {
    pub fn is_ready(&self) -> bool {
        matches!(self, Connection::Ready)
    }
}

/// Facts about the attached gateway shown in the status footer.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Backend {
    pub url: String,
    pub profile_id: String,
    pub version: String,
    pub model: String,
    pub provider: String,
    pub cwd: String,
}

/// One sidebar row.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct SessionRow {
    pub session_id: String,
    pub title: String,
    pub preview: String,
    /// Unix seconds; `0.0` when unknown.
    pub last_active_at: f64,
    pub message_count: u64,
    pub running: bool,
    pub pinned: bool,
}

impl SessionRow {
    /// What the sidebar shows: the title, else the first prompt, else a placeholder.
    pub fn label(&self) -> &str {
        if !self.title.trim().is_empty() {
            self.title.trim()
        } else if !self.preview.trim().is_empty() {
            self.preview.trim()
        } else {
            "New session"
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ToolStatus {
    /// The model is still writing the call.
    #[default]
    Generating,
    Running,
    Done,
    Failed,
}

/// One transcript entry, in display order.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Item {
    User {
        text: String,
        /// Sent but not yet admitted by the gateway.
        #[serde(default)]
        pending: bool,
        #[serde(default)]
        input_id: String,
    },
    Assistant {
        text: String,
        #[serde(default)]
        streaming: bool,
    },
    Tool {
        #[serde(default)]
        tool_id: String,
        name: String,
        #[serde(default)]
        context: String,
        #[serde(default)]
        status: ToolStatus,
        #[serde(default)]
        duration_s: Option<f64>,
    },
    Notice {
        text: String,
        #[serde(default)]
        error: bool,
    },
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ApprovalPrompt {
    pub prompt_id: String,
    pub execution_generation: u64,
    pub command: String,
    pub description: String,
    pub choices: Vec<String>,
    /// Set when it arrived as a server->client JSON-RPC request (older form).
    pub request_id: Option<String>,
    /// A response is on the wire.
    pub answering: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ClarifyPrompt {
    pub prompt_id: String,
    pub execution_generation: u64,
    pub question: String,
    pub choices: Vec<String>,
    pub draft: String,
    pub request_id: Option<String>,
    pub answering: bool,
}

/// A `sudo`/`secret` server request. The typed value never enters `AppState`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct SecretPrompt {
    pub request_id: String,
    pub method: String,
    pub prompt: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Usage {
    pub total_tokens: u64,
    pub context_used: u64,
    pub context_max: u64,
}

/// The session shown in the main area.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ActiveSession {
    pub session_id: String,
    pub title: String,
    pub model: String,
    pub cwd: String,
    pub revision: u64,
    pub execution_generation: u64,
    pub replay_epoch: String,
    pub last_seq: u64,
    /// A turn is executing.
    pub running: bool,
    /// `session.resume` is in flight; the transcript is not loaded yet.
    pub loading: bool,
    /// An interrupt was sent for the running turn.
    pub stopping: bool,
    /// Transient "thinking" status text from `thinking.delta`.
    pub activity: String,
    pub items: Vec<Item>,
    pub approval: Option<ApprovalPrompt>,
    pub clarify: Option<ClarifyPrompt>,
    pub secret: Option<SecretPrompt>,
    pub usage: Usage,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct RenameDraft {
    pub session_id: String,
    pub title: String,
}

/// A one-line message above the composer (errors from RPCs, mostly).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Notice {
    pub text: String,
    pub error: bool,
}

/// Everything the view shows.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct AppState {
    /// Per-page state (`model/pages/<page>.rs`).
    pub pages: pages::PagesState,
    /// Unix seconds. Fixtures supply it so snapshots carry no wall-clock text.
    pub now: f64,
    pub theme: ThemeChoice,
    pub profile: String,
    pub connection: Connection,
    pub backend: Backend,
    pub page: Page,
    pub sessions: Vec<SessionRow>,
    pub sessions_loaded: bool,
    /// The sidebar search box is open (it owns keyboard focus while it is).
    pub search_open: bool,
    pub session_filter: String,
    pub active: Option<ActiveSession>,
    pub composer: String,
    pub rename: Option<RenameDraft>,
    /// Session id awaiting delete confirmation.
    pub confirm_delete: Option<String>,
    pub notice: Option<Notice>,
    /// Keep the transcript pinned to its end while a turn streams.
    pub follow_tail: bool,
    /// Bumped whenever the transcript should jump to its end once.
    pub scroll_epoch: u64,
    /// A prompt typed on the landing page, sent once `session.create` answers.
    pub pending_first_prompt: Option<String>,
    /// Seed + counter for request/input ids; the app seeds it at startup.
    pub id_seed: u64,
    pub id_counter: u64,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            pages: pages::PagesState::default(),
            now: 0.0,
            theme: ThemeChoice::Light,
            profile: String::new(),
            connection: Connection::Offline,
            backend: Backend::default(),
            page: Page::Chat,
            sessions: Vec::new(),
            sessions_loaded: false,
            search_open: false,
            session_filter: String::new(),
            active: None,
            composer: String::new(),
            rename: None,
            confirm_delete: None,
            notice: None,
            follow_tail: true,
            scroll_epoch: 0,
            pending_first_prompt: None,
            id_seed: 0,
            id_counter: 0,
        }
    }
}

/// A full session snapshot from `session.create` / `session.resume`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Snapshot {
    pub session_id: String,
    pub title: String,
    pub model: String,
    pub cwd: String,
    pub revision: u64,
    pub execution_generation: u64,
    pub replay_epoch: String,
    pub last_sequence: u64,
    pub running: bool,
    pub items: Vec<Item>,
    pub approval: Option<ApprovalPrompt>,
    pub clarify: Option<ClarifyPrompt>,
}

/// One gateway `event` notification, already split out of its envelope.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct GatewayEvent {
    #[serde(rename = "type")]
    pub kind: String,
    pub session_id: String,
    pub seq: Option<u64>,
    pub replay_epoch: Option<String>,
    pub execution_generation: Option<u64>,
    pub payload: Value,
}

/// Everything that can change `AppState`: user intent and gateway results.
// Actions are short-lived values moved once through a channel; boxing the snapshot
// would only add an allocation per session open.
#[allow(clippy::large_enum_variant)]
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
pub enum Action {
    /// An event for one page; `model::pages` routes it to that page's `update`.
    Page {
        page: Page,
        #[serde(flatten)]
        event: pages::PageEvent,
    },
    // ---- user intent ----
    Navigate {
        page: Page,
    },
    NewSession,
    SelectSession {
        session_id: String,
    },
    ComposerEdited {
        text: String,
    },
    Submit,
    Stop,
    ApprovalChoice {
        choice: String,
    },
    ClarifyDraft {
        text: String,
    },
    ClarifyAnswer {
        answer: String,
    },
    /// `value: None` cancels the prompt.
    SecretAnswer {
        value: Option<String>,
    },
    OpenSearch,
    CloseSearch,
    FilterEdited {
        text: String,
    },
    BeginRename {
        session_id: String,
    },
    RenameEdited {
        title: String,
    },
    CommitRename,
    CancelRename,
    RequestDelete {
        session_id: String,
    },
    ConfirmDelete,
    CancelDelete,
    RetryConnect,
    ToggleTheme,
    /// A link clicked in the transcript.
    OpenLink {
        url: String,
    },
    /// The platform opener refused a link.
    LinkFailed {
        url: String,
        message: String,
    },
    DismissNotice,
    ScrolledUp,
    JumpToLatest,
    Tick {
        now: f64,
    },

    // ---- gateway results ----
    Connecting {
        detail: String,
    },
    Connected {
        backend: Backend,
    },
    ConnectFailed {
        message: String,
        detail: String,
    },
    BackendVersion {
        version: String,
    },
    Disconnected {
        reason: String,
        attempt: u32,
    },
    SessionsLoaded {
        sessions: Vec<SessionRow>,
    },
    SessionOpened {
        snapshot: Snapshot,
        created: bool,
    },
    SessionOpenFailed {
        session_id: String,
        message: String,
    },
    SubmitAccepted {
        input_id: String,
    },
    SubmitFailed {
        input_id: String,
        message: String,
    },
    Event {
        event: GatewayEvent,
    },
    /// Replayed events from `session.events.since`.
    Replayed {
        session_id: String,
        events: Vec<GatewayEvent>,
    },
    /// Replay cannot cover the gap: take a fresh snapshot.
    SnapshotRequired {
        session_id: String,
    },
    Mutated {
        session_id: String,
        operation: String,
        title: Option<String>,
        revision: Option<u64>,
    },
    /// Any other failed RPC, already phrased for the user.
    RpcFailed {
        context: String,
        message: String,
    },
    PromptSettled {
        prompt_id: String,
    },
    ServerRequest {
        request_id: String,
        method: String,
        params: Value,
    },
}

/// Side effects `update` asks the gateway worker for.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
pub enum Command {
    Connect,
    /// Hand a checked `http`, `https` or `mailto` URI to the platform's opener.
    OpenUri {
        uri: String,
    },
    ListSessions,
    CreateSession {
        request_id: String,
    },
    ResumeSession {
        session_id: String,
    },
    Submit {
        session_id: String,
        input_id: String,
        text: String,
    },
    Interrupt {
        session_id: String,
        execution_generation: u64,
    },
    ApprovalRespond {
        session_id: String,
        execution_generation: u64,
        prompt_id: String,
        choice: String,
    },
    ClarifyRespond {
        session_id: String,
        execution_generation: u64,
        prompt_id: String,
        answer: String,
    },
    Mutate {
        session_id: String,
        request_id: String,
        /// `None`: the worker reads the current revision first.
        expected_revision: Option<u64>,
        /// Required by the gateway for `delete`; `None` otherwise.
        expected_generation: Option<u64>,
        operation: String,
        payload: Value,
    },
    EventsSince {
        session_id: String,
        last_sequence: u64,
        replay_epoch: String,
    },
    /// A page's data request (REST or RPC); answered with `Action::Page { Fetched }`.
    Fetch {
        fetch: pages::Fetch,
    },
    /// Answer a server->client request: `Ok(result)` or `Err((code, message))`.
    RespondServerRequest {
        request_id: String,
        result: Result<Value, (i64, String)>,
    },
}

impl AppState {
    /// A UUID-shaped id that is unique per process (`id_seed`) and deterministic in tests.
    pub fn next_id(&mut self) -> String {
        self.id_counter += 1;
        let (seed, n) = (self.id_seed, self.id_counter);
        format!(
            "{:08x}-{:04x}-4{:03x}-8{:03x}-{:012x}",
            (seed >> 32) as u32,
            (seed >> 16) as u16,
            seed & 0xfff,
            (n >> 48) & 0xfff,
            n & 0xffff_ffff_ffff
        )
    }

    /// Sessions matching the sidebar filter, pinned first, newest first.
    pub fn visible_sessions(&self) -> Vec<&SessionRow> {
        let needle = self.session_filter.trim().to_lowercase();
        let mut rows: Vec<&SessionRow> = self
            .sessions
            .iter()
            .filter(|row| needle.is_empty() || row.label().to_lowercase().contains(&needle))
            .collect();
        rows.sort_by(|a, b| {
            b.pinned
                .cmp(&a.pinned)
                .then(b.last_active_at.total_cmp(&a.last_active_at))
        });
        rows
    }

    pub fn active_id(&self) -> Option<&str> {
        self.active.as_ref().map(|s| s.session_id.as_str())
    }

    /// The composer accepts a prompt: connected, nothing blocking, text present.
    pub fn can_submit(&self) -> bool {
        self.connection.is_ready()
            && !self.composer.trim().is_empty()
            && self.pending_first_prompt.is_none()
            && self.active.as_ref().is_none_or(|s| !s.loading)
    }

    fn notify(&mut self, text: impl Into<String>, error: bool) {
        self.notice = Some(Notice {
            text: text.into(),
            error,
        });
    }

    fn jump_to_end(&mut self) {
        self.follow_tail = true;
        self.scroll_epoch += 1;
    }

    fn row_mut(&mut self, session_id: &str) -> Option<&mut SessionRow> {
        self.sessions
            .iter_mut()
            .find(|row| row.session_id == session_id)
    }
}

/// Apply `action`; returns the side effects to run.
pub fn update(state: &mut AppState, action: Action) -> Vec<Command> {
    let mut out = Vec::new();
    match action {
        Action::Navigate { page } => {
            if state.page != page {
                // A notice belongs to the page that raised it.
                state.notice = None;
            }
            state.page = page;
            page_event(state, page, pages::PageEvent::Opened, &mut out);
        }
        Action::Page { page, event } => page_event(state, page, event, &mut out),
        Action::OpenLink { url } => {
            // Transcript text is untrusted: only web and mail links leave the app.
            let allowed = ["https://", "http://", "mailto:"]
                .iter()
                .any(|scheme| url.starts_with(scheme));
            if allowed && !url.chars().any(char::is_control) {
                state.notify(format!("Opening {url}"), false);
                out.push(Command::OpenUri { uri: url });
            } else {
                state.notify(
                    format!("Link not opened (only web and mail links are): {url}"),
                    true,
                );
            }
        }
        Action::LinkFailed { url, message } => {
            state.notify(format!("Could not open {url}: {message}"), true);
        }
        Action::NewSession => {
            if state.page != Page::Chat {
                state.notice = None;
            }
            state.page = Page::Chat;
            state.active = None;
            state.pending_first_prompt = None;
            state.rename = None;
            state.confirm_delete = None;
        }
        Action::SelectSession { session_id } => {
            if state.page != Page::Chat {
                state.notice = None;
            }
            state.page = Page::Chat;
            state.rename = None;
            state.confirm_delete = None;
            if state.active_id() != Some(session_id.as_str()) {
                let title = state
                    .row_mut(&session_id)
                    .map(|row| row.label().to_string())
                    .unwrap_or_default();
                state.active = Some(ActiveSession {
                    session_id: session_id.clone(),
                    title,
                    loading: true,
                    ..ActiveSession::default()
                });
                state.pending_first_prompt = None;
                out.push(Command::ResumeSession { session_id });
            }
        }
        Action::ComposerEdited { text } => state.composer = text,
        Action::Submit => submit(state, &mut out),
        Action::Stop => {
            if let Some(session) = state.active.as_mut().filter(|s| s.running && !s.stopping) {
                session.stopping = true;
                out.push(Command::Interrupt {
                    session_id: session.session_id.clone(),
                    execution_generation: session.execution_generation,
                });
            }
        }
        Action::ApprovalChoice { choice } => {
            if let Some(session) = state.active.as_mut() {
                if let Some(prompt) = session.approval.as_mut().filter(|p| !p.answering) {
                    prompt.answering = true;
                    out.push(match &prompt.request_id {
                        Some(id) => Command::RespondServerRequest {
                            request_id: id.clone(),
                            result: Ok(serde_json::json!({ "choice": choice })),
                        },
                        None => Command::ApprovalRespond {
                            session_id: session.session_id.clone(),
                            execution_generation: prompt.execution_generation,
                            prompt_id: prompt.prompt_id.clone(),
                            choice,
                        },
                    });
                }
            }
        }
        Action::ClarifyDraft { text } => {
            if let Some(prompt) = state.active.as_mut().and_then(|s| s.clarify.as_mut()) {
                prompt.draft = text;
            }
        }
        Action::ClarifyAnswer { answer } => {
            if let Some(session) = state.active.as_mut() {
                if let Some(prompt) = session.clarify.as_mut().filter(|p| !p.answering) {
                    if !answer.trim().is_empty() {
                        prompt.answering = true;
                        out.push(match &prompt.request_id {
                            Some(id) => Command::RespondServerRequest {
                                request_id: id.clone(),
                                result: Ok(serde_json::json!({ "answer": answer })),
                            },
                            None => Command::ClarifyRespond {
                                session_id: session.session_id.clone(),
                                execution_generation: prompt.execution_generation,
                                prompt_id: prompt.prompt_id.clone(),
                                answer,
                            },
                        });
                    }
                }
            }
        }
        Action::SecretAnswer { value } => {
            if value.as_deref() == Some("")
                && state
                    .active
                    .as_ref()
                    .and_then(|s| s.secret.as_ref())
                    .is_some_and(|p| p.method == "secret")
            {
                return out;
            }
            if let Some(prompt) = state.active.as_mut().and_then(|s| s.secret.take()) {
                out.push(Command::RespondServerRequest {
                    request_id: prompt.request_id,
                    result: match value {
                        Some(value) => Ok(serde_json::json!({ "value": value })),
                        None => Err((-32000, "cancelled by the user".into())),
                    },
                });
            }
        }
        Action::OpenSearch => state.search_open = true,
        Action::CloseSearch => {
            state.search_open = false;
            state.session_filter.clear();
        }
        Action::FilterEdited { text } => state.session_filter = text,
        Action::BeginRename { session_id } => {
            let title = state
                .row_mut(&session_id)
                .map(|row| row.title.clone())
                .unwrap_or_default();
            let title = match state.active.as_ref().filter(|s| s.session_id == session_id) {
                Some(active) if title.is_empty() => active.title.clone(),
                _ => title,
            };
            state.confirm_delete = None;
            state.rename = Some(RenameDraft { session_id, title });
        }
        Action::RenameEdited { title } => {
            if let Some(draft) = state.rename.as_mut() {
                draft.title = title;
            }
        }
        Action::CommitRename => {
            if let Some(draft) = state.rename.take() {
                let title = draft.title.trim().to_string();
                if !title.is_empty() {
                    let request_id = state.next_id();
                    let expected_revision = state
                        .active
                        .as_ref()
                        .filter(|s| s.session_id == draft.session_id)
                        .map(|s| s.revision);
                    out.push(Command::Mutate {
                        session_id: draft.session_id,
                        request_id,
                        expected_revision,
                        expected_generation: None,
                        operation: "rename".into(),
                        payload: serde_json::json!({ "title": title }),
                    });
                }
            }
        }
        Action::CancelRename => state.rename = None,
        Action::RequestDelete { session_id } => {
            state.rename = None;
            state.confirm_delete = Some(session_id);
        }
        Action::ConfirmDelete => {
            if let Some(session_id) = state.confirm_delete.take() {
                let request_id = state.next_id();
                let known = state
                    .active
                    .as_ref()
                    .filter(|s| s.session_id == session_id && !s.loading);
                let (expected_revision, expected_generation) = (
                    known.map(|s| s.revision),
                    known.map(|s| s.execution_generation),
                );
                out.push(Command::Mutate {
                    session_id,
                    request_id,
                    expected_revision,
                    expected_generation,
                    operation: "delete".into(),
                    payload: serde_json::json!({}),
                });
            }
        }
        Action::CancelDelete => state.confirm_delete = None,
        Action::RetryConnect => {
            if matches!(
                state.connection,
                Connection::Failed { .. } | Connection::Offline
            ) {
                state.connection = Connection::Connecting {
                    detail: String::new(),
                };
                out.push(Command::Connect);
            }
        }
        Action::ToggleTheme => {
            state.theme = match state.theme {
                ThemeChoice::Dark => ThemeChoice::Light,
                ThemeChoice::Light => ThemeChoice::Dark,
            };
        }
        Action::DismissNotice => state.notice = None,
        Action::ScrolledUp => state.follow_tail = false,
        Action::JumpToLatest => state.jump_to_end(),
        Action::Tick { now } => state.now = now,

        Action::Connecting { detail } => {
            if !matches!(state.connection, Connection::Reconnecting { .. }) {
                state.connection = Connection::Connecting { detail };
            }
        }
        Action::Connected { backend } => connected(state, backend, &mut out),
        Action::BackendVersion { version } => state.backend.version = version,
        Action::ConnectFailed { message, detail } => {
            state.connection = Connection::Failed { message, detail };
        }
        Action::Disconnected { reason, attempt } => {
            state.connection = Connection::Reconnecting { attempt, reason };
        }
        Action::SessionsLoaded { sessions } => {
            state.sessions = sessions;
            state.sessions_loaded = true;
        }
        Action::SessionOpened { snapshot, created } => {
            session_opened(state, snapshot, created, &mut out)
        }
        Action::SessionOpenFailed {
            session_id,
            message,
        } => {
            if state.active_id() == Some(session_id.as_str())
                || (session_id.is_empty() && state.pending_first_prompt.is_some())
            {
                if let Some(text) = state.pending_first_prompt.take() {
                    state.composer = text;
                }
                state.active = None;
            }
            state.notify(message, true);
        }
        Action::SubmitAccepted { input_id } => {
            if let Some(session) = state.active.as_mut() {
                for item in &mut session.items {
                    if let Item::User {
                        pending,
                        input_id: id,
                        ..
                    } = item
                    {
                        if *id == input_id {
                            *pending = false;
                        }
                    }
                }
            }
        }
        Action::SubmitFailed { input_id, message } => {
            if let Some(session) = state.active.as_mut() {
                // The prompt never reached the agent: give the text back to the composer.
                let failed = session.items.iter().position(
                    |item| matches!(item, Item::User { input_id: id, .. } if *id == input_id),
                );
                if let Some(index) = failed {
                    if let Item::User { text, .. } = session.items.remove(index) {
                        if state.composer.trim().is_empty() {
                            state.composer = text;
                        }
                    }
                }
            }
            state.notify(format!("Could not send: {message}"), true);
        }
        Action::Event { event } => apply_event(state, event, &mut out),
        Action::Replayed { session_id, events } => {
            if state.active_id() == Some(session_id.as_str()) {
                for event in events {
                    apply_event(state, event, &mut out);
                }
            }
        }
        Action::SnapshotRequired { session_id } => {
            if state.active_id() == Some(session_id.as_str()) {
                out.push(Command::ResumeSession { session_id });
            }
        }
        Action::Mutated {
            session_id,
            operation,
            title,
            revision,
        } => {
            mutated(state, &session_id, &operation, title, revision);
        }
        Action::RpcFailed { context, message } => {
            if let Some(session) = state.active.as_mut() {
                // A refused control must not leave its button latched.
                session.stopping = false;
                if let Some(prompt) = session.approval.as_mut() {
                    prompt.answering = false;
                }
                if let Some(prompt) = session.clarify.as_mut() {
                    prompt.answering = false;
                }
            }
            state.notify(format!("{context}: {message}"), true);
        }
        Action::PromptSettled { prompt_id } => {
            if let Some(session) = state.active.as_mut() {
                settle_prompt(session, &prompt_id);
            }
        }
        Action::ServerRequest {
            request_id,
            method,
            params,
        } => {
            server_request(state, request_id, &method, &params, &mut out);
        }
    }
    out
}

fn submit(state: &mut AppState, out: &mut Vec<Command>) {
    if !state.can_submit() {
        return;
    }
    let text = state.composer.trim().to_string();
    state.composer.clear();
    state.notice = None;
    state.page = Page::Chat;
    match state.active.as_ref().map(|s| s.session_id.clone()) {
        Some(session_id) => {
            let input_id = state.next_id();
            if let Some(session) = state.active.as_mut() {
                session.items.push(Item::User {
                    text: text.clone(),
                    pending: true,
                    input_id: input_id.clone(),
                });
            }
            out.push(Command::Submit {
                session_id,
                input_id,
                text,
            });
        }
        None => {
            // Sessions are created lazily, by the first prompt (as the Electron app does).
            let request_id = state.next_id();
            state.pending_first_prompt = Some(text);
            out.push(Command::CreateSession { request_id });
        }
    }
    state.jump_to_end();
}

/// Route `event` to `page` and apply what its `update` asks for.
fn page_event(state: &mut AppState, page: Page, event: pages::PageEvent, out: &mut Vec<Command>) {
    let env = pages::PageEnv {
        connected: state.connection.is_ready(),
        session_id: state.active_id().map(str::to_string),
        profile_id: state.backend.profile_id.clone(),
    };
    let result = pages::update(&mut state.pages, page, event, &env);
    out.extend(result.commands);
    if result.notice.is_some() {
        state.notice = result.notice;
    }
    if let Some(next) = result.navigate {
        state.page = next;
    }
    if let Some(model) = result.model {
        state.backend.model = model;
    }
}

fn connected(state: &mut AppState, backend: Backend, out: &mut Vec<Command>) {
    let reconnect = matches!(state.connection, Connection::Reconnecting { .. });
    state.connection = Connection::Ready;
    state.backend = backend;
    out.push(Command::ListSessions);
    page_event(state, state.page, pages::PageEvent::Opened, out);
    if let Some(session) = state.active.as_mut() {
        if reconnect && !session.loading && !session.replay_epoch.is_empty() {
            out.push(Command::EventsSince {
                session_id: session.session_id.clone(),
                last_sequence: session.last_seq,
                replay_epoch: session.replay_epoch.clone(),
            });
        } else {
            session.loading = true;
            out.push(Command::ResumeSession {
                session_id: session.session_id.clone(),
            });
        }
    }
}

fn session_opened(state: &mut AppState, snapshot: Snapshot, created: bool, out: &mut Vec<Command>) {
    let expected = state.active_id() == Some(snapshot.session_id.as_str());
    if !(expected || (created && state.active.is_none() && state.pending_first_prompt.is_some())) {
        return; // the user moved on while it loaded
    }
    let mut session = ActiveSession {
        session_id: snapshot.session_id.clone(),
        title: snapshot.title,
        model: snapshot.model,
        cwd: snapshot.cwd,
        revision: snapshot.revision,
        execution_generation: snapshot.execution_generation,
        replay_epoch: snapshot.replay_epoch,
        last_seq: snapshot.last_sequence,
        running: snapshot.running,
        items: snapshot.items,
        approval: snapshot.approval,
        clarify: snapshot.clarify,
        ..ActiveSession::default()
    };
    if session.title.is_empty() {
        if let Some(row) = state.row_mut(&session.session_id) {
            session.title = row.title.clone();
        }
    }
    if !session.model.is_empty() {
        state.backend.model.clone_from(&session.model);
    }
    if !session.cwd.is_empty() {
        state.backend.cwd.clone_from(&session.cwd);
    }
    if created {
        if let Some(text) = state.pending_first_prompt.take() {
            let input_id = state.next_id();
            session.items.push(Item::User {
                text: text.clone(),
                pending: true,
                input_id: input_id.clone(),
            });
            out.push(Command::Submit {
                session_id: session.session_id.clone(),
                input_id,
                text: text.clone(),
            });
            if !state
                .sessions
                .iter()
                .any(|row| row.session_id == session.session_id)
            {
                state.sessions.push(SessionRow {
                    session_id: session.session_id.clone(),
                    preview: text,
                    last_active_at: state.now,
                    ..SessionRow::default()
                });
            }
        }
    }
    state.active = Some(session);
    state.jump_to_end();
}

fn mutated(
    state: &mut AppState,
    session_id: &str,
    operation: &str,
    title: Option<String>,
    revision: Option<u64>,
) {
    if operation == "delete" {
        state.sessions.retain(|row| row.session_id != session_id);
        if state.active_id() == Some(session_id) {
            state.active = None;
        }
        return;
    }
    if let Some(session) = state.active.as_mut().filter(|s| s.session_id == session_id) {
        if let Some(revision) = revision {
            session.revision = session.revision.max(revision);
        }
        if let Some(title) = &title {
            session.title.clone_from(title);
        }
    }
    if let (Some(row), Some(title)) = (state.row_mut(session_id), title) {
        row.title = title;
    }
}

fn settle_prompt(session: &mut ActiveSession, prompt_id: &str) {
    if session
        .approval
        .as_ref()
        .is_some_and(|p| p.prompt_id == prompt_id)
    {
        session.approval = None;
    }
    if session
        .clarify
        .as_ref()
        .is_some_and(|p| p.prompt_id == prompt_id)
    {
        session.clarify = None;
    }
}

fn text_of(payload: &Value, key: &str) -> String {
    payload
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_string()
}

fn strings_of(payload: &Value, key: &str) -> Vec<String> {
    payload
        .get(key)
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

/// Build the approval card from an `approval.request` payload (event or server request).
pub fn approval_from(
    payload: &Value,
    generation: u64,
    request_id: Option<String>,
) -> ApprovalPrompt {
    let mut choices = strings_of(payload, "choices");
    if choices.is_empty() {
        choices = vec!["once".into(), "deny".into()];
    }
    ApprovalPrompt {
        prompt_id: text_of(payload, "prompt_id"),
        execution_generation: payload
            .get("execution_generation")
            .and_then(Value::as_u64)
            .unwrap_or(generation),
        command: text_of(payload, "command"),
        description: text_of(payload, "description"),
        choices,
        request_id,
        answering: false,
    }
}

/// Build the clarify card from a `clarify.request` payload (event or server request).
pub fn clarify_from(payload: &Value, generation: u64, request_id: Option<String>) -> ClarifyPrompt {
    // `clarify-batch-v1` gateways send `questions: [{question, choices}]`; older ones one question.
    let first = payload
        .get("questions")
        .and_then(Value::as_array)
        .and_then(|q| q.first());
    let source = first.unwrap_or(payload);
    let mut question = text_of(source, "question");
    if question.is_empty() {
        question = text_of(source, "prompt");
    }
    ClarifyPrompt {
        prompt_id: text_of(payload, "prompt_id"),
        execution_generation: payload
            .get("execution_generation")
            .and_then(Value::as_u64)
            .unwrap_or(generation),
        question,
        choices: strings_of(source, "choices"),
        draft: String::new(),
        request_id,
        answering: false,
    }
}

fn server_request(
    state: &mut AppState,
    request_id: String,
    method: &str,
    params: &Value,
    out: &mut Vec<Command>,
) {
    let unsupported = |out: &mut Vec<Command>, request_id: String| {
        out.push(Command::RespondServerRequest {
            request_id,
            result: Err((-32601, format!("{method} is not supported by this client"))),
        });
    };
    let target = text_of(params, "session_id");
    let Some(session) = state
        .active
        .as_mut()
        .filter(|s| target.is_empty() || s.session_id == target)
    else {
        return unsupported(out, request_id);
    };
    let generation = session.execution_generation;
    match method {
        "approval" | "approval.request" => {
            session.approval = Some(approval_from(params, generation, Some(request_id)))
        }
        "clarify" | "clarify.request" => {
            session.clarify = Some(clarify_from(params, generation, Some(request_id)))
        }
        "sudo" | "secret" => {
            let mut prompt = text_of(params, "prompt");
            if prompt.is_empty() {
                prompt = if method == "sudo" {
                    "Password for sudo".into()
                } else {
                    "Enter the secret".into()
                };
            }
            session.secret = Some(SecretPrompt {
                request_id,
                method: method.into(),
                prompt,
            });
        }
        _ => unsupported(out, request_id),
    }
}

/// Close the streaming assistant segment, if one is open.
fn end_segment(session: &mut ActiveSession) {
    for item in &mut session.items {
        if let Item::Assistant { streaming, .. } = item {
            *streaming = false;
        }
    }
    session
        .items
        .retain(|item| !matches!(item, Item::Assistant { text, .. } if text.trim().is_empty()));
}

fn append_text(session: &mut ActiveSession, delta: &str) {
    if delta.is_empty() {
        return;
    }
    if let Some(Item::Assistant {
        text,
        streaming: true,
    }) = session.items.last_mut()
    {
        text.push_str(delta);
    } else {
        session.items.push(Item::Assistant {
            text: delta.to_string(),
            streaming: true,
        });
    }
}

fn finish_turn(session: &mut ActiveSession) {
    end_segment(session);
    session.running = false;
    session.stopping = false;
    session.activity.clear();
    for item in &mut session.items {
        if let Item::Tool { status, .. } = item {
            if matches!(status, ToolStatus::Generating | ToolStatus::Running) {
                *status = ToolStatus::Failed;
            }
        }
    }
}

fn apply_event(state: &mut AppState, event: GatewayEvent, out: &mut Vec<Command>) {
    let payload = &event.payload;
    if event.kind == "sessions.changed" {
        out.push(Command::ListSessions);
        return;
    }
    if event.kind == "session.updated" {
        let session_id = match text_of(payload, "session_id") {
            id if id.is_empty() => event.session_id.clone(),
            id => id,
        };
        let title = payload
            .get("title")
            .and_then(Value::as_str)
            .map(str::to_string);
        let operation = text_of(payload, "operation");
        mutated(
            state,
            &session_id,
            &operation,
            title,
            payload.get("revision").and_then(Value::as_u64),
        );
    }
    let Some(session) = state
        .active
        .as_mut()
        .filter(|s| s.session_id == event.session_id)
    else {
        if matches!(event.kind.as_str(), "message.start" | "message.complete") {
            if let Some(row) = state.row_mut(&event.session_id) {
                row.running = event.kind == "message.start";
            }
        }
        return;
    };
    if let Some(seq) = event.seq {
        let same_epoch = event
            .replay_epoch
            .as_deref()
            .is_none_or(|epoch| epoch == session.replay_epoch);
        if same_epoch && seq <= session.last_seq {
            return; // already applied (a replay overlapping live delivery)
        }
        if let Some(epoch) = event.replay_epoch.as_ref().filter(|_| !same_epoch) {
            session.replay_epoch.clone_from(epoch);
        }
        session.last_seq = seq;
    }
    if let Some(generation) = event.execution_generation {
        session.execution_generation = session.execution_generation.max(generation);
    }
    let mut jump = false;
    match event.kind.as_str() {
        "message.start" => {
            session.running = true;
            session.stopping = false;
            for item in &mut session.items {
                if let Item::User { pending, .. } = item {
                    *pending = false;
                }
            }
        }
        "message.delta" => append_text(session, &text_of(payload, "text")),
        "message.interim" => {
            end_segment(session);
            let text = text_of(payload, "text");
            if !text.trim().is_empty() {
                session.items.push(Item::Assistant {
                    text,
                    streaming: false,
                });
            }
        }
        "thinking.delta" | "reasoning.delta" => {
            let text = text_of(payload, "text");
            if event.kind == "thinking.delta" {
                session.activity = text;
            }
        }
        "tool.generating" => {
            end_segment(session);
            session.items.push(Item::Tool {
                tool_id: String::new(),
                name: text_of(payload, "name"),
                context: String::new(),
                status: ToolStatus::Generating,
                duration_s: None,
            });
        }
        "tool.start" => {
            end_segment(session);
            let (id, name, context) = (
                text_of(payload, "tool_id"),
                text_of(payload, "name"),
                text_of(payload, "context"),
            );
            let placeholder = session.items.iter_mut().rev().find(|item| {
                matches!(item, Item::Tool { tool_id, name: n, status: ToolStatus::Generating, .. } if tool_id.is_empty() && *n == name)
            });
            match placeholder {
                Some(Item::Tool {
                    tool_id,
                    context: c,
                    status,
                    ..
                }) => {
                    *tool_id = id;
                    *c = context;
                    *status = ToolStatus::Running;
                }
                _ => session.items.push(Item::Tool {
                    tool_id: id,
                    name,
                    context,
                    status: ToolStatus::Running,
                    duration_s: None,
                }),
            }
        }
        "tool.complete" => {
            let id = text_of(payload, "tool_id");
            let failed = payload
                .get("is_error")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let done = if failed {
                ToolStatus::Failed
            } else {
                ToolStatus::Done
            };
            let duration = payload.get("duration_s").and_then(Value::as_f64);
            let found = session
                .items
                .iter_mut()
                .rev()
                .find(|item| matches!(item, Item::Tool { tool_id, .. } if *tool_id == id));
            match found {
                Some(Item::Tool {
                    status, duration_s, ..
                }) => {
                    *status = done;
                    *duration_s = duration;
                }
                _ => session.items.push(Item::Tool {
                    tool_id: id,
                    name: text_of(payload, "name"),
                    context: text_of(payload, "context"),
                    status: done,
                    duration_s: duration,
                }),
            }
        }
        "message.complete" => {
            let text = text_of(payload, "text");
            match session.items.last_mut() {
                // The final text is authoritative for the open segment.
                Some(Item::Assistant {
                    text: shown,
                    streaming: true,
                }) if !text.is_empty() => *shown = text,
                Some(Item::Assistant { .. }) => {}
                _ if !text.trim().is_empty() => session.items.push(Item::Assistant {
                    text,
                    streaming: false,
                }),
                _ => {}
            }
            finish_turn(session);
            session.approval = None;
            session.clarify = None;
            let error = match payload.get("error") {
                Some(Value::String(message)) => message.clone(),
                Some(Value::Object(map)) => map
                    .get("message")
                    .and_then(Value::as_str)
                    .unwrap_or("the turn failed")
                    .to_string(),
                _ => String::new(),
            };
            let status = text_of(payload, "status");
            if !error.is_empty() {
                session.items.push(Item::Notice {
                    text: error,
                    error: true,
                });
            } else if status == "interrupted" || status == "cancelled" {
                session.items.push(Item::Notice {
                    text: "Stopped.".into(),
                    error: false,
                });
            }
            jump = true;
        }
        "error" => {
            let message = text_of(payload, "message");
            if !message.is_empty() {
                session.items.push(Item::Notice {
                    text: message,
                    error: true,
                });
            }
        }
        "approval.request" => {
            session.approval = Some(approval_from(payload, session.execution_generation, None));
            jump = true;
        }
        "clarify.request" => {
            session.clarify = Some(clarify_from(payload, session.execution_generation, None));
            jump = true;
        }
        "approval.settled" | "clarify.settled" => {
            settle_prompt(session, &text_of(payload, "prompt_id"))
        }
        "session.info" => {
            if let Some(running) = payload.get("running").and_then(Value::as_bool) {
                if session.running && !running {
                    finish_turn(session);
                }
                session.running = running;
            }
            if let Some(revision) = payload.get("revision").and_then(Value::as_u64) {
                session.revision = session.revision.max(revision);
            }
            if let Some(title) = payload
                .get("title")
                .and_then(Value::as_str)
                .filter(|t| !t.is_empty())
            {
                session.title = title.to_string();
            }
            if let Some(model) = payload
                .get("model")
                .and_then(Value::as_str)
                .filter(|m| !m.is_empty())
            {
                session.model = model.to_string();
            }
        }
        "session.usage" => {
            let usage = payload.get("usage").unwrap_or(&Value::Null);
            let read = |key: &str| usage.get(key).and_then(Value::as_u64).unwrap_or(0);
            session.usage = Usage {
                total_tokens: read("total"),
                context_used: read("context_used"),
                context_max: read("context_max"),
            };
        }
        "session.replay_gap" => out.push(Command::ResumeSession {
            session_id: session.session_id.clone(),
        }),
        _ => {}
    }
    let (session_id, title, running) = (
        session.session_id.clone(),
        session.title.clone(),
        session.running,
    );
    if let Some(row) = state.row_mut(&session_id) {
        row.running = running;
        if !title.is_empty() {
            row.title = title;
        }
    }
    if jump && state.follow_tail {
        state.scroll_epoch += 1;
    }
}
