//! Two small things that only Windows itself can do: open a link in the user's browser, and colour the title bar.

use std::ptr;
use std::thread;

use tauri::{Url, WebviewWindow};
use windows_sys::Win32::Foundation::COLORREF;
use windows_sys::Win32::Graphics::Dwm::{DWMWA_CAPTION_COLOR, DwmSetWindowAttribute};
use windows_sys::Win32::UI::Shell::ShellExecuteW;
use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

use crate::{GROUND, wide};

/// Open a web page in the default browser. Nothing else: Windows would start a program for `file:` and many others.
pub fn open_link(url: &Url) {
    if !is_web_page(url) {
        return;
    }
    let address = wide(url.as_str()); // parsed by `Url`, so there are no spaces or quotes in it
    // On a thread of its own: it can take a while.
    thread::spawn(move || {
        // SAFETY: both texts end with a zero and live until it returns. The rest may be null.
        unsafe {
            ShellExecuteW(
                ptr::null_mut(), wide("open").as_ptr(), address.as_ptr(), ptr::null(), ptr::null(), SW_SHOWNORMAL,
            );
        }
    });
}

fn is_web_page(url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https") && url.host_str().is_some_and(|host| host != "tauri.localhost")
}

/// The title bar in the colour of the page. Windows 10 cannot do it, and keeps its dark one.
pub fn colour_title_bar(window: &WebviewWindow) {
    let colour: COLORREF = u32::from_le_bytes([GROUND.0, GROUND.1, GROUND.2, 0]);
    if let Ok(hwnd) = window.hwnd() {
        // SAFETY: the window is ours, and the size is that of the value.
        unsafe {
            DwmSetWindowAttribute(
                hwnd.0, DWMWA_CAPTION_COLOR as u32, (&raw const colour).cast(), size_of::<COLORREF>() as u32,
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_web_pages_are_opened() {
        let opened = |address: &str| is_web_page(&Url::parse(address).unwrap());
        assert!(opened("https://example.com/a?b=c#d") && opened("HTTP://example.com"));
        for address in [
            "file:///C:/Windows/System32/calc.exe", "javascript:alert(1)", "ms-settings:display", "mailto:a@example.com",
            "data:text/html,x", "about:blank", "http://tauri.localhost/index.html",
        ] {
            assert!(!opened(address), "{address}");
        }
    }

    #[test]
    fn an_address_cannot_end_its_place_on_a_command_line() {
        let url = Url::parse("https://example.com/a\" --b?c=\" d#e\" f").unwrap();
        assert!(!url.as_str().contains(['"', ' ']), "{url}");
    }
}
