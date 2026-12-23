//! The production side of in-place adoption: the source install's own
//! `scripts/corsia` stops and starts its service, launchd and the loopback
//! port prove what it did, and the app's bundled backend and Python make the
//! backup. Nothing here reads the CLI's output to decide anything, with one exception: a
//! checkout whose `service.sh`, read before its stop, passes `--wait` to `launchctl bootout`
//! (`PASSES_WAIT`) predates #1746, and its stop's failure line is then fixed text
//! (`BOOTOUT_EXIT_1_LINE`).

use std::{
    collections::BTreeSet,
    ffi::OsString,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

use crate::{
    adoption::{self, ReadyError, RestartLook, StopProcess},
    release_proof, run_service_command,
    service_management::service_label,
    startup_failure::StartupFailure,
    unregister_service, wait_for_service, wait_for_startup, NOT_RUNNING_WINDOW, STARTUP_CAP,
};

/// The source's own drain cap, in seconds; a self-restart it started may drain this long.
const SOURCE_DRAIN_CAP_SECONDS: u64 = 1800;
/// A self-restart request is stuck only once it is older than the longest drain
/// plus a margin for the teardown and boot after it.
const STUCK_AFTER: Duration = Duration::from_secs(SOURCE_DRAIN_CAP_SECONDS + 300);
/// The variables of the app's own environment the CLI is given.
const INHERITED: [&str; 5] = ["HOME", "PATH", "USER", "LANG", "TMPDIR"];
const COUNT_INTERVAL: Duration = Duration::from_secs(1);
const PROOF_TIMEOUT: Duration = Duration::from_secs(15);
/// The argument list of the `launchctl bootout --wait` call in a checkout's `service.sh` older
/// than #1746. macOS 15 rejects `--wait`, so such a stop fails with the job still loaded. Current
/// checkouts do not contain this text (their one `bootout --wait` is a comment, spelled
/// differently), so they never take the app's own bootout. Remove this path when Take over
/// stops accepting source installs whose `service.sh` predates #1746.
const PASSES_WAIT: &str = "\"bootout\", \"--wait\"";
/// The first macOS release whose `launchctl bootout` rejects `--wait`.
const REJECTS_WAIT_FROM: u32 = 15;
/// The line a checkout's stop ends with when its bounded bootout returns exactly 1: launchd
/// rejected the `--wait` and the job is still loaded. It is frozen in every checkout older than
/// #1746, which `PASSES_WAIT` proves the checkout is, so a later rewording cannot affect it. It
/// comes only after the checkout's ownership, port and local-model checks passed and its drain
/// ran, so a refused stop never ends with it (a foreign job, a definition it does not own, a job
/// that does not own the port and a local model that would not stop all refuse before any
/// bootout, with nothing drained). `exit 2` ends differently: the script's own bound ran out on
/// a job that is not letting go, so a second bootout would only wait again.
const BOOTOUT_EXIT_1_LINE: &str = "stop failed (bounded bootout exit 1)";

/// What the source backend's drain counts as running (`turn_core.active_turn_count`).
/// Read only, over `mode=ro` and never immutable: the database is live.
const COUNT_PROGRAM: &str = "import sqlite3, sys; from pathlib import Path; c = sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True, timeout=1); print(c.execute(\"SELECT COUNT(*) FROM active_turns WHERE status='running'\").fetchone()[0])";
const PREFLIGHT_PROGRAM: &str = "import sys; sys.path.insert(0, sys.argv[1]); from infra.adoption_snapshot import preflight_main; sys.exit(preflight_main(sys.argv[2:]))";
const RESTART_PROGRAM: &str = "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from infra.adoption_snapshot import restart_in_flight_age; age = restart_in_flight_age(Path(sys.argv[2])); print('none' if age is None else age)";
const SNAPSHOT_PROGRAM: &str = "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from infra.adoption_snapshot import create_adoption_snapshot; print(create_adoption_snapshot(Path(sys.argv[2])))";
const RESTORE_PROGRAM: &str = "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from infra.adoption_snapshot import restore_adoption_snapshot; restore_adoption_snapshot(Path(sys.argv[2]), Path(sys.argv[3]))";

/// The app's bundled backend and the Python that runs it.
#[derive(Clone, Debug)]
pub struct Bundled {
    pub python: PathBuf,
    pub backend: PathBuf,
    pub packages: PathBuf,
}

impl Bundled {
    pub fn in_resources(resources: &Path) -> Self {
        Self {
            python: resources.join("python314t/bin/python3"),
            backend: resources.join("backend"),
            packages: resources.join("python314t/backend-packages"),
        }
    }
}

pub struct SourceLifecycle {
    source: adoption::SourceInstall,
    bundled: Bundled,
    launchctl: PathBuf,
    env: Vec<(&'static str, OsString)>,
    proof_timeout: Duration,
    bootout_timeout: Duration,
    /// The macOS major version; replaced in tests.
    macos_major: Option<u32>,
    count_interval: Duration,
    /// Reads a process's start time; replaced in tests.
    stop_clock: fn(u32) -> Option<String>,
    /// Whether a listener on the port runs from the directory; replaced in tests.
    listener_runs_from: fn(u16, &Path) -> bool,
}

impl SourceLifecycle {
    pub fn new(source: adoption::SourceInstall, bundled: Bundled) -> Self {
        Self {
            source,
            bundled,
            launchctl: PathBuf::from("/bin/launchctl"),
            env: INHERITED
                .iter()
                .filter_map(|name| std::env::var_os(name).map(|value| (*name, value)))
                .collect(),
            proof_timeout: PROOF_TIMEOUT,
            bootout_timeout: release_proof::BOOTOUT_TIMEOUT,
            macos_major: macos_major(),
            count_interval: COUNT_INTERVAL,
            stop_clock: process_started,
            listener_runs_from: release_proof::listener_runs_from,
        }
    }

    /// The port a source install with no plist serves; see `SourceInstall::plain_port`.
    pub fn plain_port(&self) -> u16 {
        self.source.plain_port()
    }

    fn target() -> String {
        format!(
            "gui/{}/{}",
            unsafe { libc::geteuid() },
            adoption::SOURCE_LABEL
        )
    }

    /// The checkout's CLI, run in the checkout with nothing but the basics.
    fn cli(&self, verb: &str) -> Command {
        let mut command = Command::new(&self.source.cli);
        command
            .arg(verb)
            .env_clear()
            .envs(self.env.iter().map(|(name, value)| (name, value)))
            .current_dir(
                self.source
                    .cli
                    .parent()
                    .and_then(Path::parent)
                    .unwrap_or(Path::new("/")),
            )
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        command
    }

    /// The bundled Python, as the app's own service runs it.
    fn python(&self, program: &str) -> Command {
        let mut command = Command::new(&self.bundled.python);
        command
            .args(["-B", "-c", program])
            .env_clear()
            .envs(self.env.iter().map(|(name, value)| (name, value)))
            .env("CORSIA_WORKSPACE", &self.source.workspace)
            .env("CORSIA_STATE_DIR", &self.source.state)
            .env("PYTHONPATH", &self.bundled.packages)
            .env("PYTHONNOUSERSITE", "1")
            .current_dir(&self.bundled.backend);
        command
    }

    /// Put the state backup back: what the restore said, and whether it worked. One that worked
    /// can still say that it had to copy the whole database.
    fn run_restore(&self, state: &Path, snapshot: &Path) -> Result<(String, Result<(), String>), String> {
        let output = self
            .python(RESTORE_PROGRAM)
            .arg(&self.bundled.backend)
            .arg(state)
            .arg(snapshot)
            .output()
            .map_err(|error| format!("could not restore the state backup: {error}"))?;
        let result = output
            .status
            .success()
            .then_some(())
            .ok_or_else(|| format!("the state restore exited {}", output.status));
        Ok((String::from_utf8_lossy(&output.stderr).trim().to_string(), result))
    }

    /// launchd's own account of the source job: `Some(print output)` while it is loaded.
    fn loaded_job(&self) -> Result<Option<String>, String> {
        let output = Command::new(&self.launchctl)
            .args(["print", &Self::target()])
            .output()
            .map_err(|error| {
                log::warn!("could not check the existing install: {error}");
                "CORSIA couldn’t check whether the existing install is running".to_string()
            })?;
        Ok(output
            .status
            .success()
            .then(|| String::from_utf8_lossy(&output.stdout).into_owned()))
    }

    /// The checkout's stop passes `--wait` to `launchctl bootout` and this macOS rejects it.
    fn stop_rejected_by_macos(&self) -> bool {
        let script = self
            .source
            .cli
            .parent()
            .map(|scripts| scripts.join("corsia.d/service.sh"));
        self.macos_major.is_some_and(|major| major >= REJECTS_WAIT_FROM)
            && script
                .and_then(|path| std::fs::read_to_string(path).ok())
                .is_some_and(|text| text.contains(PASSES_WAIT))
    }

    /// Asks launchd to unload the source job, plainly: macOS 15 rejects `--wait`, which a
    /// checkout older than the bootout fix still passes. Its status is a report; `released`
    /// decides whether the job let go.
    fn bootout(&self) {
        if let Err(error) = release_proof::launchctl_bootout(&self.launchctl, &Self::target()) {
            log::warn!("could not ask launchd to stop the existing install: {error}");
        }
    }

    fn wait_until(&self, timeout: Duration, mut done: impl FnMut() -> bool) -> bool {
        let deadline = Instant::now() + timeout;
        while !done() {
            if Instant::now() >= deadline {
                return false;
            }
            thread::sleep(Duration::from_millis(50));
        }
        true
    }

    fn is_down(&self) -> Result<(), String> {
        if self.loaded_job()?.is_some() {
            return Err("launchd still lists the existing install".into());
        }
        if let Some(port) = self.source.port {
            if !release_proof::port_refuses(port) {
                return Err(format!("port {port} still accepts connections"));
            }
        }
        Ok(())
    }

    /// Proof that the source holds nothing adoption touches: launchd and the port say it is
    /// down, the process launchd ran before the stop is gone, and the database opens exclusively.
    /// A plain install has no job or process id to prove gone, and the database check alone
    /// passes while its backend holds an idle connection, so no listener on its port may still
    /// run from its backend folder.
    fn released(&self, pid: Option<u32>) -> Result<(), String> {
        let database = self.source.state.join("corsia.db");
        let port = self.plain_port();
        let let_go = || -> Result<(), String> {
            if self.source.plist.is_some() {
                self.is_down()?;
            } else if (self.listener_runs_from)(port, &self.source.working_directory) {
                return Err(format!("port {port} still accepts connections"));
            }
            if let Some(pid) = pid.filter(|pid| !release_proof::pid_is_gone(*pid)) {
                return Err(format!("process {pid} is still running"));
            }
            release_proof::database_released(&self.bundled.python, &database)
        };
        let mut last = String::new();
        if self.wait_until(self.proof_timeout, || match let_go() {
            Ok(()) => true,
            Err(error) => {
                last = error;
                false
            }
        }) {
            Ok(())
        } else {
            Err(last)
        }
    }

    /// Running turns, read-only; `None` when it cannot be read, which the
    /// window shows as no count and never as zero.
    fn running_turns(&self) -> Option<u32> {
        let output = self
            .python(COUNT_PROGRAM)
            .arg(self.source.state.join("corsia.db"))
            .output()
            .inspect_err(|error| log::warn!("could not count running work: {error}"))
            .ok()?;
        if !output.status.success() {
            log::warn!("could not count running work: exited {}", output.status);
            return None;
        }
        String::from_utf8_lossy(&output.stdout).trim().parse().ok()
    }

    /// A path as the person sees it: the home folder written `~`.
    fn shown(&self, path: &Path) -> String {
        let home = self
            .env
            .iter()
            .find(|(name, _)| *name == "HOME")
            .map(|(_, value)| PathBuf::from(value));
        match home.and_then(|home| path.strip_prefix(&home).ok().map(Path::to_path_buf)) {
            Some(rest) if rest.as_os_str().is_empty() => "~".into(),
            Some(rest) => format!("~/{}", rest.display()),
            None => path.display().to_string(),
        }
    }

    /// The checkout a backend folder belongs to (`<checkout>/backend`).
    fn checkout_of<'a>(&self, backend: &'a Path) -> &'a Path {
        match (backend.file_name(), backend.parent()) {
            (Some(name), Some(parent)) if name == "backend" => parent,
            _ => backend,
        }
    }

    /// `<checkout>/scripts/corsia restart`, then the source answers again. The
    /// source's own script decides what a restart means; this only proves it.
    pub fn restart_existing(&mut self) -> Result<(), String> {
        let status = self
            .cli("restart")
            .status()
            .map_err(|error| format!("could not restart the existing install: {error}"))?;
        if !status.success() {
            return Err(format!("`corsia restart` exited {status}"));
        }
        self.wait_for_source()
    }

    /// The source writes no launcher refusals, so no log is searched; the
    /// existing install is named by the failure's kind alone.
    fn wait_for_source(&self) -> Result<(), String> {
        let Some(port) = self.source.port else {
            return Ok(());
        };
        wait_for_startup(
            port,
            None,
            || {
                Ok(self
                    .loaded_job()?
                    .and_then(|job| release_proof::pid_from_launchctl_print(&job)))
            },
            NOT_RUNNING_WINDOW,
            STARTUP_CAP,
            None,
        )
        .map_err(|failure| match failure {
            StartupFailure::TimedOut { .. } => {
                "the existing install did not answer after it was started".into()
            }
            StartupFailure::Restarted => "the existing install restarted while it was starting".into(),
            StartupFailure::Exited { .. } => "the existing install stopped while it was starting".into(),
            StartupFailure::DataTooOld(refused) => refused.message,
            StartupFailure::PidUnreadable(error) => error,
        })
    }

    fn start_cli(&self) -> Result<(), String> {
        let status = self
            .cli("start")
            .status()
            .map_err(|error| format!("could not start the existing install: {error}"))?;
        status
            .success()
            .then_some(())
            .ok_or_else(|| format!("`corsia start` exited {status}"))
    }
}

