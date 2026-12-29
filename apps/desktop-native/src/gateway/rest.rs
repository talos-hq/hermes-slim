//! The gateway's REST API for the native app: one fresh single-use `native-http`
//! ticket per request, sent in `X-Hermes-Gateway-Ticket`, and never an `Origin` header.
//!
//! Tickets come from one long-lived `hermes gateway tickets --serve` child (a request
//! line in, a ticket line out). The exchange itself is a minimal HTTP/1.1 client over a
//! loopback `TcpStream`: the facade's HTTP client only speaks GET/HEAD/POST and the API
//! needs PUT, PATCH and DELETE. Everything here blocks: call it off the UI thread.

use super::attach::hermes_command;
use super::Config;
use crate::model::pages::{FetchError, HttpMethod};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{mpsc, Mutex};
use std::time::Duration;

const HELLO_WAIT: Duration = Duration::from_secs(60);
const TICKET_WAIT: Duration = Duration::from_secs(20);
const CONNECT_WAIT: Duration = Duration::from_secs(5);
const IO_WAIT: Duration = Duration::from_secs(120);
const MAX_RESPONSE: u64 = 32 * 1024 * 1024;

/// The ticket child process. Dropping it ends the child.
struct Serve {
    child: Child,
    stdin: ChildStdin,
    lines: mpsc::Receiver<String>,
    next_id: u64,
}

impl Drop for Serve {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Serve {
    fn start(config: &Config) -> Result<Self, String> {
        let (program, mut args) = hermes_command();
        if let Some(profile) = config.profile.as_deref().filter(|p| !p.is_empty()) {
            args.extend(["--profile".to_string(), profile.to_string()]);
        }
        args.extend(["gateway", "tickets", "--serve"].map(String::from));
        let mut command = Command::new(&program);
        command
            .args(&args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        if let Ok(cwd) = std::env::var("HERMES_DESKTOP_CWD") {
            if !cwd.trim().is_empty() {
                command.current_dir(cwd);
            }
        }
        let mut child = command
            .spawn()
            .map_err(|error| format!("could not run `{program}`: {error}"))?;
        let (stdin, stdout) = (child.stdin.take(), child.stdout.take());
        let (Some(stdin), Some(stdout)) = (stdin, stdout) else {
            let _ = child.kill();
            return Err("the ticket helper has no pipes".into());
        };
        let (tx, lines) = mpsc::channel();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if tx.send(line).is_err() {
                    break;
                }
            }
        });
        let serve = Self {
            child,
            stdin,
            lines,
            next_id: 0,
        };
        let hello = serve.line(HELLO_WAIT)?;
        match hello["type"].as_str() {
            Some("hello") => Ok(serve),
            _ => Err(hello["error"]["message"]
                .as_str()
                .unwrap_or("the ticket helper did not start")
                .to_string()),
        }
    }

    fn line(&self, wait: Duration) -> Result<Value, String> {
        let line = self
            .lines
            .recv_timeout(wait)
            .map_err(|_| "the ticket helper stopped answering".to_string())?;
        serde_json::from_str(&line)
            .map_err(|_| "the ticket helper sent a line that is not JSON".to_string())
    }

    fn mint(&mut self, purpose: &str) -> Result<String, String> {
        self.next_id += 1;
        let request = json!({ "id": self.next_id, "purpose": purpose });
        writeln!(self.stdin, "{request}")
            .and_then(|()| self.stdin.flush())
            .map_err(|error| error.to_string())?;
        loop {
            let reply = self.line(TICKET_WAIT)?;
            if reply["id"].as_u64() != Some(self.next_id) {
                continue; // the answer to a request that timed out earlier
            }
            return match reply["ticket"].as_str() {
                Some(ticket) if reply["ok"] == json!(true) => Ok(ticket.to_string()),
                _ => Err(reply["error"]["message"]
                    .as_str()
                    .unwrap_or("the gateway refused a ticket")
                    .to_string()),
            };
        }
    }
}

/// Mints `native-http` tickets, starting (and once restarting) the helper on demand.
pub struct Tickets {
    config: Config,
    serve: Mutex<Option<Serve>>,
}

