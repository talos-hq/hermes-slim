//! Portal theme tokens (Light default, Dark supported) + bundled SIL-OFL fonts.
//!
//! Matched to `apps/desktop/src/themes/portal.ts` and
//! `apps/desktop/src/app/redesign/tokens/{color,shape,sidebar,space}.css`.

use crate::model::ThemeChoice;
use kernal_api::gfx::{Color, RegionStyle, TextStyle, Theme, ThemeMode};

pub const FONT_BODY: &[u8] = include_bytes!("../assets/fonts/MonaSans-Regular.ttf");
pub const FONT_DISPLAY: &[u8] = include_bytes!("../assets/fonts/Oswald-Medium.ttf");

/// Left global navigation rail width (`--portal-rail-width: 200px` expanded).
pub const RAIL_WIDTH: f32 = 200.0;
/// Docked Chats panel inner width so outer divider sits at exact Electron x=538.
pub const SIDEBAR_WIDTH: f32 = 324.0;
pub const SIDEBAR_MIN_WIDTH: f32 = 280.0;
pub const SIDEBAR_MAX_WIDTH: f32 = 380.0;
/// Top chat tab bar height (`--portal-chat-bar-height: 48px`).
pub const TAB_BAR_HEIGHT: f32 = 48.0;
/// Bottom status strip height on the outer canvas (floating frame bottom at exact Electron y=760).
pub const STATUS_BAR_HEIGHT: f32 = 40.0;
/// Outer workspace card corner radius (`--portal-radius-frame: 15px`).
pub const FRAME_RADIUS: f32 = 15.0;
/// Outer canvas gap around the floating workspace frame (`6px`).
pub const FRAME_GAP: f32 = 6.0;

pub const TEXT_SIZE: f32 = 13.5;
/// Section headers (Agents, Your agents, Your account and data).
pub const HEADER_SIZE: f32 = 12.0;
/// Hints, subtitles, metadata chips.
pub const HINT_SIZE: f32 = 12.0;
pub const SPACING: f32 = 8.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Palette {
    /// Outer window canvas (left rail, 6px gutters, bottom status floor).
    pub canvas: Color,
    /// Stage fill inside the floating rounded workspace frame.
    pub background: Color,
    /// Docked Chats panel fill inside the workspace frame.
    pub sidebar: Color,
    /// Elevated white/navy surface (composer pill, active agent card).
    pub surface: Color,
    pub foreground: Color,
    pub muted: Color,
    pub border: Color,
    /// Brand accent (`#0000f2` light / `#8585ff` dark).
    pub primary: Color,
    /// Soft brand tint for count badges and info banners.
    pub primary_soft: Color,
    /// Quiet selection fill (active rail pill, active tab, selected chat row).
    pub nav_active: Color,
    /// Soft neutral pill (`New chat` button, subtle cards).
    pub pill: Color,
    /// Selection / active-row fill passed to the gfx facade.
    pub accent: Color,
    pub destructive: Color,
    pub success: Color,
    pub user_bubble: Color,
    /// Fill of cards (empty states, grouped Settings rows, tool calls).
    pub card: Color,
    pub bubble_border: Color,
    /// High-contrast circular composer CTA fill and foreground.
    pub cta_bg: Color,
    pub cta_fg: Color,
    /// 3-stop Portal spectrum edge under the composer (`blue -> red -> yellow`).
    pub spectrum: [Color; 3],
}

pub const LIGHT: Palette = Palette {
    canvas: Color::rgb(0xf2, 0xf2, 0xf2),
    background: Color::rgb(0xf6, 0xf6, 0xf7),
    sidebar: Color::rgb(0xfc, 0xfc, 0xfd),
    surface: Color::rgb(0xff, 0xff, 0xff),
    foreground: Color::rgb(0x17, 0x17, 0x19),
    muted: Color::rgb(0x4a, 0x4a, 0x54),
    border: Color::rgb(0xd8, 0xd8, 0xd8),
    primary: Color::rgb(0x00, 0x00, 0xf2),
    primary_soft: Color::rgb(0xdd, 0xdd, 0xf6),
    nav_active: Color::rgb(0xdb, 0xdb, 0xdc),
    pill: Color::rgb(0xf1, 0xf1, 0xf3),
    accent: Color::rgb(0xe5, 0xe5, 0xe5),
    destructive: Color::rgb(0xb3, 0x29, 0x3d),
    success: Color::rgb(0x0f, 0x6d, 0x4a),
    user_bubble: Color::rgb(0xea, 0xea, 0xec),
    card: Color::rgb(0xe9, 0xe9, 0xea),
    bubble_border: Color::rgb(0xd8, 0xd8, 0xd8),
    cta_bg: Color::rgb(0x1d, 0x1d, 0x22),
    cta_fg: Color::rgb(0xff, 0xff, 0xff),
    spectrum: [
        Color::rgb(0x00, 0x00, 0xf2),
        Color::rgb(0xe5, 0x39, 0x35),
        Color::rgb(0xfd, 0xd8, 0x35),
    ],
};

