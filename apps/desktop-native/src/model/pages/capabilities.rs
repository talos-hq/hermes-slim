//! Capabilities page state: skills, toolsets and MCP servers, each a searchable list
//! with an enable switch. The three endpoints answer different shapes; each row is
//! parsed into one `Item` where it enters, so the view draws a single kind of list.
//!
//! A switch is optimistic: the row flips at once, the PUT follows, and a refusal flips
//! it back with the gateway's reason. Changes reach new sessions only (the gateway never
//! swaps a running conversation's tools), which the view says under the list.

use super::{encode_segment, FetchError, HttpMethod, Out, PageEnv, PageEvent, Remote};
use crate::model::{Notice, Page};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const PAGE: Page = Page::Capabilities;
/// Characters of a SKILL.md kept for the detail card.
const DOC_LIMIT: usize = 4000;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Tab {
    #[default]
    Skills,
    Toolsets,
    Mcp,
}

impl Tab {
    pub const ALL: [Tab; 3] = [Tab::Skills, Tab::Toolsets, Tab::Mcp];

    /// The tab's id in events, fetch tags and hit ids.
    pub fn slug(self) -> &'static str {
        match self {
            Tab::Skills => "skills",
            Tab::Toolsets => "toolsets",
            Tab::Mcp => "mcp",
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Tab::Skills => "Skills",
            Tab::Toolsets => "Toolsets",
            Tab::Mcp => "MCP servers",
        }
    }

    fn from_slug(slug: &str) -> Option<Tab> {
        Tab::ALL.into_iter().find(|tab| tab.slug() == slug)
    }

    fn list_path(self) -> &'static str {
        match self {
            Tab::Skills => "/api/skills",
            Tab::Toolsets => "/api/tools/toolsets",
            Tab::Mcp => "/api/mcp/servers",
        }
    }
}

/// One row of any tab.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Item {
    /// What the toggle endpoint calls it (skill, toolset or server name).
    pub id: String,
    pub title: String,
    pub description: String,
    pub enabled: bool,
    /// The short right-hand column: category, platform or transport.
    pub group: String,
    /// Label / value lines of the detail card.
    pub facts: Vec<(String, String)>,
}

/// One tab's rows and selection.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Listing {
    pub rows: Remote<Vec<Item>>,
    /// The gateway has no such endpoint (HTTP 404): an older or trimmed build.
    pub unavailable: bool,
    pub selected: Option<String>,
    /// Ids whose switch is waiting for the gateway's answer.
    pub pending: Vec<String>,
}

/// The selected skill's SKILL.md (`GET /api/skills/content`).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Doc {
    pub name: String,
    pub path: String,
    /// The body without its front matter, cut to `DOC_LIMIT` characters.
    pub content: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    pub tab: Tab,
    pub query: String,
    pub skills: Listing,
    pub toolsets: Listing,
    pub mcp: Listing,
    /// First visible row of the current list (the view pages it by hand).
    pub offset: usize,
    pub doc: Remote<Doc>,
    /// The last toggle's outcome, shown above the list.
    pub flash: Option<Notice>,
}

impl State {
    pub fn listing(&self, tab: Tab) -> &Listing {
        match tab {
            Tab::Skills => &self.skills,
            Tab::Toolsets => &self.toolsets,
            Tab::Mcp => &self.mcp,
        }
    }

    fn listing_mut(&mut self, tab: Tab) -> &mut Listing {
        match tab {
            Tab::Skills => &mut self.skills,
            Tab::Toolsets => &mut self.toolsets,
            Tab::Mcp => &mut self.mcp,
        }
    }

    /// The current tab's rows that match the search box, in the gateway's order.
    pub fn visible(&self) -> Vec<&Item> {
        let needle = self.query.trim().to_lowercase();
        let rows = self.listing(self.tab).rows.ready();
        rows.into_iter()
            .flatten()
            .filter(|item| {
                needle.is_empty()
                    || [&item.id, &item.title, &item.description, &item.group]
                        .iter()
                        .any(|text| text.to_lowercase().contains(&needle))
            })
            .collect()
    }

