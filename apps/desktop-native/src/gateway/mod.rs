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

/// Start the worker thread. It idles until the first `Command::Connect`.
pub fn start(config: Config) -> std::io::Result<Link> {
    let runtime = RuntimeBuilder::current_thread().enable_all().thread_name("hermes-gateway").build()?;
    let (action_tx, actions) = mpsc::channel();
    let (commands, inbox) = async_engine::unbounded_channel();
    let loopback = commands.clone();
    std::thread::Builder::new().name("hermes-gateway".into()).spawn(move || {
        runtime.run(client::run(config, action_tx, loopback, inbox));
    })?;
    Ok(Link { actions, commands })
}