pub const DARK: Palette = Palette {
    canvas: Color::rgb(0x0a, 0x0a, 0x1a),
    background: Color::rgb(0x07, 0x07, 0x1a),
    sidebar: Color::rgb(0x0c, 0x0c, 0x20),
    surface: Color::rgb(0x13, 0x13, 0x28),
    foreground: Color::rgb(0xf2, 0xf2, 0xf2),
    muted: Color::rgb(0xa1, 0xa1, 0xab),
    border: Color::rgb(0x26, 0x26, 0x38),
    primary: Color::rgb(0x85, 0x85, 0xff),
    primary_soft: Color::rgb(0x1e, 0x1e, 0x44),
    nav_active: Color::rgb(0x1c, 0x1c, 0x32),
    pill: Color::rgb(0x17, 0x17, 0x2c),
    accent: Color::rgb(0x24, 0x24, 0x3e),
    destructive: Color::rgb(0xf0, 0x94, 0x9e),
    success: Color::rgb(0x00, 0xb5, 0xab),
    user_bubble: Color::rgb(0x17, 0x17, 0x2e),
    card: Color::rgb(0x13, 0x13, 0x25),
    bubble_border: Color::rgb(0x26, 0x26, 0x38),
    cta_bg: Color::rgb(0xf2, 0xf2, 0xf2),
    cta_fg: Color::rgb(0x0d, 0x0d, 0x1e),
    spectrum: [
        Color::rgb(0x5b, 0x5b, 0xff),
        Color::rgb(0xe5, 0x39, 0x35),
        Color::rgb(0xfd, 0xd8, 0x35),
    ],
};

pub fn palette(choice: ThemeChoice) -> &'static Palette {
    match choice {
        ThemeChoice::Dark => &DARK,
        ThemeChoice::Light => &LIGHT,
    }
}

/// Subtle input/button outline matching Portal Light (`#c6c6cc`) and Portal Dark (`#262638`).
pub fn control_border(choice: ThemeChoice) -> Color {
    match choice {
        ThemeChoice::Dark => DARK.border,
        ThemeChoice::Light => Color::rgb(0xc6, 0xc6, 0xcc),
    }
}

/// The facade theme for `choice`. Apply through `WindowOptions::theme` and, on a change
/// only, `Frame::set_theme`.
pub fn theme(choice: ThemeChoice) -> Theme {
    let palette = palette(choice);
    let mode = match choice {
        ThemeChoice::Dark => ThemeMode::Dark,
        ThemeChoice::Light => ThemeMode::Light,
    };
    let mut theme = Theme::with_mode(mode)
        .with_background(palette.canvas)
        .with_foreground(palette.foreground)
        .with_accent(palette.primary)
        .with_selection(palette.accent)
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

pub fn display(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).foreground),
        strong: true,
        display: true,
        ..TextStyle::default()
    }
}

pub fn mono_muted(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).muted),
        monospace: true,
        ..TextStyle::default()
    }
}

pub fn accent_strong(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).primary),
        strong: true,
        ..TextStyle::default()
    }
}

pub fn muted_strong(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).muted),
        strong: true,
        ..TextStyle::default()
    }
}

pub fn success_text(choice: ThemeChoice) -> TextStyle {
    TextStyle {
        color: Some(palette(choice).success),
        ..TextStyle::default()
    }
}

/// Portal soft rounded card (borderless on light/dark stage).
pub fn card(choice: ThemeChoice) -> RegionStyle {
    let palette = palette(choice);
    RegionStyle::new()
        .fill(palette.card)
        .corner_radius(12.0)
        .padding_xy(16.0, 14.0)
        .full_width(true)
}

/// User message bubble: compact soft rounded grey pill (NOT full-width).
pub fn bubble(choice: ThemeChoice, width: f32) -> RegionStyle {
    let palette = palette(choice);
    RegionStyle::new()
        .fill(palette.user_bubble)
        .corner_radius(10.0)
        .padding_xy(14.0, 8.0)
        .width(width)
}

/// Outline around a destructive action (Stop, Delete).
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

pub fn on_primary() -> TextStyle {
    TextStyle {
        color: Some(Color::rgb(255, 255, 255)),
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
