//! Scheduled jobs page: the job list on the left; on the right the selected job (its
//! actions, facts, prompt and recent runs) or the "New job" form. State and fetches live
//! in `model/pages/cron.rs`.
//!
//! Every button sits in a row at a known height (the toolbar, or the action row that
//! heads the right column) so `--dump-state` can say where it is; nothing clickable
//! lives below text that wraps.

use super::capabilities::{
    facts, flash, header, state_card, Cursor, BUTTON_ROW_H, GRID_INSET, GRID_ROW_H, LINE_H, ROW_H,
};
use super::page_frame;
use crate::model::pages::cron::{label, Form, Job, Run, State};
use crate::model::pages::Remote;
use crate::model::{AppState, Page};
use crate::theme;
use crate::view::widgets::{age, button_width, fit};
use crate::view::{ViewCtx, CARD_PAD};
use kernal_api::gfx::{Column, ColumnAlign, Frame, ScrollOptions, TextRole};
use serde_json::{json, Value};

const PAGE: Page = Page::Cron;
const NAME_W: f32 = 170.0;
const SCHEDULE_W: f32 = 120.0;
const NEXT_W: f32 = 120.0;
const LAST_W: f32 = 44.0;
const FORM_LABEL_W: f32 = 70.0;
const FORM_FIELD_W: f32 = 290.0;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let page = &state.pages.cron;
    page_frame(f, state, ctx, |f, ctx| {
        let mut at = header(
            f,
            ctx,
            state.theme,
            "Scheduled jobs",
            "Prompts the agent runs on a schedule, in this window's profile.",
        );
        let jobs = page.jobs.ready().map_or(&[][..], Vec::as_slice);
        let reserved = BUTTON_ROW_H
            + if page.flash.is_some() {
                BUTTON_ROW_H
            } else {
                0.0
            };
        // One grid row is the column header.
        let fit_rows = at.rows_that_fit(reserved).saturating_sub(1).max(3);
        let offset = page.offset.min(jobs.len().saturating_sub(1));
        toolbar(f, state, page, ctx, &mut at, (offset, fit_rows, jobs.len()));
        flash(f, ctx, PAGE, page.flash.as_ref(), &mut at);
        if page.unavailable {
            state_card(
                f,
                state.theme,
                "Not available",
                "This gateway has no scheduled-jobs API (it answered 404). Update Hermes to manage jobs here.",
            );
            return;
        }
        match &page.jobs {
            Remote::Idle => state_card(
                f,
                state.theme,
                "Not connected",
                "Connect to a gateway to see its scheduled jobs.",
            ),
            Remote::Loading => f.status("Loading…", TextRole::Accent),
            Remote::Failed(message) => {
                state_card(f, state.theme, "Could not load the jobs", message);
            }
            Remote::Ready(_) if jobs.is_empty() && page.form.open => {
                side(f, state, page, ctx, &at);
            }
            Remote::Ready(_) if jobs.is_empty() => state_card(
                f,
                state.theme,
                "No scheduled jobs",
                "Use New job to have the agent run a prompt on a schedule, such as a morning brief.",
            ),
            Remote::Ready(_) => {
                let shown = &jobs[offset..(offset + fit_rows).min(jobs.len())];
                f.horizontal(|f| {
                    list(f, state, page, ctx, &at, shown);
                    f.vertical(|f| side(f, state, page, ctx, &at));
                });
            }
        }
    });
}

fn toolbar(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &mut Cursor,
    (offset, fit_rows, total): (usize, usize, usize),
) {
    let y = at.y;
    f.horizontal(|f| {
        let ready = page.profile.is_some() && !page.form.open;
        if button(f, ctx, y, ready, "New job", "new") {
            ctx.page_ui(PAGE, "new", Value::Null);
        }
        if button(f, ctx, y, true, "Refresh", "refresh") {
            ctx.page_ui(PAGE, "refresh", Value::Null);
        }
        if total > fit_rows {
            let last = (offset + fit_rows).min(total);
            let text = format!("{}–{last} of {total}", offset + 1);
            f.styled_label(&text, theme::muted(state.theme));
            let back = json!(offset.saturating_sub(fit_rows));
            if button(f, ctx, y, offset > 0, "Previous", "prev") {
                ctx.page_ui(PAGE, "scroll", back);
            }
            let forward = json!(offset + fit_rows);
            if button(f, ctx, y, last < total, "Next", "next") {
                ctx.page_ui(PAGE, "scroll", forward);
            }
        }
    });
    at.y += BUTTON_ROW_H;
}

/// A plain button in a row at height `y`: `cron.action.<id>`; true when clicked.
fn button(
    f: &mut Frame<'_>,
    ctx: &mut ViewCtx,
    y: f32,
    enabled: bool,
    text: &str,
    id: &str,
) -> bool {
    let x = ctx.right_edge() - f.available_width();
    if enabled {
        ctx.hit(
            format!("cron.action.{id}"),
            [x, y, button_width(f, text), ROW_H],
        );
    }
    f.enabled(enabled, |f| f.button(text))
}

