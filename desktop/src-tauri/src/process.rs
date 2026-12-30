//! The service and the bot as hidden processes, started and stopped like `launcher.py` and `neuro_tray.pyw` do it.

use std::ffi::OsStr;
use std::fs;
use std::os::windows::fs::MetadataExt;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{CloseHandle, FILETIME, STILL_ACTIVE};
use windows_sys::Win32::System::Threading::{
    CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW, GetExitCodeProcess, GetProcessTimes, OpenProcess,
    PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW,
};

use crate::logs;

pub const STOP_TIMEOUT: Duration = Duration::from_secs(10);
const POLL: Duration = Duration::from_millis(50);
const BOT_LOCK: &str = "bot.lock"; // in memory_dir: the pid of the running Discord bot
const LOCK_SLACK: u64 = 60 * 10_000_000; // a minute: the clock may be set while Windows starts

/// How to start one of the two.
#[derive(Clone, Debug, PartialEq)]
pub struct Program {
    /// For the user: "The Discord bot".
    pub name: &'static str,
    pub log: PathBuf,
    python: PathBuf,
    module: &'static str,
    root: PathBuf,
}

impl Program {
    /// In its own environment, or in the Python from PATH if that is not set up.
    pub fn service(root: &Path, logs_dir: &Path) -> Self {
        Self {
            name: "The companion service",
            log: logs_dir.join("service.log"),
            python: venv_python(root, "service").unwrap_or_else(|| "python".into()),
            module: "core.companion_service",
            root: root.to_owned(),
        }
    }

    /// `None` if its environment is not set up: it cannot run in another one.
    pub fn bot(root: &Path, logs_dir: &Path) -> Option<Self> {
        Some(Self {
            name: "The Discord bot",
            log: logs_dir.join("discord_bot.log"),
            python: venv_python(root, "discord_bot")?,
            module: "discord_bot.bot",
            root: root.to_owned(),
        })
    }

    fn command(&self) -> Command {
        python_module(&self.python, self.module, &self.root)
    }

    /// Hidden, with a console of its own. Its stderr goes to the log. The error is a text for the user.
    pub fn start(self) -> Result<Background, String> {
        // stdout is dropped: the service prints its access token there.
        let child = logs::open(&self.log).and_then(|log| {
            self.command().stderr(log).creation_flags(CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW).spawn()
        });
        match child {
            Ok(child) => Ok(Background { program: self, child }),
            Err(error) => Err(format!("{} could not be started: {error}", self.name)),
        }
    }
}

fn venv_python(root: &Path, part: &str) -> Option<PathBuf> {
    let python = root.join(part).join(r".venv\Scripts\python.exe");
    python.is_file().then_some(python)
}

fn python_module(python: &Path, module: &str, root: &Path) -> Command {
    let mut command = Command::new(python);
    command.args(["-m", module]).current_dir(root);
    command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    command.env("PYTHONIOENCODING", "utf-8"); // or its log is in Windows' code page, and read as UTF-8 a é in it is lost
    command
}

/// A process that the app has started.
pub struct Background {
    program: Program,
    child: Child,
}

impl Background {
    pub fn running(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    pub fn log(&self) -> &Path {
        &self.program.log
    }

    /// What to tell the user if it ended by itself with an error. The log gets it too: a crash in a library leaves nothing there.
    pub fn problem(&mut self) -> Option<String> {
        let status = self.child.try_wait().ok()??;
        if status.success() {
            return None;
        }
        let (log, code) = (&self.program.log, status.code().unwrap_or(-1));
        logs::note(log, &format!("ended with exit code {code} (0x{code:08X})"));
        Some(format!("{} stopped (exit code {code}). See {}", self.program.name, log.display()))
    }

    /// Ctrl+Break, which Python turns into a clean end. Only a process on the same console can send it: a helper does.
    fn ask_to_stop(&self, deadline: Instant) -> bool {
        let mut command = python_module(&self.program.python, "core.process_control", &self.program.root);
        let helper = command.arg(self.child.id().to_string()).creation_flags(CREATE_NO_WINDOW).spawn();
        helper.is_ok_and(|mut helper| {
            let asked = wait(&mut helper, deadline);
            let _ = helper.kill(); // if it hangs
            asked == Some(true)
        })
    }
}

/// Whether it ended well, or `None` if it has not ended in time.
fn wait(child: &mut Child, deadline: Instant) -> Option<bool> {
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return Some(status.success()),
            Ok(None) if Instant::now() < deadline => thread::sleep(POLL),
            _ => return None,
        }
    }
}