    /// The selected row of the current tab, if it still exists.
    pub fn selected(&self) -> Option<&Item> {
        let listing = self.listing(self.tab);
        let id = listing.selected.as_deref()?;
        listing.rows.ready()?.iter().find(|item| item.id == id)
    }
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => {
            for tab in Tab::ALL {
                load(state, tab, env, &mut out);
            }
        }
        PageEvent::Ui { name, value } => ui(state, &name, &value, env, &mut out),
        PageEvent::Fetched { tag, result } => fetched(state, &tag, result),
    }
    out
}

/// Ask for a tab's rows. Rows already shown stay up while the fresh ones travel.
fn load(state: &mut State, tab: Tab, env: &PageEnv, out: &mut Out) {
    let listing = state.listing_mut(tab);
    if !env.connected || listing.rows.is_loading() {
        return;
    }
    if listing.rows.ready().is_none() {
        listing.rows = Remote::Loading;
    }
    out.get(PAGE, &format!("list:{}", tab.slug()), tab.list_path());
}

fn ui(state: &mut State, name: &str, value: &Value, env: &PageEnv, out: &mut Out) {
    let text = value.as_str().unwrap_or_default();
    match name {
        "tab" => {
            if let Some(tab) = Tab::from_slug(text) {
                state.tab = tab;
                state.offset = 0;
            }
        }
        "search" => {
            state.query = text.to_string();
            state.offset = 0;
        }
        "scroll" => state.offset = value.as_u64().map_or(0, |n| n as usize),
        "refresh" => {
            state.flash = None;
            for tab in Tab::ALL {
                load(state, tab, env, out);
            }
        }
        "dismiss" => state.flash = None,
        "select" => select(state, text, env, out),
        "toggle" => toggle(state, text, env, out),
        _ => {}
    }
}

fn select(state: &mut State, id: &str, env: &PageEnv, out: &mut Out) {
    let tab = state.tab;
    state.listing_mut(tab).selected = Some(id.to_string());
    if tab != Tab::Skills {
        return;
    }
    let shown = state.doc.ready().is_some_and(|doc| doc.name == id);
    if env.connected && !shown {
        state.doc = Remote::Loading;
        let path = format!("/api/skills/content?name={}", encode_segment(id));
        out.get(PAGE, &format!("doc:{id}"), &path);
    }
}

fn toggle(state: &mut State, id: &str, env: &PageEnv, out: &mut Out) {
    let tab = state.tab;
    if !env.connected {
        state.flash = Some(Notice {
            text: "Not connected to the gateway.".into(),
            error: true,
        });
        return;
    }
    let listing = state.listing_mut(tab);
    if listing.pending.iter().any(|pending| pending == id) {
        return;
    }
    let Remote::Ready(rows) = &mut listing.rows else {
        return;
    };
    let Some(item) = rows.iter_mut().find(|item| item.id == id) else {
        return;
    };
    item.enabled = !item.enabled;
    let enabled = item.enabled;
    listing.pending.push(id.to_string());
    state.flash = None;
    let segment = encode_segment(id);
    let (path, body) = match tab {
        Tab::Skills => (
            "/api/skills/toggle".to_string(),
            json!({ "name": id, "enabled": enabled }),
        ),
        Tab::Toolsets => (
            format!("/api/tools/toolsets/{segment}"),
            json!({ "enabled": enabled }),
        ),
        Tab::Mcp => (
            format!("/api/mcp/servers/{segment}/enabled"),
            json!({ "enabled": enabled }),
        ),
    };
    let tag = format!("toggle:{}:{id}", tab.slug());
    out.http(PAGE, &tag, HttpMethod::Put, &path, Some(body));
}