fn column(width: f32) -> Column {
    Column {
        width,
        align: ColumnAlign::Left,
    }
}

fn list(
    f: &mut Frame<'_>,
    state: &AppState,
    page: &State,
    ctx: &mut ViewCtx,
    at: &Cursor,
    shown: &[Job],
) {
    let columns = [
        column(NAME_W),
        column(SCHEDULE_W),
        column(NEXT_W),
        column(LAST_W),
    ];
    let muted = theme::muted(state.theme);
    let size = theme::TEXT_SIZE;
    let drawn = f.grid("cron.list", &columns, |grid| {
        for title in ["Job", "Schedule", "Next run", "Last"] {
            grid.cell(|f| f.styled_label(title, theme::muted_small(state.theme)));
        }
        for (index, job) in shown.iter().enumerate() {
            let y = at.y + GRID_INSET + GRID_ROW_H * (index + 1) as f32;
            ctx.hit(format!("cron.row.{}", job.id), [at.left, y, NAME_W, ROW_H]);
            let selected = page.selected.as_deref() == Some(job.id.as_str());
            let clicked = grid.cell(|f| {
                let name = fit(f, &label(job), size, NAME_W - 12.0);
                f.selectable_row(&name, selected)
            });
            if clicked && !selected {
                ctx.page_ui(PAGE, "select", json!(job.id));
            }
            grid.cell(|f| f.styled_label(&fit(f, &job.schedule, size, SCHEDULE_W), muted));
            let next = if job.enabled {
                job.next_run.as_str()
            } else {
                "paused"
            };
            grid.cell(|f| f.styled_label(&fit(f, next, size, NEXT_W), muted));
            grid.cell(|f| match job.last_status.as_str() {
                "" => f.styled_label("-", muted),
                "ok" => f.styled_label("ok", muted),
                other => f.styled_label(
                    &fit(f, other, size, LAST_W),
                    theme::destructive(state.theme),
                ),
            });
        }
    });
    if drawn.is_err() {
        f.label("Scheduled jobs");
    }
}

/// The right column: an action row at the cursor's height, then the form or the job.
fn side(f: &mut Frame<'_>, state: &AppState, page: &State, ctx: &mut ViewCtx, at: &Cursor) {
    let muted = theme::muted(state.theme);
    let y = at.y;
    let job = page.selected();
    f.horizontal(|f| {
        if page.form.open {
            let saving = page.form.saving;
            let text = if saving { "Creating…" } else { "Create job" };
            if button(f, ctx, y, !saving, text, "create") {
                ctx.page_ui(PAGE, "create", Value::Null);
            }
            if button(f, ctx, y, !saving, "Cancel", "cancel") {
                ctx.page_ui(PAGE, "cancel_new", Value::Null);
            }
        } else if let Some(job) = job {
            let id = json!(job.id);
            let free = !page.is_busy(&job.id);
            if page.confirm_delete.as_deref() == Some(job.id.as_str()) {
                let question = format!("Delete {}? Its schedule is removed.", label(job));
                f.styled_label(&question, theme::destructive(state.theme));
                if button(f, ctx, y, free, "Delete", "confirm_delete") {
                    ctx.page_ui(PAGE, "confirm_delete", id);
                }
                if button(f, ctx, y, true, "Keep", "cancel_delete") {
                    ctx.page_ui(PAGE, "cancel_delete", Value::Null);
                }
            } else {
                if job.enabled {
                    if button(f, ctx, y, free, "Pause", "pause") {
                        ctx.page_ui(PAGE, "pause", id.clone());
                    }
                } else {
                    if button(f, ctx, y, free, "Resume", "resume") {
                        ctx.page_ui(PAGE, "resume", id.clone());
                    }
                }
                if button(f, ctx, y, free, "Run now", "run") {
                    ctx.page_ui(PAGE, "run", id.clone());
                }
                if button(f, ctx, y, free, "Delete", "delete") {
                    ctx.page_ui(PAGE, "delete", id);
                }
            }
        } else {
            f.styled_label("Pick a job to see its runs and actions.", muted);
        }
    });
    let height = (at.rest() - BUTTON_ROW_H).max(40.0);
    let view = ScrollOptions::new("cron.side", height);
    let left = ctx.right_edge() - f.available_width();
    let _ = f.scroll_with(&view, |f| {
        if page.form.open {
            form(f, state, &page.form, ctx, left, y + BUTTON_ROW_H);
        } else if let Some(job) = job {
            detail(f, state, page, job);
        }
    });
}

