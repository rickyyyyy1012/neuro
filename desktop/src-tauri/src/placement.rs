//! Where the window was, and how large, kept in `window.json` in the app's own data folder (not in Neuro's).
//!
//! It is noted while the window is moved, and written when it is hidden and when the app ends: Windows can end it with
//! the window still open. Nothing here may keep the app from starting: without a usable file the window opens as always.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewWindow, Window};
use windows_sys::Win32::Foundation::RECT;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    GetWindowPlacement, GetWindowRect, IsIconic, IsWindowVisible, IsZoomed, WINDOWPLACEMENT,
};

use crate::lock;

const FILE: &str = "window.json";
/// Windows 10 and 11 have an invisible edge around a window, in pixels at 100%: one that is snapped to the side of the
/// screen reaches over it by this much.
const EDGE: f64 = 8.0;

/// In physical pixels, with the frame. `scale` is that of the monitor it was on.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
struct Placement {
    x: i32,
    y: i32,
    width: i32,
    height: i32,
    scale: f64,
    #[serde(default)]
    maximized: bool,
}

/// What is not covered by the taskbar.
#[derive(Clone, Copy, Debug)]
struct Screen {
    x: i32,
    y: i32,
    width: i32,
    height: i32,
    scale: f64,
}

/// What has changed since the file was written.
#[derive(Default)]
pub struct Noted(Mutex<Option<Placement>>);

/// The window was moved or resized.
pub fn note(window: &Window) {
    if let Some(now) = current(window) {
        *lock(&window.state::<Noted>().0) = Some(now);
    }
}

/// `None` while it is hidden or minimised: then it is where nobody has put it.
fn current(window: &Window) -> Option<Placement> {
    let (hwnd, scale) = (window.hwnd().ok()?.0, window.scale_factor().ok()?);
    let mut place = WINDOWPLACEMENT { length: size_of::<WINDOWPLACEMENT>() as u32, ..Default::default() };
    let mut now = RECT::default();
    // SAFETY: the window is ours, and the calls only write to the two structs.
    let (maximized, known) = unsafe {
        if IsWindowVisible(hwnd) == 0 || IsIconic(hwnd) != 0 {
            return None;
        }
        (IsZoomed(hwnd) != 0, GetWindowPlacement(hwnd, &mut place) != 0 && GetWindowRect(hwnd, &mut now) != 0)
    };
    // For a maximised window the size that it goes back to. Not for others: a snapped one would lose its place.
    let RECT { left, top, right, bottom } = if maximized { place.rcNormalPosition } else { now };
    known.then_some(Placement { x: left, y: top, width: right - left, height: bottom - top, scale, maximized })
}

/// Write down what was noted. No matter if it fails.
pub fn save(app: &AppHandle) {
    if let (Some(placement), Some(path)) = (lock(&app.state::<Noted>().0).take(), file(app)) {
        write(&path, &placement);
    }
}

/// Put the new window, which is still hidden, where it was the last time.
pub fn restore(window: &WebviewWindow) -> tauri::Result<()> {
    let app = window.app_handle();
    let Some(saved) = file(app).and_then(|path| read(&path)) else {
        return Ok(());
    };
    let screens: Vec<_> = window
        .available_monitors()?
        .iter()
        .map(|monitor| {
            let (area, scale) = (monitor.work_area(), monitor.scale_factor());
            let (width, height) = (area.size.width as i32, area.size.height as i32);
            Screen { x: area.position.x, y: area.position.y, width, height, scale }
        })
        .collect();
    let config = &app.config().app.windows[0];
    let smallest = (config.min_width.unwrap_or_default(), config.min_height.unwrap_or_default());
    let Some(new) = fitted(saved, &screens, smallest) else {
        return Ok(());
    };
    window.set_position(PhysicalPosition::new(new.x, new.y))?; // first: on another monitor the frame may be thicker
    let (outer, inner) = (window.outer_size()?, window.inner_size()?);
    window.set_size(PhysicalSize::new(
        (new.width as u32).saturating_sub(outer.width.saturating_sub(inner.width)),
        (new.height as u32).saturating_sub(outer.height.saturating_sub(inner.height)),
    ))?;
    if new.maximized {
        window.maximize()?; // happens when it is shown
    }
    Ok(())
}