/// The backend's answer to the restart look: `none`, or the age in seconds of
/// the youngest in-flight request.
fn classify_restart(answer: &str) -> RestartLook {
    if answer == "none" {
        return RestartLook::Settled;
    }
    match answer.parse::<f64>() {
        Ok(age) if age.is_finite() && age > STUCK_AFTER.as_secs_f64() => RestartLook::Stuck,
        Ok(age) if age.is_finite() => RestartLook::Young,
        _ => {
            log::warn!("could not read the age of a restart request");
            RestartLook::Unknown
        }
    }
}

/// When the kernel says a process started, as `seconds.microseconds`; `None`
/// when no such process exists. A pid alone can be reused, the pair cannot.
fn process_started(pid: u32) -> Option<String> {
    let mut info: libc::proc_bsdinfo = unsafe { std::mem::zeroed() };
    let size = std::mem::size_of::<libc::proc_bsdinfo>() as libc::c_int;
    let written = unsafe {
        libc::proc_pidinfo(
            pid as libc::c_int,
            libc::PROC_PIDTBSDINFO,
            0,
            std::ptr::addr_of_mut!(info).cast(),
            size,
        )
    };
    (written == size).then(|| format!("{}.{:06}", info.pbi_start_tvsec, info.pbi_start_tvusec))
}

/// The macOS major version, or `None` when the system will not say.
fn macos_major() -> Option<u32> {
    let name = std::ffi::CString::new("kern.osproductversion").ok()?;
    let mut buffer = [0_u8; 32];
    let mut size = buffer.len();
    let status = unsafe {
        libc::sysctlbyname(
            name.as_ptr(),
            buffer.as_mut_ptr().cast(),
            &mut size,
            std::ptr::null_mut(),
            0,
        )
    };
    if status != 0 {
        return None;
    }
    String::from_utf8_lossy(&buffer[..size.min(buffer.len())])
        .trim_end_matches('\0')
        .split('.')
        .next()?
        .parse()
        .ok()
}

/// A fresh, private file for one `corsia stop`'s output.
fn stop_record() -> Option<(std::fs::File, PathBuf)> {
    use std::os::unix::fs::OpenOptionsExt;
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_nanos());
    let path = std::env::temp_dir().join(format!(
        "corsia-adopt-stop-{}-{nanos}.log",
        std::process::id()
    ));
    std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&path)
        .ok()
        .map(|file| (file, path))
}

/// The last line the checkout's CLI wrote, without its colour codes and marker glyph: its own
/// words for why it refused. Shown to the person; only `BOOTOUT_EXIT_1_LINE` is matched.
fn refusal_line(path: &Path) -> Option<String> {
    use std::io::{Read, Seek, SeekFrom};
    let mut file = std::fs::File::open(path).ok()?;
    let length = file.metadata().ok()?.len();
    file.seek(SeekFrom::Start(length.saturating_sub(4096)))
        .ok()?;
    let mut tail = Vec::new();
    file.read_to_end(&mut tail).ok()?;
    let text = String::from_utf8_lossy(&tail);
    let mut plain = String::new();
    let mut characters = text.chars().peekable();
    while let Some(character) = characters.next() {
        if character == '\u{1b}' {
            // An ANSI escape: `ESC [ ... <letter>`.
            for next in characters.by_ref() {
                if next.is_ascii_alphabetic() {
                    break;
                }
            }
        } else {
            plain.push(character);
        }
    }
    let line = plain
        .lines()
        .map(|line| {
            line.trim_start_matches(|c: char| !c.is_alphanumeric())
                .trim()
        })
        .rfind(|line| !line.is_empty())?;
    Some(line.chars().take(400).collect())
}

/// The `CORSIA_SERVICE_GENERATION => <value>` line of `launchctl print`.
fn printed_generation(printed: &str) -> Option<&str> {
    printed
        .lines()
        .find_map(|line| line.trim().strip_prefix("CORSIA_SERVICE_GENERATION => "))
}

