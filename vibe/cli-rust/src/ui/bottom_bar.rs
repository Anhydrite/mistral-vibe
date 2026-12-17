//! Bottom bar: the sessions button and the cwd, which a click copies whole, on the left; usage and context gauges on the right.

use ratatui::Frame;
use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::Style;
use ratatui::text::{Line, Span};
use ratatui::widgets::Paragraph;

use super::bottom_bar_parts::{link_areas, sessions_hint, spans};
use super::footer_fit::{self, COPY_ICON, GAUGE_SEP, Tone};
use super::theme;
use crate::app::App;
use crate::rail::nav::{self, Chrome};
use crate::selection::{Granularity, cells};
use crate::utils::paths::collapse_home;
use unicode_width::UnicodeWidthStr;

/// What a click on a painted bar link does.
#[derive(Clone)]
pub enum BarLinkAction {
    /// Open the Sessions page, as Left does.
    OpenSessions,
    /// Copy the whole working directory.
    CopyPath(String),
}

/// A link painted in the bar this frame, for mouse click routing.
pub struct BarLink {
    pub area: Rect,
    pub action: BarLinkAction,
}

pub fn draw(app: &mut App, f: &mut Frame, area: Rect) {
    let below = Rect::new(
        area.x,
        area.y + 1,
        area.width,
        area.height.saturating_sub(1),
    );
    super::reverse_search::draw_hints(app, f, below);
    let area = Rect { height: 1, ..area };
    crate::mouse::register_region(app, area, crate::mouse::MouseTarget::BottomBar);
    let cwd = app
        .session
        .cwd
        .clone()
        .map(crate::replay::footer_cwd)
        .map_or_else(|| "-".into(), |cwd| collapse_home(&cwd));
    let muted = theme::muted_style();
    // While a quit is pending the left side is replaced by the confirm hint.
    let quit = app.quit.active().map(|pending| {
        let extra = if pending.extra.is_empty() {
            String::new()
        } else {
            format!(" ({})", pending.extra)
        };
        Line::from(vec![
            Span::styled("Press ", muted),
            Span::styled(pending.key.label(), Style::default().fg(theme::primary())),
            Span::styled(format!(" again to quit{extra}"), muted),
        ])
    });
    // The history search line takes the quit hint's slot.
    let quit = quit.or_else(|| super::reverse_search::line(app, area.width));
    let path = app.session.cwd.clone().map(crate::replay::footer_cwd);
    let model = app.session.startup_config.active_model.clone();
    let lead_spans = crate::sessions_page::left_opens_now(app)
        .then(sessions_hint)
        .unwrap_or_default();
    let lead_width = lead_spans.iter().map(Span::width).sum::<usize>();
    // Navigation mode's letters lead the cwd and the context gauge, when shown; the rest fits beside them.
    let letter = |chrome, shown: bool| super::rail::chrome_letter(app, chrome).filter(|_| shown);
    let cwd_letter = letter(Chrome::Cwd, quit.is_none() && path.is_some());
    let context_letter = letter(Chrome::Context, app.session.tokens.1 > 0);
    let model_letter = letter(Chrome::Model, !model.is_empty());
    let thinking_letter = letter(Chrome::Thinking, model.contains('['));
    let fitted = footer_fit::fit(footer_fit::Inputs {
        width: (area.width as usize).saturating_sub(
            [
                &cwd_letter,
                &context_letter,
                &model_letter,
                &thinking_letter,
            ]
            .into_iter()
            .flatten()
            .map(Span::width)
            .sum(),
        ),
        cwd: &cwd,
        lead: lead_width,
        copy_icon: path.is_some(),
        quit: quit.as_ref().map(Line::width),
        model: &model,
        tokens: app.session.tokens,
        context_unmeasured: app.session.context_unmeasured
            && app.subagents.viewed_subagent_id.is_none(),
        usage: crate::usage_gauge::footer_usage(app),
    });
    let mut left = quit.map_or_else(Vec::new, |line| line.spans);
    // Each link's span range in `left`, its click action, and whether it ends on the copy icon.
    let mut links = Vec::new();
    if fitted.lead {
        let start = left.len();
        left.extend(lead_spans);
        // The trailing separator is not part of the button.
        links.push((start, left.len() - 1, BarLinkAction::OpenSessions, false));
    }
    let cwd_start = left.len();
    let mut path_start = cwd_start;
    if !fitted.cwd.is_empty() {
        left.extend(cwd_letter);
        path_start = left.len();
        left.push(Span::styled(fitted.cwd, muted));
    }
    let cwd_end = left.len();
    if fitted.copy_icon {
        left.push(Span::raw(" "));
        left.extend(spans(vec![(COPY_ICON.to_owned(), Tone::Text)]));
    }
    // The whole path, with its copy icon, is one button that copies it.
    if let Some(path) = path.filter(|_| cwd_end > path_start) {
        let action = BarLinkAction::CopyPath(path);
        links.push((path_start, left.len(), action, fitted.copy_icon));
    }
    let mut right = Vec::new();
    // The model's name leads the right side, so it sits left of the usage gauges;
    // navigation mode's letters lead it and its thinking level.
    let model_text = fitted
        .model
        .first()
        .map_or_else(String::new, |(text, _)| text.clone());
    let (name, level) = match model_text.find('[') {
        Some(at) => model_text.split_at(at),
        None => (model_text.as_str(), ""),
    };
    let thinking_gap = usize::from(thinking_letter.is_some());
    let thinking_cells = match level.is_empty() {
        true => 0,
        false => thinking_gap + thinking_letter.as_ref().map_or(0, Span::width) + level.width(),
    };
    let thinking_width = thinking_cells.saturating_sub(thinking_gap) as u16;
    let model_width =
        (model_letter.as_ref().map_or(0, Span::width) + name.width() + thinking_cells) as u16;
    right.extend(model_letter);
    if !name.is_empty() {
        right.push(Span::styled(
            name.to_owned(),
            theme::text(theme::foreground()),
        ));
        if !level.is_empty() {
            if let Some(letter) = thinking_letter {
                right.extend([Span::raw(" "), letter]);
            }
            right.push(Span::styled(level.to_owned(), theme::muted_style()));
        }
    }
    let gauge = fitted.context.iter().map(|(text, _)| text.width());
    let context_width =
        (gauge.sum::<usize>() + context_letter.iter().map(Span::width).sum::<usize>()) as u16;
    for (gauge, letter) in [(fitted.usage, None), (fitted.context, context_letter)] {
        if gauge.is_empty() {
            continue;
        }
        if !right.is_empty() {
            right.push(Span::styled(GAUGE_SEP, muted));
        }
        right.extend(letter);
        right.extend(spans(gauge));
    }
    let left = Line::from(left);
    let right_width = right.iter().map(Span::width).sum::<usize>() as u16;
    let right = Line::from(right);
    let left_width = (left.width() as u16).min(area.width);
    let cwd_x = area.x
        + left.spans[..cwd_start]
            .iter()
            .map(Span::width)
            .sum::<usize>() as u16;
    let cwd_spans = left.spans.get(cwd_start..cwd_end).unwrap_or_default();
    let cwd_width = cwd_spans.iter().map(Span::width).sum::<usize>() as u16;
    app.view.footer_cwd_area =
        match app.session.cwd.is_some() && cwd_width > 0 && cwd_x < area.right() {
            true => Rect::new(cwd_x, area.y, cwd_width.min(area.right() - cwd_x), 1),
            false => Rect::default(),
        };
    // The spacer never collapses below one cell.
    let spaced = (area.x + left_width + 1).min(area.right());
    let right_x = area.right().saturating_sub(right_width).max(spaced);
    app.view.bottom_bar_links = link_areas(&left, area, links);
    f.render_widget(
        Paragraph::new(left),
        Rect {
            width: left_width,
            ..area
        },
    );
    f.render_widget(
        Paragraph::new(right),
        Rect {
            x: right_x,
            width: area.right() - right_x,
            ..area
        },
    );
    // The model's name leads the right side; a click on it opens `/model`.
    app.view.model_area = if right_width == 0 || model_width == 0 {
        Rect::default()
    } else {
        Rect {
            x: right_x,
            width: model_width.min(area.right().saturating_sub(right_x)),
            height: 1,
            ..area
        }
    };
    // The thinking level ends the model's cells; navigation mode reaches it there.
    app.view.thinking_area = match thinking_width {
        0 => Rect::default(),
        _ => Rect {
            x: (right_x + model_width).saturating_sub(thinking_width),
            width: thinking_width.min(area.right().saturating_sub(right_x)),
            height: 1,
            ..area
        },
    };
    if app.view.mouse_position.is_some_and(|at| model_at(app, at)) {
        super::list_hover::paint_button(f.buffer_mut(), app.view.model_area);
    }
    // The context gauge ends the right side; a click on it opens `/context`.
    app.view.footer_tokens_area = if context_width == 0 {
        Rect::default()
    } else {
        Rect {
            x: right_x + right_width.saturating_sub(context_width),
            width: context_width.min(area.right() - right_x),
            height: 1,
            ..area
        }
    };
    if app.view.mouse_position.is_some_and(|at| tokens_at(app, at)) {
        super::list_hover::paint_button(f.buffer_mut(), app.view.footer_tokens_area);
    }
    if let Some(chrome @ (Chrome::Cwd | Chrome::Context)) = nav::focused(app) {
        super::list_hover::paint_button(f.buffer_mut(), nav::area(app, chrome));
    }
    super::reverse_search::draw_caret(app, f, area);
    paint_selection(app, f, area);
}

