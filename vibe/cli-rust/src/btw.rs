//! `/btw <question>`: a side question asked outside the conversation.
//!
//! The question goes to the app server's one-shot completion
//! (`session/aside`), never to the session's turn: the main agent keeps
//! working, its history is untouched, and the answer lands in a floating
//! modal. A side question has no tools, exactly because it starts no turn.

use std::sync::Arc;

use crossterm::event::{KeyCode, KeyEvent};
use serde_json::json;

use crate::app::{App, Severity};
use crate::server::{method, Client};

/// Shown when the command has no question to ask.
pub const USAGE: &str = "Usage: /btw <question>";

/// What the modal shows while it waits for the model.
pub const THINKING: &str = "Thinking…";
/// The model answered nothing: no model, no credential or a provider failure.
pub const NO_ANSWER: &str =
    "The side question could not be answered. Check the model and its credential, then ask again.";

/// Rows the modal scrolls by on PgUp/PgDn.
const PAGE: u16 = 5;

/// The open `/btw` modal.
#[derive(Default)]
pub struct State {
    pub open: bool,
    pub question: String,
    pub answer: Option<String>,
    pub pending: bool,
    pub failed: bool,
    /// Rows scrolled from the top of the answer.
    pub scroll: u16,
    /// The last row the answer can be scrolled to, measured at paint time.
    pub max_scroll: u16,
    /// Bumped on every ask, so a late answer cannot overwrite a newer question.
    pub generation: u64,
}

/// A `session/aside` answer.
pub enum Event {
    Answered {
        generation: u64,
        answer: Option<String>,
    },
}

/// `/btw <question>`: open the modal and ask the server.
pub fn ask(app: &mut App, client: &Arc<Client>, question: &str) {
    let question = question.trim();
    if question.is_empty() {
        crate::ui::notice::show_sticky(app, Severity::Warning, USAGE);
        return;
    }
    let Some(session_id) = app.session.session_id.clone() else {
        crate::ui::notice::show_sticky(app, Severity::Warning, "No active session.");
        return;
    };
    let Some(tx) = app.command_tx.clone() else {
        return;
    };
    let generation = app.btw.generation.wrapping_add(1);
    app.btw = State {
        open: true,
        question: question.to_owned(),
        pending: true,
        generation,
        ..State::default()
    };
    let client = client.clone();
    let question = question.to_owned();
    crate::work::spawn(async move {
        let params = json!({ "sessionId": session_id, "question": question });
        let answer = client
            .request(method::SESSION_ASIDE, params)
            .await
            .ok()
            .and_then(|value| {
                value
                    .get("answer")
                    .and_then(|answer| answer.as_str())
                    .map(str::to_owned)
            });
        let _ = tx.try_send(crate::commands::CommandEvent::Btw(Box::new(
            Event::Answered { generation, answer },
        )));
    });
}

/// Apply an answer, dropping the one a newer question made stale.
pub fn apply(app: &mut App, event: Event) {
    match event {
        Event::Answered { generation, answer } => {
            if !app.btw.open || app.btw.generation != generation {
                return;
            }
            app.btw.pending = false;
            app.btw.scroll = 0;
            app.btw.failed = answer.is_none();
            app.btw.answer = answer;
        }
    }
}

/// The text the modal's body shows below the question.
pub fn body(app: &App) -> &str {
    match (&app.btw.answer, app.btw.pending) {
        (_, true) => THINKING,
        (Some(answer), false) => answer.as_str(),
        (None, false) => NO_ANSWER,
    }
}

/// Scroll the answer by a step, `up` away from the end.
pub fn scroll(app: &mut App, up: bool, step: u16) {
    let max = app.btw.max_scroll;
    app.btw.scroll = if up {
        app.btw.scroll.saturating_sub(step)
    } else {
        app.btw.scroll.saturating_add(step).min(max)
    };
}

pub fn handle_key(app: &mut App, key: KeyEvent) {
    match key.code {
        KeyCode::Esc | KeyCode::Char('q') => app.btw.open = false,
        KeyCode::Down => scroll(app, false, 1),
        KeyCode::Up => scroll(app, true, 1),
        KeyCode::PageDown => scroll(app, false, PAGE),
        KeyCode::PageUp => scroll(app, true, PAGE),
        KeyCode::Home => app.btw.scroll = 0,
        KeyCode::End => app.btw.scroll = app.btw.max_scroll,
        _ => {}
    }
}