/// The `working directory = ` line of `launchctl print`, used only to name the folder in the refusal.
fn printed_working_directory(printed: &str) -> Option<&str> {
    printed
        .lines()
        .find_map(|line| line.trim().strip_prefix("working directory = "))
}

impl adoption::Lifecycle for SourceLifecycle {
    fn check_ready(
        &mut self,
        state: &Path,
        variable_names: &BTreeSet<String>,
    ) -> Result<(), ReadyError> {
        if self.source.plist.is_some() {
            let Some(printed) = self.loaded_job().map_err(ReadyError::Failed)? else {
                // An unloaded job may be in the middle of its own restart.
                return Err(match self.look_for_restart(state) {
                    RestartLook::Young | RestartLook::Stuck => ReadyError::Restarting,
                    RestartLook::Settled => ReadyError::NotRunning,
                    RestartLook::Unknown => ReadyError::Failed(
                        "could not tell whether the existing install is restarting".into(),
                    ),
                });
            };
            // Match the checkout's loaded-definition rule before asking it to stop.
            let running = printed_working_directory(&printed);
            let proven = matches!(
                (self.source.generation.as_deref(), printed_generation(&printed)),
                (Some(expected), Some(loaded)) if expected == loaded
            );
            let older_settings = matches!(
                (self.source.generation.as_deref(), printed_generation(&printed)),
                (Some(expected), Some(loaded)) if expected != loaded
            ) && running.map(Path::new)
                == Some(self.source.working_directory.as_path());
            if older_settings {
                return Err(ReadyError::OlderSettings);
            }
            if !proven {
                return Err(ReadyError::WrongFolder {
                    running: running
                        .map(|directory| self.shown(self.checkout_of(Path::new(directory)))),
                    checkout: self.shown(self.checkout_of(&self.source.working_directory)),
                });
            }
        }
        let output = self
            .python(PREFLIGHT_PROGRAM)
            .arg(&self.bundled.backend)
            .arg(state)
            .args(variable_names)
            .output()
            .map_err(|error| {
                ReadyError::Failed(format!("could not check the existing install: {error}"))
            })?;
        match output.status.code() {
            Some(0) => Ok(()),
            // Exit 4: the source is partway through restarting itself.
            Some(4) => Err(ReadyError::Restarting),
            // Exit 5: the data is from a newer schema than the bundled backend opens (the
            // backend owns the version, so the app holds no copy of it).
            Some(5) => Err(ReadyError::Failed(
                "adoption refused before changes: your data is newer than this app".into(),
            )),
            // Exit 6 carries the backend's words and the release that still upgrades the data.
            Some(6) => Err(serde_json::from_slice(&output.stderr).map_or_else(
                |error| ReadyError::Failed(format!("could not read why the existing data was refused: {error}")),
                ReadyError::DataTooOld,
            )),
            // Exit 3 carries a refusal written to be shown: names and byte counts only.
            Some(3) => Err(ReadyError::Refused(
                String::from_utf8_lossy(&output.stderr).trim().to_string(),
            )),
            _ => Err(ReadyError::Failed(format!(
                "could not check the existing install: exited {}",
                output.status
            ))),
        }
    }

    fn look_for_restart(&mut self, state: &Path) -> RestartLook {
        let output = match self
            .python(RESTART_PROGRAM)
            .arg(&self.bundled.backend)
            .arg(state)
            .output()
        {
            Ok(output) if output.status.success() => output,
            Ok(output) => {
                log::warn!("could not look for a restart: exited {}", output.status);
                return RestartLook::Unknown;
            }
            Err(error) => {
                log::warn!("could not look for a restart: {error}");
                return RestartLook::Unknown;
            }
        };
        classify_restart(String::from_utf8_lossy(&output.stdout).trim())
    }

    fn stop_old(
        &mut self,
        progress: &mut dyn FnMut(Option<u32>),
        spawned: &mut dyn FnMut(StopProcess) -> Result<(), String>,
    ) -> Result<(), String> {
        // The stop's output goes to a file, never a pipe: a pipe closed by an app that quit
        // would kill the stop mid-drain. It is read only after the stop has failed, to show
        // the checkout's own refusal; only `BOOTOUT_EXIT_1_LINE` is looked for in it.
        let record = stop_record();
        // Read before the stop: whether the checkout's stop passes `--wait`, which macOS 15 rejects.
        let rejected_wait = self.stop_rejected_by_macos();
        // The process launchd runs for the source, read before the stop so a failed stop can
        // still be judged by whether that process let go.
        let source_pid = if self.source.plist.is_some() {
            self.loaded_job().ok().flatten()
                .and_then(|print| release_proof::pid_from_launchctl_print(&print))
        } else {
            None
        };
        let mut command = self.cli("stop");
        if let Some((file, _)) = &record {
            if let Ok(file) = file.try_clone() {
                command.stdout(Stdio::from(file));
            }
        }
        let mut child = command
            .spawn()
            .map_err(|error| format!("could not stop the existing install: {error}"))?;
        // Recorded as soon as it exists, so a Force Quit leaves the journal naming it. A
        // running stop that cannot be named (its start time unreadable, or the journal write
        // failing) is still never killed: it is let to finish and the switch is then undone,
        // because a Force Quit now could not be recovered from.
        let mut unrecorded = None::<String>;
        match (self.stop_clock)(child.id()) {
            Some(started) => {
                let stop = StopProcess {
                    pid: child.id(),
                    started,
                };
                if let Err(error) = spawned(stop) {
                    unrecorded = Some(format!("the journal could not name it: {error}"));
                }
            }
            None => match child.try_wait() {
                // Already gone: there is nothing left to wait for, so nothing to name.
                Ok(Some(_)) => {}
                _ => unrecorded = Some("its start time could not be read".into()),
            },
        }
        let mut counted = None::<Instant>;
        let status = loop {
            if let Some(status) = child.try_wait().map_err(|error| {
                format!("could not wait for the existing install to stop: {error}")
            })? {
                break status;
            }
            if counted.map_or(true, |at| at.elapsed() >= self.count_interval) {
                progress(self.running_turns());
                counted = Some(Instant::now());
            }
            thread::sleep(Duration::from_millis(50));
        };
        let refusal = record.and_then(|(_, path)| {
            let line = refusal_line(&path);
            let _ = std::fs::remove_file(&path);
            line
        });
        // An exit status is a report, not proof. Whatever it says, the stop counts only once
        // the install has let go of everything adoption touches next: launchd and the port,
        // the process launchd ran, and the database. The source's bootout can report a failure
        // after launchd has already torn the job down (`bounded bootout exit 2`).
        if self.source.plist.is_none() {
            if !status.success() {
                return Err(match refusal {
                    Some(line) => format!("`corsia stop` exited {status}: {line}"),
                    None => format!("`corsia stop` exited {status}"),
                });
            }
            if let Some(why) = unrecorded {
                return Err(format!("the stop could not be recorded ({why}), so the switch is being undone"));
            }
            return self.released(None);
        }
        // A checkout older than #1746 stops its job with `launchctl bootout --wait`, which macOS
        // 15 rejects, so its failed stop leaves a drained job loaded. The app then unloads the
        // job itself, but only when the stop ended with its exit 1 bootout line (a refusal ends
        // differently and never boots out, and `exit 2` is a job that is not letting go) and
        // launchd reports a readable process id for the loaded job, so the process-exit proof in
        // `released` has a process to check. A plain bootout returns at once, and launchd keeps
        // the job listed until its process has exited, so the app waits, up to the job's own exit
        // bound, for it to be unlisted. The checks below still decide whether it stopped.
        let bootout_exit_1 = refusal
            .as_deref()
            .is_some_and(|line| line.contains(BOOTOUT_EXIT_1_LINE));
        if !status.success()
            && rejected_wait
            && bootout_exit_1
            && self
                .loaded_job()
                .ok()
                .flatten()
                .and_then(|job| release_proof::pid_from_launchctl_print(&job))
                .is_some()
        {
            self.bootout();
            self.wait_until(self.bootout_timeout, || !matches!(self.loaded_job(), Ok(Some(_))));
        }
        let let_go = self.released(source_pid);
        if !status.success() {
            match &let_go {
                Ok(()) => log::warn!(
                    "`corsia stop` exited {status} but the existing install has let go: {}",
                    refusal.as_deref().unwrap_or("no output")
                ),
                Err(why) => {
                    log::warn!("`corsia stop` exited {status} and the install has not let go: {why}");
                    return Err(match refusal {
                        Some(line) => format!("`corsia stop` exited {status}: {line}"),
                        None => format!("`corsia stop` exited {status}"),
                    });
                }
            }
        }
        if let Some(why) = unrecorded {
            log::warn!("the stop process could not be recorded: {why}");
            return Err(format!(
                "the stop could not be recorded ({why}), so the switch is being undone"
            ));
        }
        let_go
    }

