//! Models page state: the model picker. Lists what `model.options` reports, and applies
//! a pick to the open session (`session.mutate` operation `model`) or as the default for new
//! sessions (`POST /api/model/set`).

use super::{FetchError, HttpMethod, Out, PageEnv, PageEvent, Remote};
use crate::model::Page;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const PAGE: Page = Page::Models;
/// Rows laid out at once (the facade has no virtualized list); the filter narrows the rest.
pub const MAX_ROWS: usize = 120;

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Provider {
    pub slug: String,
    pub name: String,
    pub models: Vec<String>,
    pub is_current: Option<bool>,
    pub warning: Option<String>,
    /// A custom endpoint's URL; the default-model route needs it to know the provider.
    pub api_url: Option<String>,
}

/// The `model.options` result: providers that can be used now, and the current pick.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Options {
    pub providers: Vec<Provider>,
    pub model: String,
    pub provider: String,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Pick {
    pub provider: String,
    pub model: String,
}

/// Where a pick is applied.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Target {
    /// The open chat session, from its next turn.
    Session,
    /// `model.default` in config.yaml: new sessions.
    Default,
}

/// The gateway wants a yes before switching to a costly model.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Confirm {
    pub pick: Pick,
    pub target: Target,
    pub message: String,
    /// The gateway's one-time token for a session switch (empty for the default).
    #[serde(default)]
    pub token: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    /// `GET /api/model/info`: the default model's resolved metadata.
    pub info: Remote<Value>,
    pub options: Remote<Options>,
    pub filter: String,
    pub selected: Option<Pick>,
    /// A switch is in flight.
    pub applying: Option<Target>,
    pub session_at_apply: Option<String>,
    pub confirm: Option<Confirm>,
}

/// One line of the picker list.
#[derive(Clone, Debug, PartialEq)]
pub enum Row<'a> {
    Provider(&'a Provider),
    Model { provider: &'a Provider, model: &'a str, current: bool },
}

impl State {
    /// Providers and their models that match the filter, capped at `MAX_ROWS` models.
    /// The second value is how many matching models were left out.
    pub fn rows(&self) -> (Vec<Row<'_>>, usize) {
        let Some(options) = self.options.ready() else {
            return (Vec::new(), 0);
        };
        let needle = self.filter.trim().to_lowercase();
        let (mut rows, mut shown, mut hidden) = (Vec::new(), 0usize, 0usize);
        // The configured provider leads, so the current model is on screen without a filter.
        let (current, others): (Vec<&Provider>, Vec<&Provider>) =
            options.providers.iter().partition(|p| p.slug == options.provider);
        for provider in current.into_iter().chain(others) {
            let whole = needle.is_empty() || provider.name.to_lowercase().contains(&needle) || provider.slug.to_lowercase().contains(&needle);
            let models: Vec<&str> = provider.models.iter().map(String::as_str).filter(|m| whole || m.to_lowercase().contains(&needle)).collect();
            if models.is_empty() && !(whole && needle.is_empty()) {
                continue;
            }
            rows.push(Row::Provider(provider));
            for model in models {
                if shown == MAX_ROWS {
                    hidden += 1;
                    continue;
                }
                shown += 1;
                let current = provider.slug == options.provider && model == options.model;
                rows.push(Row::Model { provider, model, current });
            }
        }
        (rows, hidden)
    }
}

/// The page's own vocabulary for `PageEvent::Ui`.
enum Ui {
    Refresh,
    Filter(String),
    Select(Pick),
    Apply(Target),
    Confirm,
    CancelConfirm,
}

fn parse_ui(name: &str, value: Value) -> Option<Ui> {
    Some(match name {
        "refresh" => Ui::Refresh,
        "filter" => Ui::Filter(value.as_str()?.to_string()),
        "select" => Ui::Select(serde_json::from_value(value).ok()?),
        "apply" => Ui::Apply(serde_json::from_value(value).ok()?),
        "confirm" => Ui::Confirm,
        "cancel_confirm" => Ui::CancelConfirm,
        _ => return None,
    })
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => load(state, env, false, &mut out),
        PageEvent::Ui { name, value } => match parse_ui(&name, value) {
            Some(Ui::Refresh) => load(state, env, true, &mut out),
            Some(Ui::Filter(text)) => state.filter = text,
            Some(Ui::Select(pick)) => {
                if state.applying.is_none() && state.confirm.is_none() {
                    state.selected = Some(pick);
                }
            }
            Some(Ui::Apply(target)) => {
                if let Some(pick) = state.selected.clone() {
                    apply(state, env, pick, target, None, &mut out);
                }
            }
            Some(Ui::Confirm) => {
                if let Some(confirm) = state.confirm.take() {
                    if confirm.target == Target::Session && state.session_at_apply != env.session_id
                    {
                        out.notice("Chat changed. Select the model again.", true);
                        return out;
                    }
                    apply(state, env, confirm.pick, confirm.target, Some(confirm.token), &mut out);
                }
            }
            Some(Ui::CancelConfirm) => state.confirm = None,
            None => {}
        },
        PageEvent::Fetched { tag, result } => match tag.as_str() {
            "info" => state.info = Remote::settle(result, |value| value.is_object().then_some(value)),
            "options" => state.options = Remote::settle(result, |value| serde_json::from_value(value).ok()),
            "set_session" => applied(state, env, Target::Session, result, &mut out),
            "set_default" => applied(state, env, Target::Default, result, &mut out),
            _ => {}
        },
    }
    out
}

