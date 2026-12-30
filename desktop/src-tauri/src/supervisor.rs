//! Keeps the service and the bot running for as long as the app does, like the tray (`neuro_tray.pyw`).
//!
//! What already runs is used as it is, and only what the app has started is ever stopped, or started again after a crash
//! (`Revival`). All of it happens on one thread, which takes requests between two looks at the service. So nothing here
//! can wait for each other, and nobody else ever waits for a lock longer than it takes to copy a few values.

use std::mem;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde::Serialize;

use crate::client::{self, Health};
use crate::config::Config;
use crate::lock;
use crate::process::{self, Background, Program};
use crate::service_file::{ServiceFile, Token};

const START_TIMEOUT: Duration = Duration::from_secs(60);
const WATCH_INTERVAL: Duration = Duration::from_secs(2);
const START_INTERVAL: Duration = Duration::from_millis(200); // while the service starts
const SESSION_END_TIMEOUT: Duration = Duration::from_secs(4); // Windows ends an app after 5
const CLOSING: &str = "Neuro is closing.";
/// How long to wait before a crashed program is started again: longer each time, and after the last one never. The first
/// is long enough for Windows to end the app too, if it is the one who ended the program.
const REVIVE_AFTER: [Duration; 5] =
    [Duration::from_secs(5), Duration::from_secs(30), Duration::from_secs(120), Duration::from_secs(600), Duration::from_secs(1200)];
const REVIVE_WINDOW: Duration = Duration::from_secs(3600); // starts that are longer ago do not count any more

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum State {
    #[default]
    Starting,
    Up,
    Down,
}

/// `ServiceInfo` in `desktop/src/lib/native.ts`, which says what the fields mean.
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct ServiceInfo {
    pub state: State,
    pub host: String,
    pub port: u16,
    pub token: Token,
    pub service_started_by_app: bool,
    pub bot_started_by_app: bool,
    pub bot_running: bool,
    pub problem: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Part {
    Service,
    Bot,
}

enum Request {
    Restart(Part, Sender<Result<(), String>>),
    /// Stop what the app has started, and do nothing after it. `kill`: also what does not stop in time.
    Quit { timeout: Duration, kill: bool, done: Sender<()> },
}

#[derive(Default)]
struct Shared {
    info: Mutex<ServiceInfo>,
    config: Mutex<Option<Config>>,
    quitting: AtomicBool,
}

/// The rest of the app's way to the thread.
#[derive(Clone)]
pub struct Supervisor {
    requests: Sender<Request>,
    shared: Arc<Shared>,
}

impl Supervisor {
    pub fn new(root: Result<PathBuf, String>, with_bot: bool) -> (Self, Worker) {
        let (requests, receiver) = mpsc::channel();
        let shared = Arc::new(Shared::default());
        let worker = Worker::new(root, with_bot, receiver, shared.clone());
        (Self { requests, shared }, worker)
    }

    pub fn info(&self) -> ServiceInfo {
        lock(&self.shared.info).clone()
    }

    /// `config.toml` as it was when the service was last looked for or started. `None` if it cannot be read.
    pub fn config(&self) -> Option<Config> {
        lock(&self.shared.config).clone()
    }

    pub fn is_quitting(&self) -> bool {
        self.shared.quitting.load(Ordering::Relaxed)
    }

    /// Takes seconds. The error is a text for the user.
    pub fn restart(&self, part: Part) -> Result<(), String> {
        let (done, answer) = mpsc::channel();
        let asked = self.requests.send(Request::Restart(part, done));
        asked.ok().and_then(|()| answer.recv().ok()).unwrap_or_else(|| Err(CLOSING.to_owned()))
    }

    /// Stops what the app has started. Takes seconds.
    pub fn quit(&self) {
        if let Some(stopped) = self.ask_to_quit(process::STOP_TIMEOUT, true) {
            let _ = stopped.recv();
        }
    }

    /// The same when the user logs off. What is slow is left to Windows. Returns at once after `quit`.
    pub fn end_session(&self) {
        if let Some(stopped) = self.ask_to_quit(SESSION_END_TIMEOUT, false) {
            let _ = stopped.recv_timeout(SESSION_END_TIMEOUT);
        }
    }

    fn ask_to_quit(&self, timeout: Duration, kill: bool) -> Option<Receiver<()>> {
        self.shared.quitting.store(true, Ordering::Relaxed);
        let (done, stopped) = mpsc::channel();
        self.requests.send(Request::Quit { timeout, kill, done }).ok().map(|()| stopped)
    }
}

/// Starts a program again that has crashed: the bot without a network after the PC was started, for example, while the
/// user is away and only sees that Neuro does not answer in Discord. What crashes at every start is left alone in the end.
#[derive(Default)]
struct Revival {
    /// Of the last hour.
    starts: Vec<Instant>,
    due: Option<Instant>,
}

impl Revival {
    /// It has crashed. What to add to the text for the user.
    fn plan(&mut self, now: Instant) -> &'static str {
        self.starts.retain(|start| now.duration_since(*start) < REVIVE_WINDOW);
        self.due = REVIVE_AFTER.get(self.starts.len()).map(|pause| now + *pause);
        if self.due.is_some() { ". It is started again soon." } else { ". It was started again a few times, and stays off now." }
    }

    /// Whether to start it now. True once for each plan.
    fn is_due(&mut self, now: Instant) -> bool {
        let due = self.due.is_some_and(|due| now >= due);
        if due {
            self.due = None;
            self.starts.push(now);
        }
        due
    }
}

