//! Models page state: the current model as the gateway reports it.

use super::{Out, PageEnv, PageEvent, Remote};
use crate::model::Page;
use serde::{Deserialize, Serialize};
use serde_json::Value;

const PAGE: Page = Page::Models;

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {
    /// `GET /api/model/info`.
    pub info: Remote<Value>,
}

pub fn update(state: &mut State, event: PageEvent, env: &PageEnv) -> Out {
    let mut out = Out::default();
    match event {
        PageEvent::Opened => load(state, env, &mut out),
        PageEvent::Ui { name, .. } if name == "refresh" => load(state, env, &mut out),
        PageEvent::Ui { .. } => {}
        PageEvent::Fetched { tag, result } if tag == "info" => {
            state.info = Remote::settle(result, |value| value.is_object().then_some(value));
        }
        PageEvent::Fetched { .. } => {}
    }
    out
}

fn load(state: &mut State, env: &PageEnv, out: &mut Out) {
    if env.connected && !state.info.is_loading() {
        state.info = Remote::Loading;
        out.get(PAGE, "info", "/api/model/info");
    }
}
