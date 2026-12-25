//! Composer: multi-line prompt box, Send / Stop.
//!
//! `Frame::text_area` inserts a newline on Enter. Send-on-Enter is done here: when an
//! unshifted Enter arrives in a frame where the text gained a newline, that newline is
//! removed again and the prompt is submitted. Shift+Enter keeps its newline.

use super::widgets::push_right;
use super::ViewCtx;
use crate::model::{Action, AppState};
use crate::theme;
use kernal_api::gfx::{Event, Frame, Key};

const MAX_ROWS: usize = 8;

/// `new` with the newline that Enter just inserted into `old` taken out again.
pub fn strip_inserted_newline(old: &str, new: &str) -> Option<String> {
    if new.len() != old.len() + 1 {
        return None;
    }
    let prefix = old
        .bytes()
        .zip(new.bytes())
        .take_while(|(a, b)| a == b)
        .count();
    (new.as_bytes().get(prefix) == Some(&b'\n') && old[prefix..] == new[prefix + 1..])
        .then(|| format!("{}{}", &new[..prefix], &new[prefix + 1..]))
}

fn enter_pressed(f: &Frame<'_>) -> bool {
    f.events().iter().any(|event| {
        matches!(event, Event::Key { key: Key::Enter, pressed: true, repeat: false, modifiers }
            if !modifiers.shift && !modifiers.ctrl && !modifiers.alt)
    })
}

/// Rows the box shows for `text`: two at rest, growing with the draft up to `MAX_ROWS`.
pub fn rows_for(text: &str) -> usize {
    (text.split('\n').count()).clamp(2, MAX_ROWS)
}

/// Height of the text area for `rows` rows (monospace line + frame), measured.
pub fn area_height(rows: usize) -> f32 {
    6.0 + 14.0 * rows as f32
}

/// Height of the whole composer card for `text`.
pub fn card_height(text: &str) -> f32 {
    2.0 * super::CARD_PAD.1 + area_height(rows_for(text)) + theme::SPACING + super::BIG_BUTTON_H
}

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let ready = state.connection.is_ready();
    let running = state.active.as_ref().is_some_and(|s| s.running);
    let stopping = state.active.as_ref().is_some_and(|s| s.stopping);
    let muted = theme::muted_small(state.theme);
    f.card(|f| {
        let mut text = state.composer.clone();
        let rows = rows_for(&text);
        // Geometry for `--dump-state`: the card is anchored to the body's bottom edge.
        let inner_right = ctx.right_edge() - super::CARD_PAD.0;
        let inner_left = inner_right - f.available_width();
        let button_top = ctx.body_bottom() - super::CARD_PAD.1 - super::BIG_BUTTON_H;
        let area_h = area_height(rows);
        if ready {
            ctx.hit(
                "composer.input",
                [
                    inner_left,
                    button_top - theme::SPACING - area_h,
                    inner_right - inner_left,
                    area_h,
                ],
            );
        }
        let button = [inner_right - 100.0, button_top, 88.0, super::BIG_BUTTON_H];
        let edited = f.enabled(ready, |f| f.text_area(&mut text, rows));
        let mut submit = false;
        if edited {
            if let Some(stripped) =
                strip_inserted_newline(&state.composer, &text).filter(|_| enter_pressed(f))
            {
                text = stripped;
                submit = true;
            }
            if text != state.composer {
                ctx.emit(Action::ComposerEdited { text: text.clone() });
            }
        }
        f.horizontal(|f| {
            let hint = match (ready, state.active.is_some()) {
                (false, _) => "Waiting for the Hermes gateway…",
                (true, false) => "What are we building?  Enter sends, Shift+Enter adds a line.",
                (true, true) => "Send a follow-up.  Enter sends, Shift+Enter adds a line.",
            };
            f.styled_label(hint, muted);
            let jump = running && !state.follow_tail;
            push_right(f, if jump { 250.0 } else { 100.0 });
            if jump && f.button("Jump to latest") {
                ctx.emit(Action::JumpToLatest);
            }
            if running {
                if !stopping {
                    ctx.hit("composer.stop", button);
                }
                if f.enabled(!stopping, |f| {
                    f.secondary_button(if stopping { "Stopping…" } else { "Stop" })
                }) {
                    ctx.emit(Action::Stop);
                }
            } else {
                let can_send = ready && !text.trim().is_empty();
                if can_send {
                    ctx.hit("composer.send", button);
                }
                if f.enabled(can_send, |f| f.primary_button("Send")) {
                    submit = true;
                }
            }
        });
        if submit && !text.trim().is_empty() {
            ctx.emit(Action::Submit);
        }
    });
}
