//! Profiles page state: the profile list, this window's own profile, its SOUL.md and
//! the create form.
//!
//! What the gateway allows a window (a `native-http` grant is bound to one profile):
//! listing every profile, reading and writing its OWN `SOUL.md`, and creating a profile
//! (a separate `native-profile-create` grant, picked in `gateway/rest.rs`). It may not
//! read another profile's SOUL, rename or delete a profile, or retarget itself, so
//! "switch" is a launch hint (`hermes desktop --profile <name>`), never a request.

use super::{encode_segment, FetchError, HttpMethod, Out, PageEnv, PageEvent, Remote};
use crate::model::{Notice, Page};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const PAGE: Page = Page::Profiles;

/// One row of `GET /api/profiles`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Profile {
    pub name: String,
    /// Its home directory.
    pub path: String,
    pub is_default: bool,
    pub model: String,
    pub provider: String,
    pub description: String,
    pub skill_count: u64,
    pub gateway_running: bool,
}

/// `GET /api/profiles/<name>/soul`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Soul {
    pub content: String,
    /// False when the profile has no SOUL.md yet (saving creates it).
    pub exists: bool,
}

/// The "New profile" form.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Form {
    pub open: bool,
    pub name: String,
    pub error: Option<String>,
    pub saving: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    pub profiles: Remote<Vec<Profile>>,
    /// The gateway has no profile API (HTTP 404).
    pub unavailable: bool,
    /// The profile this window is attached to.
    pub own: Option<String>,
    /// The CLI's sticky default (`hermes profile use`), from `/api/profiles/active`.
    pub sticky: Option<String>,
    pub selected: Option<String>,
    pub details: bool,
    /// The own profile's SOUL.md.
    pub soul: Remote<Soul>,
    /// An unsaved edit of the SOUL.
    pub draft: Option<String>,
    pub saving: bool,
    pub form: Form,
    pub flash: Option<Notice>,
    /// First visible row of the list.
    pub offset: usize,
}

impl State {
    pub fn selected(&self) -> Option<&Profile> {
        let name = self.selected.as_deref()?;
        self.profiles.ready()?.iter().find(|p| p.name == name)
    }

    /// The SOUL text the editor shows: the unsaved edit, else what the gateway has.
    pub fn soul_text(&self) -> &str {
        match (&self.draft, self.soul.ready()) {
            (Some(draft), _) => draft,
            (None, Some(soul)) => &soul.content,
            (None, None) => "",
        }
    }
}

/// The command that opens a window on `name`.
pub fn launch_command(name: &str) -> String {
    format!("hermes desktop --profile {name}")
}

pub fn parse_profiles(value: &Value) -> Option<Vec<Profile>> {
    let text = |row: &Value, key: &str| row[key].as_str().unwrap_or_default().to_string();
    let rows = value["profiles"].as_array()?;
    Some(
        rows.iter()
            .map(|row| Profile {
                name: text(row, "name"),
                path: text(row, "path"),
                is_default: row["is_default"].as_bool().unwrap_or(false),
                model: text(row, "model"),
                provider: text(row, "provider"),
                description: text(row, "description"),
                skill_count: row["skill_count"].as_u64().unwrap_or(0),
                gateway_running: row["gateway_running"].as_bool().unwrap_or(false),
            })
            .filter(|profile| !profile.name.is_empty())
            .collect(),
    )
}

/// Which listed profile a window attached to `profile_id` (the gateway's id for a
/// profile: its home path) belongs to. The REST API wants the NAME (`?profile=`,
/// `/api/profiles/<name>/…`) and refuses any name that is not the grant's own.
pub fn own_profile(profiles: &[Profile], profile_id: &str) -> Option<String> {
    let id = profile_id.trim_end_matches('/');
    if id.is_empty() {
        return None;
    }
    let by_path = profiles
        .iter()
        .find(|profile| profile.path.trim_end_matches('/') == id);
    // The gateway resolves symlinks in its id and may not in the list: fall back to
    // the layout (`<root>/profiles/<name>`, anything else being the default root).
    let by_layout = || match id.rsplit_once("/profiles/") {
        Some((_, name)) if !name.contains('/') => profiles.iter().find(|p| p.name == name),
        _ => profiles.iter().find(|p| p.is_default),
    };
    by_path.or_else(by_layout).map(|p| p.name.clone())
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => load(state, env, &mut out),
        PageEvent::Ui { name, value } => ui(state, &name, &value, env, &mut out),
        PageEvent::Fetched { tag, result } => fetched(state, &tag, result, env, &mut out),
    }
    out
}

fn load(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected || state.profiles.is_loading() {
        return;
    }
    if state.profiles.ready().is_none() {
        state.profiles = Remote::Loading;
    }
    out.get(PAGE, "list", "/api/profiles");
    out.get(PAGE, "active", "/api/profiles/active");
}