/// What there is of the service.
#[derive(Debug, PartialEq)]
enum Found {
    Up(ServiceFile),
    /// It listens, but does not answer now.
    Busy,
    /// It answers, but `service.json` is missing or damaged, or not written yet.
    NoFile,
    Gone,
}

fn find(config: &Config) -> Found {
    let file = ServiceFile::read(&config.memory_dir);
    let mut port = config.port;
    if let Some(file) = &file {
        match client::health(&config.host, file.port) {
            Health::Ok => return Found::Up(file.clone()),
            Health::Busy => return Found::Busy,
            Health::Gone if file.port == port => return Found::Gone,
            Health::Gone => port = config.port, // left behind by a killed service
        }
    }
    match client::health(&config.host, port) {
        Health::Ok => Found::NoFile,
        Health::Busy => Found::Busy,
        Health::Gone => Found::Gone,
    }
}

pub struct Worker {
    root: Result<PathBuf, String>,
    with_bot: bool,
    requests: Receiver<Request>,
    shared: Arc<Shared>,
    service: Option<Background>, // only what the app has started
    bot: Option<Background>,
    /// Until when the service may take to start.
    waiting: Option<Instant>,
    /// Where the service was when it last answered, for as long as it has not gone.
    last: Option<ServiceFile>,
    /// The bot is started once, when the service is there for the first time.
    bot_due: bool,
    service_revival: Revival,
    bot_revival: Revival,
    service_problem: Option<String>,
    bot_problem: Option<String>,
}

impl Worker {
    fn new(root: Result<PathBuf, String>, with_bot: bool, requests: Receiver<Request>, shared: Arc<Shared>) -> Self {
        Self {
            root, with_bot, requests, shared, service: None, bot: None, waiting: None, last: None, bot_due: true,
            service_revival: Revival::default(), bot_revival: Revival::default(), service_problem: None, bot_problem: None,
        }
    }

    /// `on_change` is called on this thread when `Supervisor::info` has changed.
    pub fn spawn(self, on_change: impl Fn() + Send + 'static) {
        thread::spawn(move || self.run(&on_change));
    }

    fn run(mut self, on_change: &dyn Fn()) {
        self.start();
        loop {
            self.check(on_change);
            let pause = if self.waiting.is_some() { START_INTERVAL } else { WATCH_INTERVAL };
            match self.requests.recv_timeout(pause) {
                Ok(Request::Restart(Part::Service, done)) => {
                    let _ = done.send(self.restart_service(on_change));
                }
                Ok(Request::Restart(Part::Bot, done)) => {
                    let _ = done.send(self.restart_bot());
                }
                Ok(Request::Quit { timeout, kill, done }) => {
                    let ours = self.service.take().into_iter().chain(self.bot.take()).collect();
                    if kill {
                        process::stop_all(ours, timeout);
                    } else {
                        process::ask_all(ours, timeout);
                    }
                    let _ = done.send(());
                    return;
                }
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return,
            }
        }
    }

    /// Start the service if it is not running yet. The bot follows when it is there: it cannot start without it.
    fn start(&mut self) {
        let started = self.load_config().and_then(|config| match find(&config) {
            Found::Gone => self.start_service(&config),
            _ => {
                self.waiting = Some(Instant::now() + START_TIMEOUT);
                Ok(())
            }
        });
        self.service_problem = started.err();
    }

