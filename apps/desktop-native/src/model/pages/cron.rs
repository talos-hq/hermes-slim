//! Scheduled jobs page state: the job list, the selected job's recent runs, the
//! pause / resume / run now / delete actions and the create form.
//!
//! Every `/api/cron/jobs*` call names this window's profile (`?profile=<name>`): a
//! `native-http` grant is refused without it, because the default list scans every
//! profile. The name comes from `GET /api/profiles` (see `profiles::own_profile`).
//! Pause and resume are optimistic and roll back on refusal; run now and delete wait
//! for the gateway, and delete asks first.

use super::profiles::{own_profile, parse_profiles};
use super::{encode_segment, FetchError, HttpMethod, Out, PageEnv, PageEvent, Remote};
use crate::model::{Notice, Page};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const PAGE: Page = Page::Cron;
const RUNS_SHOWN: usize = 10;

/// One job of `GET /api/cron/jobs`.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Job {
    pub id: String,
    pub name: String,
    pub prompt: String,
    /// The schedule as the gateway words it (`0 9 * * *`, `every 60m`).
    pub schedule: String,
    pub enabled: bool,
    /// `scheduled`, `paused`, `completed`, …
    pub state: String,
    /// Local wall-clock times as `YYYY-MM-DD HH:MM`; empty when there is none.
    pub next_run: String,
    pub last_run: String,
    /// `ok`, `error`, or empty before the first run.
    pub last_status: String,
    pub last_error: String,
    pub deliver: String,
    /// A run is in flight right now.
    pub running: bool,
}

/// One run of `GET /api/cron/jobs/<id>/runs` (a session the job produced).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Run {
    pub id: String,
    pub title: String,
    /// Unix seconds.
    pub started_at: f64,
    pub ended_at: f64,
    pub end_reason: String,
    pub model: String,
    pub messages: u64,
    pub active: bool,
}

/// The "New job" form.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Form {
    pub open: bool,
    pub name: String,
    pub schedule: String,
    pub prompt: String,
    pub error: Option<String>,
    pub saving: bool,
}

/// A pause or resume waiting for the gateway, with the row to restore on refusal.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Pending {
    pub id: String,
    pub before: Job,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    /// This window's profile name, once known.
    pub profile: Option<String>,
    pub jobs: Remote<Vec<Job>>,
    /// The gateway has no cron API (HTTP 404).
    pub unavailable: bool,
    pub selected: Option<String>,
    /// Recent runs of the selected job.
    pub runs: Remote<Vec<Run>>,
    /// The job whose delete is waiting for "Delete" / "Keep".
    pub confirm_delete: Option<String>,
    pub pending: Vec<Pending>,
    /// Jobs with a run-now or delete request in flight.
    pub busy: Vec<String>,
    pub form: Form,
    pub flash: Option<Notice>,
    /// First visible row of the list.
    pub offset: usize,
}

impl State {
    pub fn selected(&self) -> Option<&Job> {
        let id = self.selected.as_deref()?;
        self.jobs.ready()?.iter().find(|job| job.id == id)
    }

    /// A request for this job is in flight: its buttons wait.
    pub fn is_busy(&self, id: &str) -> bool {
        self.busy.iter().any(|busy| busy == id) || self.pending.iter().any(|p| p.id == id)
    }

