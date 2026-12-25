//! Gateway attach + `hermes-gateway-v1` client on a worker thread.
//!
//! The UI thread talks to it only through channels: `Command`s in, `Action`s out.
//! `attach.rs` runs `hermes gateway attach`, `protocol.rs` owns the wire shapes,
//! `client.rs` is the actor that holds the socket.

pub mod attach;
mod client;
pub mod protocol;

use crate::model::{Action, Command};
use kernal_api::async_engine::{self, RuntimeBuilder, UnboundedSender};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc;

/// Where and how to reach a gateway.
#[derive(Clone, Debug, Default)]
pub struct Config {
    pub profile: Option<String>,
    /// Skip attach for the first connection (tests); needs `gateway_ticket`.
    pub gateway_url: Option<String>,
    pub gateway_ticket: Option<String>,
}

/// The UI's handle on the worker. Dropping it ends the worker.
pub struct Link {
    pub actions: mpsc::Receiver<Action>,
    commands: UnboundedSender<client::Msg>,
}

impl Link {
    pub fn send(&self, command: Command) {
        // A closed worker has already reported why through `actions`.
        let _ = self.commands.send(client::Msg::Command(command));
    }
}

const RUN_SLICE: std::time::Duration = std::time::Duration::from_secs(3600);

/// Set once the host asks the process to terminate (SIGTERM); the window closes on its next frame so the
/// process exits 0 (a test runner can tell a stop from a crash).
pub static QUIT: AtomicBool = AtomicBool::new(false);

/// Watch for a termination request on a small thread of its own.
pub fn watch_signals() -> std::io::Result<()> {
    let runtime = RuntimeBuilder::current_thread()
        .enable_all()
        .thread_name("hermes-signals")
        .build()?;
    std::thread::Builder::new()
        .name("hermes-signals".into())
        .spawn(move || {
            let mut wait = Box::pin(async {
                let Ok(mut terminate) = async_engine::TerminationSignal::new() else {
                    return;
                };
                terminate.recv().await;
                QUIT.store(true, Ordering::SeqCst);
            });
            while runtime.run_within(wait.as_mut(), RUN_SLICE).is_err() {}
        })?;
    Ok(())
}

/// Start the worker thread. It idles until the first `Command::Connect`.
pub fn start(config: Config) -> std::io::Result<Link> {
    let runtime = RuntimeBuilder::current_thread()
        .enable_all()
        .thread_name("hermes-gateway")
        .build()?;
    let (action_tx, actions) = mpsc::channel();
    let (commands, inbox) = async_engine::unbounded_channel();
    let loopback = commands.clone();
    std::thread::Builder::new()
        .name("hermes-gateway".into())
        .spawn(move || {
            // `run_within` is the bounded entry point; the worker has no deadline, so the
            // same pinned future is simply resumed each time the bound passes.
            let mut worker = Box::pin(client::run(config, action_tx, loopback, inbox));
            while runtime.run_within(worker.as_mut(), RUN_SLICE).is_err() {}
        })?;
    Ok(Link { actions, commands })
}
