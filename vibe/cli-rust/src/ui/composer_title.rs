//! The composer's top-border title: the active model, its thinking level muted, the instant rate, then the agent and approval policy.

use std::time::Duration;

use ratatui::layout::Rect;
use ratatui::style::Color;
use ratatui::text::{Line, Span};
use unicode_width::UnicodeWidthStr;

use super::theme;
use crate::agents;
use crate::app::App;
use crate::rail::nav::Chrome;
use crate::server::AgentSafety;

/// Between the model, the rate, the agent and the policy.
const SEP: &str = " · ";
const RATE_WINDOW: Duration = Duration::from_millis(100);

/// The policy label's color per safety; the borders stay neutral.
fn safety_color(safety: AgentSafety) -> Color {
    match safety {
        AgentSafety::Safe => theme::success(),
        AgentSafety::Neutral => theme::muted(),
        AgentSafety::Destructive | AgentSafety::Smart => theme::warning(),
        AgentSafety::Yolo => theme::error(),
    }
}

/// The instantaneous output tokens per second, e.g. `42 tok/s`; empty without recent tokens.
pub fn rate(tokens_per_second: f64) -> String {
    match tokens_per_second {
        tps if tps <= 0.0 => String::new(),
        tps if tps < 10.0 => format!("{tps:.1} tok/s"),
        tps => format!("{tps:.0} tok/s"),
    }
}

/// The title at `width` cells, right-aligned on the top border, and the model's cells within it.
pub struct Title {
    pub line: Line<'static>,
    /// The model name's offset and width from the title's left edge; zero wide when hidden.
    pub model: (u16, u16),
    /// The thinking level's width at the end of the model; zero when hidden.
    pub thinking: u16,
    /// The mode label's offset and width from the title's left edge.
    pub mode: (u16, u16),
}

/// ` 42 tok/s · lean · accept edits ─`, dropping the rate first when the line is too narrow.
pub fn title(app: &App, width: u16) -> Title {
    let letter = |chrome| super::rail::chrome_letter(app, chrome);
    let cells = |span: &Option<Span>| span.as_ref().map_or(0, Span::width);
    let policy = agents::displayed(app);
    let bypass = agents::bypass_tool_permissions(app);
    let policy_name = agents::indicator_policy_name(policy, bypass);
    let mode_letter = letter(Chrome::Mode).filter(|_| !policy_name.is_empty());
    let policy_width = cells(&mode_letter) + policy_name.width();
    let agent = agents::indicator_agent_name(app).map(|agent| format!("{agent}{SEP}"));
    let agent = agent.unwrap_or_default();
    let mode_width = agent.width() + policy_width;
    let mode_style = theme::text(safety_color(agents::indicator_safety(policy, bypass)));
    let border = theme::border_style();
    let rate = app
        .session
        .stats_rate_at
        .filter(|at| crate::clock::since(*at) < RATE_WINDOW)
        .map(|_| rate(app.session.stats.tokens_per_second))
        .unwrap_or_default();
    // The border keeps a corner of its own on each side of the title.
    let room = (width as usize).saturating_sub(2);
    let rate = match rate.width() + SEP.width() + mode_width <= room {
        true => rate,
        false => String::new(),
    };
    let mut spans = vec![Span::raw(" ")];
    if !rate.is_empty() {
        spans.push(Span::styled(rate, theme::muted_style()));
        spans.push(Span::styled(SEP, theme::muted_style()));
    }
    // Only the policy name opens the mode picker; an agent prefix is no approval policy.
    let at = spans.iter().map(Span::width).sum::<usize>() + agent.width();
    let mode_cells = (at as u16, policy_width as u16);
    if mode_width > 0 {
        if !agent.is_empty() {
            spans.push(Span::styled(agent, mode_style));
        }
        spans.extend(mode_letter);
        spans.push(Span::styled(format!("{policy_name} "), mode_style));
    }
    spans.push(Span::styled("─", border));
    // The model's name lives in the bottom bar; the title keeps no cells for it.
    Title {
        line: Line::from(spans),
        model: (1, 0),
        thinking: 0,
        mode: mode_cells,
    }
}

/// The bottom-border hint shown while Ctrl+S holds a stashed draft and can restore it.
pub fn stash_hint(app: &App) -> Line<'static> {
    if app.chat_input.stash.is_none() || !crate::composer_stash::key_reaches_stash(app) {
        return Line::default();
    }
    let hint = (
        crate::hints::key::CTRL_S,
        crate::hints::action::RESTORE_STASH,
    );
    let mut spans = vec![Span::raw(" ")];
    spans.extend(super::hint_line::spans(&[hint]));
    spans.push(Span::raw(" "));
    spans.push(Span::styled("─", theme::border_style()));
    Line::from(spans).right_aligned()
}

/// The bottom border's one hint line: the stash's restore key, else navigation mode's keys.
pub fn bottom_hint(app: &App) -> Line<'static> {
    let stash = stash_hint(app);
    match stash.spans.is_empty() {
        true => nav_hints(app),
        false => stash,
    }
}

/// Keys on a box's bottom border, right-aligned, ending on the border's last cell.
pub(crate) fn border_hint(hints: &[crate::hints::Hint]) -> Line<'static> {
    let mut spans = vec![Span::raw(" ")];
    spans.extend(super::hint_line::spans(hints));
    spans.push(Span::raw(" "));
    spans.push(Span::styled("─", theme::border_style()));
    Line::from(spans).right_aligned()
}

/// The bottom-border keys while navigation mode is on the chips, the title or the footer.
fn nav_hints(app: &App) -> Line<'static> {
    let Some(hints) = crate::rail::nav::hints(app) else {
        return Line::default();
    };
    let mut spans = vec![Span::raw(" ")];
    spans.extend(super::hint_line::spans(&hints));
    spans.push(Span::raw(" "));
    spans.push(Span::styled("─", theme::border_style()));
    Line::from(spans).right_aligned()
}

/// Publish where the title painted the model, its thinking level and the mode in the composer at `area`, for clicks and navigation mode.
pub fn place_model(app: &mut App, area: Rect, title: &Title) {
    let left = area.right().saturating_sub(title.line.width() as u16);
    let cells = |(offset, width): (u16, u16)| Rect::new(left + offset, area.y, width, 1);
    app.view.model_area = cells(title.model);
    let thinking = title.thinking;
    let model_end = left + title.model.0 + title.model.1;
    app.view.thinking_area = Rect::new(model_end - thinking, area.y, thinking, 1);
    app.view.mode_area = cells(title.mode);
}

/// Whether `at` is on the composer's mode label while a click there may open the mode picker.
pub fn mode_at(app: &App, at: (u16, u16)) -> bool {
    app.focus() == crate::focus::Focus::Composer && app.view.mode_area.contains(at.into())
}

/// Whether `at` is on the composer's model name while a click there may open `/model`, gated like the typed command.
pub fn model_at(app: &App, at: (u16, u16)) -> bool {
    app.focus() == crate::focus::Focus::Composer
        && app.view.model_area.contains(at.into())
        && crate::commands::submission::model_command_refusal(app).is_none()
}