    fn load_config(&self) -> Result<Config, String> {
        let config = Config::load(self.root.as_ref()?)?;
        *lock(&self.shared.config) = Some(config.clone());
        Ok(config)
    }

    fn config(&self) -> Option<Config> {
        lock(&self.shared.config).clone()
    }

    fn start_service(&mut self, config: &Config) -> Result<(), String> {
        let root = self.root.as_ref()?;
        self.service = Some(Program::service(root, &config.logs_dir).start()?);
        self.waiting = Some(Instant::now() + START_TIMEOUT);
        Ok(())
    }

    /// Nothing happens if a bot runs already.
    fn start_bot(&mut self, config: &Config) -> Result<(), String> {
        if !self.with_bot || process::bot_is_up(&config.memory_dir) {
            return Ok(());
        }
        let program = Program::bot(self.root.as_ref()?, &config.logs_dir)
            .ok_or("The Discord bot is not set up. See discord_bot/README.md")?;
        self.bot = Some(program.start()?);
        Ok(())
    }

    /// Look at everything once, and tell the app if something has changed.
    fn check(&mut self, on_change: &dyn Fn()) {
        self.notice_ended();
        if self.service_revival.is_due(Instant::now()) {
            self.start(); // or use the one that somebody else has started meanwhile
        }
        let Some(config) = self.config() else {
            return self.publish(State::Down, None, on_change);
        };
        let found = find(&config);
        if self.waiting.is_some_and(|until| Instant::now() >= until) {
            self.waiting = None;
            let log = config.logs_dir.join("service.log");
            self.service_problem =
                Some(format!("The companion service did not get ready in time. See {}", log.display()));
        }
        if found == Found::Gone && self.service.is_none() && self.waiting.take().is_some() {
            // What was there at the start was a service on its way out: it answers for some seconds after the end has
            // begun. One that has been up since then is left alone.
            self.service_problem = self.start_service(&config).err();
        }
        let state = match found {
            Found::Up(file) => {
                self.last = Some(file);
                self.waiting = None;
                self.service_problem = None;
                self.service_revival.due = None;
                let revive_bot = self.bot_revival.is_due(Instant::now());
                if mem::take(&mut self.bot_due) || revive_bot {
                    self.bot_problem = self.start_bot(&config).err();
                }
                State::Up
            }
            Found::Busy if self.last.is_some() => State::Up, // e.g. while it makes a backup
            _ if self.waiting.is_some() => State::Starting,
            Found::NoFile => {
                self.service_problem.get_or_insert_with(|| {
                    "The companion service runs, but its file service.json is missing or damaged. Restart it.".to_owned()
                });
                State::Down
            }
            _ => State::Down,
        };
        if state != State::Up {
            self.last = None;
        }
        self.publish(state, Some(&config), on_change);
    }

    /// Forget what the app has started and what has ended by itself. If that was an error, the user is told, and it is
    /// started again later. Without an error somebody has stopped it, or it is switched off.
    fn notice_ended(&mut self) {
        let now = Instant::now();
        if let Some(service) = &mut self.service
            && !service.running()
        {
            let crash = service.problem();
            let next = crash.as_ref().map_or("", |_| self.service_revival.plan(now));
            let problem = if self.waiting.take().is_some() {
                Some(format!("The companion service did not start. See {}", service.log().display()))
            } else {
                crash
            };
            self.service_problem = problem.map(|problem| problem + next);
            self.service = None;
        }
        if let Some(bot) = &mut self.bot
            && !bot.running()
        {
            self.bot_problem = bot.problem().map(|problem| problem + self.bot_revival.plan(now));
            self.bot = None;
        }
    }

    fn publish(&mut self, state: State, config: Option<&Config>, on_change: &dyn Fn()) {
        let bot_running = self.bot.is_some() || config.is_some_and(|config| process::bot_is_up(&config.memory_dir));
        if bot_running {
            self.bot_problem = None;
        }
        let mut info = ServiceInfo {
            state,
            service_started_by_app: self.service.is_some(),
            bot_started_by_app: self.bot.is_some(),
            bot_running,
            problem: self.service_problem.clone().or_else(|| self.bot_problem.clone()),
            ..Default::default()
        };
        if let (State::Up, Some(file), Some(config)) = (state, &self.last, config) {
            (info.host, info.port, info.token) = (config.host.clone(), file.port, file.token.clone());
        }
        let old = mem::replace(&mut *lock(&self.shared.info), info.clone());
        if old != info {
            on_change();
        }
    }