    fn stop_is_running(&mut self, stop: &StopProcess) -> bool {
        process_started(stop.pid).as_deref() == Some(stop.started.as_str())
    }

    fn old_is_down(&mut self) -> Result<(), String> {
        if self.source.plist.is_none() {
            return Ok(());
        }
        self.is_down()
            .map_err(|error| format!("the existing install is running again: {error}"))
    }

    fn backup(&mut self, state: &Path) -> Result<PathBuf, String> {
        let output = self
            .python(SNAPSHOT_PROGRAM)
            .arg(&self.bundled.backend)
            .arg(state)
            .output()
            .map_err(|error| format!("could not start the state backup: {error}"))?;
        if !output.status.success() {
            return Err(format!("the state backup exited {}", output.status));
        }
        let snapshot = String::from_utf8(output.stdout)
            .map_err(|_| "the state backup returned a non-UTF-8 path")?;
        let snapshot = PathBuf::from(snapshot.trim());
        if !snapshot.is_dir() {
            return Err("the state backup did not create a snapshot".into());
        }
        Ok(snapshot)
    }

    fn start_new(&mut self, _state: &Path, port: u16, app_dir: &Path) -> Result<(), String> {
        let since = std::time::SystemTime::now();
        run_service_command("register")?;
        wait_for_service(port, app_dir)?;
        release_proof::replaced_since(
            &format!("gui/{}/{}", unsafe { libc::geteuid() }, service_label()),
            since,
        )
    }

    fn stop_new(&mut self, state: &Path, port: u16) -> Result<(), String> {
        let pid = release_proof::launchd_pid(&format!(
            "gui/{}/{}",
            unsafe { libc::geteuid() },
            service_label()
        ));
        unregister_service()?;
        release_proof::prove_released(pid, port, &self.bundled.python, &state.join("corsia.db"))
    }

    fn restore_backup(&mut self, state: &Path, snapshot: &Path) -> Result<(), String> {
        let (said, result) = self.run_restore(state, snapshot)?;
        if !said.is_empty() {
            log::warn!("the state restore said: {said}");
        }
        result
    }

