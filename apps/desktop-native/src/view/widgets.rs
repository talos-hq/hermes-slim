//! Small layout helpers over the neutral facade.

use crate::theme;
use kernal_api::gfx::Frame;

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

/// Width a plain `Frame::button` takes for `text`.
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