impl Tickets {
    pub fn new(config: Config) -> Self {
        Self {
            config,
            serve: Mutex::new(None),
        }
    }

    pub fn mint(&self, purpose: &str) -> Result<String, String> {
        let mut guard = self
            .serve
            .lock()
            .map_err(|_| "the ticket helper is unusable".to_string())?;
        if let Some(serve) = guard.as_mut() {
            if let Ok(ticket) = serve.mint(purpose) {
                return Ok(ticket);
            }
            // The gateway restarted under the helper: start a new one against the new daemon.
            *guard = None;
        }
        let mut serve = Serve::start(&self.config)?;
        let ticket = serve.mint(purpose)?;
        *guard = Some(serve);
        Ok(ticket)
    }
}

/// `host:port` of the gateway's HTTP listener, from its WebSocket URL. Loopback only.
pub fn authority(ws_url: &str) -> Option<String> {
    let rest = ws_url.strip_prefix("ws://")?;
    let authority = rest.split(['/', '?']).next()?.to_string();
    let loopback = authority
        .to_socket_addrs()
        .ok()?
        .any(|address| address.ip().is_loopback());
    loopback.then_some(authority)
}

/// The request bytes. `path` is an absolute path with an optional query.
pub fn encode_request(
    method: HttpMethod,
    authority: &str,
    path: &str,
    ticket: &str,
    body: Option<&Value>,
) -> Result<Vec<u8>, String> {
    if !path.starts_with('/') || path.bytes().any(|b| b.is_ascii_control() || b == b' ') {
        return Err(format!("not a request path: {path:?}"));
    }
    let verb = serde_json::to_value(method)
        .ok()
        .and_then(|v| v.as_str().map(str::to_string))
        .unwrap_or_default();
    let payload = body.map(|value| value.to_string().into_bytes());
    let mut head = format!(
        "{verb} {path} HTTP/1.1\r\nHost: {authority}\r\nAccept: application/json\r\nConnection: close\r\nX-Hermes-Gateway-Ticket: {ticket}\r\n"
    );
    if let Some(payload) = &payload {
        head.push_str(&format!(
            "Content-Type: application/json\r\nContent-Length: {}\r\n",
            payload.len()
        ));
    } else if method != HttpMethod::Get {
        head.push_str("Content-Length: 0\r\n");
    }
    head.push_str("\r\n");
    let mut bytes = head.into_bytes();
    bytes.extend(payload.unwrap_or_default());
    Ok(bytes)
}

fn dechunk(mut body: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    loop {
        let end = body.windows(2).position(|w| w == b"\r\n")?;
        let size_text = std::str::from_utf8(&body[..end]).ok()?;
        let size = usize::from_str_radix(size_text.split(';').next()?.trim(), 16).ok()?;
        body = &body[end + 2..];
        if size == 0 {
            return Some(out);
        }
        out.extend(body.get(..size)?);
        body = body.get(size + 2..)?;
    }
}

/// Status and JSON body of a complete `Connection: close` response.
pub fn parse_response(raw: &[u8]) -> Result<(u16, Value), String> {
    let malformed = || "the gateway sent a malformed HTTP response".to_string();
    let split = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .ok_or_else(malformed)?;
    let head = std::str::from_utf8(&raw[..split]).map_err(|_| malformed())?;
    let mut lines = head.split("\r\n");
    let status: u16 = lines
        .next()
        .and_then(|line| line.split(' ').nth(1))
        .and_then(|code| code.parse().ok())
        .ok_or_else(malformed)?;
    let chunked = lines.any(|line| {
        let (name, value) = line.split_once(':').unwrap_or((line, ""));
        name.eq_ignore_ascii_case("transfer-encoding")
            && value.to_ascii_lowercase().contains("chunked")
    });
    let body = &raw[split + 4..];
    let body = if chunked {
        dechunk(body).ok_or_else(malformed)?
    } else {
        body.to_vec()
    };
    if body.iter().all(u8::is_ascii_whitespace) {
        return Ok((status, Value::Null));
    }
    match serde_json::from_slice(&body) {
        Ok(value) => Ok((status, value)),
        Err(_) if status >= 400 => Ok((
            status,
            Value::String(
                String::from_utf8_lossy(&body)
                    .trim()
                    .chars()
                    .take(300)
                    .collect(),
            ),
        )),
        Err(_) => Err("the gateway answered with something that is not JSON".into()),
    }
}

