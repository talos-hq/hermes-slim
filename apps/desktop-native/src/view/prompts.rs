//! Approval, clarify and secret cards shown between the transcript and the composer.

use super::{FocusOwner, ViewCtx};
use crate::model::{Action, ActiveSession, AppState, ApprovalPrompt, ClarifyPrompt};
use crate::theme;
use kernal_api::gfx::{Event, Frame, Icon, Key, TextRole};

/// Wire choice -> button label. Unknown choices show their wire name.
const APPROVAL_LABELS: &[(&str, &str)] = &[
    ("once", "Allow once"),
    ("session", "Allow this session"),
    ("always", "Always allow"),
    ("deny", "Deny"),
];

/// Height of the clarify card's answer row (a single-line text field), measured.
const FIELD_ROW_H: f32 = 20.0;

/// Width of a `primary_button` / `secondary_button`: its text plus padding, at least 88.
fn big_button_width(f: &Frame<'_>, label: &str, strong: bool) -> f32 {
    let text = f.text_width(label, theme::TEXT_SIZE) * if strong { 1.06 } else { 1.0 };
    (text + 8.0).max(88.0)
}

pub fn approval_label(choice: &str) -> &str {
    APPROVAL_LABELS
        .iter()
        .find(|(wire, _)| *wire == choice)
        .map_or(choice, |(_, label)| label)
}

pub fn render(f: &mut Frame<'_>, state: &AppState, session: &ActiveSession, ctx: &mut ViewCtx) {
    if let Some(prompt) = &session.secret {
        if ctx.focus_owner != FocusOwner::Secret {
            f.clear_keyboard_focus();
            ctx.focus_owner = FocusOwner::Secret;
        }
        f.card(|f| {
            f.horizontal(|f| {
                f.icon(Icon::Lock, 24.0, TextRole::Warning);
                f.styled_label(&prompt.prompt, theme::strong());
            });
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
                let submit = f.primary_button("Submit") || input.submitted;
                let cancel = f.secondary_button("Cancel") || escape;
                if submit || cancel {
                    let value = std::mem::take(&mut ctx.secret);
                    ctx.emit(Action::SecretAnswer {
                        value: submit.then_some(value),
                    });
                }
            });
        });
    } else if ctx.focus_owner == FocusOwner::Secret {
        ctx.secret.clear();
        f.clear_keyboard_focus();
        ctx.focus_owner = FocusOwner::Composer;
    }
    if let Some(prompt) = &session.approval {
        approval(f, state, prompt, ctx);
    }
    if let Some(prompt) = &session.clarify {
        clarify(f, state, prompt, ctx);
    }
}

fn approval(f: &mut Frame<'_>, state: &AppState, prompt: &ApprovalPrompt, ctx: &mut ViewCtx) {
    f.card(|f| {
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
        // The card ends one spacing above the composer card; its buttons are its last row.
        let lonely = state.active.as_ref().is_some_and(|s| s.clarify.is_none());
        let top = ctx.body_bottom()
            - super::composer::card_height(&state.composer)
            - theme::SPACING
            - super::CARD_PAD.1
            - super::BIG_BUTTON_H;
        let inner_right = ctx.right_edge() - super::CARD_PAD.0;
        f.enabled(!prompt.answering, |f| {
            f.horizontal(|f| {
                for (index, choice) in prompt.choices.iter().enumerate() {
                    let label = approval_label(choice);
                    if lonely && !prompt.answering {
                        let width = big_button_width(f, label, index == 0);
                        ctx.hit(
                            format!("approval.{choice}"),
                            [
                                inner_right - f.available_width(),
                                top,
                                width,
                                super::BIG_BUTTON_H,
                            ],
                        );
                    }
                    let clicked = if index == 0 {
                        f.primary_button(label)
                    } else {
                        f.secondary_button(label)
                    };
                    if clicked {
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
    f.card(|f| {
        f.styled_label("Hermes has a question", theme::muted_small(state.theme));
        f.label(&prompt.question);
        f.enabled(!prompt.answering, |f| {
            if !prompt.choices.is_empty() {
                // Last rows of the card: the choices, then the answer field (one row).
                let top = ctx.body_bottom()
                    - super::composer::card_height(&state.composer)
                    - theme::SPACING
                    - super::CARD_PAD.1
                    - FIELD_ROW_H
                    - theme::SPACING
                    - super::BIG_BUTTON_H;
                let inner_right = ctx.right_edge() - super::CARD_PAD.0;
                f.horizontal(|f| {
                    for (index, choice) in prompt.choices.iter().enumerate() {
                        if !prompt.answering {
                            let width = big_button_width(f, choice, false);
                            ctx.hit(
                                format!("clarify.choice.{index}"),
                                [
                                    inner_right - f.available_width(),
                                    top,
                                    width,
                                    super::BIG_BUTTON_H,
                                ],
                            );
                        }
                        if f.secondary_button(choice) {
                            ctx.emit(Action::ClarifyAnswer {
                                answer: choice.clone(),
                            });
                        }
                    }
                });
            }
            f.horizontal(|f| {
                let mut draft = prompt.draft.clone();
                if f.text_field(&mut draft) {
                    ctx.emit(Action::ClarifyDraft {
                        text: draft.clone(),
                    });
                }
                if f.button("Answer") && !draft.trim().is_empty() {
                    ctx.emit(Action::ClarifyAnswer { answer: draft });
                }
            });
        });
    });
}