/// Whether `at` is on the model's name in the bar while a click there may open `/model`, which needs an idle session like the typed command.
pub fn model_at(app: &App, at: (u16, u16)) -> bool {
    let focus = app.focus();
    (focus.is_rail_surface() || matches!(focus, crate::focus::Focus::Composer))
        && app.view.model_area.contains(at.into())
        && crate::commands::submission::accepts_idle_command(app)
}

/// Whether `at` is on the footer's context gauge; a click there toggles `/context`, a side-channel read that also runs while a turn generates.
pub fn tokens_at(app: &App, at: (u16, u16)) -> bool {
    use crate::focus::Focus;
    // A rail window is no picker: the gauge stays clickable over it.
    let focus = app.focus();
    (focus.is_rail_surface() || matches!(focus, Focus::Composer | Focus::ContextApp))
        && !app.view.footer_tokens_area.is_empty()
        && app.view.footer_tokens_area.contains(at.into())
}

/// Whether a click at `at` acts on the footer (the model's name, the context gauge or a painted link) instead of selecting text.
pub fn clickable_at(app: &App, at: (u16, u16)) -> bool {
    model_at(app, at) || tokens_at(app, at) || link_at(app, at).is_some()
}

/// The painted link at `at` (the sessions button or the cwd's copy button), unless an overlay drawn over the footer blocks it.
pub fn link_at(app: &App, at: (u16, u16)) -> Option<&BarLink> {
    use crate::focus::Focus;
    if matches!(app.focus(), Focus::Config | Focus::ReleaseNotes) {
        return None;
    }
    app.view
        .bottom_bar_links
        .iter()
        .find(|link| link.area.contains(at.into()))
}