/// The human-readable reason in an error body (FastAPI's `detail`, or `error`/`message`).
fn error_text(status: u16, body: &Value) -> String {
    let text = ["detail", "error", "message"]
        .iter()
        .find_map(|key| match &body[*key] {
            Value::String(text) => Some(text.clone()),
            Value::Object(inner) => inner
                .get("message")
                .and_then(Value::as_str)
                .map(str::to_string),
            _ => None,
        });
    let text = text
        .or_else(|| body.as_str().map(str::to_string))
        .filter(|text| !text.is_empty());
    match text {
        Some(text) => format!("{text} (HTTP {status})"),
        None => format!("The gateway answered HTTP {status}."),
    }
}

fn exchange(authority: &str, request: &[u8]) -> std::io::Result<Vec<u8>> {
    let address = authority
        .to_socket_addrs()?
        .find(|address| address.ip().is_loopback())
        .ok_or_else(|| {
            std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "the gateway address is not loopback",
            )
        })?;
    let mut stream = TcpStream::connect_timeout(&address, CONNECT_WAIT)?;
    stream.set_read_timeout(Some(IO_WAIT))?;
    stream.set_write_timeout(Some(IO_WAIT))?;
    stream.write_all(request)?;
    let mut raw = Vec::new();
    stream.take(MAX_RESPONSE).read_to_end(&mut raw)?;
    Ok(raw)
}

/// One request against the gateway at `authority`, with the given ticket.
pub fn call_with_ticket(
    authority: &str,
    ticket: &str,
    method: HttpMethod,
    path: &str,
    body: Option<&Value>,
) -> Result<Value, FetchError> {
    let transport = |message: String| FetchError { status: 0, message };
    let request = encode_request(method, authority, path, ticket, body).map_err(transport)?;
    let raw = exchange(authority, &request)
        .map_err(|error| transport(format!("Could not reach the gateway: {error}")))?;
    let (status, value) = parse_response(&raw).map_err(transport)?;
    if (200..300).contains(&status) {
        Ok(value)
    } else {
        Err(FetchError {
            status,
            message: error_text(status, &value),
        })
    }
}

/// The grant a request needs. Creating a profile is a registry operation with a grant of
/// its own (`hermes_cli/dashboard_auth/native_http.py`); every other route this app
/// calls is `native-http`.
pub fn ticket_purpose(method: HttpMethod, path: &str) -> &'static str {
    let route = path.split('?').next().unwrap_or(path).trim_end_matches('/');
    if method == HttpMethod::Post && route == "/api/profiles" {
        "native-profile-create"
    } else {
        "native-http"
    }
}