    /// Start it again, with what is now in `config.toml`. The bot stays: it connects again by itself.
    fn restart_service(&mut self, on_change: &dyn Fn()) -> Result<(), String> {
        let before = self.config();
        let config = self.load_config()?;
        self.notice_ended();
        if self.service.is_none() && find(before.as_ref().unwrap_or(&config)) != Found::Gone {
            // Stopping it could end somebody's neuro.cmd session.
            return Err("The service was not started by the app. Restart it where it was started.".to_owned());
        }
        (self.service_problem, self.last) = (None, None);
        self.service_revival = Revival::default();
        self.publish(State::Starting, Some(&config), on_change);
        process::stop_all(self.service.take().into_iter().collect(), process::STOP_TIMEOUT);
        let started = self.start_service(&config);
        self.service_problem = started.clone().err();
        started
    }

    fn restart_bot(&mut self) -> Result<(), String> {
        if !self.with_bot {
            return Err("The bot is switched off by the environment variable NEURO_NO_BOT.".to_owned());
        }
        let config = self.load_config()?;
        process::stop_all(self.bot.take().into_iter().collect(), process::STOP_TIMEOUT);
        if process::bot_is_up(&config.memory_dir) {
            return Err("The bot was not started by the app. Restart it where it was started.".to_owned());
        }
        self.bot_due = false;
        self.bot_revival = Revival::default();
        let started = self.start_bot(&config);
        self.bot_problem = started.clone().err();
        started
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;
    use std::cell::Cell;
    use std::fs;
    use std::io::{Read, Write};
    use std::net::{TcpListener, TcpStream};
    use std::path::Path;
    use std::thread::JoinHandle;

    /// Answers `/health` until it is dropped.
    struct FakeService {
        port: u16,
        stop: Arc<AtomicBool>,
        thread: Option<JoinHandle<()>>,
    }

    impl FakeService {
        fn new() -> Self {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            let stop = Arc::new(AtomicBool::new(false));
            let stopped = stop.clone();
            let thread = thread::spawn(move || {
                for stream in listener.incoming() {
                    if stopped.load(Ordering::Relaxed) {
                        return;
                    }
                    let mut stream = stream.unwrap();
                    let _ = stream.read(&mut [0; 4096]);
                    let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{\"ok\": true}");
                }
            });
            Self { port, stop, thread: Some(thread) }
        }
    }

    impl Drop for FakeService {
        fn drop(&mut self) {
            self.stop.store(true, Ordering::Relaxed);
            let _ = TcpStream::connect(("127.0.0.1", self.port));
            let _ = self.thread.take().unwrap().join();
        }
    }

    fn worker(root: &Path) -> (Supervisor, Worker) {
        Supervisor::new(Ok(root.to_owned()), false)
    }

    fn write(root: &Path, configured: u16, listens: u16, token: &str) {
        fs::create_dir_all(root.join("memory")).unwrap();
        fs::write(root.join("config.toml"), format!("[service]\nport = {configured}\n")).unwrap();
        let file = format!("{{\"port\": {listens}, \"token\": \"{token}\", \"pid\": 1}}");
        fs::write(root.join("memory/service.json"), file).unwrap();
    }

    #[test]
    fn a_running_service_is_used_watched_and_left_alone() {
        let temp = TempDir::new();
        let service = FakeService::new();
        write(temp.path(), service.port, service.port, "first");
        let (supervisor, mut worker) = worker(temp.path());
        let changes = Cell::new(0);
        let count = || changes.set(changes.get() + 1);

        worker.start();
        worker.check(&count);
        let info = supervisor.info();
        assert_eq!((info.state, info.port, info.token.reveal()), (State::Up, service.port, "first"));
        assert_eq!((info.service_started_by_app, info.bot_running, info.problem), (false, false, None));
        worker.check(&count);
        assert_eq!(changes.get(), 1, "only a real change is told");

        write(temp.path(), service.port, service.port, "second"); // restarted from outside
        worker.check(&count);
        assert_eq!((supervisor.info().token.reveal(), changes.get()), ("second", 2));

        let refused = worker.restart_service(&count).unwrap_err();
        assert_eq!(refused, "The service was not started by the app. Restart it where it was started.");
        assert!(worker.restart_bot().unwrap_err().contains("NEURO_NO_BOT"));

        drop(service);
        worker.check(&count);
        worker.check(&count);
        assert_eq!(supervisor.info(), ServiceInfo { state: State::Down, ..Default::default() });
        assert!(worker.service.is_none() && worker.waiting.is_none(), "one that the app has not started is not started behind the user's back");
        assert_eq!(changes.get(), 3);
    }

    #[test]
    fn the_port_in_the_file_counts_when_config_toml_has_been_edited() {
        let temp = TempDir::new();
        let service = FakeService::new();
        write(temp.path(), 1, service.port, "secret");
        let config = Config::load(temp.path()).unwrap();
        assert_eq!(find(&config), Found::Up(ServiceFile::read(&config.memory_dir).unwrap()));
    }

    #[test]
    fn a_service_without_a_usable_file_is_not_up() {
        let temp = TempDir::new();
        let service = FakeService::new();
        write(temp.path(), service.port, 1, "of a killed service");
        assert_eq!(find(&Config::load(temp.path()).unwrap()), Found::NoFile);
        let (supervisor, mut worker) = worker(temp.path());
        worker.start();
        worker.check(&|| {});
        assert_eq!(supervisor.info().state, State::Starting, "the file may still come");
        worker.waiting = Some(Instant::now());
        worker.check(&|| {});
        let info = supervisor.info();
        assert_eq!(info.state, State::Down);
        assert!(info.problem.unwrap().starts_with("The companion service did not get ready in time."));
    }

    #[test]
    fn a_service_that_was_only_closing_at_the_start_is_replaced() {
        let temp = TempDir::new();
        let closing = FakeService::new();
        write(temp.path(), closing.port, 1, "");
        fs::remove_file(temp.path().join("memory/service.json")).unwrap(); // the first thing that goes
        python_in(temp.path(), "service", "where.exe");
        let (supervisor, mut worker) = worker(temp.path());
        worker.start();
        worker.check(&|| {});
        assert!(worker.service.is_none(), "not beside one that still answers");

        drop(closing);
        worker.check(&|| {});
        assert!(worker.service.is_some() && worker.waiting.is_some());
        assert_eq!((supervisor.info().state, supervisor.info().problem), (State::Starting, None));
        wait_for_end(&mut worker.service);
    }

    #[test]
    fn a_service_that_cannot_be_started_is_tried_once() {
        let temp = TempDir::new();
        let closing = FakeService::new();
        write(temp.path(), closing.port, 1, "");
        python_in(temp.path(), "service", "where.exe");
        fs::write(temp.path().join("logs"), "a file where the folder should be").unwrap();
        let (supervisor, mut worker) = worker(temp.path());
        worker.start();
        drop(closing);
        worker.check(&|| {});
        assert!(worker.service.is_none() && worker.waiting.is_none());
        let info = supervisor.info();
        assert_eq!(info.state, State::Down);
        assert!(info.problem.unwrap().starts_with("The companion service could not be started: "));
    }

    #[test]
    fn a_problem_with_the_folder_or_the_config_is_shown() {
        let (supervisor, mut nowhere) = Supervisor::new(Err("Neuro's folder was not found.".to_owned()), true);
        nowhere.start();
        nowhere.check(&|| {});
        let info = supervisor.info();
        assert_eq!((info.state, info.problem.as_deref()), (State::Down, Some("Neuro's folder was not found.")));
        assert_eq!(nowhere.restart_service(&|| {}).unwrap_err(), "Neuro's folder was not found.");

        let temp = TempDir::new();
        fs::write(temp.path().join("config.toml"), "[service\n").unwrap();
        let (supervisor, mut damaged) = worker(temp.path());
        damaged.start();
        damaged.check(&|| {});
        assert!(supervisor.info().problem.unwrap().starts_with("config.toml is damaged in line 1"));
    }

    #[test]
    fn after_the_end_requests_are_refused_and_nothing_hangs() {
        let temp = TempDir::new();
        let service = FakeService::new();
        write(temp.path(), service.port, service.port, "secret");
        let (supervisor, worker) = worker(temp.path());
        worker.spawn(|| {});
        supervisor.quit();
        assert!(supervisor.is_quitting());
        assert_eq!(supervisor.restart(Part::Service).unwrap_err(), "Neuro is closing.");
        supervisor.end_session();
    }

    /// `root` gets an environment for `part` whose Python is another program: one that fails at once, or that ends well.
    fn python_in(root: &Path, part: &str, program: &str) {
        let folder = root.join(part).join(r".venv\Scripts");
        fs::create_dir_all(&folder).unwrap();
        fs::copy(Path::new(r"C:\Windows\System32").join(program), folder.join("python.exe")).unwrap();
    }

    fn wait_for_end(process: &mut Option<Background>) {
        let until = Instant::now() + Duration::from_secs(20);
        while process.as_mut().unwrap().running() {
            assert!(Instant::now() < until, "it does not end");
            thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn what_crashes_is_started_again_later_each_time_and_in_the_end_not_any_more() {
        let (mut revival, start) = (Revival::default(), Instant::now());
        let mut now = start;
        for pause in REVIVE_AFTER {
            assert!(revival.plan(now).contains("started again soon"));
            assert!(!revival.is_due(now + pause - Duration::from_millis(1)));
            now += pause;
            assert!(revival.is_due(now));
            assert!(!revival.is_due(now + REVIVE_WINDOW), "once");
        }
        assert!(now - start < REVIVE_WINDOW, "or it would never end");
        assert!(revival.plan(now).contains("stays off"));
        assert!(!revival.is_due(now + REVIVE_WINDOW));
        now += REVIVE_WINDOW; // it was started by hand, and ran for long
        assert!(revival.plan(now).contains("started again soon"));
        assert!(revival.is_due(now + REVIVE_AFTER[0]));
    }

    #[test]
    fn a_crashed_service_is_started_again() {
        let temp = TempDir::new();
        write(temp.path(), 1, 1, "of the crashed one");
        python_in(temp.path(), "service", "where.exe"); // it does not know what `-m` is
        let (supervisor, mut worker) = worker(temp.path());
        worker.start();
        wait_for_end(&mut worker.service);
        worker.check(&|| {});
        let info = supervisor.info();
        assert_eq!((info.state, info.service_started_by_app), (State::Down, false));
        let problem = info.problem.unwrap();
        assert!(problem.starts_with("The companion service did not start. See ") && problem.ends_with("started again soon."), "{problem}");
        let log = fs::read_to_string(temp.path().join("logs/service.log")).unwrap();
        assert!(log.lines().last().unwrap().ends_with(" ended with exit code 1 (0x00000001)"), "{log}");

        worker.service_revival.due = Some(Instant::now());
        worker.check(&|| {});
        assert!(worker.waiting.is_some() && worker.service_revival.starts.len() == 1);
        wait_for_end(&mut worker.service);
        assert!(worker.restart_service(&|| {}).is_ok());
        assert!(worker.service_revival.starts.is_empty(), "the user begins anew");
    }

    #[test]
    fn a_crashed_bot_is_started_again_but_not_one_that_was_stopped() {
        let temp = TempDir::new();
        let service = FakeService::new();
        write(temp.path(), service.port, service.port, "secret");
        python_in(temp.path(), "discord_bot", "where.exe");
        let (supervisor, mut worker) = Supervisor::new(Ok(temp.path().to_owned()), true);
        worker.start();
        worker.check(&|| {});
        wait_for_end(&mut worker.bot);
        worker.check(&|| {});
        let problem = supervisor.info().problem.unwrap();
        assert!(problem.starts_with("The Discord bot stopped (exit code 1). See ") && problem.ends_with("started again soon."), "{problem}");
        worker.check(&|| {});
        assert!(worker.bot.is_none(), "not at once");

        worker.bot_revival.due = Some(Instant::now());
        python_in(temp.path(), "discord_bot", "cmd.exe"); // it has nothing to read, and ends well
        worker.check(&|| {});
        assert_eq!((supervisor.info().bot_running, supervisor.info().problem), (true, None));
        wait_for_end(&mut worker.bot);
        worker.check(&|| {});
        assert!(worker.bot.is_none() && worker.bot_revival.due.is_none());
        assert_eq!(supervisor.info().problem, None);
    }

    #[test]
    fn what_the_page_gets() {
        let info = ServiceInfo { state: State::Up, port: 8903, token: "secret".into(), ..Default::default() };
        let json = serde_json::to_value(&info).unwrap();
        assert_eq!((&json["state"], &json["token"], &json["problem"]), (&"up".into(), &"secret".into(), &().into()));
        assert!(!format!("{info:?}").contains("secret"));
    }
}