fn load(state: &mut State, env: &PageEnv, refresh: bool, out: &mut Out) {
    if !env.connected {
        return;
    }
    if !state.info.is_loading() {
        if state.info.ready().is_none() {
            state.info = Remote::Loading;
        }
        out.get(PAGE, "info", "/api/model/info");
    }
    if !state.options.is_loading() {
        if state.options.ready().is_none() {
            state.options = Remote::Loading;
        }
        let mut params = json!({ "refresh": refresh });
        if let Some(session_id) = &env.session_id {
            params["session_id"] = json!(session_id);
        }
        out.rpc(PAGE, "options", "model.options", params);
    }
}

fn apply(state: &mut State, env: &PageEnv, pick: Pick, target: Target, token: Option<String>, out: &mut Out) {
    let confirmed = token.is_some();
    if state.applying.is_some() || state.confirm.is_some() || !env.connected {
        return;
    }
    match (target, &env.session_id) {
        (Target::Session, Some(session_id)) => {
            let mut payload = json!({ "model": pick.model, "provider": pick.provider });
            // A confirmed resend presents the one-time token the gateway handed out.
            if let Some(token) = token {
                payload["confirm"] = json!(token);
            }
            out.mutate(PAGE, "set_session", session_id, "model", payload);
        }
        (Target::Session, None) => {
            out.notice("Open a chat session first, or set the model as the default.", true);
            return;
        }
        (Target::Default, _) => {
            let mut body = json!({ "scope": "main", "provider": pick.provider, "model": pick.model, "confirm_expensive_model": confirmed });
            let provider = state.options.ready().and_then(|o| o.providers.iter().find(|p| p.slug == pick.provider));
            if let Some(url) = provider.and_then(|p| p.api_url.as_deref()).filter(|url| !url.is_empty()) {
                body["base_url"] = json!(url);
            }
            out.http(PAGE, "set_default", HttpMethod::Post, "/api/model/set", Some(body));
        }
    }
    state.selected = Some(pick);
    state.applying = Some(target);
    state.session_at_apply = env.session_id.clone();
}

