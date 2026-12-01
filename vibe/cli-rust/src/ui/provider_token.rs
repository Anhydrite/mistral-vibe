//! `/opencode` bottom-app: the stored token's mask, a bullet-masked input, hints.

use ratatui::layout::Rect;
use ratatui::style::{Modifier, Style};
use ratatui::widgets::{Block, Borders, Clear};
use ratatui::Frame;

use super::{hint_line, theme};
use crate::app::App;
use crate::hints::{self, action, key, Hint};

const TITLE: &str = "OpenCode Go token";

const PLACEHOLDER: &str = "paste the token from https://opencode.ai/console/account#api-keys";

const HINTS: &[Hint] = &[(key::ENTER, action::SAVE), hints::CANCEL];

/// Borders, title, status, blank, input and footer rows.
const CHROME: u16 = 7;

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    let height = CHROME + hint_line::extra(HINTS, area.width);
    let kind = super::bottom_app::Kind::ProviderToken;
    super::bottom_app::draw(app, f, area, height, kind, |app, f, area| {
        draw_box(app, f, area)
    });
}

fn draw_box(app: &mut App, f: &mut Frame, area: Rect) {
    f.render_widget(Clear, area);
    f.buffer_mut()
        .set_style(area, Style::default().bg(theme::background()));
    let border = theme::border_style().bg(theme::background());
    f.render_widget(
        Block::default().borders(Borders::ALL).border_style(border),
        area,
    );

    let x = area.x + 2;
    let width = area.width.saturating_sub(4);
    f.buffer_mut().set_stringn(
        x,
        area.y + 1,
        TITLE,
        width as usize,
        Style::default()
            .fg(theme::primary())
            .bg(theme::background())
            .add_modifier(Modifier::BOLD),
    );
    let status = status_line(app);
    let muted = theme::muted_style().bg(theme::background());
    f.buffer_mut()
        .set_stringn(x, area.y + 2, &status, width as usize, muted);
    draw_draft(
        app,
        f,
        Rect::new(x, area.y + 4, width, 1),
        app.view.cursor_on,
    );
    hint_line::draw_footer(f, area, HINTS);
}

/// `Token stored: …3f9a (OPENCODE_API_KEY)`, or that none is stored yet.
fn status_line(app: &App) -> String {
    let state = &app.provider_token;
    match &state.view.masked {
        Some(masked) => format!("Stored: {masked}  ({})", state.view.env_var),
        None => "No token stored".to_owned(),
    }
}

/// One bullet per character of the draft, with the caret on its own cell.
fn draw_draft(app: &App, f: &mut Frame, area: Rect, cursor_on: bool) {
    let state = &app.provider_token;
    let base = Style::default()
        .fg(theme::foreground())
        .bg(theme::background());
    if state.draft.is_empty() {
        let muted = theme::muted_style().bg(theme::background());
        f.buffer_mut()
            .set_stringn(area.x, area.y, PLACEHOLDER, area.width as usize, muted);
        if cursor_on && area.width > 0 {
            f.buffer_mut().set_style(
                Rect::new(area.x, area.y, 1, 1),
                theme::fixed::input_caret(muted),
            );
        }
        return;
    }
    let caret = theme::fixed::input_caret(base);
    let before = state.draft[..state.cursor].chars().count();
    let total = state.draft.chars().count();
    for column in 0..(total as u16).min(area.width) {
        let style = match column as usize == before && cursor_on {
            true => caret,
            false => base,
        };
        f.buffer_mut()
            .set_string(area.x + column, area.y, "•", style);
    }
}
