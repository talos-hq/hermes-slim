//! Approval, clarify and secret cards shown between the transcript and the composer.

use super::widgets::{card, hint};
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, ActiveSession, AppState, ApprovalPrompt, ClarifyPrompt};
use crate::theme;
use kernal_api::gfx::{ButtonKind, Event, Frame, Icon, Key, TextRole};

/// Wire choice -> button label. Unknown choices show their wire name.
const APPROVAL_LABELS: &[(&str, &str)] = &[
    ("once", "Allow once"),
    ("session", "Allow this session"),
    ("always", "Always allow"),
    ("deny", "Deny"),
];

pub fn approval_label(choice: &str) -> &str {
    APPROVAL_LABELS
        .iter()
        .find(|(wire, _)| *wire == choice)
        .map_or(choice, |(_, label)| label)
}

pub fn render(f: &mut Frame<'_>, state: &AppState, session: &ActiveSession, ctx: &mut ViewCtx) {
    if let Some(prompt) = &session.secret {
        let id = (session.session_id.clone(), prompt.request_id.clone());
        if ctx.prompt_id.as_ref() != Some(&id) {
            ctx.secret.clear();
            ctx.prompt_id = Some(id);
        }
        ctx.focus_open(FocusOwner::Secret);
        card(f, state.theme, |f| {
            f.horizontal(|f| {
                f.icon(Icon::Lock, 24.0, TextRole::Warning);
                f.styled_label(&prompt.prompt, theme::strong());
            });
            ctx.focus_field(f, FocusOwner::Secret);
            let input = f.secret_input_labelled(&prompt.prompt, &mut ctx.secret, false);
            let escape = f.events().iter().any(|e| {
                matches!(
                    e,
                    Event::Key {
                        key: Key::Escape,
                        pressed: true,
                        ..
                    }
                )
            });
            f.horizontal(|f| {
                let ready = prompt.method != "secret" || !ctx.secret.is_empty();
                let submit = ctx.track_if(f, ready, "secret.submit", |f| {
                    f.enabled(ready, |f| f.primary_button("Submit"))
                }) || (ready && input.submitted);
                let cancel =
                    ctx.track(f, "secret.cancel", |f| f.secondary_button("Cancel")) || escape;
                if submit || cancel {
                    let value = std::mem::take(&mut ctx.secret);
                    ctx.emit(Action::SecretAnswer {
                        value: (!cancel).then_some(value),
                    });
                }
            });
        });
    } else if ctx.prompt_id.take().is_some() {
        ctx.secret.clear();
        ctx.focus_close(FocusOwner::Secret);
    }

    if let Some(prompt) = &session.approval {
        approval(f, state, prompt, ctx);
    }
    if let Some(prompt) = &session.clarify {
        clarify(f, state, prompt, ctx);
    }
}

fn approval(f: &mut Frame<'_>, state: &AppState, prompt: &ApprovalPrompt, ctx: &mut ViewCtx) {
    card(f, state.theme, |f| {
        f.horizontal(|f| {
            f.icon(Icon::Shield, 24.0, TextRole::Warning);
            f.styled_label("Approval needed", theme::strong());
            if !prompt.description.is_empty() {
                f.styled_label(&prompt.description, theme::muted(state.theme));
            }
        });
        if !prompt.command.is_empty() {
            f.code_box(&prompt.command);
        }
        let open = !prompt.answering;
        f.enabled(open, |f| {
            f.horizontal(|f| {
                for (index, choice) in prompt.choices.iter().enumerate() {
                    let label = approval_label(choice);
                    // One primary action: the first choice.
                    let kind = if index == 0 {
                        ButtonKind::Primary
                    } else {
                        ButtonKind::Secondary
                    };
                    let id = format!("approval.{choice}");
                    if ctx.track_if(f, open, id, |f| f.button_with(label, kind)) {
                        ctx.emit(Action::ApprovalChoice {
                            choice: choice.clone(),
                        });
                    }
                }
            });
        });
    });
}

fn clarify(f: &mut Frame<'_>, state: &AppState, prompt: &ClarifyPrompt, ctx: &mut ViewCtx) {
    card(f, state.theme, |f| {
        hint(f, state.theme, "Hermes has a question");
        f.label(&prompt.question);
        let open = !prompt.answering;
        f.enabled(open, |f| {
            if !prompt.choices.is_empty() {
                f.horizontal(|f| {
                    for (index, choice) in prompt.choices.iter().enumerate() {
                        let id = format!("clarify.choice.{index}");
                        if ctx.track_if(f, open, id, |f| f.secondary_button(choice)) {
                            ctx.emit(Action::ClarifyAnswer {
                                answer: choice.clone(),
                            });
                        }
                    }
                });
            }
            f.horizontal(|f| {
                let mut draft = prompt.draft.clone();
                if ctx.track_if(f, open, "clarify.input", |f| f.text_field(&mut draft)) {
                    ctx.emit(Action::ClarifyDraft {
                        text: draft.clone(),
                    });
                }
                let filled = !draft.trim().is_empty();
                if ctx.track_if(f, open && filled, "clarify.answer", |f| {
                    f.enabled(filled, |f| f.button("Answer"))
                }) {
                    ctx.emit(Action::ClarifyAnswer { answer: draft });
                }
            });
        });
    });
}
