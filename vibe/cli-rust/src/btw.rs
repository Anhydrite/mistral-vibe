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
use crate::server::{method, Client, RpcError};

/// Shown when the command has no question to ask.
pub const USAGE: &str = "Usage: /btw <question>";

/// What the modal shows while it waits for the model.
pub const THINKING: &str = "Thinking…";
/// The model answered nothing: no model, no credential or a provider failure.
pub const NO_ANSWER: &str =
    "The side question could not be answered. Check the model and its credential, then ask again.";
/// Leads the reason a `session/aside` request failed, so a broken app server
/// reads as one in the modal instead of looking like a missing credential.
const FAILED_PREFIX: &str = "The side question could not be answered: ";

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

/// What a `session/aside` request left to show in the modal.
pub enum Outcome {
    /// The model answered.
    Answer(String),
    /// The server answered without text: no model, no credential.
    Empty,
    /// The request failed; the text is the server's own reason.
    Failed(String),
}

/// A `session/aside` request settling, answered or not.
pub enum Event {
    Answered { generation: u64, outcome: Outcome },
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
        let outcome = match client.request_err(method::SESSION_ASIDE, params).await {
            Ok(value) => match value.get("answer").and_then(|answer| answer.as_str()) {
                Some(answer) => Outcome::Answer(answer.to_owned()),
                None => Outcome::Empty,
            },
            // The server's own reason, not a guess: an app server too old for
            // `session/aside` says so here instead of hiding behind NO_ANSWER.
            Err(error) => Outcome::Failed(describe(&error)),
        };
        let _ = tx.try_send(crate::commands::CommandEvent::Btw(Box::new(
            Event::Answered {
                generation,
                outcome,
            },
        )));
    });
}

/// The modal text for a failed request: the server's message, or its code when
/// the message is empty, so the line never falls back to the generic advice.
fn describe(error: &RpcError) -> String {
    let message = error.message.trim();
    if message.is_empty() {
        format!(
            "{FAILED_PREFIX}{} failed ({})",
            method::SESSION_ASIDE,
            error.code()
        )
    } else {
        format!("{FAILED_PREFIX}{message}")
    }
}

/// What an outcome leaves in the modal: the text to show, and whether it is a
/// failure the body paints as a warning.
fn shown(outcome: Outcome) -> (Option<String>, bool) {
    match outcome {
        Outcome::Answer(answer) => (Some(answer), false),
        Outcome::Empty => (None, true),
        Outcome::Failed(reason) => (Some(reason), true),
    }
}

/// Apply an outcome, dropping the one a newer question made stale.
pub fn apply(app: &mut App, event: Event) {
    match event {
        Event::Answered {
            generation,
            outcome,
        } => {
            if !app.btw.open || app.btw.generation != generation {
                return;
            }
            let (answer, failed) = shown(outcome);
            app.btw.pending = false;
            app.btw.scroll = 0;
            app.btw.failed = failed;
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

#[cfg(test)]
mod tests {
    use super::*;

    fn error(value: serde_json::Value) -> RpcError {
        serde_json::from_value(value).expect("an RPC error frame")
    }

    #[test]
    fn a_failed_request_shows_the_server_message() {
        let reason = describe(&error(json!({
            "code": "method_not_found",
            "message": "Method not found: session/aside",
        })));
        let (text, failed) = shown(Outcome::Failed(reason));
        assert!(failed);
        assert_eq!(
            text.as_deref(),
            Some("The side question could not be answered: Method not found: session/aside")
        );
    }

    #[test]
    fn an_empty_message_falls_back_to_the_code() {
        let reason = describe(&error(json!({ "code": "transport", "message": "  " })));
        let (text, failed) = shown(Outcome::Failed(reason));
        assert!(failed);
        let text = text.expect("a reason");
        assert!(text.contains("session/aside failed"), "{text}");
        assert!(text.contains("transport"), "{text}");
    }

    #[test]
    fn an_answer_is_not_a_failure() {
        let (text, failed) = shown(Outcome::Answer("yes".to_owned()));
        assert!(!failed);
        assert_eq!(text.as_deref(), Some("yes"));
    }

    #[test]
    fn an_empty_answer_is_a_failure() {
        let (text, failed) = shown(Outcome::Empty);
        assert!(failed);
        assert!(text.is_none());
    }
}