/// Ask every process to stop, then end those that have not done so in time.
pub fn stop_all(processes: Vec<Background>, timeout: Duration) {
    for mut process in ask_all(processes, timeout) {
        let _ = process.child.kill();
        let _ = process.child.wait();
    }
}

/// Ask every process to stop. Returns those that still run after the time.
pub fn ask_all(processes: Vec<Background>, timeout: Duration) -> Vec<Background> {
    let deadline = Instant::now() + timeout;
    let mut left: Vec<_> = processes
        .into_iter()
        .filter_map(|mut process| process.running().then(|| (process.ask_to_stop(deadline), process)))
        .collect();
    // One that could not be asked will not end by itself: no reason to wait for it.
    left.retain_mut(|(asked, process)| !*asked || wait(&mut process.child, deadline).is_none());
    left.into_iter().map(|(_, process)| process).collect()
}

/// Whether a Discord bot runs, whoever started it.
pub fn bot_is_up(memory_dir: &Path) -> bool {
    let lock = memory_dir.join(BOT_LOCK);
    let pid = fs::read_to_string(&lock).ok().and_then(|text| text.trim().parse().ok());
    let Some((program, created)) = pid.filter(|pid| *pid > 0).and_then(running_program) else {
        return false;
    };
    let is_python =
        program.file_name().and_then(OsStr::to_str).is_some_and(|name| name.to_lowercase().starts_with("python"));
    is_python && fs::metadata(&lock).is_ok_and(|lock| wrote(created, lock.last_write_time()))
}

/// Whether a process of that age can have written the file. Windows gives the pid of an ended process to a new one,
/// which may be a Python too: our own service, for example.
fn wrote(created: u64, written: u64) -> bool {
    created <= written.saturating_add(LOCK_SLACK)
}

