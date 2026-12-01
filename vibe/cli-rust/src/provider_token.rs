//! `/opencode`: drafts the OpenCode Go API token and saves it through the app server.

use std::sync::Arc;

use serde_json::{json, Value};

use crate::app::App;
use crate::commands::{submission::new_message_id, CommandEvent};
use crate::server::{method, Client};
use crate::transcript::local;

/// The config provider `/opencode` configures.
pub const PROVIDER: &str = "opencode-go";

pub const SAVED_MESSAGE: &str = "OpenCode Go token saved.";
pub const CLEARED_MESSAGE: &str = "OpenCode Go token removed.";

/// Bounds the draft, far above any real token.
const MAX_TOKEN_BYTES: usize = 4096;

/// What a `providerAuth/token/read` answer tells the box.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ReadView {
    /// The last four characters of the stored token; none when it is unset.
    pub masked: Option<String>,
    /// The environment variable the token is stored under.
    pub env_var: String,
    /// The env file the token falls back to.
    pub env_file: String,
}

#[derive(Default)]
pub struct ProviderTokenApp {
    /// While set the box replaces the input box.
    pub open: bool,
    /// A `providerAuth/token/read` is in flight, so another `/opencode` is dropped.
    pub loading: bool,
    pub view: ReadView,
    /// The token being typed; rendered as bullets, never as text.
    pub draft: String,
    /// Byte index of the caret in `draft`.
    pub cursor: usize,
    /// The session the token was read for; a reply for another is dropped.
    pub session_id: Option<String>,
}

impl ProviderTokenApp {
    /// The draft's token, trimmed; empty when nothing was typed.
    pub fn token(&self) -> &str {
        self.draft.trim()
    }

    /// Append `text` at the caret, bounded by [`MAX_TOKEN_BYTES`].
    pub fn insert(&mut self, text: &str) {
        let room = MAX_TOKEN_BYTES.saturating_sub(self.draft.len());
        let text: String = text.chars().filter(|it| !it.is_control()).collect();
        let end = text.char_indices().map(|(i, c)| i + c.len_utf8());
        let end = end.take_while(|end| *end <= room).last().unwrap_or(0);
        self.draft.insert_str(self.cursor, &text[..end]);
        self.cursor += end;
    }

    /// Delete the character before the caret.
    pub fn backspace(&mut self) {
        if let Some(prev) = self.draft[..self.cursor].chars().next_back() {
            self.cursor -= prev.len_utf8();
            self.draft.remove(self.cursor);
        }
    }

    /// Delete the character after the caret.
    pub fn delete(&mut self) {
        if self.cursor < self.draft.len() {
            self.draft.remove(self.cursor);
        }
    }

    /// Move the caret one character right, or to the end when `forward` is false.
    pub fn move_caret(&mut self, forward: bool) {
        match forward {
            true => {
                if let Some(next) = self.draft[self.cursor..].chars().next() {
                    self.cursor += next.len_utf8();
                }
            }
            false => {
                if let Some(prev) = self.draft[..self.cursor].chars().next_back() {
                    self.cursor -= prev.len_utf8();
                }
            }
        }
    }

    /// Jump the caret to either end of the draft.
    pub fn caret_to(&mut self, end: bool) {
        self.cursor = if end { self.draft.len() } else { 0 };
    }

    /// Whether Enter would write: a typed token, or a stored one to clear.
    pub fn has_work(&self) -> bool {
        !self.token().is_empty() || self.view.masked.is_some()
    }
}

