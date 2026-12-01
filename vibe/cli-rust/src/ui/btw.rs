//! The `/btw` modal: the question, then the answer as it arrived, floating
//! over the conversation it deliberately never enters.

use ratatui::layout::Rect;
use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Borders, Clear, Paragraph};
use ratatui::Frame;

use super::{markdown, theme};
use crate::app::App;
use crate::btw;

/// The modal covers at most this share of the screen, and never more rows.
const WIDTH_PERCENT: u32 = 92;
const MAX_WIDTH: u16 = 160;
const HEIGHT_PERCENT: u32 = 80;
const MAX_HEIGHT: u16 = 40;
/// Columns the border and the padding cost the body.
const PADDING: u16 = 4;
/// Rows the question may take above the answer.
const QUESTION_ROWS: u16 = 3;
/// The last row inside the border, under the body.
const HINT_ROWS: u16 = 1;

const HINT: &str = "esc close  ·  drag to select, ctrl+c copy  ·  wheel scroll";

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    let width = ((area.width as u32 * WIDTH_PERCENT / 100) as u16)
        .min(MAX_WIDTH)
        .min(area.width);
    let height = ((area.height as u32 * HEIGHT_PERCENT / 100) as u16)
        .min(MAX_HEIGHT)
        .min(area.height);
    if width < 12 || height < 6 {
        return;
    }
    let box_area = Rect::new(
        area.x + (area.width - width) / 2,
        area.y + (area.height - height) / 2,
        width,
        height,
    );

    // Clear first: `set_style` alone would keep the glyphs underneath.
    f.render_widget(Clear, box_area);
    let base = Style::default().bg(theme::background());
    f.buffer_mut().set_style(box_area, base);
    f.render_widget(
        Block::default()
            .borders(Borders::ALL)
            .border_style(theme::border_style().bg(theme::background())),
        box_area,
    );
    f.buffer_mut().set_string(
        box_area.x + 2,
        box_area.y + 1,
        "Side question",
        Style::default()
            .fg(theme::primary())
            .bg(theme::background())
            .add_modifier(Modifier::BOLD),
    );

    let body_width = box_area.width.saturating_sub(PADDING).max(1);
    let body_height = box_area
        .height
        .saturating_sub(QUESTION_ROWS + HINT_ROWS + 2)
        .max(1);

    // The whole body is one selectable region, so Ctrl+C reads it back from
    // the frame like a bottom app's text.
    let content = Rect::new(
        box_area.x + 2,
        box_area.y + 1,
        body_width,
        box_area.height.saturating_sub(2),
    );
    crate::mouse::register_region(app, content, crate::mouse::MouseTarget::Btw);
    app.view.bottom_app_selection_region = super::selection::frame_region(content);
    app.view.bottom_app_selection_chrome.clear();

    // The question reads as a label: greyed, so the answer is what stands out.
    let question: Vec<Line<'static>> = markdown::render_widget(&app.btw.question, body_width)
        .into_iter()
        .take(QUESTION_ROWS as usize)
        .map(muted)
        .collect();
    let question_rows = question.len() as u16;
    f.render_widget(
        Paragraph::new(question),
        Rect::new(box_area.x + 2, box_area.y + 2, body_width, question_rows),
    );

    let body = body_lines(app, body_width);
    // The scroll kept in range, so the last page never runs past the answer.
    let scroll = usize::from(app.btw.scroll).min(body.len().saturating_sub(body_height as usize));
    app.btw.scroll = scroll as u16;
    app.btw.max_scroll = body.len().saturating_sub(body_height as usize) as u16;
    f.render_widget(
        Paragraph::new(
            body.into_iter()
                .skip(scroll)
                .take(body_height as usize)
                .collect::<Vec<_>>(),
        ),
        Rect::new(
            box_area.x + 2,
            box_area.y + 2 + question_rows,
            body_width,
            body_height,
        ),
    );

    f.buffer_mut().set_string(
        box_area.x + 2,
        box_area.y + box_area.height.saturating_sub(2),
        HINT,
        theme::muted_style().bg(theme::background()),
    );
    // Last, so the highlight lands on the painted text and the copy reads it.
    super::selection::overlay_region(app, f, crate::selection::RegionId::BottomApp);
}

/// One line repainted as a placeholder, whatever the markdown made of it: the
/// faintest text the theme has, so the question reads as a label and the
/// answer is what the eye lands on.
fn muted(line: Line<'static>) -> Line<'static> {
    let text: String = line
        .spans
        .iter()
        .map(|span| span.content.as_ref())
        .collect();
    Line::from(Span::styled(text, theme::placeholder_style()))
}

/// The answer laid out for `width` columns: markdown while it is there, one
/// muted or warning line while it is still coming or failed.
fn body_lines(app: &App, width: u16) -> Vec<Line<'static>> {
    let text = btw::body(app);
    match (app.btw.pending, app.btw.failed) {
        (true, _) => vec![Line::from(Span::styled(
            text.to_owned(),
            theme::muted_style(),
        ))],
        // A failure carries the server's own reason, long enough to need the
        // same wrapping as an answer: laid out once, then painted as a warning.
        (false, true) => warning(markdown::render_widget(text, width)),
        (false, false) => markdown::render_widget(text, width),
    }
}

/// Repaint laid-out lines as a warning, keeping the wrapping that laid them out.
fn warning(lines: Vec<Line<'static>>) -> Vec<Line<'static>> {
    let style = Style::default().fg(theme::warning());
    lines
        .into_iter()
        .map(|line| {
            Line::from(
                line.spans
                    .into_iter()
                    .map(|span| span.patch_style(style))
                    .collect::<Vec<_>>(),
            )
        })
        .collect()
}
