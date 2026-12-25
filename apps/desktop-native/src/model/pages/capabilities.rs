//! Capabilities page state. Stub: add fields to `State` and handle events in `update`
//! (see `models.rs` for the fetch round trip).

use super::{Out, PageEnv, PageEvent};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct State {}

pub fn update(_state: &mut State, _event: PageEvent, _env: &PageEnv) -> Out {
    Out::default()
}
