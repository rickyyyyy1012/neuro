//! Neuro's desktop app: a window for the companion service, and an icon in the notification area.
//!
//! The page (`desktop/src/`) talks to the service itself. This side starts and stops the processes (`supervisor`), tells
//! the page where the service is, and shows the service's brain page (`brain`). The page's side of the commands and
//! events is `desktop/src/lib/native.ts`.

mod brain;
mod client;
mod config;
mod logs;
mod paths;
mod process;
mod service_file;
mod supervisor;
#[cfg(test)]
mod testing;
mod tray;

use std::env;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError, mpsc};
use std::thread;

use tauri::async_runtime::spawn_blocking;
use tauri::webview::{Color, NewWindowResponse, PageLoadEvent, WebviewWindowBuilder};
use tauri::{App, AppHandle, Emitter, Manager, RunEvent, Url, WindowEvent};
use windows_sys::Win32::UI::WindowsAndMessaging::{MB_ICONINFORMATION, MB_SETFOREGROUND, MessageBoxW};

use brain::{Bounds, Brain};
use supervisor::{Part, ServiceInfo, Supervisor, Worker};

const MAIN: &str = "main"; // the window, and our own webview in it
const BLACK: Color = Color(0, 0, 0, 255); // like in tauri.conf.json, so that nothing flashes white
const MAX_TAIL_LINES: usize = 5000;

/// The user has started the app while it was quitting, which can take 10 seconds and cannot be seen.
#[derive(Default)]
struct StartAgain(AtomicBool);

#[tauri::command]
fn service_info(supervisor: tauri::State<'_, Supervisor>) -> ServiceInfo {
    supervisor.info()
}

#[tauri::command]
async fn restart_service(supervisor: tauri::State<'_, Supervisor>) -> Result<(), String> {
    let supervisor = supervisor.inner().clone();
    in_background(move || supervisor.restart(Part::Service)).await
}

#[tauri::command]
async fn restart_bot(supervisor: tauri::State<'_, Supervisor>) -> Result<(), String> {
    let supervisor = supervisor.inner().clone();
    in_background(move || supervisor.restart(Part::Bot)).await
}

#[tauri::command]
async fn log_tail(supervisor: tauri::State<'_, Supervisor>, name: String, lines: usize) -> Result<String, String> {
    let file = match name.as_str() {
        "service" => "service.log",
        "bot" => "discord_bot.log",
        _ => return Err("There is no such log.".to_owned()),
    };
    let Some(config) = supervisor.config() else {
        return Ok(String::new());
    };
    in_background(move || {
        let path = config.logs_dir.join(file);
        logs::tail(&path, lines.min(MAX_TAIL_LINES)).map_err(|error| format!("{file} cannot be read: {error}"))
    })
    .await
}

#[tauri::command]
async fn brain_show(app: AppHandle, bounds: Bounds) -> Result<(), String> {
    in_background(move || brain::show(&app, bounds)).await
}

#[tauri::command]
async fn brain_hide(app: AppHandle) -> Result<(), String> {
    in_background(move || brain::hide(&app)).await
}

/// For work that waits: on a thread of its own, neither on the window's nor on one that serves other requests.
async fn in_background<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    spawn_blocking(work).await.unwrap_or_else(|error| Err(error.to_string()))
}

pub fn run() {
    keep_loopback_direct();
    let without_bot = env::var("NEURO_NO_BOT").is_ok_and(|value| !value.is_empty() && value != "0");
    let (supervisor, worker) = Supervisor::new(paths::find_root(), !without_bot);
    let app = tauri::Builder::default()
        // First: a second start ends here, before it does anything else.
        .plugin(tauri_plugin_single_instance::init(|app, _, _| second_start(app)))
        .plugin(tauri_plugin_http::init())
        .manage(supervisor)
        .manage(Brain::default())
        .manage(StartAgain::default())
        .invoke_handler(tauri::generate_handler![
            service_info, restart_service, restart_bot, log_tail, brain_show, brain_hide
        ])
        .setup(|app| {
            if let Err(error) = set_up(app, worker) {
                could_not_start(&error); // Tauri would panic, which nobody would see
                std::process::exit(1);
            }
            Ok(())
        })
        .on_window_event(|window, event| match event {
            WindowEvent::CloseRequested { api, .. } => {
                api.prevent_close();
                hide_window(window.app_handle());
            }
            WindowEvent::ScaleFactorChanged { .. } => {
                let app = window.app_handle().clone();
                thread::spawn(move || brain::place_again(&app));
            }
            _ => {}
        })
        .build(tauri::generate_context!());
    match app {
        Ok(app) => app.run(|app, event| {
            if let RunEvent::Exit = event {
                app.state::<Supervisor>().end_session(); // only if Windows ends the app: "Quit Neuro" has done it before
            }
        }),
        Err(error) => could_not_start(&error),
    }
}