/// The exe of a process that runs, and when it was created, in the time of Windows files (0 if that is not known).
fn running_program(pid: u32) -> Option<(PathBuf, u64)> {
    let mut name = [0u16; 1024];
    let (mut size, mut code) = (name.len() as u32, 0);
    let (mut created, mut other) = (FILETIME::default(), [FILETIME::default(); 3]);
    // SAFETY: the handle is checked and closed, and the buffer is as long as `size` says.
    unsafe {
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if process.is_null() {
            return None;
        }
        let known = GetExitCodeProcess(process, &mut code) != 0
            && code == STILL_ACTIVE as u32
            && QueryFullProcessImageNameW(process, 0, name.as_mut_ptr(), &mut size) != 0;
        let [exit, kernel, user] = &mut other;
        if GetProcessTimes(process, &mut created, exit, kernel, user) == 0 {
            created = FILETIME::default();
        }
        CloseHandle(process);
        if !known {
            return None;
        }
    }
    let created = u64::from(created.dwHighDateTime) << 32 | u64::from(created.dwLowDateTime);
    Some((PathBuf::from(String::from_utf16_lossy(&name[..size as usize])), created))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;

    fn venv_in(root: &Path, part: &str) -> PathBuf {
        let python = root.join(part).join(r".venv\Scripts\python.exe");
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, "").unwrap();
        python
    }

    fn parts(program: &Program) -> (PathBuf, Vec<String>, PathBuf) {
        let command = program.command();
        (
            command.get_program().into(),
            command.get_args().map(|part| part.to_string_lossy().into_owned()).collect(),
            command.get_current_dir().unwrap().to_owned(),
        )
    }

    #[test]
    fn the_service_runs_in_its_own_environment_or_in_the_python_from_path() {
        let temp = TempDir::new();
        let (root, logs) = (temp.path(), temp.path().join("logs"));
        let args = vec!["-m".to_owned(), "core.companion_service".to_owned()];
        let program = Program::service(root, &logs);
        assert_eq!(parts(&program), ("python".into(), args.clone(), root.to_owned()));
        assert_eq!(program.log, logs.join("service.log"));
        let python = venv_in(root, "service");
        assert_eq!(parts(&Program::service(root, &logs)), (python, args, root.to_owned()));
    }

    #[test]
    fn python_writes_its_log_as_the_app_reads_it() {
        let temp = TempDir::new();
        let command = Program::service(temp.path(), temp.path()).command();
        let encoding = command.get_envs().find(|(name, _)| *name == "PYTHONIOENCODING");
        assert_eq!(encoding.unwrap().1, Some(OsStr::new("utf-8")));
    }

    #[test]
    fn the_bot_runs_in_its_own_environment_only() {
        let temp = TempDir::new();
        let (root, logs) = (temp.path(), temp.path().join("logs"));
        venv_in(root, "service");
        assert_eq!(Program::bot(root, &logs), None);
        let python = venv_in(root, "discord_bot");
        let program = Program::bot(root, &logs).unwrap();
        assert_eq!(parts(&program), (python, vec!["-m".into(), "discord_bot.bot".into()], root.to_owned()));
        assert_eq!(program.log, logs.join("discord_bot.log"));
    }

    #[test]
    fn a_program_that_cannot_be_started_is_a_problem() {
        let temp = TempDir::new();
        let mut program = Program::service(temp.path(), &temp.path().join("logs"));
        program.python = temp.path().join("no python.exe");
        let problem = program.start().err().unwrap();
        assert!(problem.starts_with("The companion service could not be started: "), "{problem}");
    }

    #[test]
    fn an_ended_process_says_so_only_after_an_error() {
        let temp = TempDir::new();
        let ended = |code: &str| {
            let child = Command::new("cmd").args(["/c", "exit", code]).spawn().unwrap();
            let mut process = Background { program: Program::service(temp.path(), &temp.path().join("logs")), child };
            process.child.wait().unwrap();
            assert!(!process.running());
            process.problem()
        };
        assert_eq!(ended("0"), None);
        let log = temp.path().join("logs").join("service.log");
        assert_eq!(ended("3").unwrap(), format!("The companion service stopped (exit code 3). See {}", log.display()));
    }

    #[test]
    fn the_lock_of_the_bot_counts_only_with_a_living_python_in_it() {
        let temp = TempDir::new();
        let lock = temp.path().join(BOT_LOCK);
        assert!(!bot_is_up(temp.path()));
        let this_test = std::process::id().to_string(); // it runs, but it is no Python
        for content in ["", "0", "-4", "bot", "4294967295", &this_test] {
            fs::write(&lock, content).unwrap();
            assert!(!bot_is_up(temp.path()), "{content}");
        }
    }

    #[test]
    fn a_process_that_is_younger_than_the_lock_did_not_write_it() {
        let temp = TempDir::new();
        let lock = temp.path().join(BOT_LOCK);
        fs::write(&lock, "").unwrap();
        let written = fs::metadata(&lock).unwrap().last_write_time();
        let (program, created) = running_program(std::process::id()).unwrap();
        assert_eq!(program.file_name(), std::env::current_exe().unwrap().file_name());
        assert!(created > 0 && created <= written, "{created} {written}");
        assert!(wrote(created, written));
        assert!(wrote(created, created - LOCK_SLACK / 2), "the clock was set");
        assert!(!wrote(created, created - 2 * LOCK_SLACK));
    }
}
