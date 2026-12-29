//! Portal floating composer pill:
//! - Single-row white rounded container (`radius 12px`, 1px subtle border, soft shadow)
//! - Left `+` attachment icon, frameless `Ask Hermes anything` text input
//! - Right-aligned bold model picker trigger, `Med ⌄`, mic icon, and dark circular CTA
//!   button (`Waveform` / `Send` / red `Stop`)
//! - Signature 2px royal-blue -> red -> yellow spectrum edge flush along the bottom!

use super::widgets::danger_button;
use super::{FocusOwner, ViewCtx};
use crate::model::{Action, AppState, Page};
use crate::theme;
use kernal_api::gfx::{ButtonKind, Frame, Icon, RegionStyle, TextAreaOptions};

const MAX_ROWS: usize = 6;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let palette = theme::palette(state.theme);
    let ready = state.connection.is_ready();
    let running = state.active.as_ref().is_some_and(|s| s.running);
    let stopping = state.active.as_ref().is_some_and(|s| s.stopping);

    let jump = running && !state.follow_tail;
    if jump {
        f.horizontal(|f| {
            let push = ((f.available_width() - 120.0) * 0.5).max(0.0);
            if push > 0.0 {
                f.space(push);
            }
            if ctx.track(f, "composer.jump", |f| {
                f.button_with("Scroll to bottom", ButtonKind::Subtle)
            }) {
                ctx.emit(Action::JumpToLatest);
            }
        });
        f.space(6.0);
    }

    let pill = RegionStyle::new()
        .fill(palette.surface)
        .border(theme::control_border(state.theme))
        .corner_radius(12.0)
        .padding(0.0)
        .full_width(true)
        .shadow(true);

    f.region(&pill, |f| {
        let mut text = state.composer.clone();
        let placeholder = if !ready {
            "Waiting for the Hermes gateway…"
        } else if state.active.is_none() {
            "Make a routine with Hermes"
        } else {
            "Ask Hermes anything"
        };

        let model_name = if state.backend.model.is_empty() {
            "Mock Model".to_string()
        } else {
            prettify_model(&state.backend.model)
        };

        let mut submit = false;
        let inner = RegionStyle::new().padding_xy(12.0, 7.5).full_width(true);
        // Nested list removes egui's default 8px vertical item_spacing between `inner` and
        // `gradient_bar`, locking the composer pill height to Electron's exact 56px.
        f.list(|f| {
            f.list(|f| {
                f.region(&inner, |f| {
                    let total_w = f.available_width();
                    let model_w = f.text_width(&model_name, 13.0) + 12.0;
                    // Exact width of trailing cluster matching Electron:
                    // `Mock Model` + 12px + `Med v` + 12px + `mic v` + 10px + 35px circle.
                    let right_cluster_w = if running {
                        model_w + 150.0
                    } else {
                        model_w + 128.0
                    };
                    let input_w = (total_w - 34.0 - right_cluster_w).max(120.0);

                    f.horizontal_centered(35.0, |f| {
                        f.icon_color(Icon::Plus, 16.0, palette.foreground);
                        f.space(4.0);

                        // Keep single-line input inline (no ScrollArea wrapper inside horizontal row);
                        // only enable scrolling cap once the user types multiple lines.
                        let mut options = TextAreaOptions::new()
                            .placeholder(placeholder)
                            .submit_on_enter(true)
                            .frameless(true)
                            .desired_width(input_w);
                        if text.lines().count() > 2 {
                            options = options.rows(1, MAX_ROWS);
                        }
                        if ready {
                            ctx.focus_field(f, FocusOwner::Composer);
                        }
                        let output = ctx.track_if(f, ready, "composer.input", |f| {
                            f.enabled(ready, |f| f.text_area_with(&mut text, &options))
                        });
                        if output.changed && text != state.composer {
                            ctx.emit(Action::ComposerEdited { text: text.clone() });
                        }
                        submit |= output.submitted;

                        // Push trailing cluster flush to the right inner edge of the pill.
                        let gap = (f.available_width() - right_cluster_w).max(4.0);
                        f.space(gap);

                        // Model selector label (opens Models page).
                        let model_btn = RegionStyle::new().corner_radius(4.0).padding_xy(4.0, 2.0);
                        if ctx.track(f, "composer.model", |f| {
                            f.clickable_region(&model_btn, |f| {
                                f.sized_label(&model_name, 13.0, theme::strong());
                            })
                        }) {
                            ctx.emit(Action::Navigate { page: Page::Models });
                        }

                        // Effort indicator (`Med ⌄`) + mic icon + chevron (exact Electron spacing).
                        f.space(12.0);
                        f.sized_label("Med", 12.5, theme::muted(state.theme));
                        f.icon_color(Icon::ChevronDown, 11.0, palette.muted);
                        f.space(12.0);
                        f.icon_color(Icon::Mic, 14.0, palette.muted);
                        f.icon_color(Icon::ChevronDown, 10.0, palette.muted);
                        f.space(10.0);

                        // Right-most exact circular 35x35 CTA button (Stop while running, else Send/Talk).
                        if running {
                            let label = if stopping { "Stopping…" } else { "■  Stop" };
                            let clicked = ctx.track_if(f, !stopping, "composer.stop", |f| {
                                f.enabled(!stopping, |f| danger_button(f, state.theme, label))
                            });
                            if clicked {
                                ctx.emit(Action::Stop);
                            }
                        } else {
                            let has_text = !text.trim().is_empty();
                            let can_send = ready && has_text;
                            let circle = RegionStyle::new()
                                .fill(palette.cta_bg)
                                .corner_radius(17.5)
                                .padding_xy(9.0, 9.0);
                            let clicked = ctx.track_if(f, can_send, "composer.send", |f| {
                                f.clickable_region(&circle, |f| {
                                    let glyph = if has_text { Icon::Send } else { Icon::Waveform };
                                    f.icon_color(glyph, 17.0, palette.cta_fg);
                                })
                            });
                            submit |= clicked && can_send;
                        }
                    });
                });

                // Signature 2px Portal spectrum bar flush along the bottom edge of the pill.
                f.gradient_bar(&palette.spectrum, 2.5);
            });
        });

        if submit && !text.trim().is_empty() {
            ctx.emit(Action::Submit);
        }
    });
}

fn prettify_model(raw: &str) -> String {
    let trimmed = raw.rsplit('/').next().unwrap_or(raw).trim();
    if trimmed.eq_ignore_ascii_case("mock-model") {
        return "Mock Model".to_string();
    }
    trimmed.to_string()
}