fn set_up(app: &mut App, worker: Worker) -> tauri::Result<()> {
    let own = [Url::parse("http://tauri.localhost").ok(), app.config().build.dev_url.clone().filter(|_| tauri::is_dev())];
    let own = own.map(|url| url.map(|url| url.origin()));
    let window = app.config().app.windows[0].clone();
    WebviewWindowBuilder::from_config(app, &window)?
        .on_navigation(move |to| own.contains(&Some(to.origin()))) // our page has access to Neuro: nothing else in its place
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .browser_accelerator_keys(tauri::is_dev()) // F5 would lose drafts. Copy, paste, undo and the like stay.
        .on_page_load(|window, load| {
            if load.event() == PageLoadEvent::Started {
                let app = window.app_handle().clone();
                thread::spawn(move || brain::hide(&app)); // after a reload our page starts with the chat
            }
        })
        .build()?;
    let (changed, changes) = mpsc::channel();
    tray::create(app.handle(), changed.clone(), changes)?;
    let app = app.handle().clone();
    worker.spawn(move || {
        let _ = app.emit_to(MAIN, "service-changed", ());
        let _ = changed.send(());
    });
    Ok(())
}

/// Nobody sees the window until it is opened from the tray again, often for days. A webview does not notice that by itself:
/// without `hide` our page would go on asking for the status, and the brain page drawing. The brain page goes altogether,
/// for its memory.
fn hide_window(app: &AppHandle) {
    let _ = app.get_window(MAIN).map(|window| window.hide());
    let _ = app.get_webview(MAIN).map(|webview| webview.hide());
    let app = app.clone();
    thread::spawn(move || brain::close(&app));
}

fn second_start(app: &AppHandle) {
    if app.state::<Supervisor>().is_quitting() {
        app.state::<StartAgain>().0.store(true, Ordering::Relaxed);
    } else {
        show_window(app);
    }
}

/// After everything has stopped.
fn exit(app: &AppHandle) {
    if app.state::<StartAgain>().0.load(Ordering::Relaxed) { app.request_restart() } else { app.exit(0) }
}

fn show_window(app: &AppHandle) {
    if let Some(window) = app.get_window(MAIN)
        && !app.state::<Supervisor>().is_quitting()
    {
        let _ = app.get_webview(MAIN).map(|webview| webview.show());
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

fn could_not_start(error: &tauri::Error) {
    popup(&format!("Neuro could not start: {error}"));
}

/// A small message box. Blocks until it is closed.
fn popup(text: &str) {
    let wide = |text: &str| text.encode_utf16().chain([0]).collect::<Vec<_>>();
    // SAFETY: both texts end with a zero and live until the box is closed.
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(), wide(text).as_ptr(), wide("Neuro").as_ptr(), MB_ICONINFORMATION | MB_SETFOREGROUND,
        );
    }
}

/// The page's requests go through reqwest. Built without its `system-proxy` it ignores the proxy of Windows, but not
/// HTTP_PROXY, which would get the token.
fn keep_loopback_direct() {
    if env::var_os("HTTP_PROXY").is_none() && env::var_os("ALL_PROXY").is_none() {
        return;
    }
    let mut direct = env::var("NO_PROXY").unwrap_or_default();
    if !direct.is_empty() {
        direct.push(',');
    }
    direct.push_str("127.0.0.1,localhost");
    // SAFETY: nothing else runs yet.
    unsafe { env::set_var("NO_PROXY", direct) };
}