/// Highlight the bottom-bar selection and, on a pending release, copy its text.
fn paint_selection(app: &mut App, f: &mut Frame, area: Rect) {
    let Some((anchor, head)) = app
        .selection
        .bottom_bar
        .as_ref()
        .map(|sel| (sel.anchor, sel.head))
    else {
        return;
    };
    // A press still on its cell is a click so far: nothing to highlight, as in the transcript.
    if anchor == head && app.selection.granularity == Granularity::Char {
        return;
    }
    let last = area.right().saturating_sub(1);
    let lo = anchor.min(head).max(area.x);
    // A character drag stops before the cell under the pointer, so a drag to the next cell selects one character.
    let end = anchor.max(head);
    let exclusive = app.selection.granularity == Granularity::Char && end < last;
    let hi = (end - u16::from(exclusive)).min(last);
    if lo > hi {
        app.selection.bottom_bar = None;
        return;
    }
    // The chain picks char/word/paragraph; snap the span the same way the
    // transcript does, once the painted row is known.
    let (x0, x1) = selected_columns(f.buffer_mut(), area, lo, hi, app.selection.granularity);
    // Cache the text every paint so a copy key can read it with autocopy off.
    let text = read_row(f.buffer_mut(), area.y, x0, x1);
    if let Some(sel) = app.selection.bottom_bar.as_mut() {
        sel.text = text;
    }
    honor_pending_copy(app);
    let style = Style::default()
        .fg(theme::selection_fg())
        .bg(theme::selection_bg());
    let buf = f.buffer_mut();
    for x in x0..=x1 {
        if let Some(cell) = buf.cell_mut((x, area.y)) {
            cell.set_style(cell.style().patch(style));
        }
    }
    app.view.copy_light.paint(buf, &[(area.y, x0, x1)]);
    app.view.selection_spans.push((area.y, x0, x1));
}

/// Copy a bottom-bar selection whose release armed a deferred copy, using the
/// text cached at paint time so no frame buffer is read. Called from paint and
/// before a new press supersedes the selection, so the copy is never dropped.
pub fn honor_pending_copy(app: &mut App) {
    let Some(sel) = app.selection.bottom_bar.as_ref() else {
        return;
    };
    if !sel.pending_copy {
        return;
    }
    let text = sel.text.clone();
    crate::ui::selection::autocopy(app, &text);
    if let Some(sel) = app.selection.bottom_bar.as_mut() {
        sel.pending_copy = false;
    }
}

/// Widen the raw column range `[lo, hi]` to the click granularity, reading the
/// painted row: a word snaps to its `\w+` run, a paragraph to the whole line.
pub fn selected_columns(
    buf: &Buffer,
    area: Rect,
    lo: u16,
    hi: u16,
    granularity: Granularity,
) -> (u16, u16) {
    let y = area.y;
    let right = area.right().saturating_sub(1);
    match granularity {
        Granularity::Char => (lo, hi),
        Granularity::Word => (
            cells::word_start(buf, lo, area.x, y),
            cells::word_end(buf, hi, right, y),
        ),
        Granularity::Paragraph => {
            let x0 = cells::skip_blanks_right(buf, area.x, right, y);
            (x0, cells::trim_blanks_left(buf, right, x0, y))
        }
    }
}

/// Read cells `[x0, x1]` on screen row `y` back as text, trimming trailing blanks.
fn read_row(buf: &Buffer, y: u16, x0: u16, x1: u16) -> String {
    let row: String = (x0..=x1)
        .filter_map(|x| buf.cell((x, y)).map(|cell| cell.symbol()))
        .collect();
    row.trim_end().to_string()
}