    fn job_mut(&mut self, id: &str) -> Option<&mut Job> {
        match &mut self.jobs {
            Remote::Ready(jobs) => jobs.iter_mut().find(|job| job.id == id),
            _ => None,
        }
    }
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

fn jobs_path(profile: &str) -> String {
    format!("/api/cron/jobs?profile={}", encode_segment(profile))
}

/// `/api/cron/jobs/<id><suffix>?profile=<profile>`.
fn job_path(profile: &str, id: &str, suffix: &str) -> String {
    format!(
        "/api/cron/jobs/{}{suffix}?profile={}",
        encode_segment(id),
        encode_segment(profile)
    )
}

fn load(state: &mut State, env: &PageEnv, out: &mut Out) {
    if !env.connected || state.jobs.is_loading() {
        return;
    }
    if state.jobs.ready().is_none() {
        state.jobs = Remote::Loading;
    }
    match state.profile.clone() {
        Some(profile) => {
            out.get(PAGE, "jobs", &jobs_path(&profile));
            load_runs(state, out);
        }
        None => out.get(PAGE, "profiles", "/api/profiles"),
    }
}

fn load_runs(state: &mut State, out: &mut Out) {
    let (Some(profile), Some(id)) = (state.profile.as_deref(), state.selected.as_deref()) else {
        return;
    };
    let path = format!("{}&limit={RUNS_SHOWN}", job_path(profile, id, "/runs"));
    out.get(PAGE, &format!("runs:{id}"), &path);
}

fn flash(state: &mut State, text: impl Into<String>, error: bool) {
    state.flash = Some(Notice {
        text: text.into(),
        error,
    });
}

fn ui(state: &mut State, name: &str, value: &Value, env: &PageEnv, out: &mut Out) {
    let text = value.as_str().unwrap_or_default();
    match name {
        "refresh" => {
            state.flash = None;
            load(state, env, out);
        }
        "dismiss" => state.flash = None,
        "scroll" => state.offset = value.as_u64().map_or(0, |n| n as usize),
        "select" if !state.form.open && state.selected.as_deref() != Some(text) => {
            state.selected = Some(text.to_string());
            state.confirm_delete = None;
            state.runs = Remote::Loading;
            load_runs(state, out);
        }
        "new" if !state.form.open => {
            state.confirm_delete = None;
            state.form = Form {
                open: true,
                ..Form::default()
            };
        }
        "cancel_new" if !state.form.saving => state.form = Form::default(),
        "form_name" => state.form.name = text.to_string(),
        "form_schedule" => {
            state.form.schedule = text.to_string();
            state.form.error = None;
        }
        "form_prompt" => state.form.prompt = text.to_string(),
        "create" => create(state, env, out),
        "delete" => state.confirm_delete = Some(text.to_string()),
        "cancel_delete" => state.confirm_delete = None,
        "pause" | "resume" | "run" | "confirm_delete" => act(state, name, text, env, out),
        _ => {}
    }
}

/// A request on one job. `pause` and `resume` change the row before the answer.
fn act(state: &mut State, action: &str, id: &str, env: &PageEnv, out: &mut Out) {
    let Some(profile) = state.profile.clone() else {
        return;
    };
    if state.form.open
        || (action == "confirm_delete"
            && (state.confirm_delete.as_deref() != Some(id)
                || state.selected.as_deref() != Some(id)))
        || state.is_busy(id)
    {
        return;
    }
    if !env.connected {
        flash(state, "Not connected to the gateway.", true);
        return;
    }
    let Some(job) = state.job_mut(id) else {
        return;
    };
    let before = job.clone();
    let (method, suffix) = match action {
        "pause" => {
            job.enabled = false;
            job.state = "paused".into();
            (HttpMethod::Post, "/pause")
        }
        "resume" => {
            job.enabled = true;
            job.state = "scheduled".into();
            (HttpMethod::Post, "/resume")
        }
        "run" => (HttpMethod::Post, "/trigger"),
        _ => (HttpMethod::Delete, ""),
    };
    if matches!(action, "pause" | "resume") {
        let id = id.to_string();
        state.pending.push(Pending { id, before });
    } else {
        state.busy.push(id.to_string());
    }
    state.flash = None;
    state.confirm_delete = None;
    let path = job_path(&profile, id, suffix);
    out.http(PAGE, &format!("{action}:{id}"), method, &path, None);
}

fn create(state: &mut State, env: &PageEnv, out: &mut Out) {
    let Some(profile) = state.profile.clone() else {
        return;
    };
    let form = &mut state.form;
    if form.saving {
        return;
    }
    let (name, schedule, prompt) = (form.name.trim(), form.schedule.trim(), form.prompt.trim());
    form.error = if schedule.is_empty() {
        Some("Give the job a schedule, such as `0 9 * * *` or `every 2h`.".into())
    } else if prompt.is_empty() {
        Some("Say what the agent should do each time the job runs.".into())
    } else if !env.connected {
        Some("Not connected to the gateway.".into())
    } else {
        None
    };
    if form.error.is_some() {
        return;
    }
    let body = json!({ "name": name, "schedule": schedule, "prompt": prompt });
    form.saving = true;
    out.http(
        PAGE,
        "create",
        HttpMethod::Post,
        &jobs_path(&profile),
        Some(body),
    );
}

fn fetched(
    state: &mut State,
    tag: &str,
    result: Result<Value, FetchError>,
    env: &PageEnv,
    out: &mut Out,
) {
    let (kind, id) = tag.split_once(':').unwrap_or((tag, ""));
    match kind {
        "profiles" => {
            let own = result.and_then(|value| {
                parse_profiles(&value)
                    .and_then(|profiles| own_profile(&profiles, &env.profile_id))
                    .ok_or_else(|| FetchError {
                        status: 0,
                        message: "Could not tell which profile this window is attached to.".into(),
                    })
            });
            match own {
                Ok(profile) => {
                    out.get(PAGE, "jobs", &jobs_path(&profile));
                    state.profile = Some(profile);
                }
                Err(error) => {
                    state.unavailable = error.status == 404;
                    state.jobs = Remote::Failed(error.message);
                }
            }
        }
        "jobs" => {
            state.unavailable = matches!(&result, Err(error) if error.status == 404);
            state.jobs = Remote::settle(result, |value| {
                Some(value.as_array()?.iter().map(parse_job).collect())
            });
            state.pending.clear();
        }
        // Only the selected job's runs are shown; a late answer for another is dropped.
        "runs" if state.selected.as_deref() == Some(id) => {
            state.runs = Remote::settle(result, |value| {
                Some(value["runs"].as_array()?.iter().map(parse_run).collect())
            });
        }
        "pause" | "resume" => paused(state, kind, id, result),
        "run" => {
            state.busy.retain(|busy| busy != id);
            match result {
                Ok(value) => {
                    let job = replace(state, id, &value);
                    flash(
                        state,
                        format!("{job} was started. Refresh to see the run."),
                        false,
                    );
                    if state.selected.as_deref() == Some(id) {
                        load_runs(state, out);
                    }
                }
                Err(error) => flash(state, format!("Run now failed: {}", error.message), true),
            }
        }
        "confirm_delete" => deleted(state, id, result),
        "create" => created(state, result),
        _ => {}
    }
}

/// Put the gateway's version of a job in its row; returns the job's display name.
fn replace(state: &mut State, id: &str, value: &Value) -> String {
    let fresh = parse_job(value);
    match state.job_mut(id) {
        Some(job) if fresh.id == id => {
            *job = fresh;
            label(job)
        }
        Some(job) => label(job),
        None => id.to_string(),
    }
}

/// What a job is called on screen: its name, or its id when it has none.
pub fn label(job: &Job) -> String {
    if job.name.trim().is_empty() {
        job.id.clone()
    } else {
        job.name.trim().to_string()
    }
}

fn paused(state: &mut State, action: &str, id: &str, result: Result<Value, FetchError>) {
    let before = state
        .pending
        .iter()
        .position(|pending| pending.id == id)
        .map(|index| state.pending.remove(index).before);
    match result {
        Ok(value) => {
            let job = replace(state, id, &value);
            let verb = if action == "pause" { "paused" } else { "resumed" };
            flash(state, format!("{job} {verb}."), false);
        }
        Err(error) => {
            if let (Some(before), Some(job)) = (before, state.job_mut(id)) {
                *job = before;
            }
            let verb = if action == "pause" { "paused" } else { "resumed" };
            flash(state, format!("Not {verb}: {}", error.message), true);
        }
    }
}

fn deleted(state: &mut State, id: &str, result: Result<Value, FetchError>) {
    state.busy.retain(|busy| busy != id);
    match result {
        Ok(_) => {
            let name = state.job_mut(id).map_or_else(|| id.to_string(), |job| label(job));
            if let Remote::Ready(jobs) = &mut state.jobs {
                jobs.retain(|job| job.id != id);
            }
            if state.selected.as_deref() == Some(id) {
                state.selected = None;
                state.runs = Remote::Idle;
            }
            flash(state, format!("{name} deleted."), false);
        }
        Err(error) => flash(state, format!("Not deleted: {}", error.message), true),
    }
}

fn created(state: &mut State, result: Result<Value, FetchError>) {
    state.form.saving = false;
    match result {
        Ok(value) => {
            let job = parse_job(&value);
            flash(state, format!("{} created.", label(&job)), false);
            state.form = Form::default();
            state.selected = Some(job.id.clone());
            state.confirm_delete = None;
            // A new job has not run yet: no need to ask.
            state.runs = Remote::Ready(Vec::new());
            match &mut state.jobs {
                Remote::Ready(jobs) => jobs.push(job),
                other => *other = Remote::Ready(vec![job]),
            }
        }
        Err(error) => state.form.error = Some(error.message),
    }
}

/// `2026-12-25T09:00:00-08:00` as `2026-12-25 09:00` (the gateway's local time).
fn short_time(value: &Value) -> String {
    let text = value.as_str().unwrap_or_default();
    match (text.get(..10), text.get(11..16)) {
        (Some(date), Some(time)) if text.as_bytes().get(10) == Some(&b'T') => {
            format!("{date} {time}")
        }
        _ => String::new(),
    }
}

fn parse_job(row: &Value) -> Job {
    let text = |key: &str| row[key].as_str().unwrap_or_default().to_string();
    let schedule = match row["schedule_display"].as_str() {
        Some(display) => display.to_string(),
        None => row["schedule"]["display"]
            .as_str()
            .unwrap_or_default()
            .to_string(),
    };
    Job {
        id: text("id"),
        name: text("name"),
        prompt: text("prompt"),
        schedule,
        enabled: row["enabled"].as_bool().unwrap_or(false),
        state: text("state"),
        next_run: short_time(&row["next_run_at"]),
        last_run: short_time(&row["last_run_at"]),
        last_status: text("last_status"),
        last_error: text("last_error"),
        deliver: text("deliver"),
        running: row["live_execution"].is_object(),
    }
}

fn parse_run(row: &Value) -> Run {
    let text = |key: &str| row[key].as_str().unwrap_or_default().to_string();
    Run {
        id: text("id"),
        title: text("title"),
        started_at: row["started_at"].as_f64().unwrap_or(0.0),
        ended_at: row["ended_at"].as_f64().unwrap_or(0.0),
        end_reason: text("end_reason"),
        model: text("model"),
        messages: row["message_count"].as_u64().unwrap_or(0),
        active: row["is_active"].as_bool().unwrap_or(false),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::pages::{Fetch, Source};
    use crate::model::Command;

    // Answers recorded from an isolated gateway (`e2e/harness.py`), paths scrubbed.
    const PROFILES: &str = include_str!("../../../testdata/pages/profiles.json");
    const JOBS: &str = include_str!("../../../testdata/pages/cron-jobs.json");
    const CREATED: &str = include_str!("../../../testdata/pages/cron-job-created.json");
    const PAUSED: &str = include_str!("../../../testdata/pages/cron-job-paused.json");
    const TRIGGERED: &str = include_str!("../../../testdata/pages/cron-job-triggered.json");
    const RUNS: &str = include_str!("../../../testdata/pages/cron-runs.json");
    /// The recorded "Morning brief" job.
    const JOB: &str = "587fd1cfc9d5";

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

    fn paths(out: &Out) -> Vec<String> {
        requests(out).into_iter().map(|r| r.1).collect()
    }

    fn loaded() -> State {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, &online());
        answer(&mut state, "profiles", Ok(recorded(PROFILES)));
        answer(&mut state, "jobs", Ok(recorded(JOBS)));
        state
    }

    fn job(state: &State) -> &Job {
        state
            .jobs
            .ready()
            .unwrap()
            .iter()
            .find(|job| job.id == JOB)
            .expect("the recorded job")
    }

    #[test]
    fn opening_finds_the_windows_profile_then_lists_its_jobs() {
        let mut state = State::default();
        assert!(update(&mut state, PageEvent::Opened, &PageEnv::default())
            .commands
            .is_empty());
        let out = update(&mut state, PageEvent::Opened, &online());
        assert_eq!(paths(&out), ["/api/profiles"]);
        assert!(state.jobs.is_loading());

        let out = answer(&mut state, "profiles", Ok(recorded(PROFILES)));
        assert_eq!(state.profile.as_deref(), Some("default"));
        assert_eq!(paths(&out), ["/api/cron/jobs?profile=default"]);

        answer(&mut state, "jobs", Ok(recorded(JOBS)));
        let jobs = state.jobs.ready().unwrap();
        assert_eq!(jobs.len(), 2);
        let brief = job(&state);
        assert_eq!(
            (brief.name.as_str(), brief.schedule.as_str()),
            ("Morning brief", "0 9 * * *")
        );
        assert_eq!(brief.next_run, "2026-12-25 09:00");
        assert_eq!(brief.last_run, "2026-12-24 17:56");
        assert_eq!(brief.last_status, "ok");
        assert!(brief.enabled && !brief.running);
        assert_eq!(jobs[1].schedule, "every 60m");
        assert_eq!(jobs[1].last_status, "", "never ran");

        // Reopening goes straight to the jobs and keeps the rows up meanwhile.
        let out = update(&mut state, PageEvent::Opened, &online());
        assert_eq!(paths(&out), ["/api/cron/jobs?profile=default"]);
        assert_eq!(state.jobs.ready().map(Vec::len), Some(2));
    }

    #[test]
    fn empty_failed_and_missing_lists_are_different_states() {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, &online());
        answer(&mut state, "profiles", Ok(recorded(PROFILES)));
        answer(&mut state, "jobs", Ok(json!([])));
        assert_eq!(state.jobs, Remote::Ready(vec![]));

        // Recorded: a request without `?profile=` is refused with this detail.
        answer(
            &mut state,
            "jobs",
            refused(403, "profile_scope_mismatch (HTTP 403)"),
        );
        assert_eq!(
            state.jobs,
            Remote::Failed("profile_scope_mismatch (HTTP 403)".into())
        );
        assert!(!state.unavailable);
        answer(&mut state, "jobs", refused(404, "Not Found (HTTP 404)"));
        assert!(state.unavailable);

        // A window whose profile is not in the list cannot name it: say so.
        let mut state = State::default();
        let nowhere = PageEnv {
            profile_id: "/elsewhere/profiles/ghost".into(),
            ..online()
        };
        update(&mut state, PageEvent::Opened, &nowhere);
        let event = PageEvent::Fetched {
            tag: "profiles".into(),
            result: Ok(recorded(PROFILES)),
        };
        assert!(update(&mut state, event, &nowhere).commands.is_empty());
        assert!(matches!(&state.jobs, Remote::Failed(text) if text.contains("which profile")));
    }

