//! Capabilities page. Stub: fill in here (state in `model.rs`, RPCs in `gateway/`).

use super::stub;
use crate::model::AppState;
use crate::view::ViewCtx;
use kernal_api::gfx::Frame;

pub fn render(f: &mut Frame<'_>, state: &AppState, ctx: &mut ViewCtx) {
    stub(
        f,
        state,
        ctx,
        "Capabilities",
        "Toolsets, skills, MCP servers and plugins available to the agent.",
    );
}