fn soul_path(name: &str) -> String {
    format!("/api/profiles/{}/soul", encode_segment(name))
}

fn error(text: impl Into<String>) -> Option<Notice> {
    Some(Notice {
        text: text.into(),
        error: true,
    })
}

fn ui(state: &mut State, name: &str, value: &Value, env: &PageEnv, out: &mut Out) {
    let text = value.as_str().unwrap_or_default();
    match name {
        "refresh" => {
            state.flash = None;
            load(state, env, out);
        }
        "dismiss" => state.flash = None,
        "select" => {
            state.selected = Some(text.to_string());
            state.details = true;
        }
        "back" => state.details = false,
        "scroll" => state.offset = value.as_u64().map_or(0, |n| n as usize),
        "soul_edit" if !state.saving => {
            let unchanged = state.soul.ready().is_some_and(|soul| soul.content == text);
            state.draft = (!unchanged).then(|| text.to_string());
        }
        "soul_revert" if !state.saving => state.draft = None,
        // The view put the launch command on the clipboard.
        "copied" => {
            state.flash = Some(Notice {
                text: format!("Copied `{}`. Run it to open that profile.", launch_command(text)),
                error: false,
            });
        }
        "soul_save" => save_soul(state, env, out),
        "new" => {
            state.form = Form {
                open: true,
                ..Form::default()
            };
        }
        "cancel_new" => state.form = Form::default(),
        "form_name" => {
            state.form.name = text.to_string();
            state.form.error = None;
        }
        "create" => create(state, env, out),
        _ => {}
    }
}

fn save_soul(state: &mut State, env: &PageEnv, out: &mut Out) {
    let (Some(own), Some(draft)) = (state.own.as_deref(), state.draft.as_deref()) else {
        return;
    };
    if state.saving {
        return;
    }
    if !env.connected {
        state.flash = error("Not connected to the gateway.");
        return;
    }
    state.saving = true;
    state.flash = None;
    let body = json!({ "content": draft });
    out.http(
        PAGE,
        "soul_save",
        HttpMethod::Put,
        &soul_path(own),
        Some(body),
    );
}

fn create(state: &mut State, env: &PageEnv, out: &mut Out) {
    let name = state.form.name.trim().to_string();
    if state.form.saving {
        return;
    }
    if name.is_empty() {
        state.form.error = Some("Give the profile a name.".into());
        return;
    }
    if !env.connected {
        state.form.error = Some("Not connected to the gateway.".into());
        return;
    }
    state.form.saving = true;
    state.form.error = None;
    let body = json!({ "name": name });
    out.http(PAGE, "create", HttpMethod::Post, "/api/profiles", Some(body));
}

fn fetched(
    state: &mut State,
    tag: &str,
    result: Result<Value, FetchError>,
    env: &PageEnv,
    out: &mut Out,
) {
    match tag {
        "list" => {
            state.unavailable = matches!(&result, Err(error) if error.status == 404);
            state.profiles = Remote::settle(result, |value| parse_profiles(&value));
            let Some(profiles) = state.profiles.ready() else {
                return;
            };
            state.own = own_profile(profiles, &env.profile_id);
            if state.selected().is_none() {
                state.selected = state
                    .own
                    .clone()
                    .or_else(|| profiles.first().map(|profile| profile.name.clone()));
            }
            if let Some(own) = state.own.as_deref() {
                if state.soul.ready().is_none() && !state.soul.is_loading() {
                    state.soul = Remote::Loading;
                    out.get(PAGE, "soul", &soul_path(own));
                }
            }
        }
        "active" => {
            if let Ok(value) = result {
                state.sticky = value["active"].as_str().map(str::to_string);
            }
        }
        "soul" => {
            state.soul = Remote::settle(result, |value| {
                Some(Soul {
                    content: value["content"].as_str()?.to_string(),
                    exists: value["exists"].as_bool().unwrap_or(true),
                })
            });
        }
        "soul_save" => {
            state.saving = false;
            match result {
                Ok(_) => {
                    if let Some(content) = state.draft.take() {
                        state.soul = Remote::Ready(Soul {
                            content,
                            exists: true,
                        });
                    }
                    state.flash = Some(Notice {
                        text: "SOUL.md saved. New sessions use it.".into(),
                        error: false,
                    });
                }
                Err(failure) => {
                    state.flash = error(format!("SOUL.md was not saved: {}", failure.message));
                }
            }
        }
        "create" => created(state, result, env, out),
        _ => {}
    }
}