    #[test]
    fn selecting_a_job_loads_its_recent_runs() {
        let mut state = loaded();
        let out = ui(&mut state, "select", json!(JOB));
        assert_eq!(
            paths(&out),
            [format!("/api/cron/jobs/{JOB}/runs?profile=default&limit=10")]
        );
        assert!(state.runs.is_loading());
        // A late answer for another job is dropped.
        answer(&mut state, "runs:other", Ok(json!({ "runs": [] })));
        assert!(state.runs.is_loading());

        answer(&mut state, &format!("runs:{JOB}"), Ok(recorded(RUNS)));
        let runs = state.runs.ready().unwrap();
        assert_eq!(runs.len(), 1);
        assert_eq!(runs[0].title, "Morning brief · Dec 24 17:55");
        assert_eq!(runs[0].end_reason, "cron_complete");
        assert_eq!((runs[0].messages, runs[0].active), (2, false));
        assert!(runs[0].ended_at > runs[0].started_at);
        assert!(ui(&mut state, "select", json!(JOB)).commands.is_empty());
    }

    #[test]
    fn pause_is_optimistic_and_takes_the_gateways_row() {
        let mut state = loaded();
        let out = ui(&mut state, "pause", json!(JOB));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Post,
                format!("/api/cron/jobs/{JOB}/pause?profile=default"),
                None
            )]
        );
        assert!(!job(&state).enabled && job(&state).state == "paused");
        assert!(state.is_busy(JOB));
        assert!(ui(&mut state, "resume", json!(JOB)).commands.is_empty());

        answer(&mut state, &format!("pause:{JOB}"), Ok(recorded(PAUSED)));
        assert!(!state.is_busy(JOB));
        assert_eq!(job(&state).state, "paused");
        assert_eq!(
            state.flash.as_ref().map(|f| f.text.as_str()),
            Some("Morning brief paused.")
        );
    }

    #[test]
    fn a_refused_pause_or_resume_restores_the_row() {
        let mut state = loaded();
        let before = job(&state).clone();
        ui(&mut state, "pause", json!(JOB));
        // Recorded: acting on a deleted job answers 404 with this detail.
        answer(
            &mut state,
            &format!("pause:{JOB}"),
            refused(404, "Job not found (HTTP 404)"),
        );
        assert_eq!(job(&state), &before, "rolled back");
        assert!(!state.is_busy(JOB));
        let flash = state.flash.clone().unwrap();
        assert!(flash.error && flash.text == "Not paused: Job not found (HTTP 404)");
        assert!(!state.unavailable, "a missing job is not a missing feature");

        // Nothing changes, and nothing is sent, without a gateway.
        let event = PageEvent::Ui {
            name: "pause".into(),
            value: json!(JOB),
        };
        let offline = PageEnv::default();
        assert!(update(&mut state, event, &offline).commands.is_empty());
        assert_eq!(job(&state), &before);
    }

    #[test]
    fn run_now_waits_for_the_gateway_then_reloads_the_selected_jobs_runs() {
        let mut state = loaded();
        ui(&mut state, "select", json!(JOB));
        let out = ui(&mut state, "run", json!(JOB));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Post,
                format!("/api/cron/jobs/{JOB}/trigger?profile=default"),
                None
            )]
        );
        assert!(state.is_busy(JOB));
        assert!(ui(&mut state, "run", json!(JOB)).commands.is_empty());

        let out = answer(&mut state, &format!("run:{JOB}"), Ok(recorded(TRIGGERED)));
        assert!(!state.is_busy(JOB));
        assert_eq!(
            paths(&out),
            [format!("/api/cron/jobs/{JOB}/runs?profile=default&limit=10")]
        );
        assert!(state.flash.as_ref().is_some_and(|f| !f.error));

        ui(&mut state, "run", json!(JOB));
        answer(
            &mut state,
            &format!("run:{JOB}"),
            refused(500, "scheduler is down (HTTP 500)"),
        );
        let flash = state.flash.clone().unwrap();
        assert!(flash.error && flash.text.contains("scheduler is down"));
    }

    #[test]
    fn delete_asks_first_and_removes_the_row_only_on_success() {
        let mut state = loaded();
        ui(&mut state, "select", json!(JOB));
        assert!(ui(&mut state, "delete", json!(JOB)).commands.is_empty());
        assert_eq!(state.confirm_delete.as_deref(), Some(JOB));
        ui(&mut state, "cancel_delete", Value::Null);
        assert_eq!(state.confirm_delete, None);
        assert!(ui(&mut state, "confirm_delete", json!(JOB))
            .commands
            .is_empty());
        ui(&mut state, "delete", json!(JOB));
        ui(&mut state, "new", Value::Null);
        ui(&mut state, "select", json!("another"));
        assert_eq!(state.selected.as_deref(), Some(JOB));
        assert!(state.confirm_delete.is_none());
        ui(&mut state, "cancel_new", Value::Null);

        ui(&mut state, "delete", json!(JOB));
        let out = ui(&mut state, "confirm_delete", json!(JOB));
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Delete,
                format!("/api/cron/jobs/{JOB}?profile=default"),
                None
            )]
        );
        assert_eq!(state.confirm_delete, None);
        assert_eq!(state.jobs.ready().map(Vec::len), Some(2), "still listed");

        answer(
            &mut state,
            &format!("confirm_delete:{JOB}"),
            refused(500, "disk full (HTTP 500)"),
        );
        assert_eq!(state.jobs.ready().map(Vec::len), Some(2));
        assert!(state.flash.as_ref().is_some_and(|f| f.error));

        ui(&mut state, "confirm_delete", json!(JOB));
        answer(
            &mut state,
            &format!("confirm_delete:{JOB}"),
            Ok(json!({ "ok": true })),
        );
        let left: Vec<&str> = state
            .jobs
            .ready()
            .unwrap()
            .iter()
            .map(|job| job.name.as_str())
            .collect();
        assert_eq!(left, ["Hourly check"]);
        assert_eq!((state.selected.clone(), &state.runs), (None, &Remote::Idle));
        assert_eq!(
            state.flash.as_ref().map(|f| f.text.as_str()),
            Some("Morning brief deleted.")
        );
    }

    #[test]
    fn the_create_form_validates_posts_and_selects_the_new_job() {
        let mut state = State::default();
        update(&mut state, PageEvent::Opened, &online());
        answer(&mut state, "profiles", Ok(recorded(PROFILES)));
        answer(&mut state, "jobs", Ok(json!([])));

        ui(&mut state, "new", Value::Null);
        assert!(state.form.open);
        assert!(ui(&mut state, "create", Value::Null).commands.is_empty());
        assert!(state.form.error.as_deref().unwrap().contains("schedule"));
        ui(&mut state, "form_schedule", json!("0 9 * * *"));
        assert_eq!(state.form.error, None);
        assert!(ui(&mut state, "create", Value::Null).commands.is_empty());
        assert!(state.form.error.as_deref().unwrap().contains("agent should do"));

        ui(&mut state, "form_name", json!("Morning brief"));
        ui(&mut state, "form_prompt", json!("Summarize my inbox."));
        let out = ui(&mut state, "create", Value::Null);
        let body =
            json!({ "name": "Morning brief", "schedule": "0 9 * * *", "prompt": "Summarize my inbox." });
        assert_eq!(
            requests(&out),
            [(
                HttpMethod::Post,
                "/api/cron/jobs?profile=default".to_string(),
                Some(body)
            )]
        );
        assert!(state.form.saving);
        assert!(ui(&mut state, "create", Value::Null).commands.is_empty());

        answer(&mut state, "create", Ok(recorded(CREATED)));
        assert_eq!(state.form, Form::default());
        assert_eq!(state.selected.as_deref(), Some(JOB));
        assert_eq!(state.runs, Remote::Ready(vec![]));
        assert_eq!(job(&state).next_run, "2026-12-25 09:00");
        assert_eq!(
            state.flash.as_ref().map(|f| f.text.as_str()),
            Some("Morning brief created.")
        );
    }

    #[test]
    fn a_refused_create_keeps_the_form_with_the_gateways_reason() {
        let mut state = loaded();
        ui(&mut state, "new", Value::Null);
        ui(&mut state, "form_schedule", json!("not a schedule"));
        ui(&mut state, "form_prompt", json!("x"));
        ui(&mut state, "create", Value::Null);
        // Recorded: POST with an unparseable schedule answers 400 starting like this.
        let reason = "Invalid schedule 'not a schedule'. Use:\n  - Interval: '30m', 'every 30m', 'every 2h' (recurring) (HTTP 400)";
        answer(&mut state, "create", refused(400, reason));
        assert!(state.form.open && !state.form.saving);
        assert_eq!(state.form.error.as_deref(), Some(reason));
        assert_eq!(state.form.schedule, "not a schedule");
        assert_eq!(state.jobs.ready().map(Vec::len), Some(2));

        ui(&mut state, "cancel_new", Value::Null);
        assert_eq!(state.form, Form::default());
    }
}
