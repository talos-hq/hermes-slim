//! Command line and environment.

use std::path::PathBuf;

pub const USAGE: &str = "\
hermes-desktop: native Hermes desktop UI

USAGE:
    hermes-desktop [OPTIONS]

OPTIONS:
    --profile <NAME>                 Hermes profile to attach to
    --theme <dark|light>             Palette (default dark; a fixture's own theme wins)
    --size <WxH>                     Window / snapshot size in logical pixels (default 1280x880)
    --scale <FACTOR>                 Snapshot HiDPI scale, 0.25..=8 (default 1)

  Offline rendering (no gateway, no display):
    --fixture <state.json>           Load the whole AppState from JSON
    --screenshot <out.png>           With --fixture: render headlessly, write the PNG, exit

  Live debugging / test hooks:
    --exit-after-ms <MS>             Close the window after MS milliseconds
    --screenshot-after-ms <MS> <PNG> Capture the live window after MS milliseconds
    --dump-state <PATH>              Keep PATH (JSON, replaced atomically) in step with the
                                     model: {seq, frame, window, state, hit, press}
    --control <PATH>                 Read model actions (one JSON object per line) appended
                                     to PATH and apply them as if the user had acted
    --probe <TEXT>                   Headless: attach, create a session, submit TEXT, print
                                     every model action as a JSON line, exit 0 on completion
    --probe-timeout-ms <MS>          Probe deadline (default 60000)
    --probe-answer <CHOICE>          Probe: answer an approval with CHOICE / a clarify with it
    --gateway-url <ws://...>         Skip `gateway attach`; connect here (needs a ticket)
    --gateway-ticket <TICKET>        Single-use ticket for --gateway-url

ENVIRONMENT:
    HERMES_DESKTOP_HERMES            hermes executable (default: `hermes` on PATH)
    HERMES_DESKTOP_PYTHON            run `<python> -m hermes_cli.main` instead
    HERMES_DESKTOP_CWD               working directory for the gateway and new sessions
    HERMES_DESKTOP_GATEWAY_URL / HERMES_DESKTOP_GATEWAY_TICKET   as the flags
";

#[derive(Clone, Debug, PartialEq)]
pub struct Options {
    pub profile: Option<String>,
    pub theme: Option<String>,
    pub size: (f32, f32),
    pub scale: f32,
    pub fixture: Option<PathBuf>,
    pub screenshot: Option<PathBuf>,
    pub exit_after_ms: Option<u64>,
    pub screenshot_after: Option<(u64, PathBuf)>,
    pub dump_state: Option<PathBuf>,
    pub control: Option<PathBuf>,
    pub probe: Option<String>,
    pub probe_timeout_ms: u64,
    pub probe_answer: Option<String>,
    pub gateway_url: Option<String>,
    pub gateway_ticket: Option<String>,
    pub help: bool,
    pub version: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            profile: None,
            theme: None,
            size: (1280.0, 880.0),
            scale: 1.0,
            fixture: None,
            screenshot: None,
            exit_after_ms: None,
            screenshot_after: None,
            dump_state: None,
            control: None,
            probe: None,
            probe_timeout_ms: 60_000,
            probe_answer: None,
            gateway_url: None,
            gateway_ticket: None,
            help: false,
            version: false,
        }
    }
}

pub fn parse_size(text: &str) -> Result<(f32, f32), String> {
    let parsed = text
        .split_once(['x', 'X'])
        .and_then(|(w, h)| Some((w.trim().parse::<f32>().ok()?, h.trim().parse::<f32>().ok()?)));
    match parsed {
        Some((w, h)) if w >= 320.0 && h >= 240.0 && w <= 16384.0 && h <= 16384.0 => Ok((w, h)),
        _ => Err(format!(
            "--size expects WxH between 320x240 and 16384x16384, got `{text}`"
        )),
    }
}

pub fn parse(args: impl IntoIterator<Item = String>) -> Result<Options, String> {
    let mut options = Options::default();
    let mut args = args.into_iter();
    while let Some(flag) = args.next() {
        let mut value = |name: &str| args.next().ok_or_else(|| format!("{name} needs a value"));
        let number = |name: &str, text: String| {
            text.parse::<u64>()
                .map_err(|_| format!("{name} expects milliseconds, got `{text}`"))
        };
        match flag.as_str() {
            "-h" | "--help" => options.help = true,
            "-V" | "--version" => options.version = true,
            "--profile" => options.profile = Some(value("--profile")?),
            "--theme" => options.theme = Some(value("--theme")?),
            "--size" => options.size = parse_size(&value("--size")?)?,
            "--scale" => {
                let text = value("--scale")?;
                options.scale = text
                    .parse::<f32>()
                    .map_err(|_| format!("--scale expects a number, got `{text}`"))?;
            }
            "--fixture" => options.fixture = Some(value("--fixture")?.into()),
            "--screenshot" => options.screenshot = Some(value("--screenshot")?.into()),
            "--exit-after-ms" => {
                options.exit_after_ms = Some(number("--exit-after-ms", value("--exit-after-ms")?)?)
            }
            "--screenshot-after-ms" => {
                let ms = number("--screenshot-after-ms", value("--screenshot-after-ms")?)?;
                options.screenshot_after = Some((ms, value("--screenshot-after-ms")?.into()));
            }
            "--dump-state" => options.dump_state = Some(value("--dump-state")?.into()),
            "--control" => options.control = Some(value("--control")?.into()),
            "--probe" => options.probe = Some(value("--probe")?),
            "--probe-timeout-ms" => {
                options.probe_timeout_ms =
                    number("--probe-timeout-ms", value("--probe-timeout-ms")?)?
            }
            "--probe-answer" => options.probe_answer = Some(value("--probe-answer")?),
            "--gateway-url" => options.gateway_url = Some(value("--gateway-url")?),
            "--gateway-ticket" => options.gateway_ticket = Some(value("--gateway-ticket")?),
            other => return Err(format!("unknown argument `{other}` (see --help)")),
        }
    }
    if options.screenshot.is_some() && options.fixture.is_none() {
        return Err(
            "--screenshot needs --fixture (use --screenshot-after-ms for a live window)".into(),
        );
    }
    if options.gateway_url.is_none() {
        options.gateway_url = std::env::var("HERMES_DESKTOP_GATEWAY_URL")
            .ok()
            .filter(|v| !v.is_empty());
    }
    if options.gateway_ticket.is_none() {
        options.gateway_ticket = std::env::var("HERMES_DESKTOP_GATEWAY_TICKET")
            .ok()
            .filter(|v| !v.is_empty());
    }
    Ok(options)
}
