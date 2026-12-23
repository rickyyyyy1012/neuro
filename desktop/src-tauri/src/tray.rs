//! The icon in the notification area. The app lives there: closing the window only hides it.

use std::sync::mpsc::Receiver;
use std::thread;
use std::time::Duration;

use serde_json::Value;
use tauri::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, Wry};

use crate::supervisor::{Part, State, Supervisor};
use crate::{MAIN, client, popup, show_window};

const ID: &str = "tray";
const REFRESH_INTERVAL: Duration = Duration::from_secs(10);

/// `changes` gets something whenever the service has changed: then the status line is made anew at once.
pub fn create(app: &AppHandle, changes: Receiver<()>) -> tauri::Result<()> {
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
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                show_window(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    let supervisor = app.state::<Supervisor>().inner().clone();
    thread::spawn(move || keep_status(&supervisor, &status, &changes));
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
    if let Some(window) = app.get_window(MAIN) {
        let _ = window.hide();
    }
    if let Some(tray) = app.tray_by_id(ID) {
        let _ = tray.set_visible(false);
    }
    let app = app.clone();
    thread::spawn(move || {
        app.state::<Supervisor>().quit();
        app.exit(0);
    });
}

fn keep_status(supervisor: &Supervisor, line: &MenuItem<Wry>, changes: &Receiver<()>) {
    while !supervisor.is_quitting() {
        let info = supervisor.info();
        let text = match info.state {
            State::Up => status_line(client::status(&info.host, info.port, &info.token).as_ref()),
            State::Starting => "service starting".to_owned(),
            State::Down => status_line(None),
        };
        if supervisor.is_quitting() || line.set_text(text).is_err() {
            return;
        }
        let _ = changes.recv_timeout(REFRESH_INTERVAL);
        while changes.try_recv().is_ok() {}
    }
}

/// "41/1000 · energy 72% · mischief 41%". Older services have other names for the two numbers.
fn status_line(status: Option<&Value>) -> String {
    let Some(status) = status else {
        return "service not running".to_owned();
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
    fn the_status_line_without_an_answer_or_with_an_odd_one() {
        assert_eq!(status_line(None), "service not running");
        for odd in [json!({}), json!([]), json!({"ok_count": "7", "mood": null})] {
            assert_eq!(status_line(Some(&odd)), "?/? · energy ? · mischief ?");
        }
    }
}