fn created(state: &mut State, result: Result<Value, FetchError>, env: &PageEnv, out: &mut Out) {
    state.form.saving = false;
    match result {
        Ok(value) => {
            let name = value["name"]
                .as_str()
                .unwrap_or(state.form.name.trim())
                .to_string();
            state.flash = Some(Notice {
                text: format!(
                    "Profile {name} created. Open it with `{}`.",
                    launch_command(&name)
                ),
                error: false,
            });
            state.form = Form::default();
            // Shown as soon as the refreshed list has it.
            state.selected = Some(name);
            load(state, env, out);
        }
        Err(failure) => state.form.error = Some(failure.message),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::pages::{Fetch, Source};
    use crate::model::Command;

    // Answers recorded from an isolated gateway (`e2e/harness.py`), paths scrubbed.
    const PROFILES: &str = include_str!("../../../testdata/pages/profiles.json");
    const ACTIVE: &str = include_str!("../../../testdata/pages/profiles-active.json");
    const CREATED: &str = include_str!("../../../testdata/pages/profile-created.json");
    const SOUL: &str = include_str!("../../../testdata/pages/profile-soul.json");

    fn online() -> PageEnv {
        PageEnv {
            connected: true,
            session_id: None,
            profile_id: "/srv/hermes-e2e/state".into(),
        }
    }

    fn recorded(text: &str) -> Value {
        serde_json::from_str(text).expect("recorded answer")
    }

    fn ui(state: &mut State, name: &str, value: Value) -> Out {
        let name = name.to_string();
        update(state, PageEvent::Ui { name, value }, &online())
    }

    fn answer(state: &mut State, tag: &str, result: Result<Value, FetchError>) -> Out {
        let tag = tag.to_string();
        update(state, PageEvent::Fetched { tag, result }, &online())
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
        answer(&mut state, "list", Ok(recorded(PROFILES)));
        answer(&mut state, "active", Ok(recorded(ACTIVE)));
        answer(&mut state, "soul", Ok(recorded(SOUL)));
        state
    }

    #[test]
    fn opening_lists_profiles_marks_this_windows_own_and_reads_its_soul() {
        let mut state = State::default();
        assert!(update(&mut state, PageEvent::Opened, &PageEnv::default())
            .commands
            .is_empty());
        let out = update(&mut state, PageEvent::Opened, &online());
        let paths: Vec<String> = requests(&out).into_iter().map(|r| r.1).collect();
        assert_eq!(paths, ["/api/profiles", "/api/profiles/active"]);
        assert!(state.profiles.is_loading());

        let out = answer(&mut state, "list", Ok(recorded(PROFILES)));
        let names: Vec<&str> = state
            .profiles
            .ready()
            .unwrap()
            .iter()
            .map(|p| p.name.as_str())
            .collect();
        assert_eq!(names, ["default", "research"]);
        assert_eq!(state.own.as_deref(), Some("default"));
        assert_eq!(state.selected.as_deref(), Some("default"), "own is preselected");
        assert_eq!(
            requests(&out),
            [(HttpMethod::Get, "/api/profiles/default/soul".to_string(), None)]
        );
        let selected = state.selected().unwrap();
        assert_eq!(
            (selected.model.as_str(), selected.provider.as_str()),
            ("mock-model", "custom")
        );
        assert_eq!(selected.path, "/srv/hermes-e2e/state");

        answer(&mut state, "active", Ok(recorded(ACTIVE)));
        assert_eq!(state.sticky.as_deref(), Some("default"));
        answer(&mut state, "soul", Ok(recorded(SOUL)));
        assert!(state.soul_text().starts_with("You are Hermes Agent"));
    }

    #[test]
    fn the_own_profile_is_found_by_path_then_by_layout() {
        let profiles = parse_profiles(&recorded(PROFILES)).unwrap();
        let own = |id: &str| own_profile(&profiles, id);
        assert_eq!(own("/srv/hermes-e2e/state").as_deref(), Some("default"));
        assert_eq!(
            own("/srv/hermes-e2e/state/profiles/research/").as_deref(),
            Some("research")
        );
        // A resolved symlink: the path differs from the list, the layout still tells.
        assert_eq!(
            own("/mnt/real/state/profiles/research").as_deref(),
            Some("research")
        );
        assert_eq!(own("/mnt/real/state").as_deref(), Some("default"));
        assert_eq!(own("/mnt/real/state/profiles/ghost"), None);
        assert_eq!(own(""), None);
    }

    #[test]
    fn empty_failed_and_missing_lists_are_different_states() {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, &online());
        let out = answer(&mut state, "list", Ok(json!({ "profiles": [] })));
        assert_eq!(state.profiles, Remote::Ready(vec![]));
        assert!(out.commands.is_empty() && state.own.is_none() && state.selected.is_none());

        answer(&mut state, "list", refused(500, "boom (HTTP 500)"));
        assert_eq!(state.profiles, Remote::Failed("boom (HTTP 500)".into()));
        assert!(!state.unavailable);
        answer(&mut state, "list", refused(404, "Not Found (HTTP 404)"));
        assert!(state.unavailable);
    }

    #[test]
    fn the_soul_edit_is_a_draft_until_saved_and_survives_a_refused_save() {
        let mut state = loaded();
        let original = state.soul_text().to_string();
        ui(&mut state, "soul_edit", json!(original));
        assert_eq!(state.draft, None, "typing the same text back is no edit");

        ui(&mut state, "soul_edit", json!("You are a careful researcher.\n"));
        assert_eq!(state.soul_text(), "You are a careful researcher.\n");
        ui(&mut state, "soul_revert", Value::Null);
        assert_eq!(state.soul_text(), original);
        assert!(ui(&mut state, "soul_save", Value::Null).commands.is_empty());

        ui(&mut state, "soul_edit", json!("You are a careful researcher.\n"));
        let out = ui(&mut state, "soul_save", Value::Null);
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Put,
                "/api/profiles/default/soul".to_string(),
                Some(json!({ "content": "You are a careful researcher.\n" }))
            )]
        );
        assert!(state.saving);
        let pending = state.draft.clone();
        ui(&mut state, "soul_edit", json!("late change"));
        assert_eq!(state.draft, pending);
        assert!(ui(&mut state, "soul_save", Value::Null).commands.is_empty());

        answer(
            &mut state,
            "soul_save",
            refused(500, "Could not write SOUL.md: disk full (HTTP 500)"),
        );
        assert!(!state.saving && state.draft.is_some(), "the edit is kept");
        assert!(state.flash.as_ref().is_some_and(|f| f.error));

        ui(&mut state, "soul_save", Value::Null);
        answer(&mut state, "soul_save", Ok(json!({ "ok": true })));
        assert_eq!(state.draft, None);
        assert_eq!(
            state.soul.ready().unwrap().content,
            "You are a careful researcher.\n"
        );
        assert!(state.flash.as_ref().is_some_and(|f| !f.error));
    }

    #[test]
    fn creating_a_profile_posts_the_name_then_reloads_and_selects_it() {
        let mut state = loaded();
        ui(&mut state, "new", Value::Null);
        assert!(state.form.open);
        assert!(ui(&mut state, "create", Value::Null).commands.is_empty());
        assert_eq!(state.form.error.as_deref(), Some("Give the profile a name."));

        ui(&mut state, "form_name", json!(" research "));
        assert_eq!(state.form.error, None);
        let out = ui(&mut state, "create", Value::Null);
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Post,
                "/api/profiles".to_string(),
                Some(json!({ "name": "research" }))
            )]
        );
        assert!(state.form.saving);

        let out = answer(&mut state, "create", Ok(recorded(CREATED)));
        let paths: Vec<String> = requests(&out).into_iter().map(|r| r.1).collect();
        assert_eq!(paths, ["/api/profiles", "/api/profiles/active"]);
        assert!(!state.form.open && state.form.name.is_empty());
        assert_eq!(state.selected.as_deref(), Some("research"));
        let flash = state.flash.clone().unwrap();
        assert!(!flash.error && flash.text.contains("hermes desktop --profile research"));
        answer(&mut state, "list", Ok(recorded(PROFILES)));
        assert_eq!(state.selected().map(|p| p.name.as_str()), Some("research"));
        assert_eq!(state.own.as_deref(), Some("default"));
    }

    #[test]
    fn a_refused_create_keeps_the_form_open_with_the_gateways_reason() {
        let mut state = loaded();
        ui(&mut state, "new", Value::Null);
        ui(&mut state, "form_name", json!("research"));
        ui(&mut state, "create", Value::Null);
        // Recorded: POST /api/profiles with a taken name answers 400 with this detail.
        let reason = "A profile named 'research' already exists. Switch to it with `hermes profile use research`, see all profiles with `hermes profile list`, or choose a different name. (HTTP 400)";
        answer(&mut state, "create", refused(400, reason));
        assert!(state.form.open && !state.form.saving);
        assert_eq!(state.form.error.as_deref(), Some(reason));
        assert_eq!(state.form.name, "research");

        ui(&mut state, "cancel_new", Value::Null);
        assert_eq!(state.form, Form::default());
    }

    #[test]
    fn selecting_another_profile_asks_the_gateway_for_nothing() {
        let mut state = loaded();
        assert!(ui(&mut state, "select", json!("research")).commands.is_empty());
        assert_eq!(state.selected().map(|p| p.path.as_str()), Some("/srv/hermes-e2e/state/profiles/research"));
        ui(&mut state, "copied", json!("research"));
        assert!(state
            .flash
            .as_ref()
            .is_some_and(|f| f.text.contains("hermes desktop --profile research")));
    }
}