fn applied(
    state: &mut State,
    env: &PageEnv,
    target: Target,
    result: Result<Value, FetchError>,
    out: &mut Out,
) {
    if state.applying.take() != Some(target) {
        return;
    }
    if target == Target::Session && state.session_at_apply != env.session_id {
        out.notice("The model request was for a different chat.", false);
        return;
    }
    let Some(pick) = state.selected.clone() else {
        return;
    };
    let value = match result {
        Ok(value) => value,
        Err(error) => {
            out.notice(format!("Could not switch model: {}", error.message), true);
            return;
        }
    };
    let wants_confirm = value["confirm_required"] == json!(true) || value["status"] == json!("confirmation_required");
    if wants_confirm {
        let message = value["confirm_message"].as_str().unwrap_or("This model is expensive. Switch anyway?").to_string();
        let token = value["confirm"].as_str().unwrap_or_default().to_string();
        state.confirm = Some(Confirm { pick, target, message, token });
        return;
    }
    if value["ok"] == json!(false) {
        let reason = value["error"].as_str().or_else(|| value["message"].as_str()).unwrap_or("the gateway refused the model");
        out.notice(format!("Could not switch model: {reason}"), true);
        return;
    }
    if value["deferred"] == json!(true) || value["status"] == json!("deferred") {
        out.notice("Model change queued for the next turn.", false);
        return;
    }
    let warning = value["warning"].as_str().filter(|w| !w.is_empty()).map(|w| format!(" {w}")).unwrap_or_default();
    match target {
        Target::Session => {
            out.notice(format!("This session now uses {}.{warning}", pick.model), false);
            out.model = Some(pick.model.clone());
        }
        Target::Default => {
            out.notice(format!("New sessions will use {}.{warning}", pick.model), false);
            if env.session_id.is_none() {
                out.model = Some(pick.model.clone());
            }
        }
    }
    if let Remote::Ready(options) = &mut state.options {
        if target == Target::Session || env.session_id.is_none() {
            (options.model, options.provider) = (pick.model.clone(), pick.provider.clone());
        }
    }
    if target == Target::Default {
        out.get(PAGE, "info", "/api/model/info");
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Fetch, Source};
    use super::*;
    use crate::model::Command;

    fn options() -> Value {
        json!({
            "model": "sonnet-4.5", "provider": "anthropic",
            "providers": [
                { "slug": "anthropic", "name": "Anthropic", "models": ["sonnet-4.5", "opus-4.5"], "is_current": true },
                { "slug": "custom", "name": "Local", "models": ["mock-model"], "warning": "unreachable", "api_url": "http://127.0.0.1:1/v1" },
            ],
        })
    }

    fn env(session: Option<&str>) -> PageEnv {
        PageEnv { connected: true, session_id: session.map(str::to_string), profile_id: String::new() }
    }

    fn ui(state: &mut State, env: &PageEnv, name: &str, value: Value) -> Out {
        update(state, PageEvent::Ui { name: name.into(), value }, env)
    }

    fn fetched(state: &mut State, env: &PageEnv, tag: &str, result: Result<Value, FetchError>) -> Out {
        update(state, PageEvent::Fetched { tag: tag.into(), result }, env)
    }

    fn loaded(env: &PageEnv) -> State {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, env);
        fetched(&mut state, env, "options", Ok(options()));
        state
    }

    fn sources(out: &Out) -> Vec<&Source> {
        out.commands.iter().map(|command| match command {
            Command::Fetch { fetch: Fetch { source, .. } } => source,
            other => panic!("{other:?}"),
        }).collect()
    }

    #[test]
    fn opening_loads_info_and_the_sessions_options() {
        let mut state = State::default();
        assert!(update(&mut state, PageEvent::Opened, &PageEnv::default()).commands.is_empty(), "offline: nothing to ask");
        let out = update(&mut state, PageEvent::Opened, &env(Some("s1")));
        assert_eq!(sources(&out)[1], &Source::Rpc { method: "model.options".into(), params: json!({ "refresh": false, "session_id": "s1" }) });
        assert!(state.options.is_loading() && state.info.is_loading());
        fetched(&mut state, &env(Some("s1")), "options", Ok(options()));
        assert_eq!(state.options.ready().unwrap().providers.len(), 2);
        fetched(&mut state, &env(None), "options", Err(FetchError { status: 0, message: "boom".into() }));
        assert_eq!(state.options, Remote::Failed("boom".into()));
    }

    #[test]
    fn the_filter_narrows_models_and_marks_the_current_one() {
        let mut state = loaded(&env(None));
        let (rows, hidden) = state.rows();
        assert_eq!((rows.len(), hidden), (5, 0));
        assert!(matches!(rows[1], Row::Model { model: "sonnet-4.5", current: true, .. }));
        ui(&mut state, &env(None), "filter", json!("OPUS"));
        let (rows, _) = state.rows();
        assert!(matches!(rows.as_slice(), [Row::Provider(p), Row::Model { model: "opus-4.5", current: false, .. }] if p.slug == "anthropic"));
        ui(&mut state, &env(None), "filter", json!("local"));
        assert_eq!(state.rows().0.len(), 2, "a provider name match keeps all of its models");
    }

    #[test]
    fn session_confirmation_and_deferred_results_do_not_overwrite_another_chat() {
        let origin = env(Some("s1"));
        let mut state = loaded(&origin);
        for deferred in [true, false] {
            ui(
                &mut state,
                &origin,
                "select",
                json!({"provider":"custom","model":"mock-model"}),
            );
            ui(&mut state, &origin, "apply", json!("session"));
            let reply = if deferred {
                json!({"deferred":true})
            } else {
                json!({"status":"confirmation_required","confirm":"cost-token"})
            };
            let out = fetched(&mut state, &origin, "set_session", Ok(reply));
            assert!(out.model.is_none());
            assert_eq!(state.options.ready().unwrap().model, "sonnet-4.5");
            assert!(ui(&mut state, &env(Some("other")), "confirm", Value::Null)
                .commands
                .is_empty());
        }
    }

    #[test]
    fn a_pick_applies_to_the_open_session_through_session_mutate() {
        let env = env(Some("s1"));
        let mut state = loaded(&env);
        ui(&mut state, &env, "select", json!({ "provider": "custom", "model": "mock-model" }));
        let out = ui(&mut state, &env, "apply", json!("session"));
        let mutation = |payload| Source::Mutate { session_id: "s1".into(), operation: "model".into(), payload };
        assert_eq!(sources(&out), [&mutation(json!({ "model": "mock-model", "provider": "custom" }))]);
        assert_eq!(state.applying, Some(Target::Session));
        assert!(ui(&mut state, &env, "apply", json!("session")).commands.is_empty(), "one switch at a time");

        ui(
            &mut state,
            &env,
            "select",
            json!({"provider":"other","model":"another"}),
        );
        assert_eq!(state.selected.as_ref().unwrap().model, "mock-model");
        // A costly model comes back with a one-time token; confirming resends it.
        let refusal = json!({ "status": "confirmation_required", "confirm": "tok-1", "confirm_message": "costly" });
        fetched(&mut state, &env, "set_session", Ok(refusal));
        assert_eq!(state.confirm.as_ref().map(|c| c.message.as_str()), Some("costly"));
        let out = ui(&mut state, &env, "confirm", Value::Null);
        assert_eq!(sources(&out), [&mutation(json!({ "model": "mock-model", "provider": "custom", "confirm": "tok-1" }))]);

        let out = fetched(&mut state, &env, "set_session", Ok(json!({ "operation": "model", "revision": 4 })));
        assert_eq!(out.model.as_deref(), Some("mock-model"));
        assert!(out.notice.is_some_and(|n| !n.error && n.text.contains("mock-model")));
        assert_eq!(state.applying, None);
        // The provider now in use leads the list, its current model right under it.
        assert!(matches!(state.rows().0[0], Row::Provider(provider) if provider.slug == "custom"));
        assert!(matches!(state.rows().0[1], Row::Model { model: "mock-model", current: true, .. }));
    }

    #[test]
    fn the_default_goes_through_rest_and_an_expensive_model_asks_first() {
        let env = env(Some("s1"));
        let mut state = loaded(&env);
        ui(&mut state, &env, "select", json!({ "provider": "anthropic", "model": "opus-4.5" }));
        let out = ui(&mut state, &env, "apply", json!("default"));
        let body = |confirmed: bool| Some(json!({ "scope": "main", "provider": "anthropic", "model": "opus-4.5", "confirm_expensive_model": confirmed }));
        assert_eq!(sources(&out), [&Source::Http { method: HttpMethod::Post, path: "/api/model/set".into(), body: body(false) }]);

        let refusal = json!({ "ok": false, "confirm_required": true, "confirm_message": "opus costs a lot" });
        assert!(fetched(&mut state, &env, "set_default", Ok(refusal)).notice.is_none());
        assert_eq!(state.confirm.as_ref().unwrap().message, "opus costs a lot");

        let out = ui(&mut state, &env, "confirm", Value::Null);
        assert_eq!(sources(&out), [&Source::Http { method: HttpMethod::Post, path: "/api/model/set".into(), body: body(true) }]);
        let out = fetched(&mut state, &env, "set_default", Ok(json!({ "ok": true })));
        assert!(out.notice.is_some_and(|n| n.text.starts_with("New sessions will use opus-4.5")));
        assert_eq!(out.model, None, "the open session keeps its own model in the footer");
        assert_eq!(state.options.ready().unwrap().model, "sonnet-4.5");
    }

    #[test]
    fn failures_and_missing_sessions_are_reported() {
        let mut state = loaded(&env(None));
        ui(&mut state, &env(None), "select", json!({ "provider": "custom", "model": "mock-model" }));
        let out = ui(&mut state, &env(None), "apply", json!("session"));
        assert!(out.commands.is_empty() && out.notice.is_some_and(|n| n.error));
        let out = ui(&mut state, &env(None), "apply", json!("default"));
        let Source::Http { body: Some(body), .. } = sources(&out)[0] else { panic!("{out:?}") };
        assert_eq!(body["base_url"], "http://127.0.0.1:1/v1", "a custom endpoint is named by its URL");
        let out = fetched(&mut state, &env(None), "set_default", Err(FetchError { status: 503, message: "Restart required (HTTP 503)".into() }));
        assert_eq!(out.notice.unwrap().text, "Could not switch model: Restart required (HTTP 503)");
        assert_eq!(state.applying, None);
        ui(&mut state, &env(None), "apply", json!("default"));
        ui(&mut state, &env(None), "cancel_confirm", Value::Null);
        let out = fetched(&mut state, &env(None), "set_default", Ok(json!({ "ok": true })));
        assert_eq!(out.model.as_deref(), Some("mock-model"), "with no session open the footer follows the default");
    }
}
