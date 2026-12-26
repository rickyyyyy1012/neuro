//! The icon in the notification area. The app lives there: closing the window only hides it.

use std::sync::mpsc::{Receiver, Sender};
use std::thread;
use std::time::Duration;

use serde_json::Value;
use tauri::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Wry};

use crate::supervisor::{Part, ServiceInfo, State, Supervisor};
use crate::{MAIN, client, exit, placement, popup, show_window};

const ID: &str = "tray";
const NOT_RUNNING: &str = "service not running";
const BUSY: &str = "service busy"; // it runs, but did not answer in time, e.g. while it makes a backup
/// The status line is made anew when the mouse comes to the icon. This is only for a menu that is opened in another way.
const REFRESH_INTERVAL: Duration = Duration::from_secs(120);

/// `changes` gets something whenever the service has changed, and through `look` when somebody may open the menu: then
/// the status line is made anew at once.
pub fn create(app: &AppHandle, look: Sender<()>, changes: Receiver<()>) -> tauri::Result<()> {
    let item = |id, text, enabled| MenuItem::with_id(app, id, text, enabled, None::<&str>);
    let status = item("status", "service starting", false)?;
    let menu = Menu::with_items(
        app,
        &[
            &item("open", "Open Neuro", true)?,
            &item("brain", "Open Brain", true)?,
            &PredefinedMenuItem::separator(app)?,
            &status,
            &item("restart-service", "Restart service", true)?,
            &item("restart-bot", "Restart bot", true)?,
            &PredefinedMenuItem::separator(app)?,
            &item("quit", "Quit Neuro", true)?,
        ],
    )?;
    let mut tray = TrayIconBuilder::with_id(ID)
        .tooltip("Neuro")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(on_menu)
        .on_tray_icon_event(move |tray, event| match event {
            TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } => {
                show_window(tray.app_handle());
            }
            TrayIconEvent::Enter { .. } | TrayIconEvent::Click { button: MouseButton::Right, .. } => {
                let _ = look.send(());
            }
            _ => {}
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    let app = app.clone();
    thread::spawn(move || keep_status(&app, &status, &changes));
    Ok(())
}

fn on_menu(app: &AppHandle, event: MenuEvent) {
    match event.id().as_ref() {
        "open" => show_window(app),
        "brain" => {
            show_window(app);
            let _ = app.emit_to(MAIN, "navigate", "brain");
        }
        "restart-service" => restart(app, Part::Service),
        "restart-bot" => restart(app, Part::Bot),
        "quit" => quit(app),
        _ => {}
    }
}

fn restart(app: &AppHandle, part: Part) {
    let supervisor = app.state::<Supervisor>().inner().clone();
    thread::spawn(move || {
        if let Err(problem) = supervisor.restart(part) {
            popup(&problem);
        }
    });
}

/// Everything that can be seen goes at once. The app ends when what it has started has stopped.
fn quit(app: &AppHandle) {
    placement::save(app);
    if let Some(window) = app.get_window(MAIN) {
        let _ = window.hide();
    }
    if let Some(tray) = app.tray_by_id(ID) {
        let _ = tray.set_visible(false);
    }
    let app = app.clone();
    thread::spawn(move || {
        app.state::<Supervisor>().quit();
        exit(&app);
    });
}

fn keep_status(app: &AppHandle, line: &MenuItem<Wry>, changes: &Receiver<()>) {
    let supervisor = app.state::<Supervisor>();
    let mut shown = None;
    while !supervisor.is_quitting() {
        let info = supervisor.info();
        let trouble = trouble(&info);
        if shown != Some(trouble)
            && let Some(tray) = app.tray_by_id(ID)
        {
            let _ = tray.set_tooltip(Some(trouble.map_or("Neuro".to_owned(), |trouble| format!("Neuro: {trouble}"))));
            shown = Some(trouble);
        }
        let text = match (info.state, trouble) {
            (State::Starting, _) => "service starting".to_owned(),
            (_, Some(trouble)) => trouble.to_owned(),
            _ => status_line(client::status(&info.host, info.port, &info.token).as_ref()),
        };
        if supervisor.is_quitting() || line.set_text(text).is_err() {
            return;
        }
        let _ = changes.recv_timeout(REFRESH_INTERVAL);
        while changes.try_recv().is_ok() {}
    }
}

/// What the icon says when something is wrong, in a few words. The app has the whole text.
fn trouble(info: &ServiceInfo) -> Option<&'static str> {
    match info.state {
        State::Down => Some(NOT_RUNNING),
        State::Up if info.problem.is_some() && !info.bot_running => Some("Discord bot not running"),
        _ => None,
    }
}

/// Of a service that runs: "41/1000 · energy 72% · mischief 41%". Older services have other names for the two numbers.
fn status_line(status: Option<&Value>) -> String {
    let Some(status) = status else {
        return BUSY.to_owned();
    };
    let number = |names: [&str; 2]| {
        names.iter().find_map(|name| status.get(name)?.as_u64()).map_or("?".to_owned(), |number| number.to_string())
    };
    let percent = |name: &str| {
        status["mood"][name].as_f64().map_or("?".to_owned(), |share| format!("{:.0}%", share.clamp(0.0, 1.0) * 100.0))
    };
    format!(
        "{}/{} · energy {} · mischief {}",
        number(["requests_today", "ok_count"]),
        number(["requests_limit", "daily_limit"]),
        percent("energy"),
        percent("mischief")
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn the_status_line() {
        let mood = json!({"energy": 0.72, "mischief": 0.408});
        let new = json!({"requests_today": 41, "requests_limit": 1000, "ok_count": 1, "daily_limit": 2, "mood": mood});
        assert_eq!(status_line(Some(&new)), "41/1000 · energy 72% · mischief 41%");
        let old = json!({"ok_count": 7, "daily_limit": 500, "mood": {"energy": 1, "mischief": 0}});
        assert_eq!(status_line(Some(&old)), "7/500 · energy 100% · mischief 0%");
    }

    #[test]
    fn the_icon_says_what_is_wrong() {
        let info = |state, bot_running, problem: Option<&str>| ServiceInfo {
            state, bot_running, problem: problem.map(str::to_owned), ..Default::default()
        };
        assert_eq!(trouble(&info(State::Up, true, None)), None);
        assert_eq!(trouble(&info(State::Up, false, None)), None, "no bot is wanted, or it was stopped");
        assert_eq!(trouble(&info(State::Up, false, Some("The Discord bot stopped."))), Some("Discord bot not running"));
        assert_eq!(trouble(&info(State::Starting, false, None)), None);
        assert_eq!(trouble(&info(State::Down, true, None)), Some("service not running"));
    }

    #[test]
    fn the_status_line_without_an_answer_or_with_an_odd_one() {
        assert_eq!(status_line(None), "service busy");
        for odd in [json!({}), json!([]), json!({"ok_count": "7", "mood": null})] {
            assert_eq!(status_line(Some(&odd)), "?/? · energy ? · mischief ?");
        }
    }
}