fn fetched(state: &mut State, tag: &str, result: Result<Value, FetchError>) {
    let (kind, rest) = tag.split_once(':').unwrap_or((tag, ""));
    match kind {
        "list" => {
            let Some(tab) = Tab::from_slug(rest) else {
                return;
            };
            let listing = state.listing_mut(tab);
            listing.unavailable = matches!(&result, Err(error) if error.status == 404);
            listing.rows = Remote::settle(result, |value| parse_rows(tab, &value));
            // A row whose switch was in flight has just been replaced by the server's truth.
            listing.pending.clear();
        }
        "toggle" => {
            let Some((slug, id)) = rest.split_once(':') else {
                return;
            };
            let Some(tab) = Tab::from_slug(slug) else {
                return;
            };
            toggled(state, tab, id, result);
        }
        // Only the answer for the skill that is still selected is shown.
        "doc" if state.skills.selected.as_deref() == Some(rest) => {
            state.doc = Remote::settle(result, |value| parse_doc(&value));
        }
        _ => {}
    }
}

fn toggled(state: &mut State, tab: Tab, id: &str, result: Result<Value, FetchError>) {
    let listing = state.listing_mut(tab);
    listing.pending.retain(|pending| pending != id);
    let Remote::Ready(rows) = &mut listing.rows else {
        return;
    };
    let Some(item) = rows.iter_mut().find(|item| item.id == id) else {
        return;
    };
    match result {
        Ok(answer) => {
            if let Some(enabled) = answer["enabled"].as_bool() {
                item.enabled = enabled;
            }
            let verb = if item.enabled { "enabled" } else { "disabled" };
            let text = format!("{} {verb}. New sessions pick this up.", item.title);
            state.flash = Some(Notice { text, error: false });
        }
        Err(error) => {
            item.enabled = !item.enabled;
            let text = format!("{} was not changed: {}", item.title, error.message);
            state.flash = Some(Notice { text, error: true });
        }
    }
}

fn text(value: &Value, key: &str) -> String {
    value[key].as_str().unwrap_or_default().to_string()
}

fn fact(facts: &mut Vec<(String, String)>, label: &str, value: String) {
    if !value.is_empty() {
        facts.push((label.to_string(), value));
    }
}

fn parse_rows(tab: Tab, value: &Value) -> Option<Vec<Item>> {
    let rows = match tab {
        Tab::Skills | Tab::Toolsets => value.as_array()?,
        Tab::Mcp => value["servers"].as_array()?,
    };
    let parse = match tab {
        Tab::Skills => parse_skill,
        Tab::Toolsets => parse_toolset,
        Tab::Mcp => parse_server,
    };
    Some(
        rows.iter()
            .map(parse)
            .filter(|item| !item.id.is_empty())
            .collect(),
    )
}

fn parse_skill(row: &Value) -> Item {
    let mut facts = Vec::new();
    fact(&mut facts, "Category", text(row, "category"));
    fact(&mut facts, "Source", text(row, "provenance"));
    let uses = row["usage"].as_u64().unwrap_or(0);
    fact(&mut facts, "Used", format!("{uses} times"));
    if row["locked"].as_bool() == Some(true) {
        fact(&mut facts, "Locked", "the agent may not edit it".into());
    }
    Item {
        id: text(row, "name"),
        title: text(row, "name"),
        description: text(row, "description"),
        enabled: row["enabled"].as_bool().unwrap_or(false),
        group: text(row, "category"),
        facts,
    }
}