    /// `corsia start` is a no-op for a job that is already loaded, so this also
    /// holds when the install never stopped. Done is the backend answering.
    fn start_old(&mut self) -> Result<(), String> {
        self.start_cli()?;
        self.wait_for_source()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{adoption::Lifecycle, startup_failure::{DataTooOld, Release}};
    use std::{
        fs,
        io::{Read, Write},
        net::TcpListener,
        os::unix::fs::PermissionsExt,
    };

    /// A temp home holding a fake checkout CLI, a fake `launchctl` and a fake
    /// bundled Python, none of which touches the real machine.
    struct Home {
        root: tempfile::TempDir,
        lifecycle: SourceLifecycle,
    }

    fn script(path: &Path, body: &str) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, format!("#!/bin/sh\n{body}\n")).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
    }

    /// A port that is free now, from below the range the kernel hands out for `bind(0)`, so
    /// no other test that binds port 0 can be given the same number while this one waits to use it.
    fn free_port() -> u16 {
        static NEXT: std::sync::atomic::AtomicU16 = std::sync::atomic::AtomicU16::new(41_000);
        loop {
            let port = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            assert!(port < 49_000, "ran out of test ports");
            if TcpListener::bind(("127.0.0.1", port)).is_ok() {
                return port;
            }
        }
    }

    /// `loaded` exists while the fake job is loaded; the CLI creates and removes it.
    fn home(stop: &str, start: &str, python: &str) -> Home {
        let root = tempfile::Builder::new()
            .prefix("corsia-source-lifecycle-")
            .tempdir_in("/private/tmp")
            .unwrap();
        let base = root.path();
        let loaded = base.join("loaded");
        let counts = base.join("counts");
        let counts = counts.to_str().unwrap();
        script(
            &base.join("checkout/scripts/corsia"),
            &format!(
                "case \"$1\" in stop) {stop};; start) {start};; esac",
                stop = stop
                    .replace("LOADED", loaded.to_str().unwrap())
                    .replace("COUNTS", counts),
                start = start.replace("LOADED", loaded.to_str().unwrap()),
            ),
        );
        // The process the fake job ran has exited, as a stopped service's has.
        fake_launchctl(base, gone_pid());
        script(
            &base.join("resources/python314t/bin/python3"),
            &python.replace("COUNTS", counts),
        );
        fs::create_dir_all(base.join("resources/backend")).unwrap();
        fs::create_dir_all(base.join("checkout/scripts/corsia.d")).unwrap();
        fs::write(base.join("checkout/scripts/corsia.d/service.sh"), OLD_SERVICE_SH).unwrap();
        let source = adoption::SourceInstall {
            plist: Some(base.join("com.corsia.prod.plist")),
            state: base.join("state"),
            workspace: base.join("work"),
            port: Some(free_port()),
            cli: base.join("checkout/scripts/corsia"),
            working_directory: base.join("checkout/backend"),
            generation: Some("gen-1".into()),
            env_file: base.join(".env"),
            plist_variable_names: vec![],
        };
        let mut lifecycle =
            SourceLifecycle::new(source, Bundled::in_resources(&base.join("resources")));
        lifecycle.launchctl = base.join("launchctl");
        lifecycle.env = vec![("HOME", base.into()), ("PATH", "/usr/bin:/bin".into())];
        lifecycle.proof_timeout = Duration::from_millis(300);
        lifecycle.bootout_timeout = Duration::from_millis(300);
        lifecycle.macos_major = Some(15);
        lifecycle.count_interval = Duration::from_millis(30);
        lifecycle.listener_runs_from = |_, _| false;
        fs::write(&loaded, "").unwrap();
        Home { root, lifecycle }
    }

    /// A launchctl that lists the source job, run by `pid`, while `loaded` exists.
    fn fake_launchctl(base: &Path, pid: u32) {
        script(
            &base.join("launchctl"),
            &format!(
                "[ -e '{loaded}' ] || exit 113\necho 'working directory = {wd}'\necho 'CORSIA_SERVICE_GENERATION => gen-1'\necho 'pid = {pid}'",
                loaded = base.join("loaded").display(),
                wd = base.join("checkout/backend").display(),
            ),
        );
    }

    /// A launchctl like `fake_launchctl` (its process has exited) that also runs `bootout` for
    /// the `bootout` verb, after recording that call's arguments in `bootouts`. Once `PRINTS`
    /// exists it counts the `print` calls after it and unlists the job on the twelfth, as a
    /// job launchd is still tearing down does.
    fn fake_launchctl_with_bootout(base: &Path, bootout: &str) {
        script(
            &base.join("launchctl"),
            &format!(
                "case \"$1\" in bootout) echo \"$@\" >> '{bootouts}'; {bootout}; exit $?;; esac\nif [ -e '{prints}' ]; then n=$(($(cat '{prints}') + 1)); echo $n > '{prints}'; [ $n -lt 12 ] || rm -f '{loaded}'; fi\n[ -e '{loaded}' ] || exit 113\necho 'working directory = {wd}'\necho 'CORSIA_SERVICE_GENERATION => gen-1'\necho 'pid = {pid}'",
                bootouts = base.join("bootouts").display(),
                prints = base.join("prints").display(),
                bootout = bootout
                    .replace("LOADED", base.join("loaded").to_str().unwrap())
                    .replace("PRINTS", base.join("prints").to_str().unwrap()),
                loaded = base.join("loaded").display(),
                wd = base.join("checkout/backend").display(),
                pid = gone_pid(),
            ),
        );
    }

    /// The `launchctl bootout --wait` call as `scripts/corsia.d/service.sh` has it in a checkout
    /// older than #1746.
    const OLD_SERVICE_SH: &str = "completed = subprocess.run(\n    [\"launchctl\", \"bootout\", \"--wait\", sys.argv[1]],\n";
    /// What a current checkout has: the words only in a comment.
    const CURRENT_SERVICE_SH: &str = "# macOS 15 rejects `bootout --wait` as an unrecognized target, so plain bootout\n";

    #[test]
    fn what_the_restore_says_is_kept_whether_or_not_it_worked() {
        for (script, said, worked) in [
            ("echo 'copying pages' >&2; exit 0", "copying pages", true),
            ("echo 'copying pages' >&2; exit 1", "copying pages", false),
            ("exit 0", "", true),
        ] {
            let home = home("", "", script);
            let state = home.root.path().join("state");
            let (heard, result) = home.lifecycle.run_restore(&state, &state.join("backups/adopt-1")).unwrap();
            assert_eq!(heard, said);
            assert_eq!(result.is_ok(), worked, "{result:?}");
        }
    }

    /// A stop that ends as `fail` in scripts/corsia does: a coloured, marked line on stdout.
    fn stop_ending(line: &str) -> String {
        format!("printf '  \\033[0;31m\u{274c} {line}\\033[0m\\n'; exit 1")
    }

    /// An old checkout's stop whose `bootout --wait` failed fast: the line `stop_old` looks for.
    fn old_stop_failed() -> String {
        stop_ending("com.corsia.prod stop failed (bounded bootout exit 1)")
    }

    /// Makes the home's checkout a current one.
    fn current_checkout(home: &Home) {
        fs::write(
            home.root.path().join("checkout/scripts/corsia.d/service.sh"),
            CURRENT_SERVICE_SH,
        )
        .unwrap();
    }

    /// A launchctl that lists the source job without a readable process id (`pid = ?`) and
    /// records any `bootout` call, which succeeds.
    fn fake_launchctl_unreadable_pid(base: &Path) {
        script(
            &base.join("launchctl"),
            &format!(
                "case \"$1\" in bootout) echo \"$@\" >> '{bootouts}'; rm -f '{loaded}'; exit 0;; esac\n[ -e '{loaded}' ] || exit 113\necho 'working directory = {wd}'\necho 'CORSIA_SERVICE_GENERATION => gen-1'\necho 'pid = ?'",
                bootouts = base.join("bootouts").display(),
                loaded = base.join("loaded").display(),
                wd = base.join("checkout/backend").display(),
            ),
        );
    }

    /// What the app asked launchd to boot out, one call per line.
    fn bootouts(home: &Home) -> String {
        fs::read_to_string(home.root.path().join("bootouts")).unwrap_or_default()
    }

    /// The id of a process that has exited and been reaped.
    fn gone_pid() -> u32 {
        let mut exited = std::process::Command::new("/usr/bin/true").spawn().unwrap();
        let pid = exited.id();
        exited.wait().unwrap();
        pid
    }

    fn quiet(_: Option<u32>) {}

    /// Listens on a port of its own and points the source at it. Binding the port `home` picked
    /// can fail: a child another test is spawning may still hold the listener that found it free.
    fn listen_as_source(home: &mut Home) -> TcpListener {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        home.lifecycle.source.port = Some(listener.local_addr().unwrap().port());
        listener
    }

    /// Answers every request on the listener with a 200 until the thread is dropped with the process.
    fn serve_health(listener: TcpListener) {
        thread::spawn(move || {
            for stream in listener.incoming() {
                let Ok(mut stream) = stream else { return };
                let mut request = [0_u8; 512];
                let _ = stream.read(&mut request);
                let _ = stream.write_all(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok");
            }
        });
    }

    #[test]
    fn unmanaged_stop_uses_checkout_cli_result_without_launchd_or_port() {
        for (stop, expected) in [("exit 0", true), ("exit 9", false)] {
            let mut home = home(stop, "exit 0", "exit 0");
            home.lifecycle.source.plist = None;
            home.lifecycle.source.port = None;
            home.lifecycle.source.generation = None;
            home.lifecycle.launchctl = home.root.path().join("missing-launchctl");
            home.lifecycle.stop_clock = |_| Some("test-start".into());
            let state = home.lifecycle.source.state.clone();
            assert!(home.lifecycle.check_ready(&state, &BTreeSet::new()).is_ok());
            assert_eq!(home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).is_ok(), expected);
        }
    }

    #[test]
    fn a_plain_install_whose_backend_still_serves_is_not_released_whatever_the_database_says() {
        use std::sync::atomic::{AtomicU32, Ordering};
        static ASKED: AtomicU32 = AtomicU32::new(0);
        let mut home = home("exit 0", "exit 0", "exit 0");
        home.lifecycle.source.plist = None;
        home.lifecycle.source.port = None;
        home.lifecycle.source.generation = None;
        home.lifecycle.stop_clock = |_| Some("test-start".into());
        // The backend still listens on the script's default port, from the checkout's backend
        // folder, while its database opens (an idle connection does not hold the lock).
        home.lifecycle.listener_runs_from = |port, directory| {
            ASKED.fetch_add(1, Ordering::Relaxed);
            port == adoption::SOURCE_DEFAULT_PORT && directory.ends_with("checkout/backend")
        };
        let error = home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap_err();
        assert_eq!(error, format!("port {} still accepts connections", adoption::SOURCE_DEFAULT_PORT));
        assert!(ASKED.load(Ordering::Relaxed) > 1, "it keeps waiting for the backend to stop");
    }

    #[test]
    fn a_plain_install_whose_env_names_another_port_is_judged_on_that_port() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        home.lifecycle.source.plist = None;
        home.lifecycle.source.port = None;
        home.lifecycle.source.generation = None;
        home.lifecycle.stop_clock = |_| Some("test-start".into());
        fs::write(&home.lifecycle.source.env_file, "export BACKEND_PORT='47123' # second instance\n").unwrap();
        // The backend serves its own port; nothing runs on the default one.
        home.lifecycle.listener_runs_from = |port, _| port == 47123;
        let error = home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap_err();
        assert_eq!(error, "port 47123 still accepts connections");
    }

    #[test]
    fn a_plain_install_whose_backend_stops_serving_during_the_wait_is_released() {
        use std::sync::atomic::{AtomicU32, Ordering};
        static ASKED: AtomicU32 = AtomicU32::new(0);
        let mut home = home("exit 0", "exit 0", "exit 0");
        home.lifecycle.source.plist = None;
        home.lifecycle.source.port = None;
        home.lifecycle.source.generation = None;
        home.lifecycle.stop_clock = |_| Some("test-start".into());
        // It returns the moment the backend stops serving; the long budget only keeps a loaded
        // machine's slow sleeps from running out the default 300 ms before the fourth look.
        home.lifecycle.proof_timeout = Duration::from_secs(10);
        home.lifecycle.listener_runs_from = |_, _| ASKED.fetch_add(1, Ordering::Relaxed) < 3;
        assert!(home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).is_ok());
        assert!(ASKED.load(Ordering::Relaxed) >= 4);
    }

    #[test]
    fn unmanaged_stop_refuses_a_locked_database() {
        use std::io::BufRead;
        let mut home = home("exit 0", "exit 0", "exec /usr/bin/python3 \"$@\"");
        home.lifecycle.source.plist = None;
        home.lifecycle.source.port = None;
        home.lifecycle.source.generation = None;
        home.lifecycle.stop_clock = |_| Some("test-start".into());
        let state = home.lifecycle.source.state.clone();
        fs::create_dir_all(&state).unwrap();
        let mut holder = Command::new("/usr/bin/python3")
            .args(["-u", "-c", "import sqlite3,sys,time; c=sqlite3.connect(sys.argv[1]); c.execute('BEGIN EXCLUSIVE'); print('locked', flush=True); time.sleep(30)"])
            .arg(state.join("corsia.db"))
            .stdout(Stdio::piped())
            .spawn().unwrap();
        let mut line = String::new();
        std::io::BufReader::new(holder.stdout.take().unwrap()).read_line(&mut line).unwrap();
        assert_eq!(line.trim(), "locked");
        let result = home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(()));
        holder.kill().unwrap();
        holder.wait().unwrap();
        assert!(result.unwrap_err().contains("database"));
        assert!(home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).is_ok());
    }

    #[test]
    fn bundled_python_receives_the_source_roots() {
        let home = home("rm -f LOADED", "touch LOADED", "env | sort");
        let output = home.lifecycle.python("ignored").output().unwrap();
        assert!(output.status.success());
        let environment = String::from_utf8(output.stdout).unwrap();
        assert!(environment.contains(&format!(
            "CORSIA_WORKSPACE={}\n",
            home.lifecycle.source.workspace.display()
        )));
        assert!(environment.contains(&format!(
            "CORSIA_STATE_DIR={}\n",
            home.lifecycle.source.state.display()
        )));
    }

    #[test]
    fn a_restarted_service_fails_well_before_the_startup_cap() {
        let home = home("rm -f LOADED", "exit 0", "exit 0");
        let calls = std::sync::atomic::AtomicUsize::new(0);
        let cap = Duration::from_secs(3);
        let began = Instant::now();
        let error = wait_for_startup(
            home.lifecycle.source.port.unwrap(),
            None,
            || {
                Ok(Some(
                    if calls.fetch_add(1, std::sync::atomic::Ordering::Relaxed) == 0 {
                        1
                    } else {
                        2
                    },
                ))
            },
            cap,
            cap,
            None,
        )
        .unwrap_err();
        assert_eq!(error, StartupFailure::Restarted);
        assert!(began.elapsed() < cap);
    }

    #[test]
    fn a_service_that_exits_without_a_restart_fails_well_before_the_startup_cap() {
        let home = home("rm -f LOADED", "exit 0", "exit 0");
        let log = crate::app_paths::log_path(home.root.path(), &home.lifecycle.source.state, "backend.log").unwrap();
        fs::create_dir_all(log.parent().unwrap()).unwrap();
        fs::write(&log, "CORSIA bundled backend refused to start: another service owns this Mac\n").unwrap();
        let mut exited = std::process::Command::new("/usr/bin/true").spawn().unwrap();
        let pid = exited.id();
        exited.wait().unwrap();
        let calls = std::sync::atomic::AtomicUsize::new(0);
        let cap = Duration::from_secs(3);
        let began = Instant::now();
        let error = wait_for_startup(
            home.lifecycle.source.port.unwrap(),
            Some(&log),
            || Ok((calls.fetch_add(1, std::sync::atomic::Ordering::Relaxed) == 0).then_some(pid)),
            cap,
            cap,
            None,
        )
        .unwrap_err();
        assert_eq!(
            error.to_string(),
            "the CORSIA service stopped while it was starting: CORSIA bundled backend refused to start: another service owns this Mac"
        );
        assert!(began.elapsed() < cap);
    }

    #[test]
    fn a_service_launchd_never_shows_running_fails_at_the_not_running_window() {
        let home = home("rm -f LOADED", "exit 0", "exit 0");
        let cap = Duration::from_secs(3);
        let began = Instant::now();
        assert_eq!(
            wait_for_startup(
                home.lifecycle.source.port.unwrap(),
                None,
                || Ok(None),
                Duration::from_millis(30),
                cap,
                None,
            )
            .unwrap_err(),
            StartupFailure::Exited { refusal: None }
        );
        assert!(began.elapsed() < cap);
    }

    #[test]
    fn a_pid_inspection_error_is_returned() {
        let home = home("rm -f LOADED", "exit 0", "exit 0");
        assert_eq!(
            wait_for_startup(
                home.lifecycle.source.port.unwrap(),
                None,
                || Err("CORSIA couldn’t check whether the existing install is running".into()),
                Duration::from_secs(3),
                Duration::from_secs(3),
                None,
            )
            .unwrap_err(),
            StartupFailure::PidUnreadable("CORSIA couldn’t check whether the existing install is running".into())
        );
    }

    #[test]
    fn a_startup_cap_reports_no_answer() {
        let stalled = home("rm -f LOADED", "exit 0", "exit 0");
        assert_eq!(
            wait_for_startup(
                stalled.lifecycle.source.port.unwrap(),
                None,
                || Ok(Some(std::process::id())),
                Duration::from_millis(30),
                Duration::from_millis(30),
                None,
            )
            .unwrap_err(),
            StartupFailure::TimedOut { refusal: None }
        );
    }

    #[test]
    fn stop_and_start_run_in_the_checkout_with_exactly_the_basics() {
        let mut home = home(
            "env | grep -v '^\\(PWD\\|SHLVL\\|_\\|OLDPWD\\)=' | sort > \"$HOME/stop.env\"; pwd -P > \"$HOME/stop.cwd\"; rm -f LOADED",
            "env | grep -v '^\\(PWD\\|SHLVL\\|_\\|OLDPWD\\)=' | sort > \"$HOME/start.env\"; touch LOADED",
            "exit 0",
        );
        home.lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap();
        let base = home.root.path().canonicalize().unwrap();
        let expected = format!(
            "HOME={}\nPATH=/usr/bin:/bin\n",
            home.root.path().display()
        );
        assert_eq!(fs::read_to_string(base.join("stop.env")).unwrap(), expected);
        assert_eq!(
            fs::read_to_string(base.join("stop.cwd")).unwrap().trim(),
            base.join("checkout").to_str().unwrap()
        );
        serve_health(listen_as_source(&mut home));
        home.lifecycle.start_old().unwrap();
        assert_eq!(
            fs::read_to_string(base.join("start.env")).unwrap(),
            expected
        );
    }

    #[test]
    fn a_stop_is_judged_by_launchd_and_the_port_never_by_its_output() {
        // Exit 0 and a loud message, but the job is still loaded.
        let mut home = home("echo 'stopped OK'", "exit 0", "exit 0");
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.contains("launchd still lists"), "{error}");
        // A failing exit status with the job still loaded is a failure, named by its exit.
        let mut home = self::home("echo 'stopped OK'; exit 1", "exit 0", "exit 0");
        assert!(home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err()
            .contains("exited"));
        // A failing exit status after launchd tore the job down (`bounded bootout exit 2`)
        // is a stop once the process launchd ran is gone and the database is free.
        let mut home = self::home("rm -f LOADED; exit 2", "exit 0", "exit 0");
        home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap();
    }

    #[test]
    fn a_failed_stop_of_a_loaded_job_is_followed_by_a_plain_bootout() {
        // The checkout's script fails (macOS 15 rejects its `--wait`) and the job stays loaded.
        let mut home = home(&old_stop_failed(), "exit 0", "exit 0");
        fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
        home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap();
        assert_eq!(
            bootouts(&home),
            format!("bootout {}\n", SourceLifecycle::target())
        );
    }

    #[test]
    fn a_bootout_that_does_not_let_go_leaves_the_stop_failed_as_before() {
        let mut home = home(&old_stop_failed(), "exit 0", "exit 0");
        fake_launchctl_with_bootout(home.root.path(), "exit 5");
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.starts_with("`corsia stop` exited"), "{error}");
        assert_eq!(bootouts(&home).lines().count(), 1);
    }

    #[test]
    fn a_job_launchd_is_still_tearing_down_is_waited_for_past_the_proof_window() {
        // Plain bootout returns at once and launchd lists the job for a while longer, longer
        // than the proof window but within the bootout bound.
        let mut home = home(&old_stop_failed(), "exit 0", "exit 0");
        fake_launchctl_with_bootout(home.root.path(), "echo 0 > PRINTS");
        home.lifecycle.bootout_timeout = Duration::from_secs(10);
        home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap();
        // The job is still listed at the bound: the same failure as without the wait.
        let mut home = self::home(&old_stop_failed(), "exit 0", "exit 0");
        fake_launchctl_with_bootout(home.root.path(), "exit 0");
        home.lifecycle.bootout_timeout = Duration::from_millis(100);
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.starts_with("`corsia stop` exited"), "{error}");
    }

    #[test]
    fn a_stop_that_succeeds_or_finds_the_job_gone_never_boots_out() {
        let mut home = home("rm -f LOADED", "exit 0", "exit 0");
        fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
        home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap();
        assert_eq!(bootouts(&home), "");
        // The script reports a failure after launchd tore the job down.
        let mut home = self::home("rm -f LOADED; exit 2", "exit 0", "exit 0");
        fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
        home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).unwrap();
        assert_eq!(bootouts(&home), "");
    }

    #[test]
    fn a_failed_stop_boots_out_only_for_a_checkout_that_passes_wait_on_macos_15() {
        // A current checkout never passes `--wait`: its failed stop is the answer.
        let mut home = home(&old_stop_failed(), "exit 0", "exit 0");
        current_checkout(&home);
        fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.starts_with("`corsia stop` exited"), "{error}");
        assert_eq!(bootouts(&home), "");
        // An older macOS accepts `--wait`, so the stop failed for another reason.
        for macos in [Some(14), None] {
            let mut home = self::home(&old_stop_failed(), "exit 0", "exit 0");
            home.lifecycle.macos_major = macos;
            fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
            assert!(home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).is_err());
            assert_eq!(bootouts(&home), "", "{macos:?}");
        }
        // The old script on macOS 15, but launchd reports no readable process id for the job:
        // `released` would have no process to prove gone.
        let mut home = self::home(&old_stop_failed(), "exit 0", "exit 0");
        fake_launchctl_unreadable_pid(home.root.path());
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.starts_with("`corsia stop` exited"), "{error}");
        assert_eq!(bootouts(&home), "");
    }

    #[test]
    fn a_clean_stop_is_not_a_stop_while_its_process_or_database_is_held() {
        // Exit 0, launchd no longer lists the job and the port refuses, but the process it ran lives on.
        let mut home = home("rm -f LOADED", "exit 0", "exit 0");
        fake_launchctl(home.root.path(), std::process::id());
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.contains("still running"), "{error}");
        // Exit 0 and the process is gone, but something still holds the database.
        let mut home = self::home("rm -f LOADED", "exit 0", "exit 1");
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.contains("database"), "{error}");
    }

    #[test]
    fn a_failed_stop_is_not_a_stop_while_its_process_or_database_is_held() {
        // launchd no longer lists the job and the port refuses, but the process it ran lives on.
        let mut home = home("rm -f LOADED; exit 2", "exit 0", "exit 0");
        fake_launchctl(home.root.path(), std::process::id());
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.contains("exited"), "{error}");
        // The process is gone, but something still holds the database.
        let mut home = self::home("rm -f LOADED; exit 2", "exit 0", "exit 1");
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.contains("exited"), "{error}");
    }

    #[test]
    fn a_refused_stop_shows_the_checkouts_own_line_and_leaves_the_job_loaded() {
        // `fail` in scripts/corsia writes a coloured, marked line to stdout and returns 1.
        let mut home = home(
            &stop_ending("Installed x does not describe this checkout"),
            "exit 0",
            "exit 0",
        );
        fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(
            error.ends_with(": Installed x does not describe this checkout"),
            "{error:?}"
        );
        assert!(
            home.root.path().join("loaded").exists(),
            "nothing was stopped"
        );
        assert_eq!(bootouts(&home), "", "a refusal is the answer");
    }

    #[test]
    fn an_old_checkouts_refusal_before_its_bootout_never_boots_out_on_macos_15() {
        // Every one of these ends a pre-#1746 stop with the job loaded, running and not drained,
        // on a macOS 15 with a readable process id: the checkout's own answer stands.
        let refusals = [
            stop_ending("Loaded com.corsia.prod is loaded from a definition for another checkout. If this checkout should run its own service, set CORSIA_SERVICE_LABEL in its .env"),
            stop_ending("Loaded com.corsia.prod has no installed definition; refusing to replace an unverified job"),
            stop_ending("Could not stop the local model; com.corsia.prod is still running"),
            stop_ending("com.corsia.prod stop failed (bounded bootout exit 2)"),
            "exit 1".to_string(),
        ];
        for stop in refusals {
            let mut home = home(&stop, "exit 0", "exit 0");
            fake_launchctl_with_bootout(home.root.path(), "rm -f LOADED");
            assert!(home.lifecycle.stop_old(&mut quiet, &mut |_| Ok(())).is_err(), "{stop}");
            assert_eq!(bootouts(&home), "", "{stop}");
            assert!(home.root.path().join("loaded").exists(), "{stop}");
        }
    }

    #[test]
    fn a_stop_that_leaves_the_port_answering_is_not_a_stop() {
        let mut home = home("rm -f LOADED", "exit 0", "exit 0");
        let _held = listen_as_source(&mut home);
        let error = home
            .lifecycle
            .stop_old(&mut quiet, &mut |_| Ok(()))
            .unwrap_err();
        assert!(error.contains("still accepts connections"), "{error}");
    }

    #[test]
    fn the_count_is_polled_while_the_stop_drains_and_an_unreadable_one_is_no_count() {
        // The drain ends only once the count has been read three times, so the number of
        // readings never depends on how fast this machine starts processes.
        let drains = "n=0; while [ $n -lt 500 ] && [ \"$(wc -l < COUNTS 2>/dev/null || echo 0)\" -lt 3 ]; do sleep 0.02; n=$((n+1)); done; rm -f LOADED";
        let mut home = home(drains, "exit 0", "echo x >> COUNTS; echo 2");
        let mut seen = vec![];
        home.lifecycle
            .stop_old(&mut |count| seen.push(count), &mut |_| Ok(()))
            .unwrap();
        assert!(seen.len() >= 3, "{seen:?}");
        assert!(seen.iter().all(|count| *count == Some(2)), "{seen:?}");

        let mut broken = self::home(
            "n=0; while [ $n -lt 500 ] && [ ! -e COUNTS ]; do sleep 0.02; n=$((n+1)); done; rm -f LOADED",
            "exit 0",
            // Only the count fails to read; the database check after the stop still passes.
            "case \"$*\" in *active_turns*) echo x >> COUNTS; exit 1;; esac",
        );
        let mut seen = vec![];
        broken
            .lifecycle
            .stop_old(&mut |count| seen.push(count), &mut |_| Ok(()))
            .unwrap();
        assert!(!seen.is_empty());
        assert!(
            seen.iter().all(Option::is_none),
            "a failed read is never shown as zero: {seen:?}"
        );
    }

    #[test]
    fn the_count_reads_the_database_read_only_and_not_as_immutable() {
        assert!(COUNT_PROGRAM.contains("?mode=ro"));
        assert!(!COUNT_PROGRAM.contains("immutable"));
        assert!(COUNT_PROGRAM.contains("status='running'"));
    }

    #[test]
    fn a_job_that_is_not_loaded_and_has_no_restart_in_flight_is_not_running() {
        let mut home = home("exit 0", "exit 0", "echo none");
        fs::remove_file(home.root.path().join("loaded")).unwrap();
        assert_eq!(
            home.lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new()),
            Err(ReadyError::NotRunning)
        );
    }

    #[test]
    fn an_unloaded_job_with_a_restart_in_flight_is_restarting_not_stopped() {
        // The source's own restart boots the job out and back in: young or old, it is a restart.
        for age in ["5", "99999"] {
            let mut home = home("exit 0", "exit 0", &format!("echo {age}"));
            fs::remove_file(home.root.path().join("loaded")).unwrap();
            assert_eq!(
                home.lifecycle
                    .check_ready(Path::new("/state"), &BTreeSet::new()),
                Err(ReadyError::Restarting),
                "request {age} s old"
            );
        }
    }

    #[test]
    fn an_unloaded_job_with_an_unreadable_restart_look_is_not_called_stopped() {
        let mut home = home("exit 0", "exit 0", "exit 7");
        fs::remove_file(home.root.path().join("loaded")).unwrap();
        assert!(matches!(
            home.lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new()),
            Err(ReadyError::Failed(_))
        ));
    }

    #[test]
    fn a_job_running_from_another_folder_names_both_folders() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        let base = home.root.path().to_path_buf();
        home.lifecycle.source.working_directory = base.join("elsewhere/backend");
        home.lifecycle.source.generation = Some("gen-elsewhere".into());
        // The fake launchctl prints `<base>/checkout/backend` and generation `gen-1`.
        assert_eq!(
            home.lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new()),
            Err(ReadyError::WrongFolder {
                running: Some("~/checkout".into()),
                checkout: "~/elsewhere".into(),
            })
        );
    }

    #[test]
    fn a_print_without_a_working_directory_line_is_adopted_when_the_generation_matches() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        let base = home.root.path().to_path_buf();
        script(
            &base.join("launchctl"),
            &format!(
                "[ -e '{}' ] || exit 113\necho 'CORSIA_SERVICE_GENERATION => gen-1'",
                base.join("loaded").display()
            ),
        );
        let answer = home
            .lifecycle
            .check_ready(Path::new("/state"), &BTreeSet::new());
        assert!(
            !matches!(answer, Err(ReadyError::WrongFolder { .. })),
            "a matching generation proves the folder: {answer:?}"
        );
    }

    #[test]
    fn a_generation_that_differs_or_is_missing_from_the_print_is_refused_as_a_different_folder() {
        for printed in [
            "echo 'CORSIA_SERVICE_GENERATION => gen-2'",
            "echo 'state = running'",
        ] {
            let mut home = home("exit 0", "exit 0", "exit 0");
            let base = home.root.path().to_path_buf();
            script(
                &base.join("launchctl"),
                &format!(
                    "[ -e '{}' ] || exit 113\n{printed}",
                    base.join("loaded").display()
                ),
            );
            assert!(matches!(
                home.lifecycle
                    .check_ready(Path::new("/state"), &BTreeSet::new()),
                Err(ReadyError::WrongFolder { running: None, .. })
            ));
        }
    }

    #[test]
    fn a_different_generation_from_the_same_folder_is_older_settings_not_a_different_folder() {
        // The fake launchctl prints `<base>/checkout/backend` and generation `gen-1`.
        let mut first = home("exit 0", "exit 0", "exit 0");
        first.lifecycle.source.generation = Some("gen-2".into());
        assert_eq!(
            first
                .lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new()),
            Err(ReadyError::OlderSettings)
        );
        // Another folder with a different generation, or a print with no generation or no
        // folder, keeps the folder refusal.
        let base = first.root.path().to_path_buf();
        first.lifecycle.source.working_directory = base.join("elsewhere/backend");
        assert!(matches!(
            first
                .lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new()),
            Err(ReadyError::WrongFolder { .. })
        ));
        for printed in [
            "echo 'state = running'",
            "echo 'CORSIA_SERVICE_GENERATION => gen-1'",
        ] {
            let mut home = home("exit 0", "exit 0", "exit 0");
            home.lifecycle.source.generation = Some("gen-2".into());
            let base = home.root.path().to_path_buf();
            script(
                &base.join("launchctl"),
                &format!(
                    "[ -e '{}' ] || exit 113\n{printed}",
                    base.join("loaded").display()
                ),
            );
            assert!(matches!(
                home.lifecycle
                    .check_ready(Path::new("/state"), &BTreeSet::new()),
                Err(ReadyError::WrongFolder { .. })
            ));
        }
    }

    #[test]
    fn a_plist_without_a_generation_is_refused_like_the_checkouts_own_stop_refuses_it() {
        // service.sh `service_loaded_definition_matches` returns 1 when the plist carries no
        // generation, so `corsia stop` would refuse after a passing preflight. The folder
        // wording still comes from the print.
        // The fake launchctl prints `<base>/checkout/backend` and generation `gen-1`.
        let mut home = home("exit 0", "exit 0", "exit 0");
        home.lifecycle.source.generation = None;
        let same = home
            .lifecycle
            .check_ready(Path::new("/state"), &BTreeSet::new());
        assert!(
            matches!(
                same,
                Err(ReadyError::WrongFolder {
                    running: Some(_),
                    ..
                })
            ),
            "the same folder is still refused without a generation: {same:?}"
        );
        let base = home.root.path().to_path_buf();
        home.lifecycle.source.working_directory = base.join("elsewhere/backend");
        assert_eq!(
            home.lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new()),
            Err(ReadyError::WrongFolder {
                running: Some("~/checkout".into()),
                checkout: "~/elsewhere".into(),
            })
        );
    }

    #[test]
    fn a_print_without_a_working_directory_is_refused_as_a_different_folder() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        let base = home.root.path().to_path_buf();
        script(
            &base.join("launchctl"),
            &format!(
                "[ -e '{}' ] || exit 113\necho 'state = running'",
                base.join("loaded").display()
            ),
        );
        let Err(ReadyError::WrongFolder { running, .. }) = home
            .lifecycle
            .check_ready(Path::new("/state"), &BTreeSet::new())
        else {
            panic!("a print that cannot prove the folder fails closed");
        };
        assert_eq!(running, None);
    }

    #[test]
    fn folders_are_shown_with_the_home_folder_as_a_tilde() {
        let home = home("exit 0", "exit 0", "exit 0");
        let base = home.root.path();
        assert_eq!(home.lifecycle.shown(&base.join("a/b")), "~/a/b");
        assert_eq!(home.lifecycle.shown(Path::new("/opt/x")), "/opt/x");
    }

    #[test]
    fn the_backends_preflight_answer_decides_whether_adoption_may_begin() {
        let ready = |python: &str| {
            let mut home = home("exit 0", "exit 0", python);
            home.lifecycle
                .check_ready(Path::new("/state"), &BTreeSet::new())
        };
        assert_eq!(ready("exit 0"), Ok(()));
        assert_eq!(
            ready("echo 'These provider keys aren’t stored in CORSIA yet: X.' >&2; exit 3"),
            Err(ReadyError::Refused(
                "These provider keys aren’t stored in CORSIA yet: X.".into()
            ))
        );
        assert!(matches!(ready("exit 1"), Err(ReadyError::Failed(_))));
        assert_eq!(ready("exit 4"), Err(ReadyError::Restarting));
        assert_eq!(
            ready(r#"echo '{"message": "Too old.", "release": {"version": "1.0", "url": "https://example.test/1.0"}}' >&2; exit 6"#),
            Err(ReadyError::DataTooOld(DataTooOld {
                message: "Too old.".into(),
                release: Release { version: "1.0".into(), url: "https://example.test/1.0".into() },
            }))
        );
        assert!(matches!(ready("echo garbage >&2; exit 6"), Err(ReadyError::Failed(_))));
        // Data from a newer schema: the backend owns the version, the app only maps its answer.
        assert_eq!(
            ready("exit 5"),
            Err(ReadyError::Failed(
                "adoption refused before changes: your data is newer than this app".into()
            ))
        );
    }

    #[test]
    fn a_restart_request_is_judged_by_its_own_age_and_an_unreadable_answer_is_unknown() {
        let look = |python: &str| {
            let mut home = home("exit 0", "exit 0", python);
            home.lifecycle.look_for_restart(Path::new("/state"))
        };
        assert_eq!(look("echo none"), RestartLook::Settled);
        assert_eq!(look("echo 12.5"), RestartLook::Young);
        assert_eq!(look("echo 0.0"), RestartLook::Young);
        assert_eq!(look("exit 7"), RestartLook::Unknown);
        assert_eq!(look("echo garbage"), RestartLook::Unknown);
        assert_eq!(look("echo nan"), RestartLook::Unknown);
    }

    #[test]
    fn a_request_is_stuck_only_past_the_longest_drain_and_the_teardown_margin() {
        assert_eq!(STUCK_AFTER.as_secs(), 2100, "1800 s of drain plus 300 s");
        assert_eq!(classify_restart("1799.0"), RestartLook::Young);
        assert_eq!(classify_restart("2099.9"), RestartLook::Young);
        assert_eq!(classify_restart("2100.0"), RestartLook::Young);
        assert_eq!(classify_restart("2100.1"), RestartLook::Stuck);
        assert_eq!(classify_restart("86400"), RestartLook::Stuck);
    }

    #[test]
    fn the_restart_program_asks_the_backends_own_read_only_look() {
        assert!(RESTART_PROGRAM.contains("restart_in_flight_age"));
    }

    #[test]
    fn restart_runs_the_checkouts_script_with_the_basics_and_proves_the_source_answers() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        let base = home.root.path().canonicalize().unwrap();
        script(
            &base.join("checkout/scripts/corsia"),
            "env | grep -v '^\\(PWD\\|SHLVL\\|_\\|OLDPWD\\)=' | sort > \"$HOME/$1.env\"; touch \"$HOME/loaded\"",
        );
        serve_health(listen_as_source(&mut home));
        home.lifecycle.restart_existing().unwrap();
        assert_eq!(
            fs::read_to_string(base.join("restart.env")).unwrap(),
            format!(
                "HOME={}\nPATH=/usr/bin:/bin\n",
                home.root.path().display()
            )
        );
    }

    #[test]
    fn a_failed_restart_is_a_failure() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        let base = home.root.path().to_path_buf();
        script(&base.join("checkout/scripts/corsia"), "exit 5");
        assert!(home
            .lifecycle
            .restart_existing()
            .unwrap_err()
            .contains("exited"));
    }

    #[test]
    fn the_stop_process_is_reported_as_soon_as_it_exists_and_is_known_while_it_lives() {
        let mut home = home("sleep 1; rm -f LOADED", "exit 0", "exit 0");
        let mut recorded = vec![];
        home.lifecycle
            .stop_old(&mut |_| {}, &mut |process| {
                recorded.push(process);
                Ok(())
            })
            .unwrap();
        assert_eq!(recorded.len(), 1, "{recorded:?}");
        let process = recorded.remove(0);
        // The stop returned, so it no longer runs; the pair was real while it did.
        assert!(!home.lifecycle.stop_is_running(&process));
        let this = StopProcess {
            pid: std::process::id(),
            started: process_started(std::process::id()).unwrap(),
        };
        assert!(home.lifecycle.stop_is_running(&this));
        // A reused pid has a different start time and is not the stop.
        let reused = StopProcess {
            started: "0.000000".into(),
            ..this
        };
        assert!(!home.lifecycle.stop_is_running(&reused));
    }

    /// A `corsia stop` that waits for `$HOME/go`, which the test creates from its progress
    /// callback (called only after the app has looked at the running stop), then finishes.
    const WAITS_FOR_GO: &str = "n=0; while [ $n -lt 500 ] && [ ! -e \"$HOME/go\" ]; do sleep 0.02; n=$((n+1)); done; touch \"$HOME/stopped\"; rm -f LOADED";

    #[test]
    fn a_stop_the_journal_cannot_name_is_let_to_finish_and_then_undone() {
        let mut home = home(WAITS_FOR_GO, "exit 0", "exit 0");
        let base = home.root.path().to_path_buf();
        let error = home
            .lifecycle
            .stop_old(
                &mut |_| fs::write(base.join("go"), "").unwrap(),
                &mut |_| Err("disk full".into()),
            )
            .unwrap_err();
        assert!(error.contains("could not be recorded"), "{error}");
        assert!(error.contains("disk full"), "{error}");
        assert!(
            base.join("stopped").exists(),
            "the stop ran to its end, it was not killed"
        );
    }

    #[test]
    fn a_running_stop_whose_start_time_cannot_be_read_is_let_to_finish_and_then_undone() {
        let mut home = home(WAITS_FOR_GO, "exit 0", "exit 0");
        home.lifecycle.stop_clock = |_| None;
        let base = home.root.path().to_path_buf();
        let mut named = false;
        let error = home
            .lifecycle
            .stop_old(
                &mut |_| fs::write(base.join("go"), "").unwrap(),
                &mut |_| {
                    named = true;
                    Ok(())
                },
            )
            .unwrap_err();
        assert!(error.contains("start time could not be read"), "{error}");
        assert!(!named);
        assert!(base.join("stopped").exists());
    }

    /// Waits until the child has exited (without reaping it), then reports no start time:
    /// a stop that finished before it could be looked at.
    fn unreadable_after_exit(pid: u32) -> Option<String> {
        let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
        unsafe {
            libc::waitid(
                libc::P_PID,
                pid as libc::id_t,
                &mut info,
                libc::WEXITED | libc::WNOWAIT,
            )
        };
        None
    }

    #[test]
    fn a_stop_that_already_exited_needs_no_record() {
        let mut home = home("rm -f LOADED", "exit 0", "exit 0");
        home.lifecycle.stop_clock = unreadable_after_exit;
        home.lifecycle
            .stop_old(&mut quiet, &mut |_| panic!("nothing to name"))
            .unwrap();
    }

    #[test]
    fn a_source_that_is_running_again_is_caught_before_the_app_starts() {
        let mut home = home("exit 0", "exit 0", "exit 0");
        assert!(home
            .lifecycle
            .old_is_down()
            .unwrap_err()
            .contains("running again"));
        fs::remove_file(home.root.path().join("loaded")).unwrap();
        home.lifecycle.old_is_down().unwrap();
        let _held = listen_as_source(&mut home);
        assert!(home.lifecycle.old_is_down().is_err());
    }
}
