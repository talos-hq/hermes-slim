//! Static shell panes have no dynamic children except clickable regions.
//! Their tracked rectangles travel with the paint cache so a replay still
//! publishes the same hit map and does not cause a spurious repaint.
use super::ViewCtx;
use crate::model::{Connection, Page, ThemeChoice};
use kernal_api::gfx::Frame;
use std::collections::HashMap;
use std::mem::Discriminant;

#[derive(Debug, PartialEq)]
pub(super) enum Content {
    Rail(Page),
    Footer {
        cwd: String,
        model: String,
        version: String,
        connection: Discriminant<Connection>,
    },
    Tab(Option<(String, String, bool, bool)>),
    Header(bool),
    Sessions(Vec<SessionLabel>),
    Agent(String, String, bool, bool, bool),
}

/// Only the rendered text and interaction identity of the short session list.
/// The scroll area itself stays live around the display list.
#[derive(Debug, PartialEq)]
pub(super) struct SessionLabel {
    pub id: String,
    pub title: String,
    pub stamp: String,
    pub running: bool,
    pub selected: bool,
}

impl Content {
    fn id(&self) -> &'static str {
        match self {
            Self::Rail(_) => "rail",
            Self::Footer { .. } => "footer",
            Self::Tab(_) => "tab",
            Self::Header(_) => "chats",
            Self::Sessions(_) => "sessions",
            Self::Agent(..) => "agent",
        }
    }
}

#[derive(Debug)]
pub(super) struct Pane {
    theme: ThemeChoice,
    content: Content,
    hits: Vec<(String, [f32; 4])>,
}

pub(super) type Panes = HashMap<&'static str, Pane>;

impl ViewCtx {
    pub(super) fn invalidate_tab(&mut self) {
        self.retained.remove("tab");
    }

    pub(super) fn retain(
        &mut self,
        f: &mut Frame<'_>,
        content: Content,
        draw: impl FnOnce(&mut Frame<'_>, &mut Self),
    ) {
        let id = content.id();
        let refresh = self
            .retained
            .get(id)
            .is_none_or(|p| p.theme != self.theme || p.content != content);
        let first = self.order.len();
        if f.retained(id, refresh, |f| draw(f, self)) {
            for (name, rect) in &self.retained[id].hits {
                self.order.push(name.clone());
                self.hits.insert(name.clone(), *rect);
            }
        } else {
            let hits = self.order[first..]
                .iter()
                .map(|name| (name.clone(), self.hits[name]))
                .collect();
            self.retained.insert(
                id,
                Pane {
                    theme: self.theme,
                    content,
                    hits,
                },
            );
        }
    }
}
