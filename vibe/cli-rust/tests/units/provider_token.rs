//! `/opencode` edits a bullet-masked token draft and opens only for its own session.

use crossterm::event::KeyCode;
use vibe_rs::app::App;
use vibe_rs::provider_token::{self, ReadView};

use crate::support::{key, redraw, row, type_text};

fn app_in_session() -> App {
    let mut app = App::default();
    app.session.session_id = Some("s".into());
    app
}

fn view() -> ReadView {
    ReadView {
        masked: Some("…3f9a".into()),
        env_var: "OPENCODE_API_KEY".into(),
        env_file: "/home/u/.vibe/.env".into(),
    }
}

#[test]
fn the_read_opens_the_box_on_the_stored_mask() {
    let mut app = app_in_session();
    app.provider_token.session_id = Some("s".into());

    provider_token::apply_read(&mut app, Ok(view()));

    assert!(app.provider_token.open);
    assert!(!app.provider_token.loading);
    assert_eq!(app.provider_token.view.masked.as_deref(), Some("…3f9a"));
}

#[test]
fn a_reply_for_another_session_opens_nothing() {
    let mut app = app_in_session();
    app.provider_token.session_id = Some("other".into());

    provider_token::apply_read(&mut app, Ok(view()));

    assert!(!app.provider_token.open);
}

#[test]
fn the_draft_is_never_rendered_as_text() {
    let mut app = app_in_session();
    app.provider_token.open = true;
    app.provider_token.view = view();

    type_text(&mut app, "oc_secret");

    let buffer = redraw(&mut app);
    let screen: Vec<String> = (0..24).map(|y| row(&buffer, y)).collect();
    assert!(screen.iter().any(|line| line.contains("OpenCode Go token")));
    assert!(screen.iter().any(|line| line.contains("Stored: …3f9a")));
    assert!(
        screen.iter().any(|line| line.contains("•••••••••")),
        "{screen:?}"
    );
    assert!(!screen.iter().any(|line| line.contains("secret")));
}

#[test]
fn backspace_and_arrows_edit_the_draft_at_the_caret() {
    let mut app = app_in_session();
    app.provider_token.open = true;

    type_text(&mut app, "abc");
    crate::support::send_key(&mut app, key(KeyCode::Left));
    crate::support::send_key(&mut app, key(KeyCode::Backspace));
    assert_eq!(app.provider_token.draft, "ac");

    crate::support::send_key(&mut app, key(KeyCode::Home));
    type_text(&mut app, "x");
    assert_eq!(app.provider_token.draft, "xac");
    assert_eq!(app.provider_token.token(), "xac");
}

#[test]
fn esc_drops_the_draft_and_leaves_the_box() {
    let mut app = app_in_session();
    app.provider_token.open = true;
    app.provider_token.view = view();
    type_text(&mut app, "draft");

    provider_token::cancel(&mut app);

    assert!(!app.provider_token.open);
    assert!(app.provider_token.draft.is_empty());
    assert!(app.provider_token.view.masked.is_none());
}

#[test]
fn a_paste_keeps_only_its_first_line() {
    let mut app = app_in_session();
    app.provider_token.open = true;

    provider_token::paste(&mut app, "oc_token\nrest");

    assert_eq!(app.provider_token.draft, "oc_token");
}

#[test]
fn enter_without_a_draft_or_a_stored_token_closes_the_box() {
    let mut app = app_in_session();
    app.provider_token.open = true;

    provider_token::save(&mut app, &crate::support::stub());

    assert!(!app.provider_token.open);
}
