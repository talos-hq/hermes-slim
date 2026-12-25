//! Composer: the prompt box (Enter sends, Shift+Enter adds a line; one row at rest,
//! growing with the draft), Send / Stop.

use super::widgets::{card, danger_button, hint, push_right};
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, AppState};
use kernal_api::gfx::{ButtonKind, Frame, TextAreaOptions};

const MAX_ROWS: usize = 8;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let ready = state.connection.is_ready();
    let running = state.active.as_ref().is_some_and(|s| s.running);
    let stopping = state.active.as_ref().is_some_and(|s| s.stopping);
    card(f, state.theme, |f| {
        let mut text = state.composer.clone();
        let placeholder = match (ready, state.active.is_some()) {
            (false, _) => "Waiting for the Hermes gateway…",
            (true, false) => "What are we building?",
            (true, true) => "Send a follow-up",
        };
        let options = TextAreaOptions::new()
            .placeholder(placeholder)
            .rows(1, MAX_ROWS)
            .submit_on_enter(true);
        if ready {
            ctx.focus_field(f, FocusOwner::Composer);
        }
        let output = ctx.track_if(f, ready, "composer.input", |f| {
            f.enabled(ready, |f| f.text_area_with(&mut text, &options))
        });
        if output.changed && text != state.composer {
            ctx.emit(Action::ComposerEdited { text: text.clone() });
        }
        let mut submit = output.submitted;
        f.horizontal(|f| {
            hint(f, state.theme, "Enter sends, Shift+Enter adds a line.");
            let jump = running && !state.follow_tail;
            push_right(f, if jump { 250.0 } else { 100.0 });
            if jump
                && ctx.track(f, "composer.jump", |f| {
                    f.button_with("Jump to latest", ButtonKind::Subtle)
                })
            {
                ctx.emit(Action::JumpToLatest);
            }
            if running {
                let label = if stopping { "Stopping…" } else { "■  Stop" };
                let clicked = ctx.track_if(f, !stopping, "composer.stop", |f| {
                    f.enabled(!stopping, |f| danger_button(f, state.theme, label))
                });
                if clicked {
                    ctx.emit(Action::Stop);
                }
            } else {
                let can_send = ready && !text.trim().is_empty();
                let clicked = ctx.track_if(f, can_send, "composer.send", |f| {
                    f.enabled(can_send, |f| f.primary_button("Send"))
                });
                submit |= clicked;
            }
        });
        if submit && !text.trim().is_empty() {
            ctx.emit(Action::Submit);
        }
    });
}
