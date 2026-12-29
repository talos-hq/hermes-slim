//! Small layout helpers over the neutral facade.

use super::ViewCtx;
use crate::model::{Action, AppState, ThemeChoice};
use crate::theme;
use kernal_api::gfx::{
    ButtonKind, Column, ColumnAlign, Frame, RegionStyle, TextAreaOptions, TextRole,
};
use std::sync::OnceLock;

const ART_HERMES_AVATAR: &[u8] = include_bytes!("../../assets/art/hermes-avatar.png");
const ART_AGENT_CARD_BG: &[u8] = include_bytes!("../../assets/art/agent-card-bg.png");
const ART_HERMES_BRAND: &[u8] = include_bytes!("../../assets/art/hermes-brand.png");

struct DecodedImage {
    size: [usize; 2],
    rgba: Vec<u8>,
}

fn decode_rgba_png(bytes: &'static [u8]) -> DecodedImage {
    let mut decoder = png::Decoder::new(std::io::Cursor::new(bytes));
    decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
    let Ok(mut reader) = decoder.read_info() else {
        return DecodedImage {
            size: [0, 0],
            rgba: Vec::new(),
        };
    };
    let mut buf = vec![0; reader.output_buffer_size().unwrap_or(0)];
    let Ok(info) = reader.next_frame(&mut buf) else {
        return DecodedImage {
            size: [0, 0],
            rgba: Vec::new(),
        };
    };
    DecodedImage {
        size: [info.width as usize, info.height as usize],
        rgba: buf[..info.buffer_size()].to_vec(),
    }
}

fn hermes_avatar_data() -> &'static DecodedImage {
    static CACHE: OnceLock<DecodedImage> = OnceLock::new();
    CACHE.get_or_init(|| decode_rgba_png(ART_HERMES_AVATAR))
}

pub fn agent_card_bg_data() -> ([usize; 2], &'static [u8]) {
    static CACHE: OnceLock<DecodedImage> = OnceLock::new();
    let img = CACHE.get_or_init(|| decode_rgba_png(ART_AGENT_CARD_BG));
    (img.size, &img.rgba)
}

/// Portal left-rail winged Hermes brand mark (20x28 logical px matching Electron).
pub fn hermes_brand_mark(f: &mut Frame<'_>) {
    static CACHE: OnceLock<DecodedImage> = OnceLock::new();
    let img = CACHE.get_or_init(|| decode_rgba_png(ART_HERMES_BRAND));
    if img.rgba.is_empty() {
        return;
    }
    f.image_rgba("portal.brand.mark", img.size, &img.rgba, 20.0, 28.0, 4.0);
}

/// Circular Portal Hermes agent avatar artwork (32px in Chats dock, 36px on Agents page).
pub fn hermes_avatar(f: &mut Frame<'_>, px: f32) {
    let img = hermes_avatar_data();
    if img.rgba.is_empty() {
        return;
    }
    f.image_rgba(
        "portal.hermes.avatar",
        img.size,
        &img.rgba,
        px,
        px,
        px * 0.5,
    );
}

/// Per-window cache for hot scroll paths. Exact keys avoid collision-induced truncation.
#[derive(Default, Debug)]
pub(super) struct TextCache {
    fits: std::collections::HashMap<(String, u32, u32, u32), String>,
    widths: std::collections::HashMap<(String, u32, u32), f32>,
}

impl TextCache {
    pub(super) fn fit(&mut self, f: &Frame<'_>, text: &str, size: f32, width: f32) -> String {
        if text.len() > 4096 {
            return fit(f, text, size, width);
        }
        let key = (
            text.to_owned(),
            size.to_bits(),
            width.to_bits(),
            f.pixels_per_point().to_bits(),
        );
        if self.fits.len() >= 512 {
            self.fits.clear();
        }
        self.fits
            .entry(key)
            .or_insert_with(|| fit(f, text, size, width))
            .clone()
    }

    pub(super) fn longest(&mut self, f: &Frame<'_>, text: &str, size: f32) -> f32 {
        let measure = || {
            text.lines()
                .map(|line| f.text_width(line, size))
                .fold(0.0_f32, f32::max)
        };
        if text.len() > 8192 {
            return measure();
        }
        let key = (
            text.to_owned(),
            size.to_bits(),
            f.pixels_per_point().to_bits(),
        );
        if self.widths.len() >= 512 {
            self.widths.clear();
        }
        *self.widths.entry(key).or_insert_with(measure)
    }
}

