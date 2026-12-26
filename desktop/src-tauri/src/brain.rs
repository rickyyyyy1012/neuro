//! The service's brain page, as a second webview that lies over our own page: it forbids to be framed.
//!
//! It gets no permission (`capabilities/default.json` names the main webview only), goes nowhere else and opens no windows.

use std::sync::{Arc, Mutex};

use serde::Deserialize;
use tauri::webview::{NewWindowResponse, WebviewBuilder};
use tauri::{AppHandle, LogicalPosition, LogicalSize, Manager, Rect, Url, WebviewUrl};

use crate::supervisor::{ServiceInfo, State, Supervisor};
use crate::{GROUND, MAIN, lock};

const LABEL: &str = "brain";

/// In CSS pixels of the main webview, which fills the window. Tauri applies the scale of the display.
#[derive(Clone, Copy, Debug, Deserialize)]
pub struct Bounds {
    x: f64,
    y: f64,
    width: f64,
    height: f64,
}

impl Bounds {
    fn position(self) -> LogicalPosition<f64> {
        LogicalPosition::new(self.x, self.y)
    }

    fn size(self) -> LogicalSize<f64> {
        LogicalSize::new(self.width.max(0.0), self.height.max(0.0))
    }

    fn rect(self) -> Rect {
        Rect { position: self.position().into(), size: self.size().into() }
    }
}

#[derive(Default)]
pub struct Brain {
    /// The address that the webview has been sent to, with the token, and its place. The lock is held while the webview
    /// is changed, so never take it on the main thread, which does the work.
    shown: Mutex<Option<(Url, Bounds)>>,
    /// The address again for the main thread, held only for a moment.
    allowed: Arc<Mutex<Option<Url>>>,
}

/// Show the page, or move it. It is loaded the first time, and again after a restart of the service: the token is new.
/// Not on the main thread. The error is a text for the user.
pub fn show(app: &AppHandle, bounds: Bounds) -> Result<(), String> {
    let supervisor = app.state::<Supervisor>();
    if supervisor.config().is_some_and(|config| !config.brain_enabled) {
        return Err("The dashboard is off: set enabled = true under [brain_ui] in config.toml.".to_owned());
    }
    let new = address(&supervisor.info()).ok_or("The companion service is not running.")?;
    let brain = app.state::<Brain>();
    let mut shown = lock(&brain.shown);
    place(app, &brain, &mut shown, new, bounds).map_err(|error| format!("The brain page cannot be shown: {error}"))
}

pub fn hide(app: &AppHandle) -> Result<(), String> {
    let brain = app.state::<Brain>();
    let _shown = lock(&brain.shown); // not while it is being created
    app.get_webview(LABEL).map_or(Ok(()), |webview| webview.hide()).map_err(|error| error.to_string())
}

/// After the window was hidden. Our page asks for it again when it is seen again.
pub fn close(app: &AppHandle) {
    let brain = app.state::<Brain>();
    let mut shown = lock(&brain.shown);
    let is_seen = app.get_window(MAIN).is_some_and(|window| window.is_visible().unwrap_or(false)); // opened again already
    if let (false, Some(webview)) = (is_seen, app.get_webview(LABEL)) {
        let _ = webview.close();
        *shown = None;
    }
}

/// After a change of the display's scale: our page is as large as before in its own pixels, so it does not ask for it.
pub fn place_again(app: &AppHandle) {
    let brain = app.state::<Brain>();
    let shown = lock(&brain.shown);
    if let (Some((_, bounds)), Some(webview)) = (&*shown, app.get_webview(LABEL)) {
        let _ = webview.set_bounds(bounds.rect());
    }
}

fn place(
    app: &AppHandle, brain: &Brain, shown: &mut Option<(Url, Bounds)>, new: Url, bounds: Bounds,
) -> tauri::Result<()> {
    let changed = shown.as_ref().is_none_or(|(address, _)| *address != new);
    if changed {
        *lock(&brain.allowed) = Some(new.clone());
    }
    if let Some(webview) = app.get_webview(LABEL) {
        webview.set_bounds(bounds.rect())?;
        if changed {
            webview.navigate(new.clone())?;
        }
        webview.show()?;
    } else {
        let window = app.get_window(MAIN).ok_or(tauri::Error::WindowNotFound)?;
        let allowed = brain.allowed.clone();
        let page = WebviewBuilder::new(LABEL, WebviewUrl::External(new.clone()))
            .background_color(GROUND)
            .focused(false)
            // Not even a reload: the page has taken the token out of its address by then.
            .on_navigation(move |to| lock(&allowed).as_ref() == Some(to))
            .on_new_window(|_, _| NewWindowResponse::Deny)
            .browser_accelerator_keys(tauri::is_dev())
            .on_download(|_, _| false);
        window.add_child(page, bounds.position(), bounds.size())?;
    }
    *shown = Some((new, bounds));
    Ok(())
}

fn address(info: &ServiceInfo) -> Option<Url> {
    if info.state != State::Up {
        return None;
    }
    let mut url = Url::parse(&format!("http://{}:{}/brain", info.host, info.port)).ok()?;
    url.query_pairs_mut().append_pair("token", info.token.reveal());
    Some(url)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_address_has_the_token_and_exists_only_while_the_service_is_up() {
        let mut info =
            ServiceInfo { state: State::Up, host: "127.0.0.1".into(), port: 8903, token: "a&b c".into(), ..Default::default() };
        assert_eq!(address(&info).unwrap().as_str(), "http://127.0.0.1:8903/brain?token=a%26b+c");
        info.state = State::Down;
        assert_eq!(address(&info), None);
    }
}