/// Within the screen that its middle is on. `None` if there is no such screen any more, or the numbers make no sense.
fn fitted(saved: Placement, screens: &[Screen], smallest: (f64, f64)) -> Option<Placement> {
    let sane = |size: i32| (1..=100_000).contains(&size);
    if !sane(saved.width) || !sane(saved.height) || !(0.5..=10.0).contains(&saved.scale) {
        return None;
    }
    let holds = |start: i32, size: i32, at: i64| (i64::from(start)..i64::from(start) + i64::from(size)).contains(&at);
    let middle = |start: i32, size: i32| i64::from(start) + i64::from(size / 2);
    let (x, y) = (middle(saved.x, saved.width), middle(saved.y, saved.height));
    let screen = screens.iter().find(|screen| holds(screen.x, screen.width, x) && holds(screen.y, screen.height, y))?;
    let edge = (EDGE * screen.scale).round() as i32;
    let size = |size: i32, smallest: f64, most: i32| {
        let size = f64::from(size) * screen.scale / saved.scale;
        (size.max(smallest * screen.scale).round() as i32).min(most)
    };
    let width = size(saved.width, smallest.0, screen.width + 2 * edge);
    let height = size(saved.height, smallest.1, screen.height + edge); // no edge at the top
    Some(Placement {
        x: saved.x.clamp(screen.x - edge, screen.x + screen.width + edge - width),
        y: saved.y.clamp(screen.y, screen.y + screen.height + edge - height),
        width,
        height,
        ..saved
    })
}

fn file(app: &AppHandle) -> Option<PathBuf> {
    app.path().app_local_data_dir().ok().map(|folder| folder.join(FILE))
}

fn read(path: &Path) -> Option<Placement> {
    serde_json::from_slice(&fs::read(path).ok()?).ok()
}

fn write(path: &Path, placement: &Placement) {
    let new = path.with_extension("tmp"); // so that there is never half a file
    if let (Some(folder), Ok(text)) = (path.parent(), serde_json::to_vec(placement)) {
        let _ = fs::create_dir_all(folder).and_then(|()| fs::write(&new, text)).and_then(|()| fs::rename(&new, path));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;

    const LEFT: Screen = Screen { x: -1920, y: 0, width: 1920, height: 1040, scale: 1.0 };
    const MAIN: Screen = Screen { x: 0, y: 0, width: 1920, height: 1040, scale: 1.0 };
    const SMALLEST: (f64, f64) = (720.0, 560.0);

    fn at(x: i32, y: i32, width: i32, height: i32) -> Placement {
        Placement { x, y, width, height, scale: 1.0, maximized: false }
    }

    #[test]
    fn a_window_that_fits_stays_where_it_is() {
        // The last three are snapped to a half, and on the other monitor.
        for place in [at(300, 100, 1100, 720), at(-8, 0, 976, 1048), at(952, 0, 976, 1048), at(-1500, 200, 1000, 700)] {
            assert_eq!(fitted(place, &[LEFT, MAIN], SMALLEST), Some(place));
        }
        let maximized = Placement { maximized: true, ..at(300, 100, 1100, 720) };
        assert_eq!(fitted(maximized, &[MAIN], SMALLEST), Some(maximized));
    }

    #[test]
    fn a_window_that_reaches_over_the_edge_is_pushed_back() {
        assert_eq!(fitted(at(1200, 500, 1100, 720), &[MAIN], SMALLEST), Some(at(828, 328, 1100, 720)));
        assert_eq!(fitted(at(-300, -100, 1100, 720), &[MAIN], SMALLEST), Some(at(-8, 0, 1100, 720)));
        assert_eq!(fitted(at(0, 0, 3000, 2000), &[MAIN], SMALLEST), Some(at(-8, 0, 1936, 1048)));
        assert_eq!(fitted(at(100, 100, 10, 10), &[MAIN], SMALLEST), Some(at(100, 100, 720, 560)));
    }

    #[test]
    fn a_place_that_does_not_exist_any_more_is_ignored() {
        for place in [
            at(-1500, 200, 1000, 700), // the other monitor is gone
            at(-32000, -32000, 160, 28), // minimised
            at(1800, 100, 1100, 720), // nearly all of it out of sight
            at(i32::MAX, i32::MAX, i32::MAX, i32::MAX),
            at(100, 100, 0, -5),
            Placement { scale: 0.0, ..at(100, 100, 1100, 720) },
            Placement { scale: f64::NAN, ..at(100, 100, 1100, 720) },
        ] {
            assert_eq!(fitted(place, &[MAIN], SMALLEST), None, "{place:?}");
        }
        assert_eq!(fitted(at(100, 100, 1100, 720), &[], SMALLEST), None);
    }

    #[test]
    fn the_size_follows_the_scale_of_the_screen() {
        let sharp = Screen { x: 0, y: 0, width: 3840, height: 2080, scale: 2.0 };
        let new = fitted(at(200, 100, 1100, 720), &[sharp], SMALLEST).unwrap();
        assert_eq!((new.width, new.height), (2200, 1440));
    }

    #[test]
    fn a_missing_or_damaged_file_is_no_problem() {
        let temp = TempDir::new();
        let path = temp.path().join("new").join(FILE);
        assert_eq!(read(&path), None);
        let place = at(1, 2, 1100, 720);
        write(&path, &place);
        write(&path, &place); // over the old one
        assert_eq!(read(&path), Some(place));
        for text in ["", "{", "[]", "{\"x\": 1}", r#"{"x":"a","y":0,"width":1,"height":1,"scale":1}"#] {
            fs::write(&path, text).unwrap();
            assert_eq!(read(&path), None, "{text}");
        }
    }
}
