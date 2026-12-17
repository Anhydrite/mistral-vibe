//! Footer mouse: a drag selects its text, even on a button; a click on a button acts on release.

use std::sync::Arc;

use crossterm::event::{MouseButton, MouseEvent, MouseEventKind};

use crate::app::App;
use crate::selection::{self, Release};
use crate::server::Client;
use crate::ui::bottom_bar::{BarLinkAction, clickable_at, link_at, model_at, tokens_at};

pub(super) fn event(app: &mut App, client: &Arc<Client>, event: MouseEvent) {
    let at = (event.column, event.row);
    match event.kind {
        MouseEventKind::Down(MouseButton::Left) => {
            // Honor a copy armed by the previous release before this press drops
            // it; the text was cached at paint time, so no buffer is read.
            crate::ui::bottom_bar::honor_pending_copy(app);
            app.overlays.notice = None;
            if clickable_at(app, at) {
                selection::cancel_drag(app);
                app.selection.chain = Default::default();
                app.selection.press = Some(at);
            } else {
                selection::bottom_bar::press(app, at);
            }
        }
        MouseEventKind::Drag(MouseButton::Left) => selection::bottom_bar::drag(app, at),
        MouseEventKind::Up(MouseButton::Left) => {
            // The press cell is cleared by release; read it first. A word or row click, or a longer drag, selects instead.
            let pressed = app.selection.press;
            let click = super::clicked(app, at);
            let action_press = pressed.is_some_and(|press| {
                link_at(app, at).is_some_and(|link| link.area.contains(press.into()))
            });
            let release = selection::release(app);
            if let Some(press) =
                pressed.filter(|_| !matches!(release, Release::Selected) && (click || action_press))
            {
                self::click(app, client, press, at);
            }
        }
        _ => {}
    }
}

/// A press and release on one button: it acts, and drops the bottom-bar selection the press started.
fn click(app: &mut App, client: &Arc<Client>, press: (u16, u16), at: (u16, u16)) {
    let action = link_at(app, at)
        .filter(|link| link.area.contains(press.into()))
        .map(|link| link.action.clone());
    let gauge = tokens_at(app, press) && tokens_at(app, at);
    let model = model_at(app, press) && model_at(app, at);
    // A click that acts ends the chain, so the next click acts again instead of selecting a word.
    if action.is_some() || gauge || model {
        app.selection.bottom_bar = None;
        app.selection.chain = Default::default();
    }
    match action {
        // The path copies whole; the sessions button opens Sessions like Left.
        Some(BarLinkAction::CopyPath(path)) => crate::ui::notice::copied(app, &path),
        Some(BarLinkAction::OpenSessions) => {
            crate::sessions_page::open(app, client, crate::sessions_page::Trigger::Footer);
            // A session switch in flight keeps the page shut: nothing to record.
            if app.sessions_page.open {
                crate::telemetry::slash_command_clicked(app, "/sessions", "footer");
            }
        }
        None => {}
    }
    if model {
        crate::model_picker::open(app, client);
        crate::telemetry::slash_command_clicked(app, "/model", "footer");
        return;
    }
    // The context gauge toggles `/context`, a side-channel read that also works while a turn generates.
    if !gauge {
        return;
    }
    if app.context_app.open {
        crate::context_app::close(app);
    } else {
        crate::context_app::open(app, client);
        crate::telemetry::slash_command_clicked(app, "/context", "footer");
    }
}
