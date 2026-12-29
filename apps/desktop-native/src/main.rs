//! `hermes-desktop`: the native Hermes desktop UI.

mod app;
mod cli;
mod gateway;
mod model;
mod probe;
mod shot;
#[cfg(test)]
mod tests;
mod theme;
mod view;

use kernal_api::gfx::{self, SnapshotOptions, WindowOptions};
use model::{Action, AppState, Connection, ThemeChoice};
use std::error::Error;
use std::process::ExitCode;

fn load_fixture(path: &std::path::Path) -> Result<AppState, Box<dyn Error>> {
    let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(serde_json::from_slice(&bytes).map_err(|e| format!("{}: {e}", path.display()))?)
}

fn window(options: &cli::Options, state: &AppState) -> WindowOptions {
    WindowOptions::new("Hermes")
        .size(options.size.0, options.size.1)
        .theme(theme::theme(state.theme))
}

fn seed() -> u64 {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as u64);
    nanos ^ (u64::from(std::process::id()) << 32)
}

fn run(options: cli::Options) -> Result<(), Box<dyn Error>> {
    let theme_override = match options.theme.as_deref() {
        None => None,
        Some("dark") => Some(ThemeChoice::Dark),
        Some("light") => Some(ThemeChoice::Light),
        Some(other) => return Err(format!("--theme expects dark or light, got `{other}`").into()),
    };
    let hooks = app::Hooks {
        exit_after_ms: options.exit_after_ms,
        screenshot_after: options.screenshot_after.clone(),
        dump_state: options.dump_state.clone(),
        control: options.control.clone(),
        size: options.size,
    };
    if let Some(path) = &options.fixture {
        let mut state = load_fixture(path)?;
        if let Some(choice) = theme_override {
            state.theme = choice;
        }
        let window = window(&options, &state);
        if let Some(out) = &options.screenshot {
            let mut app = app::App::offline(state, false);
            let snapshot = gfx::snapshot_with(
                &window,
                &SnapshotOptions::new().scale_factor(options.scale),
                &mut app,
            )?;
            shot::write_png(out, snapshot.width(), snapshot.height(), snapshot.rgba())?;
            app.write_dump(&hooks);
            println!(
                "rendered {} {}x{}",
                out.display(),
                snapshot.width(),
                snapshot.height()
            );
            return Ok(());
        }
        gateway::watch_signals()?;
        return Ok(gfx::run(
            window,
            app::App::offline(state, true).with_hooks(hooks),
        )?);
    }
    let state = AppState {
        theme: theme_override.unwrap_or_default(),
        profile: options.profile.clone().unwrap_or_default(),
        id_seed: seed(),
        connection: Connection::Connecting {
            detail: String::new(),
        },
        ..AppState::default()
    };
    let config = gateway::Config {
        profile: options.profile.clone(),
        gateway_url: options.gateway_url.clone(),
        gateway_ticket: options.gateway_ticket.clone(),
    };
    if let Some(text) = options.probe.clone() {
        let probe = probe::Probe {
            text,
            timeout: std::time::Duration::from_millis(options.probe_timeout_ms),
            answer: options.probe_answer.clone(),
        };
        return Ok(probe::run(config, state, &probe)?);
    }
    gateway::watch_signals()?;
    let link = gateway::start(config)?;
    link.send(model::Command::Connect);
    let window = window(&options, &state);
    let mut app = app::App::live(state, link, hooks);
    app.dispatch(Action::Connecting {
        detail: "Attaching to the local gateway…".into(),
    });
    Ok(gfx::run(window, app)?)
}

fn main() -> ExitCode {
    let options = match cli::parse(std::env::args().skip(1)) {
        Ok(options) => options,
        Err(message) => {
            eprintln!("hermes-desktop: {message}");
            return ExitCode::from(2);
        }
    };
    if options.help {
        print!("{}", cli::USAGE);
        return ExitCode::SUCCESS;
    }
    if options.version {
        println!("hermes-desktop {}", env!("CARGO_PKG_VERSION"));
        return ExitCode::SUCCESS;
    }
    match run(options) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("hermes-desktop: {error}");
            ExitCode::FAILURE
        }
    }
}