fn form(f: &mut Frame<'_>, state: &AppState, form: &Form, ctx: &mut ViewCtx, left: f32, top: f32) {
    let muted = theme::muted(state.theme);
    f.card(|f| {
        f.styled_label("New scheduled job", theme::strong());
        let field_x = left + CARD_PAD.0 + FORM_LABEL_W + theme::SPACING;
        let grid_top = top + CARD_PAD.1 + LINE_H + GRID_INSET;
        let columns = [column(FORM_LABEL_W), column(FORM_FIELD_W)];
        let fields = [
            ("Name", "name", &form.name),
            ("Schedule", "schedule", &form.schedule),
        ];
        let drawn = f.grid("cron.form", &columns, |grid| {
            for (index, (title, id, text)) in fields.into_iter().enumerate() {
                grid.cell(|f| f.styled_label(title, muted));
                let y = grid_top + GRID_ROW_H * index as f32;
                ctx.hit(
                    format!("cron.form.{id}"),
                    [field_x, y, super::capabilities::FIELD_W, ROW_H],
                );
                let mut value = text.clone();
                if grid.cell(|f| f.text_field(&mut value)) {
                    ctx.page_ui(PAGE, &format!("form_{id}"), json!(value));
                }
            }
        });
        if drawn.is_err() {
            f.label("New scheduled job");
        }
        f.styled_label("Prompt", muted);
        let area_y = grid_top + GRID_ROW_H * 2.0 + LINE_H;
        let area_w = f.available_width();
        ctx.hit(
            "cron.form.prompt",
            [left + CARD_PAD.0, area_y, area_w, 60.0],
        );
        let mut prompt = form.prompt.clone();
        if f.text_area(&mut prompt, 4) {
            ctx.page_ui(PAGE, "form_prompt", json!(prompt));
        }
        if let Some(error) = &form.error {
            f.styled_label(error, theme::destructive(state.theme));
        }
        f.styled_label(
            "Schedule: a cron expression (0 9 * * *), an interval (every 2h), a phrase (weekdays at 9am) or a one-shot delay (in 30m). The job delivers to the local log; set other targets with `hermes cron`.",
            theme::muted_small(state.theme),
        );
    });
}

fn detail(f: &mut Frame<'_>, state: &AppState, page: &State, job: &Job) {
    let muted = theme::muted(state.theme);
    f.card(|f| {
        f.horizontal(|f| {
            f.styled_label(&label(job), theme::strong());
            if job.running {
                f.status("running", TextRole::Accent);
            } else if job.enabled {
                f.status(&job.state, TextRole::Success);
            } else {
                f.status(&job.state, TextRole::Warning);
            }
        });
        let last = match (job.last_run.as_str(), job.last_status.as_str()) {
            ("", _) => "never".to_string(),
            (when, "") => when.to_string(),
            (when, status) => format!("{when} · {status}"),
        };
        let none = |text: &str| {
            if text.is_empty() {
                "-".to_string()
            } else {
                text.to_string()
            }
        };
        let mut lines = vec![
            ("Schedule".to_string(), none(&job.schedule)),
            ("Next run".to_string(), none(&job.next_run)),
            ("Last run".to_string(), last),
            ("Delivers to".to_string(), none(&job.deliver)),
        ];
        if !job.last_error.is_empty() {
            lines.push(("Last error".to_string(), job.last_error.clone()));
        }
        facts(f, state.theme, &lines);
        f.styled_label("Prompt", muted);
        f.label(&job.prompt);
    });
    f.card(|f| {
        f.styled_label("Recent runs", theme::strong());
        match &page.runs {
            Remote::Idle | Remote::Loading => f.status("Loading…", TextRole::Accent),
            Remote::Failed(message) => f.status(message, TextRole::Danger),
            Remote::Ready(runs) if runs.is_empty() => {
                f.styled_label("No runs yet. Run now starts one.", muted);
            }
            Remote::Ready(runs) => {
                for run in runs {
                    run_line(f, state, run);
                }
            }
        }
    });
}

fn run_line(f: &mut Frame<'_>, state: &AppState, run: &Run) {
    let muted = theme::muted(state.theme);
    f.horizontal(|f| {
        let title = if run.title.is_empty() {
            &run.id
        } else {
            &run.title
        };
        let title = fit(f, title, theme::TEXT_SIZE, 250.0);
        if run.active {
            f.status(&title, TextRole::Accent);
        } else if run.end_reason.contains("error") || run.end_reason.contains("fail") {
            f.status(&title, TextRole::Danger);
        } else {
            f.status(&title, TextRole::Success);
        }
        let mut parts = Vec::new();
        let started = age(state.now, run.started_at);
        if !started.is_empty() {
            parts.push(if started == "now" {
                "just now".to_string()
            } else {
                format!("{started} ago")
            });
        }
        if run.active {
            parts.push("running".to_string());
        } else if run.ended_at > run.started_at {
            parts.push(duration(run.ended_at - run.started_at));
        }
        parts.push(format!("{} messages", run.messages));
        if !run.model.is_empty() {
            parts.push(run.model.clone());
        }
        f.styled_label(&parts.join(" · "), muted);
    });
}

fn duration(seconds: f64) -> String {
    if seconds < 60.0 {
        format!("{seconds:.1}s")
    } else {
        let whole = seconds as u64;
        format!("{}m {:02}s", whole / 60, whole % 60)
    }
}
