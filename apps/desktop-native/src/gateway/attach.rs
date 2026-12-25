//! `hermes gateway attach --json --start|--recover`: find (or start) the profile's
//! gateway and mint one single-use, 30-second connection ticket.

use super::Config;
use serde::Deserialize;
use std::io::Read;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// Longer than attach's own 60 s start deadline, so its verdict wins over ours.
const DEADLINE: Duration = Duration::from_secs(90);

#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
#[serde(default)]
pub struct Endpoint {
    pub profile_id: String,
    pub instance_id: String,
    pub api_origin: String,
}

/// The one JSON line `gateway attach` prints. Every field is optional on the wire.
#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
#[serde(default)]
pub struct Grant {
    pub url: Option<String>,
    pub protocol: Option<String>,
    pub protocols: Vec<String>,
    pub ticket: Option<String>,
    pub endpoint: Option<Endpoint>,
    pub state: Option<String>,
    pub reason_code: Option<String>,
    pub message: Option<String>,
    pub detail: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct AttachError {
    pub message: String,
    pub detail: String,
}

impl AttachError {
    fn new(message: impl Into<String>, detail: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            detail: detail.into(),
        }
    }
}

fn env(name: &str) -> Option<String> {
    std::env::var(name)
        .ok()
        .filter(|value| !value.trim().is_empty())
}

/// The program and leading arguments that run the Hermes CLI.
pub fn hermes_command() -> (String, Vec<String>) {
    match env("HERMES_DESKTOP_PYTHON") {
        Some(python) => (python, vec!["-m".into(), "hermes_cli.main".into()]),
        None => (
            env("HERMES_DESKTOP_HERMES").unwrap_or_else(|| "hermes".into()),
            Vec::new(),
        ),
    }
}

pub fn attach_args(profile: Option<&str>, recover: bool) -> Vec<String> {
    let mut args = Vec::new();
    if let Some(profile) = profile.filter(|p| !p.is_empty()) {
        args.extend(["--profile".to_string(), profile.to_string()]);
    }
    args.extend(["gateway", "attach", "--json"].map(String::from));
    args.push(if recover { "--recover" } else { "--start" }.to_string());
    args
}

/// The last stdout line that parses as a JSON object.
pub fn parse_grant(stdout: &str) -> Option<Grant> {
    stdout
        .lines()
        .rev()
        .map(str::trim)
        .filter(|line| line.starts_with('{'))
        .find_map(|line| serde_json::from_str(line).ok())
}

fn tail(text: &str, lines: usize) -> String {
    let all: Vec<&str> = text.lines().collect();
    all[all.len().saturating_sub(lines)..].join("\n")
}

fn drain(pipe: Option<impl Read + Send + 'static>) -> std::thread::JoinHandle<String> {
    std::thread::spawn(move || {
        let mut text = String::new();
        if let Some(mut pipe) = pipe {
            let mut bytes = Vec::new();
            let _ = pipe.read_to_end(&mut bytes);
            text = String::from_utf8_lossy(&bytes).into_owned();
        }
        text
    })
}

/// Run attach to completion. Blocking: call it off the UI thread.
pub fn attach(config: &Config, recover: bool) -> Result<Grant, AttachError> {
    let (program, mut args) = hermes_command();
    args.extend(attach_args(config.profile.as_deref(), recover));
    let shown = format!("{program} {}", args.join(" "));
    let mut command = Command::new(&program);
    command
        .args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(cwd) = env("HERMES_DESKTOP_CWD") {
        command.current_dir(cwd);
    }
    let mut child = command.spawn().map_err(|error| {
        AttachError::new(
            format!("Could not run `{program}`: {error}"),
            "Install Hermes or point HERMES_DESKTOP_HERMES at the hermes executable.",
        )
    })?;
    let (stdout, stderr) = (drain(child.stdout.take()), drain(child.stderr.take()));
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if started.elapsed() > DEADLINE => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(AttachError::new(
                    format!("`{shown}` did not answer within {} s", DEADLINE.as_secs()),
                    "",
                ));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(40)),
            Err(error) => {
                return Err(AttachError::new(
                    format!("Could not wait for `{shown}`: {error}"),
                    "",
                ))
            }
        }
    };
    let (stdout, stderr) = (
        stdout.join().unwrap_or_default(),
        stderr.join().unwrap_or_default(),
    );
    let grant = parse_grant(&stdout);
    if !status.success() {
        let (message, detail) = match &grant {
            Some(grant) => (
                grant
                    .message
                    .clone()
                    .or(grant.reason_code.clone())
                    .unwrap_or_default(),
                grant.detail.clone().unwrap_or_default(),
            ),
            None => (String::new(), tail(&stderr, 12)),
        };
        let headline = message.lines().next().unwrap_or_default();
        let detail = if detail.trim().is_empty() {
            tail(&message, 12)
        } else {
            tail(&detail, 12)
        };
        return Err(AttachError::new(
            format!("`{shown}` exited with {status}. {headline}"),
            detail,
        ));
    }
    match grant {
        Some(grant) if grant.url.is_some() && grant.ticket.is_some() => Ok(grant),
        _ => Err(AttachError::new(
            format!("`{shown}` printed no connection grant"),
            tail(&stdout, 6),
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_grant_is_the_last_json_line() {
        let out = "warming up\n{\"url\":\"ws://127.0.0.1:1/api/ws\",\"ticket\":\"t\",\"protocol\":\"hermes-gateway-v1\",\"endpoint\":{\"profile_id\":\"/p\"},\"future\":1}\n";
        let grant = parse_grant(out).expect("grant");
        assert_eq!(grant.url.as_deref(), Some("ws://127.0.0.1:1/api/ws"));
        assert_eq!(grant.endpoint.expect("endpoint").profile_id, "/p");
        assert!(parse_grant("no json here").is_none());
    }

    #[test]
    fn start_and_recover_are_exclusive_and_profile_leads() {
        assert_eq!(
            attach_args(None, false),
            ["gateway", "attach", "--json", "--start"]
        );
        assert_eq!(
            attach_args(Some("work"), true),
            [
                "--profile",
                "work",
                "gateway",
                "attach",
                "--json",
                "--recover"
            ]
        );
    }
}
