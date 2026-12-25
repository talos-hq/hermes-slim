//! Classic theme tokens (one layout, two palettes).
//!
//! The facade exposes window background, body text and one accent; everything else
//! (muted text, destructive text) is applied per label through `TextStyle::color`.
//! Sidebar, card and user-bubble fills are listed for the day the facade can paint them.

use crate::model::ThemeChoice;
use kernal_api::gfx::{Color, TextStyle, Theme, ThemeMode};

pub const SIDEBAR_WIDTH: f32 = 237.0;
pub const TEXT_SIZE: f32 = 13.0;
pub const SPACING: f32 = 8.0;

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
}

pub const DARK: Palette = Palette {
    background: Color::rgb(0x0d, 0x11, 0x17),
    sidebar: Color::rgb(0x01, 0x04, 0x09),
    foreground: Color::rgb(0xe6, 0xed, 0xf3),
    muted: Color::rgb(0x7d, 0x85, 0x90),
    border: Color::rgb(0x30, 0x36, 0x3d),
    primary: Color::rgb(0x4a, 0x84, 0xfe),
    accent: Color::rgb(0x17, 0x24, 0x3a),
    destructive: Color::rgb(0xf8, 0x51, 0x49),
    user_bubble: Color::rgb(0x07, 0x16, 0x2c),
};

pub const LIGHT: Palette = Palette {
    background: Color::rgb(0xff, 0xff, 0xff),
    sidebar: Color::rgb(0xf6, 0xf8, 0xfa),
    foreground: Color::rgb(0x1f, 0x23, 0x28),
    muted: Color::rgb(0x65, 0x6d, 0x76),
    border: Color::rgb(0xd0, 0xd7, 0xde),
    primary: Color::rgb(0x00, 0x53, 0xfd),
    accent: Color::rgb(0xda, 0xe7, 0xfd),
    destructive: Color::rgb(0xcf, 0x22, 0x2e),
    user_bubble: Color::rgb(0xda, 0xe7, 0xfd),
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
        .with_accent(palette.accent);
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

pub fn muted_small(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).muted),
        small: true,
        ..TextStyle::default()
    }
}

/// Sidebar group headers that carry the accent colour (PINNED, SESSIONS).
pub fn accent_small(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).primary),
        ..muted_small(choice)
    }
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
