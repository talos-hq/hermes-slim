//! Per-page state and logic. One file per page; the `pages!` table below is the only
//! shared line a new page touches (its view goes in `view/pages/<page>.rs` + `PAGES`).
//!
//! A page owns a `State` (serde, `Default`) and one function:
//! `update(&mut State, PageEvent, &PageEnv) -> Out`. It asks for data by pushing a
//! `Fetch` (REST or gateway RPC) into `Out`; the worker answers with
//! `PageEvent::Fetched { tag, result }` addressed to the same page. Widgets report
//! through `PageEvent::Ui { name, value }`, which each page parses into its own type.

use super::{Command, Notice, Page};
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Something that happened to one page.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum PageEvent {
    /// The page became visible, or the gateway (re)connected while it was.
    Opened,
    /// A widget on the page was used. `name` and `value` are the page's own vocabulary.
    Ui {
        name: String,
        #[serde(default)]
        value: Value,
    },
    /// The answer to a `Fetch` this page issued under `tag`.
    Fetched {
        tag: String,
        result: Result<Value, FetchError>,
    },
}

/// Why a fetch failed. `status` is the HTTP status, or 0 for transport and RPC errors.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct FetchError {
    pub status: u16,
    pub message: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum HttpMethod {
    Get,
    Post,
    Put,
    Patch,
    Delete,
}

/// Where a fetch goes: the gateway's REST API (a fresh `native-http` ticket per
/// request) or a `hermes-gateway-v1` RPC on the open socket.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "via", rename_all = "snake_case")]
pub enum Source {
    Http {
        method: HttpMethod,
        /// Absolute path with query, e.g. `/api/config`.
        path: String,
        #[serde(default)]
        body: Option<Value>,
    },
    Rpc {
        method: String,
        #[serde(default)]
        params: Value,
    },
    /// A revision-fenced `session.mutate`; the worker supplies the fence and retries
    /// once on a conflict. The answer is the mutation's result.
    Mutate {
        session_id: String,
        operation: String,
        #[serde(default)]
        payload: Value,
    },
}

/// One request a page makes. The answer comes back to `page` under `tag`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Fetch {
    pub page: Page,
    pub tag: String,
    pub source: Source,
}

/// Loading / error state for anything a page fetches.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(tag = "state", content = "value", rename_all = "snake_case")]
pub enum Remote<T> {
    #[default]
    Idle,
    Loading,
    Ready(T),
    Failed(String),
}

// The page toolkit: pages are being built in parallel, so not every helper has a
// caller in every build yet.
#[allow(dead_code)]
impl<T> Remote<T> {
    pub fn ready(&self) -> Option<&T> {
        match self {
            Remote::Ready(value) => Some(value),
            _ => None,
        }
    }

    pub fn is_loading(&self) -> bool {
        matches!(self, Remote::Loading)
    }

    /// Settle from a fetch result, parsing the payload with `parse`.
    pub fn settle(
        result: Result<Value, FetchError>,
        parse: impl FnOnce(Value) -> Option<T>,
    ) -> Self {
        match result {
            Ok(value) => parse(value).map_or_else(
                || {
                    Remote::Failed(
                        "The gateway sent an answer this app does not understand.".into(),
                    )
                },
                Remote::Ready,
            ),
            Err(error) => Remote::Failed(error.message),
        }
    }
}

/// What a page may read from the rest of the app.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct PageEnv {
    pub connected: bool,
    /// The open chat session, if any (the model picker applies to it).
    pub session_id: Option<String>,
    /// The gateway's id for the profile this window is attached to (its home path).
    pub profile_id: String,
}

/// `text` as one URL path segment or query value (everything but unreserved bytes escaped).
pub fn encode_segment(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            out.push(char::from(byte));
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// What a page's `update` asks the app to do.
#[derive(Debug, Default, PartialEq)]
pub struct Out {
    pub commands: Vec<Command>,
    pub notice: Option<Notice>,
    /// Leave the page for this one (e.g. back to Chat after picking a model).
    pub navigate: Option<Page>,
    /// The model the footer should show from now on (a switch the page just made).
    pub model: Option<String>,
}

// The page toolkit: pages are being built in parallel, so not every helper has a
// caller in every build yet.
#[allow(dead_code)]
impl Out {
    pub fn fetch(&mut self, page: Page, tag: &str, source: Source) {
        let fetch = Fetch {
            page,
            tag: tag.to_string(),
            source,
        };
        self.commands.push(Command::Fetch { fetch });
    }

    pub fn get(&mut self, page: Page, tag: &str, path: &str) {
        self.http(page, tag, HttpMethod::Get, path, None);
    }

    pub fn http(
        &mut self,
        page: Page,
        tag: &str,
        method: HttpMethod,
        path: &str,
        body: Option<Value>,
    ) {
        let path = path.to_string();
        self.fetch(page, tag, Source::Http { method, path, body });
    }

    pub fn rpc(&mut self, page: Page, tag: &str, method: &str, params: Value) {
        let method = method.to_string();
        self.fetch(page, tag, Source::Rpc { method, params });
    }

    pub fn mutate(
        &mut self,
        page: Page,
        tag: &str,
        session_id: &str,
        operation: &str,
        payload: Value,
    ) {
        let (session_id, operation) = (session_id.to_string(), operation.to_string());
        self.fetch(
            page,
            tag,
            Source::Mutate {
                session_id,
                operation,
                payload,
            },
        );
    }

    pub fn notice(&mut self, text: impl Into<String>, error: bool) {
        self.notice = Some(Notice {
            text: text.into(),
            error,
        });
    }
}

/// The page table: `Page` variant => module. Adding a page is one line here, plus
/// `view/pages/<page>.rs` and its row in `view::pages::PAGES`.
macro_rules! pages {
    ($($variant:ident => $module:ident),* $(,)?) => {
        $(pub mod $module;)*

        /// Every page's state, keyed by module name (so fixtures read `pages.models`).
        #[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
        #[serde(default)]
        pub struct PagesState {
            $(pub $module: $module::State,)*
        }

        pub fn update(pages: &mut PagesState, page: Page, event: PageEvent, env: &PageEnv) -> Out {
            match page {
                $(Page::$variant => $module::update(&mut pages.$module, event, env),)*
                Page::Chat => Out::default(),
            }
        }
    };
}

pages! {
    Settings => settings,
    Models => models,
    Capabilities => capabilities,
    Cron => cron,
    Profiles => profiles,
    Messaging => messaging,
    Memory => memory,
    Logs => logs,
}