/// Read the stored token; the box opens once it lands (`apply_read`).
pub fn open(app: &mut App, client: &Arc<Client>) {
    if app.provider_token.open || app.provider_token.loading {
        return;
    }
    let (Some(session_id), Some(tx)) = (app.session.session_id.clone(), app.command_tx.clone())
    else {
        return;
    };
    app.provider_token.loading = true;
    app.provider_token.session_id = Some(session_id.clone());
    let client = client.clone();
    crate::work::spawn(async move {
        let params = json!({"sessionId": session_id, "provider": PROVIDER});
        let result = client
            .request_err(method::PROVIDER_TOKEN_READ, params)
            .await
            .map_err(|error| error.message)
            .and_then(|value| read_view(&value).ok_or_else(|| "unexpected token view".to_owned()));
        crate::input::deliver(Some(tx), CommandEvent::ProviderToken(result)).await;
    });
}

/// The token view of a read answer, `None` when the shape is not one.
fn read_view(value: &Value) -> Option<ReadView> {
    let token = value.get("token")?;
    Some(ReadView {
        masked: token
            .get("masked")
            .and_then(Value::as_str)
            .map(str::to_owned),
        env_var: string(token, "envVar"),
        env_file: string(token, "envFilePath"),
    })
}

fn string(value: &Value, key: &str) -> String {
    value
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

/// Drop a reply for a replaced session, or one another modal raced ahead of.
pub fn apply_read(app: &mut App, result: Result<ReadView, String>) {
    let read_for = app.provider_token.session_id.take();
    app.provider_token.loading = false;
    if read_for != app.session.session_id || !crate::input::composer_reachable(app) {
        return;
    }
    match result {
        Ok(view) => {
            app.provider_token.view = view;
            app.provider_token.open = true;
        }
        Err(error) => local::add_command_error(
            &mut app.view.transcript,
            &new_message_id(),
            &format!("Failed to read the OpenCode token: {error}"),
        ),
    }
}

/// Esc, or a save answered: drop the draft.
pub fn cancel(app: &mut App) {
    app.overlays.last_escape = None;
    app.provider_token = ProviderTokenApp::default();
}

/// Enter writes the draft, or clears the stored token when the draft is empty.
pub fn save(app: &mut App, client: &Arc<Client>) {
    if !app.provider_token.has_work() {
        cancel(app);
        return;
    }
    let (Some(session_id), Some(tx)) = (app.session.session_id.clone(), app.command_tx.clone())
    else {
        return;
    };
    let token = app.provider_token.token().to_owned();
    cancel(app);
    let client = client.clone();
    crate::work::spawn(async move {
        let token = (!token.is_empty()).then_some(token);
        let params = json!({"sessionId": session_id, "provider": PROVIDER, "token": token});
        let event = match client
            .request_err(method::PROVIDER_TOKEN_WRITE, params)
            .await
        {
            Ok(_) if token.is_some() => CommandEvent::Status(SAVED_MESSAGE.to_owned()),
            Ok(_) => CommandEvent::Status(CLEARED_MESSAGE.to_owned()),
            Err(error) => CommandEvent::Error(format!(
                "Failed to save the OpenCode token — {}",
                error.message
            )),
        };
        crate::input::deliver(Some(tx), event).await;
    });
}

/// The box's keys: Enter saves, Esc cancels, the rest edits the masked draft.
pub fn handle_key(app: &mut App, client: &Arc<Client>, key: crossterm::event::KeyEvent) {
    use crossterm::event::KeyCode;
    let state = &mut app.provider_token;
    match key.code {
        KeyCode::Esc => cancel(app),
        KeyCode::Enter => save(app, client),
        KeyCode::Backspace => state.backspace(),
        KeyCode::Delete => state.delete(),
        KeyCode::Left => state.move_caret(false),
        KeyCode::Right => state.move_caret(true),
        KeyCode::Home => state.caret_to(false),
        KeyCode::End => state.caret_to(true),
        KeyCode::Char(c) if key.modifiers.is_empty() => state.insert(&c.to_string()),
        _ => {}
    }
}

/// A paste keeps only its first line, as the token is single-line.
pub fn paste(app: &mut App, text: &str) {
    let line = crate::utils::text::first_line(text);
    app.provider_token.insert(line);
}
