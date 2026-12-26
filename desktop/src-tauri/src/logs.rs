//! The log files of the service and the bot: what they write to stderr.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::Path;

use windows_sys::Win32::Foundation::SYSTEMTIME;
use windows_sys::Win32::System::SystemInformation::GetLocalTime;

const MAX_LOG_BYTES: u64 = 1024 * 1024; // a log larger than this is put aside, see `open`
const BLOCK: u64 = 64 * 1024;
const MAX_TAIL_BYTES: u64 = 2 * 1024 * 1024;

/// The file to write to, with a first line that says who started the process. One that is too long becomes
/// `<name>.old.log` first: after a crash the reason may be in it.
pub fn open(path: &Path) -> io::Result<File> {
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder)?;
    }
    let old = path.with_extension("old.log");
    // If another process still writes to it, it goes on in the same file.
    let moved = fs::metadata(path).is_ok_and(|file| file.len() > MAX_LOG_BYTES) && fs::rename(path, &old).is_ok();
    let mut log = OpenOptions::new().create(true).append(true).open(path)?;
    if moved && let Some(old) = old.file_name() {
        writeln!(log, "--- what was here before is in {}", old.display())?;
    }
    writeln!(log, "--- {} started by neuro.exe", local_time())?;
    Ok(log)
}

/// A line of our own at the end. No matter if it fails: the user is told in another way too.
pub fn note(path: &Path, text: &str) {
    if let Ok(mut log) = OpenOptions::new().append(true).open(path) {
        let _ = writeln!(log, "--- {} {text}", local_time());
    }
}

fn local_time() -> String {
    let mut now = SYSTEMTIME::default();
    // SAFETY: it only writes to the struct that it is given.
    unsafe { GetLocalTime(&mut now) };
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
        now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute, now.wSecond
    )
}

/// The last lines, read from the end of the file. "" if there is no file.
pub fn tail(path: &Path, lines: usize) -> io::Result<String> {
    let mut file = match File::open(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(String::new()),
        opened => opened?,
    };
    let size = file.metadata()?.len();
    let (mut start, mut bytes) = (size, Vec::new());
    let from = loop {
        if let Some(from) = last_lines(&bytes, lines) {
            break from;
        }
        if start == 0 || size - start >= MAX_TAIL_BYTES {
            break 0;
        }
        let length = BLOCK.min(start);
        start -= length;
        file.seek(SeekFrom::Start(start))?;
        let mut block = Vec::new();
        (&mut file).take(length).read_to_end(&mut block)?;
        block.append(&mut bytes);
        bytes = block;
    };
    Ok(String::from_utf8_lossy(&bytes[from..]).into_owned())
}

/// Where the last lines begin, or `None` if there are not more than that.
fn last_lines(bytes: &[u8], lines: usize) -> Option<usize> {
    let text = bytes.strip_suffix(b"\n").unwrap_or(bytes); // the end of the last line, not a line of its own
    if lines == 0 {
        return Some(bytes.len());
    }
    text.iter().enumerate().rev().filter(|(_, byte)| **byte == b'\n').nth(lines - 1).map(|(at, _)| at + 1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;

    #[test]
    fn a_log_is_continued_until_it_is_larger_than_1_mb() {
        let temp = TempDir::new();
        let path = temp.path().join("logs/service.log");
        for old in [0, MAX_LOG_BYTES as usize] {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, vec![b'x'; old]).unwrap();
            open(&path).unwrap();
            assert!(fs::metadata(&path).unwrap().len() > old as u64);
        }
        for crash in ["first crash", "second crash"] {
            fs::write(&path, "x".repeat(MAX_LOG_BYTES as usize) + crash).unwrap();
            open(&path).unwrap();
            let text = fs::read_to_string(&path).unwrap();
            assert!(text.starts_with("--- what was here before is in service.old.log\n--- 2"), "{text}");
            assert!(text.ends_with(" started by neuro.exe\n") && text.lines().count() == 2, "{text}");
            assert!(fs::read_to_string(path.with_file_name("service.old.log")).unwrap().ends_with(crash));
        }
    }

    #[test]
    fn the_folder_is_made_and_later_output_is_added() {
        let temp = TempDir::new();
        let path = temp.path().join("new/logs/bot.log");
        let mut log = open(&path).unwrap();
        writeln!(log, "hello").unwrap();
        open(&path).unwrap();
        assert_eq!(fs::read_to_string(&path).unwrap().lines().nth(1), Some("hello"));
        assert_eq!(fs::read_to_string(&path).unwrap().lines().count(), 3);
    }

    #[test]
    fn the_tail_of_a_large_file() {
        let temp = TempDir::new();
        let path = temp.path().join("service.log");
        let line = |number: usize| format!("line {number} {}", "x".repeat(200));
        let text: String = (0..20_000).map(|number| line(number) + "\n").collect();
        fs::write(&path, &text).unwrap();
        let end = tail(&path, 3).unwrap();
        assert_eq!(end, format!("{}\n{}\n{}\n", line(19_997), line(19_998), line(19_999)));
        assert_eq!(tail(&path, 1000).unwrap().lines().count(), 1000);
        assert!(tail(&path, 20_000).unwrap().len() as u64 <= MAX_TAIL_BYTES + BLOCK);
    }

    #[test]
    fn the_tail_of_other_files() {
        let temp = TempDir::new();
        let path = temp.path().join("bot.log");
        assert_eq!(tail(&path, 5).unwrap(), "");
        for (content, lines, expected) in [
            ("", 5, ""),
            ("one", 5, "one"),
            ("one\ntwo", 1, "two"),
            ("one\ntwo\n", 1, "two\n"),
            ("one\n\n", 1, "\n"),
            ("one\r\ntwo\r\n", 2, "one\r\ntwo\r\n"),
            ("one\n", 0, ""),
        ] {
            fs::write(&path, content).unwrap();
            assert_eq!(tail(&path, lines).unwrap(), expected, "{content:?} {lines}");
        }
        fs::write(&path, b"caf\xe9\nna\xc3\xafve\n").unwrap();
        assert_eq!(tail(&path, 5).unwrap(), "caf\u{fffd}\nnaïve\n");
    }
}