fn parse_toolset(row: &Value) -> Item {
    let tools: Vec<&str> = row["tools"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    let mut facts = Vec::new();
    fact(&mut facts, "Toolset", text(row, "name"));
    fact(&mut facts, "Platform", text(row, "platform_label"));
    if row["configured"].as_bool() == Some(false) {
        fact(&mut facts, "Setup", "needs credentials (hermes tools)".into());
    }
    fact(&mut facts, "Tools", tools.join(", "));
    let label = text(row, "label");
    Item {
        id: text(row, "name"),
        title: if label.is_empty() {
            text(row, "name")
        } else {
            label
        },
        description: text(row, "description"),
        enabled: row["enabled"].as_bool().unwrap_or(false),
        group: text(row, "platform_label"),
        facts,
    }
}

fn parse_server(row: &Value) -> Item {
    let command: Vec<&str> = row["command"]
        .as_str()
        .into_iter()
        .chain(
            row["args"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str),
        )
        .collect();
    let command = command.join(" ");
    let mut facts = Vec::new();
    fact(&mut facts, "Transport", text(row, "transport"));
    fact(&mut facts, "Command", command);
    fact(&mut facts, "URL", text(row, "url"));
    fact(&mut facts, "Source", text(row, "source"));
    fact(&mut facts, "Plugin", text(row, "plugin"));
    Item {
        id: text(row, "name"),
        title: text(row, "name"),
        description: text(row, "description"),
        enabled: row["enabled"].as_bool().unwrap_or(false),
        group: text(row, "transport"),
        facts,
    }
}

/// `---` front matter repeats the name and description the card already shows.
fn without_front_matter(content: &str) -> &str {
    let Some(rest) = content.strip_prefix("---\n") else {
        return content;
    };
    match rest.find("\n---\n") {
        Some(end) => rest[end + 5..].trim_start(),
        None => content,
    }
}

fn parse_doc(value: &Value) -> Option<Doc> {
    let content = value["content"].as_str()?;
    let body = without_front_matter(content);
    let mut cut: String = body.chars().take(DOC_LIMIT).collect();
    if cut.len() < body.len() {
        cut.push_str("\n\n…");
    }
    Some(Doc {
        name: text(value, "name"),
        path: text(value, "path"),
        content: cut,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::pages::{Fetch, Source};
    use crate::model::Command;

    // Answers recorded from an isolated gateway (`e2e/harness.py`), paths scrubbed.
    const SKILLS: &str = include_str!("../../../testdata/pages/capabilities-skills.json");
    const TOOLSETS: &str = include_str!("../../../testdata/pages/capabilities-toolsets.json");
    const MCP: &str = include_str!("../../../testdata/pages/capabilities-mcp.json");
    const CONTENT: &str = include_str!("../../../testdata/pages/capabilities-skill-content.json");

    fn online() -> PageEnv {
        PageEnv {
            connected: true,
            ..PageEnv::default()
        }
    }

    fn recorded(text: &str) -> Value {
        serde_json::from_str(text).expect("recorded answer")
    }

    fn ui(state: &mut State, name: &str, value: Value) -> Out {
        let name = name.to_string();
        update(state, PageEvent::Ui { name, value }, &online())
    }

    fn answer(state: &mut State, tag: &str, result: Result<Value, FetchError>) {
        let tag = tag.to_string();
        update(state, PageEvent::Fetched { tag, result }, &online());
    }

    fn refused(status: u16, message: &str) -> Result<Value, FetchError> {
        Err(FetchError {
            status,
            message: message.to_string(),
        })
    }

    fn requests(out: &Out) -> Vec<(HttpMethod, String, Option<Value>)> {
        out.commands
            .iter()
            .map(|command| match command {
                Command::Fetch {
                    fetch:
                        Fetch {
                            source: Source::Http { method, path, body },
                            ..
                        },
                } => (*method, path.clone(), body.clone()),
                other => panic!("not an HTTP fetch: {other:?}"),
            })
            .collect()
    }

    fn loaded() -> State {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, &online());
        answer(&mut state, "list:skills", Ok(recorded(SKILLS)));
        answer(&mut state, "list:toolsets", Ok(recorded(TOOLSETS)));
        answer(&mut state, "list:mcp", Ok(recorded(MCP)));
        state
    }

    #[test]
    fn opening_loads_all_three_lists_and_nothing_while_offline() {
        let mut state = State::default();
        let out = update(&mut state, PageEvent::Opened, &PageEnv::default());
        assert!(out.commands.is_empty() && state.skills.rows == Remote::Idle);

        let out = update(&mut state, PageEvent::Opened, &online());
        let paths: Vec<String> = requests(&out).into_iter().map(|r| r.1).collect();
        assert_eq!(
            paths,
            ["/api/skills", "/api/tools/toolsets", "/api/mcp/servers"]
        );
        assert!(state.skills.rows.is_loading() && state.mcp.rows.is_loading());
        // A second open while loading asks for nothing twice.
        assert!(update(&mut state, PageEvent::Opened, &online())
            .commands
            .is_empty());
    }

    #[test]
    fn recorded_lists_parse_into_rows_with_their_details() {
        let state = loaded();
        let skills = state.skills.rows.ready().unwrap();
        assert_eq!(skills.len(), 42);
        assert_eq!(
            (skills[0].id.as_str(), skills[0].enabled),
            ("claude-code", true)
        );
        assert_eq!(skills[0].group, "autonomous-ai-agents");
        assert!(skills[0]
            .facts
            .contains(&("Source".into(), "bundled".into())));

        let toolsets = state.toolsets.rows.ready().unwrap();
        assert_eq!(toolsets.len(), 26);
        assert_eq!(toolsets[0].id, "web");
        assert_eq!(toolsets[0].title, "Web Search & Scraping");
        assert!(toolsets[0]
            .facts
            .contains(&("Tools".into(), "web_extract, web_search".into())));
        assert!(!toolsets.iter().find(|t| t.id == "kanban").unwrap().enabled);

        let servers = state.mcp.rows.ready().unwrap();
        assert_eq!(servers.len(), 1);
        assert_eq!(servers[0].group, "stdio");
        assert!(servers[0]
            .facts
            .contains(&("Command".into(), "npx -y docs-mcp".into())));
    }

    #[test]
    fn empty_error_and_missing_endpoints_are_three_different_states() {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, &online());
        answer(&mut state, "list:mcp", Ok(json!({ "servers": [] })));
        assert_eq!(state.mcp.rows, Remote::Ready(vec![]));
        assert!(!state.mcp.unavailable);

        answer(
            &mut state,
            "list:skills",
            refused(500, "boom (HTTP 500)"),
        );
        assert_eq!(state.skills.rows, Remote::Failed("boom (HTTP 500)".into()));
        assert!(!state.skills.unavailable);

        answer(
            &mut state,
            "list:toolsets",
            refused(404, "Not Found (HTTP 404)"),
        );
        assert!(state.toolsets.unavailable);

        // An answer of the wrong shape is an error, not an empty list.
        answer(&mut state, "list:mcp", Ok(json!([])));
        assert!(matches!(state.mcp.rows, Remote::Failed(_)));
    }

    #[test]
    fn a_refresh_keeps_the_rows_on_screen_until_the_new_ones_arrive() {
        let mut state = loaded();
        let out = ui(&mut state, "refresh", Value::Null);
        assert_eq!(out.commands.len(), 3);
        assert_eq!(state.skills.rows.ready().map(Vec::len), Some(42));
        answer(&mut state, "list:skills", Ok(json!([])));
        assert_eq!(state.skills.rows, Remote::Ready(vec![]));
    }

    #[test]
    fn tabs_and_search_narrow_the_visible_rows_and_rewind_the_list() {
        let mut state = loaded();
        state.offset = 20;
        ui(&mut state, "search", json!("EMAIL"));
        assert_eq!(state.offset, 0);
        let names: Vec<&str> = state.visible().iter().map(|i| i.id.as_str()).collect();
        assert!(!names.is_empty() && names.len() < 42);
        assert!(state
            .visible()
            .iter()
            .all(|item| format!("{} {} {}", item.id, item.description, item.group)
                .to_lowercase()
                .contains("email")));

        ui(&mut state, "scroll", json!(7));
        assert_eq!(state.offset, 7);
        ui(&mut state, "tab", json!("toolsets"));
        assert_eq!((state.tab, state.offset), (Tab::Toolsets, 0));
        ui(&mut state, "search", json!("browser"));
        assert_eq!(state.visible()[0].id, "browser");
        ui(&mut state, "tab", json!("nonsense"));
        assert_eq!(state.tab, Tab::Toolsets);
    }

    #[test]
    fn a_skill_toggle_is_optimistic_and_keeps_the_servers_answer() {
        let mut state = loaded();
        let out = ui(&mut state, "toggle", json!("claude-code"));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Put,
                "/api/skills/toggle".to_string(),
                Some(json!({ "name": "claude-code", "enabled": false }))
            )]
        );
        let row = |state: &State| state.skills.rows.ready().unwrap()[0].enabled;
        assert!(!row(&state), "flipped before the gateway answered");
        assert_eq!(state.skills.pending, ["claude-code"]);
        // A second click while the first is in flight is ignored.
        assert!(ui(&mut state, "toggle", json!("claude-code"))
            .commands
            .is_empty());

        answer(
            &mut state,
            "toggle:skills:claude-code",
            Ok(json!({ "ok": true, "name": "claude-code", "enabled": false })),
        );
        assert!(!row(&state) && state.skills.pending.is_empty());
        let flash = state.flash.clone().unwrap();
        assert!(!flash.error && flash.text.starts_with("claude-code disabled"));
    }

    #[test]
    fn a_refused_toggle_rolls_back_and_says_why() {
        let mut state = loaded();
        ui(&mut state, "tab", json!("toolsets"));
        let out = ui(&mut state, "toggle", json!("web"));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Put,
                "/api/tools/toolsets/web".to_string(),
                Some(json!({ "enabled": false }))
            )]
        );
        assert!(!state.toolsets.rows.ready().unwrap()[0].enabled);
        // Recorded: PUT /api/tools/toolsets/<unknown> answers 400 with this detail.
        answer(
            &mut state,
            "toggle:toolsets:web",
            refused(400, "Unknown toolset: web (HTTP 400)"),
        );
        assert!(state.toolsets.rows.ready().unwrap()[0].enabled, "rolled back");
        assert!(state.toolsets.pending.is_empty());
        let flash = state.flash.clone().unwrap();
        assert!(flash.error && flash.text.contains("Unknown toolset: web"));

        ui(&mut state, "dismiss", Value::Null);
        assert_eq!(state.flash, None);
    }

    #[test]
    fn an_mcp_toggle_names_the_server_in_the_path() {
        let mut state = loaded();
        ui(&mut state, "tab", json!("mcp"));
        let out = ui(&mut state, "toggle", json!("docs"));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Put,
                "/api/mcp/servers/docs/enabled".to_string(),
                Some(json!({ "enabled": false }))
            )]
        );
        answer(
            &mut state,
            "toggle:mcp:docs",
            Ok(json!({ "ok": true, "name": "docs", "enabled": false })),
        );
        assert!(!state.mcp.rows.ready().unwrap()[0].enabled);

        // Nothing is sent, and nothing flips, without a gateway.
        let offline = PageEnv::default();
        let event = PageEvent::Ui {
            name: "toggle".into(),
            value: json!("docs"),
        };
        assert!(update(&mut state, event, &offline).commands.is_empty());
        assert!(!state.mcp.rows.ready().unwrap()[0].enabled);
        assert!(state.flash.as_ref().is_some_and(|flash| flash.error));
    }

    #[test]
    fn selecting_a_skill_fetches_its_document_once() {
        let mut state = loaded();
        let out = ui(&mut state, "select", json!("claude-code"));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Get,
                "/api/skills/content?name=claude-code".to_string(),
                None
            )]
        );
        assert!(state.doc.is_loading());
        assert_eq!(state.selected().map(|i| i.id.as_str()), Some("claude-code"));

        // A late answer for a skill that is no longer selected is dropped.
        answer(&mut state, "doc:codex", Ok(recorded(CONTENT)));
        assert!(state.doc.is_loading());

        answer(&mut state, "doc:claude-code", Ok(recorded(CONTENT)));
        let doc = state.doc.ready().unwrap();
        assert!(doc.path.ends_with("/skills/autonomous-ai-agents/claude-code/SKILL.md"));
        assert!(doc.content.starts_with("# Claude Code"), "front matter cut");
        assert!(ui(&mut state, "select", json!("claude-code"))
            .commands
            .is_empty());

        // Other tabs have no document: selecting there asks for nothing.
        ui(&mut state, "tab", json!("toolsets"));
        assert!(ui(&mut state, "select", json!("web")).commands.is_empty());
        assert_eq!(state.selected().map(|i| i.title.as_str()), Some("Web Search & Scraping"));
    }
}
