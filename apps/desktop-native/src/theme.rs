//! Classic theme tokens (one layout, two palettes).
//!
//! The facade theme carries window background, body text, the accent (primary buttons)
//! and the selection fill; muted and destructive text are applied per label through
//! `TextStyle::color`, and the sidebar, card and bubble fills through `PaneOptions::fill`
//! and `RegionStyle`.

use crate::model::ThemeChoice;
use kernal_api::gfx::{Color, RegionStyle, TextStyle, Theme, ThemeMode};

pub const SIDEBAR_WIDTH: f32 = 237.0;
pub const SIDEBAR_MAX_WIDTH: f32 = 360.0;
pub const TEXT_SIZE: f32 = 13.0;
/// Section headers (PINNED, SESSIONS, a provider's name).
pub const HEADER_SIZE: f32 = 11.0;
/// Hints and secondary facts.
pub const HINT_SIZE: f32 = 12.0;
pub const SPACING: f32 = 8.0;
/// Space between a pane's edge and its content.
pub const PAD: f32 = 8.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Palette {
    pub background: Color,
    pub sidebar: Color,
    pub foreground: Color,
    pub muted: Color,
    pub border: Color,
    pub primary: Color,
    /// Selection / active-row fill.
    pub accent: Color,
    pub destructive: Color,
    pub user_bubble: Color,
    /// Fill of cards (tool calls, prompts, page sections, the composer).
    pub card: Color,
    /// Border of the user bubble (the blue of `user_bubble`, one step up).
    pub bubble_border: Color,
}

pub const DARK: Palette = Palette {
    background: Color::rgb(0x0d, 0x11, 0x17),
    sidebar: Color::rgb(0x01, 0x04, 0x09),
    foreground: Color::rgb(0xe6, 0xed, 0xf3),
    muted: Color::rgb(0x7d, 0x85, 0x90),
    border: Color::rgb(0x30, 0x36, 0x3d),
    primary: Color::rgb(0x4a, 0x84, 0xfe),
    accent: Color::rgb(0x23, 0x45, 0x8a),
    destructive: Color::rgb(0xf8, 0x51, 0x49),
    user_bubble: Color::rgb(0x07, 0x16, 0x2c),
    card: Color::rgb(0x0b, 0x12, 0x1d),
    bubble_border: Color::rgb(0x1a, 0x2f, 0x55),
};

pub const LIGHT: Palette = Palette {
    background: Color::rgb(0xff, 0xff, 0xff),
    sidebar: Color::rgb(0xf6, 0xf8, 0xfa),
    foreground: Color::rgb(0x1f, 0x23, 0x28),
    muted: Color::rgb(0x65, 0x6d, 0x76),
    border: Color::rgb(0xd0, 0xd7, 0xde),
    primary: Color::rgb(0x00, 0x53, 0xfd),
    accent: Color::rgb(0xb4, 0xcd, 0xfb),
    destructive: Color::rgb(0xcf, 0x22, 0x2e),
    user_bubble: Color::rgb(0xda, 0xe7, 0xfd),
    card: Color::rgb(0xf6, 0xf9, 0xfe),
    bubble_border: Color::rgb(0xb4, 0xcd, 0xfb),
};

pub fn palette(choice: ThemeChoice) -> &'static Palette {
    match choice {
        ThemeChoice::Dark => &DARK,
        ThemeChoice::Light => &LIGHT,
    }
}

/// The facade theme for `choice`. Apply it through `WindowOptions::theme` and, on a
/// change only, `Frame::set_theme` (never every frame).
pub fn theme(choice: ThemeChoice) -> Theme {
    let palette = palette(choice);
    let mode = match choice {
        ThemeChoice::Dark => ThemeMode::Dark,
        ThemeChoice::Light => ThemeMode::Light,
    };
    let mut theme = Theme::with_mode(mode)
        .with_background(palette.background)
        .with_foreground(palette.foreground)
        // Primary buttons take the accent; selected rows and radios the quieter fill.
        .with_accent(palette.primary)
        .with_selection(palette.accent)
        // Panes paint to the window's edge and pad themselves.
        .with_window_margin(0.0);
    theme.text_size = TEXT_SIZE;
    theme.spacing = SPACING;
    theme.corner_radius = 6.0;
    theme
}

pub fn muted(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).muted),
        ..TextStyle::default()
    }
}

/// Section headers that carry the accent colour (PINNED, SESSIONS, a provider's name);
/// draw them with `Frame::sized_label` at `HEADER_SIZE`.
pub fn accent_strong(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).primary),
        strong: true,
        ..TextStyle::default()
    }
}

/// Quiet section headers (TODAY, a table's column titles).
pub fn muted_strong(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).muted),
        strong: true,
        ..TextStyle::default()
    }
}

/// A card: the Classic blue-tinted fill inside a hairline border.
pub fn card(choice: ThemeChoice) -> RegionStyle {
    let palette = palette(choice);
    RegionStyle::new()
        .fill(palette.card)
        .border(palette.border)
        .corner_radius(6.0)
        .padding(10.0)
        .full_width(true)
}

/// The user's message bubble.
pub fn bubble(choice: ThemeChoice) -> RegionStyle {
    let palette = palette(choice);
    RegionStyle::new()
        .fill(palette.user_bubble)
        .border(palette.bubble_border)
        .corner_radius(6.0)
        .padding(10.0)
        .full_width(true)
}

/// The outline around a destructive action (Stop, Delete).
pub fn danger_outline(choice: ThemeChoice) -> RegionStyle {
    RegionStyle::new()
        .border(palette(choice).destructive)
        .corner_radius(6.0)
}

pub fn strong() -> TextStyle {
    TextStyle {
        strong: true,
        ..TextStyle::default()
    }
}

pub fn destructive(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).destructive),
        ..TextStyle::default()
    }
}