/// Mint a ticket and make one request.
pub fn call(
    tickets: &Tickets,
    authority: &str,
    method: HttpMethod,
    path: &str,
    body: Option<&Value>,
) -> Result<Value, FetchError> {
    let ticket = tickets
        .mint(ticket_purpose(method, path))
        .map_err(|message| FetchError {
            status: 0,
            message: format!("No gateway ticket: {message}"),
        })?;
    call_with_ticket(authority, &ticket, method, path, body)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn requests_carry_the_ticket_and_never_an_origin() {
        let bytes = encode_request(
            HttpMethod::Put,
            "127.0.0.1:9",
            "/api/config",
            "tkt",
            Some(&json!({ "a": 1 })),
        )
        .unwrap();
        let text = String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("PUT /api/config HTTP/1.1\r\nHost: 127.0.0.1:9\r\n"));
        assert!(text.contains("\r\nX-Hermes-Gateway-Ticket: tkt\r\n"));
        assert!(text.contains("\r\nContent-Length: 7\r\n") && text.ends_with("\r\n\r\n{\"a\":1}"));
        assert!(!text.to_ascii_lowercase().contains("origin"));
        assert!(encode_request(HttpMethod::Get, "h", "/api/x\r\nEvil: 1", "t", None).is_err());
        assert!(encode_request(HttpMethod::Get, "h", "api/x", "t", None).is_err());
    }

    #[test]
    fn responses_parse_plain_chunked_empty_and_error_bodies() {
        let plain = b"HTTP/1.1 200 OK\r\ncontent-length: 8\r\n\r\n{\"ok\":1}";
        assert_eq!(parse_response(plain).unwrap(), (200, json!({ "ok": 1 })));
        let chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4\r\n{\"a\"\r\n3\r\n:2}\r\n0\r\n\r\n";
        assert_eq!(parse_response(chunked).unwrap(), (200, json!({ "a": 2 })));
        assert_eq!(
            parse_response(b"HTTP/1.1 204 No Content\r\n\r\n").unwrap(),
            (204, Value::Null)
        );
        let (status, body) =
            parse_response(b"HTTP/1.1 401 Unauthorized\r\n\r\n{\"detail\":\"bad ticket\"}")
                .unwrap();
        assert_eq!(error_text(status, &body), "bad ticket (HTTP 401)");
        assert_eq!(
            error_text(500, &Value::Null),
            "The gateway answered HTTP 500."
        );
        assert!(parse_response(b"garbage").is_err());
    }

    #[test]
    fn only_creating_a_profile_asks_for_the_profile_create_grant() {
        let purpose = ticket_purpose;
        assert_eq!(
            purpose(HttpMethod::Post, "/api/profiles"),
            "native-profile-create"
        );
        assert_eq!(
            purpose(HttpMethod::Post, "/api/profiles/?x=1"),
            "native-profile-create"
        );
        assert_eq!(purpose(HttpMethod::Get, "/api/profiles"), "native-http");
        assert_eq!(
            purpose(HttpMethod::Put, "/api/profiles/default/soul"),
            "native-http"
        );
        assert_eq!(
            purpose(HttpMethod::Post, "/api/cron/jobs?profile=default"),
            "native-http"
        );
    }

    #[test]
    fn only_loopback_websocket_urls_give_an_authority() {
        assert_eq!(
            authority("ws://127.0.0.1:8123/api/ws").as_deref(),
            Some("127.0.0.1:8123")
        );
        assert_eq!(authority("wss://127.0.0.1:8123/api/ws"), None);
        assert_eq!(authority("ws://192.0.2.7:80/api/ws"), None);
    }

    #[test]
    fn a_round_trip_over_loopback_returns_the_body_or_the_servers_reason() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let authority = listener.local_addr().unwrap().to_string();
        let server = std::thread::spawn(move || {
            let mut seen = Vec::new();
            for reply in [
                "HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{\"model\":1}",
                "HTTP/1.1 403 Forbidden\r\n\r\n{\"detail\":\"profile_scope_mismatch\"}",
            ] {
                let (mut stream, _) = listener.accept().unwrap();
                let mut reader = BufReader::new(stream.try_clone().unwrap());
                let mut head = String::new();
                while !head.ends_with("\r\n\r\n") {
                    reader.read_line(&mut head).unwrap();
                }
                seen.push(head);
                stream.write_all(reply.as_bytes()).unwrap();
            }
            seen
        });
        assert_eq!(
            call_with_ticket(&authority, "t1", HttpMethod::Get, "/api/model/info", None),
            Ok(json!({ "model": 1 }))
        );
        let refused =
            call_with_ticket(&authority, "t2", HttpMethod::Delete, "/api/env?key=X", None)
                .unwrap_err();
        assert_eq!(
            (refused.status, refused.message.as_str()),
            (403, "profile_scope_mismatch (HTTP 403)")
        );
        let seen = server.join().unwrap();
        assert!(
            seen[0].starts_with("GET /api/model/info HTTP/1.1\r\n")
                && seen[0].contains("X-Hermes-Gateway-Ticket: t1\r\n")
        );
        assert!(
            seen[1].starts_with("DELETE /api/env?key=X HTTP/1.1\r\n")
                && seen[1].contains("Content-Length: 0\r\n")
        );
    }
}