/// `text` cut with an ellipsis so it fits `width` on one line at `size`.
pub fn fit(f: &Frame<'_>, text: &str, size: f32, width: f32) -> String {
    let text = text.lines().next().unwrap_or_default();
    if f.text_width(text, size) <= width {
        return text.to_string();
    }
    let chars: Vec<char> = text.chars().collect();
    // Binary search the longest prefix whose "prefix…" still fits.
    let (mut low, mut high) = (0usize, chars.len());
    while low < high {
        let mid = (low + high).div_ceil(2);
        let candidate: String = chars[..mid].iter().collect::<String>() + "…";
        if f.text_width(&candidate, size) <= width {
            low = mid;
        } else {
            high = mid - 1;
        }
    }
    chars[..low]
        .iter()
        .collect::<String>()
        .trim_end()
        .to_string()
        + "…"
}

/// Width a plain `Frame::button` takes for `text` (to reserve room for a trailing run).
pub fn button_width(f: &Frame<'_>, text: &str) -> f32 {
    f.text_width(text, theme::TEXT_SIZE) + 8.0
}

/// Push the next widget of a horizontal row so that `trailing` pixels remain after it.
pub fn push_right(f: &mut Frame<'_>, trailing: f32) {
    let gap = f.available_width() - trailing;
    if gap > 0.0 {
        f.space(gap);
    }
}

/// "5m", "3h", "2d": age of `then` relative to `now` (both unix seconds).
pub fn age(now: f64, then: f64) -> String {
    if now <= 0.0 || then <= 0.0 {
        return String::new();
    }
    let seconds = (now - then).max(0.0) as u64;
    match seconds {
        0..=59 => "now".into(),
        60..=3599 => format!("{}m", seconds / 60),
        3600..=86_399 => format!("{}h", seconds / 3600),
        _ => format!("{}d", seconds / 86_400),
    }
}

/// A card in the Classic fill and border (`theme::card`).
pub fn card<R>(
    f: &mut Frame<'_>,
    choice: ThemeChoice,
    contents: impl FnOnce(&mut Frame<'_>) -> R,
) -> R {
    f.region(&theme::card(choice), contents)
}

/// A hint or secondary fact: muted, one step under the body size.
pub fn hint(f: &mut Frame<'_>, choice: ThemeChoice, text: &str) {
    f.sized_label(text, theme::HINT_SIZE, theme::muted(choice));
}

/// A quiet section or column header.
pub fn section(f: &mut Frame<'_>, choice: ThemeChoice, text: &str) {
    f.sized_label(text, theme::HEADER_SIZE, theme::muted_strong(choice));
}

/// A section header in the accent colour (PINNED, SESSIONS, a provider's name).
pub fn accent_section(f: &mut Frame<'_>, choice: ThemeChoice, text: &str) {
    f.sized_label(text, theme::HEADER_SIZE, theme::accent_strong(choice));
}

/// A destructive action (Stop, Delete): a quiet button inside a red outline.
pub fn danger_button(f: &mut Frame<'_>, choice: ThemeChoice, text: &str) -> bool {
    f.region(&theme::danger_outline(choice), |f| {
        f.button_with(text, ButtonKind::Ghost)
    })
}

/// A single-line input with a placeholder that looks like one: bordered, and showing
/// `placeholder` while empty. `true` when edited.
pub fn input(
    f: &mut Frame<'_>,
    choice: ThemeChoice,
    value: &mut String,
    placeholder: &str,
) -> bool {
    // No row cap: a capped area scrolls inside a region whose id is the same for every
    // area in one layout, so two of them on a page would share a scroll position.
    let options = TextAreaOptions::new()
        .placeholder(placeholder)
        .submit_on_enter(true);
    let outline = RegionStyle::new()
        .border(theme::palette(choice).border)
        .corner_radius(4.0)
        .full_width(true);
    f.region(&outline, |f| f.text_area_with(value, &options).changed)
}

/// The notice of the page being shown (action results, RPC errors), with Dismiss. The
/// model drops it when the user leaves the page.
pub fn notice(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    let Some(notice) = &state.notice else {
        return;
    };
    f.horizontal(|f| {
        let role = if notice.error {
            TextRole::Danger
        } else {
            TextRole::Success
        };
        let room = f.available_width() - button_width(f, "Dismiss") - 40.0;
        f.status(&fit(f, &notice.text, theme::TEXT_SIZE, room), role);
        let id = format!("{}.notice.dismiss", super::pages::slug(state.page));
        if ctx.track(f, id, |f| f.button_with("Dismiss", ButtonKind::Ghost)) {
            ctx.emit(Action::DismissNotice);
        }
    });
}

/// `input` held to `width` (a text area takes all the width a row has left, so it sits
/// in a one-column grid). `id` names the grid.
pub fn input_sized(
    f: &mut Frame<'_>,
    choice: ThemeChoice,
    id: &str,
    width: f32,
    value: &mut String,
    placeholder: &str,
) -> bool {
    let columns = [Column {
        width,
        align: ColumnAlign::Left,
    }];
    f.grid(id, &columns, |grid| {
        grid.cell(|f| input(f, choice, value, placeholder))
    })
    .unwrap_or(false)
}
