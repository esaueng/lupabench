//! The adapter protocol (`docs/protocol.md`): how a kernel plugs in.
//!
//! An adapter is a program. lupabench starts it once per request, writes
//! one JSON request line to its stdin, closes stdin, and reads one JSON
//! response from its stdout. A process per request isolates crashes and lets
//! the harness kill a request that runs out of time. Everything the judge
//! needs comes back as data (measured properties and a triangle mesh), so the
//! judge never links a kernel.
//!
//! A [`Session`] is the other way to run one: a process that keeps its part, and
//! answers one request after another until its stdin closes.

use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender, SyncSender};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::geom::Aabb;
use crate::history::History;
use crate::mesh::Mesh;

/// Protocol version tag every request and response carries.
pub const PROTOCOL: &str = "lupabench/1";

/// What the harness asks for alongside a body.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Options {
    /// Chordal deflection for the returned mesh, millimetres.
    pub deflection: f64,
    /// Whether to return a mesh at all.
    pub mesh: bool,
}

/// A request.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Request {
    /// Identify the adapter.
    Hello,
    /// Replay a history and measure the result.
    Replay {
        /// Case id.
        id: String,
        /// The history (`lupabench.history/1` or `/2`).
        history: History,
        /// Measurement options.
        options: Options,
    },
    /// Read reference B-rep files (STEP) as one body and measure it. A
    /// reference reader is configured separately from the kernel under test.
    Reference {
        /// Case id.
        id: String,
        /// Absolute paths of the files; their solids together are the body.
        files: Vec<PathBuf>,
        /// Measurement options.
        options: Options,
    },
    /// In a job: take a part to work on, instead of the one before. It comes from a
    /// history or from STEP files.
    Open {
        /// Job id.
        id: String,
        /// How to build it.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        history: Option<History>,
        /// Absolute paths of the files to read, when there is no history.
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        files: Vec<PathBuf>,
    },
    /// In a job: carry out more features on the part, all of them or none.
    Edit {
        /// The features. A name in a pattern means one of these.
        history: History,
    },
    /// In a job: measure the part as it is now.
    Measure {
        /// Measurement options.
        options: Options,
    },
    /// In a job: write the part to a STEP file, in millimetres.
    Export {
        /// Its absolute path.
        file: PathBuf,
    },
    /// In a job: give up the request that runs. It has no answer of its own.
    Cancel,
}

/// What an adapter needs for any job. The other two requests of a job are optional.
pub const JOB: [&str; 3] = ["open", "edit", "measure"];

impl Request {
    /// The options, if it asks for a body.
    #[must_use]
    pub const fn options(&self) -> Option<&Options> {
        match self {
            Self::Replay { options, .. }
            | Self::Reference { options, .. }
            | Self::Measure { options } => Some(options),
            _ => None,
        }
    }

    /// The same request for another mesh.
    #[must_use]
    pub fn with(&self, options: Options) -> Self {
        let mut other = self.clone();
        if let Self::Replay { options: o, .. }
        | Self::Reference { options: o, .. }
        | Self::Measure { options: o } = &mut other
        {
            *o = options;
        }
        other
    }
}

/// A request on the wire.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Envelope {
    /// [`PROTOCOL`].
    pub protocol: String,
    /// The request.
    #[serde(flatten)]
    pub request: Request,
}

impl Envelope {
    /// The one line that asks for this.
    ///
    /// # Errors
    ///
    /// When a number is not finite.
    pub fn line(request: &Request) -> Result<String, String> {
        let envelope = Self {
            protocol: PROTOCOL.to_owned(),
            request: request.clone(),
        };
        let line = serde_json::to_string(&envelope).map_err(|e| e.to_string())?;
        Ok(line + "\n")
    }
}

/// A measured body.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Body {
    /// Enclosed volume, mm³.
    pub volume: f64,
    /// Boundary area, mm².
    pub area: f64,
    /// Tight axis-aligned box.
    pub bbox: Aabb,
    /// Face count.
    pub faces: usize,
    /// Edge count.
    pub edges: usize,
    /// Vertex count.
    pub vertices: usize,
    /// Faces by surface kind: `plane`, `cylinder`, `cone`, `sphere`, `torus`,
    /// `bspline`, `other`.
    #[serde(default)]
    pub face_kinds: BTreeMap<String, usize>,
    /// Whether the kernel's own validity checks pass.
    pub valid: bool,
    /// The first validity failure, if any.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub invalid_reason: Option<String>,
    /// Boundary mesh at the requested deflection, when asked for.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mesh: Option<Mesh>,
    /// Kernel time for the request, milliseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ms: Option<f64>,
}

/// Who refused a request.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Refuser {
    /// The kernel was asked, and gave an error or nothing at all.
    Kernel,
    /// The adapter stopped before it asked the kernel.
    Adapter,
}

/// A response.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum Response {
    /// The adapter identifies itself.
    Hello {
        /// Kernel name.
        kernel: String,
        /// Kernel version or commit.
        version: String,
        /// Feature kinds it replays.
        #[serde(default)]
        capabilities: Vec<String>,
        /// The requests that it takes in a job. Without any it knows no jobs.
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        jobs: Vec<String>,
    },
    /// The request succeeded.
    Ok {
        /// The measured body.
        body: Body,
    },
    /// The part of the job was opened, edited or written.
    Done {
        /// Kernel time for the request, milliseconds.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        ms: Option<f64>,
    },
    /// The request was given up, and the part is as it was before.
    Cancelled,
    /// An operation was refused (a typed error, not a crash).
    Refused {
        /// Where: `profile`, `extrude`, `boolean:cut`, `import`, ...
        stage: String,
        /// The kernel's message.
        reason: String,
        /// Who refused. Older adapters do not say.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        by: Option<Refuser>,
    },
    /// The history uses something the adapter does not replay.
    Unsupported {
        /// What.
        feature: String,
        /// Detail.
        #[serde(default)]
        reason: String,
    },
    /// A malformed request or an internal adapter failure.
    Error {
        /// Detail.
        reason: String,
    },
}

/// Why a request produced no response.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Failure {
    /// The adapter ran past the budget and was killed.
    Timeout(Duration),
    /// The adapter exited abnormally; the tail of its stderr.
    Crash(String),
    /// The adapter could not be started or answered something unreadable.
    Protocol(String),
    /// Its part was lost in a request that is no part of its job, and is not there again.
    Lost(String),
}

/// Most bytes kept from an adapter's stdout (256 MiB). Past it the adapter
/// is killed and the request is a crash, so a runaway adapter cannot
/// exhaust the harness's memory.
pub const MAX_STDOUT: usize = 256 << 20;

/// Most bytes kept from an adapter's stderr (the last 1 MiB of it). The
/// rest is read and dropped, so a chatty adapter is neither blocked nor
/// killed for its logging.
pub const MAX_STDERR: usize = 1 << 20;

/// How often the harness looks at a running adapter.
const POLL: Duration = Duration::from_millis(5);

/// A configured adapter command.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Adapter {
    /// Program and arguments.
    pub command: Vec<String>,
    /// Most stdout bytes accepted from one request ([`MAX_STDOUT`]).
    pub max_stdout: usize,
    /// Most stderr bytes kept from one request ([`MAX_STDERR`]).
    pub max_stderr: usize,
}

enum Event {
    Stdout(Vec<u8>),
    Stderr(Vec<u8>),
    /// Stdout passed its cap; the reader has stopped.
    Overflow,
}

/// Read stdout to its end, or until it passes `cap`.
fn read_stdout<R: Read + Send + 'static>(mut pipe: R, cap: usize, tx: Sender<Event>) {
    thread::spawn(move || {
        let mut bytes = Vec::new();
        let mut chunk = vec![0u8; 64 << 10];
        loop {
            match pipe.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    if bytes.len() + n > cap {
                        let _ = tx.send(Event::Overflow);
                        return;
                    }
                    bytes.extend_from_slice(&chunk[..n]);
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => break,
            }
        }
        let _ = tx.send(Event::Stdout(bytes));
    });
}

/// Read stderr to its end, keeping only its last `cap` bytes.
fn read_stderr<R: Read + Send + 'static>(mut pipe: R, cap: usize, tx: Sender<Event>) {
    thread::spawn(move || {
        let mut bytes = Vec::new();
        let mut chunk = vec![0u8; 64 << 10];
        loop {
            match pipe.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    bytes.extend_from_slice(&chunk[..n]);
                    if bytes.len() > 2 * cap.max(1) {
                        bytes.drain(..bytes.len() - cap);
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => break,
            }
        }
        if bytes.len() > cap {
            bytes.drain(..bytes.len() - cap);
        }
        let _ = tx.send(Event::Stderr(bytes));
    });
}

/// Kill every process in the adapter's process group (the adapter is its
/// leader, so the group id is its pid). Std-only: the `kill` utility
/// signals a group by its negated id.
#[cfg(unix)]
fn kill_group(pgid: u32) {
    let _ = Command::new("kill")
        .args(["-s", "KILL", "--", &format!("-{pgid}")])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
}

#[cfg(not(unix))]
const fn kill_group(_pgid: u32) {}

impl Adapter {
    /// An adapter from a command line split on whitespace, with the default
    /// output caps.
    ///
    /// # Errors
    ///
    /// When the command is empty.
    pub fn parse(command: &str) -> Result<Self, String> {
        let command: Vec<String> = command.split_whitespace().map(str::to_owned).collect();
        if command.is_empty() {
            return Err("empty adapter command".to_owned());
        }
        Ok(Self::new(command))
    }

    /// An adapter running `command` (program, then arguments), with the
    /// default output caps.
    #[must_use]
    pub const fn new(command: Vec<String>) -> Self {
        Self {
            command,
            max_stdout: MAX_STDOUT,
            max_stderr: MAX_STDERR,
        }
    }

    /// Start the program in its own process group.
    fn spawn(&self) -> Result<Child, Failure> {
        let (program, args) = self
            .command
            .split_first()
            .ok_or_else(|| Failure::Protocol("empty adapter command".to_owned()))?;
        let mut command = Command::new(program);
        command
            .args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt as _;
            command.process_group(0);
        }
        command
            .spawn()
            .map_err(|e| Failure::Protocol(format!("cannot start {program}: {e}")))
    }

    /// Start the program for a whole job.
    ///
    /// # Errors
    ///
    /// When it cannot be started.
    pub fn start(&self) -> Result<Session, Failure> {
        let mut child = self.spawn()?;
        let lost = || Failure::Protocol("adapter without pipes".to_owned());
        // One answer is awaited at a time. An adapter that writes more has to wait, so what it
        // writes does not pile up here.
        let (answers, incoming) = mpsc::sync_channel(1);
        let (tail, stderr) = mpsc::channel();
        let (requests, outgoing) = mpsc::channel::<String>();
        let pipes = (child.stdin.take(), child.stdout.take(), child.stderr.take());
        let session = Session {
            child,
            requests: Some(requests),
            answers: incoming,
            stderr,
            max_stdout: self.max_stdout,
        };
        let (Some(mut stdin), Some(stdout), Some(err)) = pipes else {
            return Err(lost());
        };
        read_lines(stdout, self.max_stdout, answers);
        read_stderr(err, self.max_stderr, tail);
        // Its end closes stdin. An adapter that no longer reads has ended, which shows
        // when its answer is awaited.
        thread::spawn(move || {
            for line in outgoing {
                if stdin.write_all(line.as_bytes()).is_err() || stdin.flush().is_err() {
                    break;
                }
            }
        });
        Ok(session)
    }

    /// Run one request under `timeout`.
    ///
    /// The adapter runs in its own process group. The request is written
    /// from its own thread, so an adapter that never reads its stdin cannot
    /// block the harness. When the adapter exits, runs out of time, or
    /// writes more than [`Self::max_stdout`] bytes, its whole group is
    /// killed: nothing it started outlives the request. Output is read
    /// until the pipes close or the budget runs out, whichever is first; a
    /// pipe still held open at the budget (by a process that left the
    /// group) is a timeout, and its reader is left behind, not waited for.
    ///
    /// # Errors
    ///
    /// [`Failure`] when no well-formed response arrives.
    pub fn call(&self, request: &Request, timeout: Duration) -> Result<Response, Failure> {
        let line = Envelope::line(request).map_err(Failure::Protocol)?;
        let deadline = Instant::now() + timeout;
        let mut child = self.spawn()?;
        let pid = child.id();
        let (tx, rx) = mpsc::channel();
        let (mut out, mut err) = (None, None);
        match child.stdout.take() {
            Some(pipe) => read_stdout(pipe, self.max_stdout, tx.clone()),
            None => out = Some(Vec::new()),
        }
        match child.stderr.take() {
            Some(pipe) => read_stderr(pipe, self.max_stderr, tx.clone()),
            None => err = Some(Vec::new()),
        }
        drop(tx);
        if let Some(mut stdin) = child.stdin.take() {
            // Dropping the pipe at the end closes it. A write error (the
            // adapter exited without reading) is the adapter's business.
            thread::spawn(move || {
                let _ = stdin.write_all(line.as_bytes());
            });
        }
        let mut status = None;
        let outcome = loop {
            if status.is_none() {
                match child.try_wait() {
                    Ok(Some(s)) => {
                        status = Some(s);
                        // Whatever the adapter left running in its group
                        // dies with the request, and lets go of the pipes.
                        kill_group(pid);
                    }
                    Ok(None) => {}
                    Err(e) => {
                        break Err(Failure::Crash(format!("cannot wait for the adapter: {e}")));
                    }
                }
            }
            if status.is_some() && out.is_some() && err.is_some() {
                break Ok(());
            }
            let now = Instant::now();
            if now >= deadline {
                break Err(Failure::Timeout(timeout));
            }
            match rx.recv_timeout((deadline - now).min(POLL)) {
                Ok(Event::Stdout(bytes)) => out = Some(bytes),
                Ok(Event::Stderr(bytes)) => err = Some(bytes),
                Ok(Event::Overflow) => {
                    break Err(Failure::Crash(format!(
                        "adapter wrote more than {} bytes to stdout",
                        self.max_stdout
                    )));
                }
                Err(RecvTimeoutError::Timeout) => {}
                // Both readers are done; only the exit is awaited.
                Err(RecvTimeoutError::Disconnected) => thread::sleep(POLL),
            }
        };
        if let Err(failure) = outcome {
            if status.is_none() {
                kill_group(pid);
                let _ = child.kill();
                let _ = child.wait();
            }
            return Err(failure);
        }
        let (Some(status), Some(out), Some(err)) = (status, out, err) else {
            return Err(Failure::Protocol("adapter output lost".to_owned()));
        };
        read_response(status, &out, &err)
    }
}

/// Read stdout line by line. One longer than `cap` ends it.
fn read_lines<R: Read + Send + 'static>(mut pipe: R, cap: usize, tx: SyncSender<Event>) {
    thread::spawn(move || {
        let mut line = Vec::new();
        let mut chunk = vec![0u8; 64 << 10];
        loop {
            let read = match pipe.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => n,
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            };
            let mut rest = &chunk[..read];
            while let Some(end) = rest.iter().position(|&b| b == b'\n') {
                line.extend_from_slice(&rest[..end]);
                rest = &rest[end + 1..];
                if line.len() <= cap && tx.send(Event::Stdout(std::mem::take(&mut line))).is_err() {
                    return;
                }
            }
            line.extend_from_slice(rest);
            if line.len() > cap {
                let _ = tx.send(Event::Overflow);
                return;
            }
        }
        // It may leave out the last line's end.
        if !line.is_empty() {
            let _ = tx.send(Event::Stdout(line));
        }
    });
}

/// How long an adapter that closed its stdout has to end, and to say why.
const LAST_WORDS: Duration = Duration::from_secs(5);

/// An adapter at work on one job. Its process group is killed when this is dropped.
#[derive(Debug)]
pub struct Session {
    child: Child,
    requests: Option<Sender<String>>,
    answers: Receiver<Event>,
    stderr: Receiver<Event>,
    max_stdout: usize,
}

impl Session {
    /// Send a request, and do not wait for its answer.
    ///
    /// # Errors
    ///
    /// When it cannot be written as JSON.
    pub fn send(&self, request: &Request) -> Result<(), Failure> {
        let line = Envelope::line(request).map_err(Failure::Protocol)?;
        if let Some(requests) = &self.requests {
            // An adapter that has ended says so when its answer is awaited.
            let _ = requests.send(line);
        }
        Ok(())
    }

    /// The next answer, or nothing when there is none in this time.
    ///
    /// # Errors
    ///
    /// When the adapter has ended or its answer is unreadable.
    pub fn wait(&mut self, time: Duration) -> Result<Option<Response>, Failure> {
        match self.answers.recv_timeout(time) {
            Ok(Event::Stdout(line)) => read_answer(&line).map(Some),
            Ok(Event::Overflow) => Err(Failure::Crash(format!(
                "adapter wrote more than {} bytes to stdout",
                self.max_stdout
            ))),
            Ok(Event::Stderr(_)) | Err(RecvTimeoutError::Timeout) => Ok(None),
            Err(RecvTimeoutError::Disconnected) => Err(self.ended()),
        }
    }

    /// Send a request and wait for its answer.
    ///
    /// # Errors
    ///
    /// As [`Self::wait`], and when the answer takes longer than `timeout`. An answer that
    /// nobody asked for is an error too: it would be taken for the next one.
    pub fn ask(&mut self, request: &Request, timeout: Duration) -> Result<Response, Failure> {
        if self.wait(Duration::ZERO)?.is_some() {
            return Err(Failure::Protocol("two answers to one request".to_owned()));
        }
        self.send(request)?;
        self.wait(timeout)?.ok_or(Failure::Timeout(timeout))
    }

    /// Why the adapter ended before its job did.
    fn ended(&mut self) -> Failure {
        let deadline = Instant::now() + LAST_WORDS;
        self.requests = None;
        let status = loop {
            match self.child.try_wait() {
                Ok(Some(status)) => break status.to_string(),
                Ok(None) if Instant::now() < deadline => thread::sleep(POLL),
                Ok(None) => break "it closed its stdout".to_owned(),
                Err(e) => break e.to_string(),
            }
        };
        kill_group(self.child.id());
        let left = deadline.saturating_duration_since(Instant::now());
        let err = match self.stderr.recv_timeout(left) {
            Ok(Event::Stderr(bytes)) => bytes,
            _ => Vec::new(),
        };
        Failure::Crash(format!("{status}: {}", tail(&err)))
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        kill_group(self.child.id());
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The last lines of what a program had to say, the last one first.
fn tail(err: &[u8]) -> String {
    let err = String::from_utf8_lossy(err);
    err.lines().rev().take(3).collect::<Vec<_>>().join(" | ")
}

/// The response of an adapter that exited with `status` after writing
/// `out` and `err`.
fn read_response(
    status: std::process::ExitStatus,
    out: &[u8],
    err: &[u8],
) -> Result<Response, Failure> {
    if !status.success() {
        return Err(Failure::Crash(format!("{status}: {}", tail(err))));
    }
    read_answer(out)
}

/// The response that an adapter wrote.
fn read_answer(out: &[u8]) -> Result<Response, Failure> {
    let text = String::from_utf8_lossy(out);
    let body = text.trim();
    let value: serde_json::Value = serde_json::from_str(body)
        .map_err(|e| Failure::Protocol(format!("unreadable response: {e}")))?;
    if value.get("protocol").and_then(serde_json::Value::as_str) != Some(PROTOCOL) {
        return Err(Failure::Protocol(format!("response is not {PROTOCOL}")));
    }
    serde_json::from_value(value).map_err(|e| Failure::Protocol(format!("bad response: {e}")))
}

/// Write `response` as the protocol's one response line (for adapters
/// written in Rust against this crate, such as the test adapter).
///
/// # Errors
///
/// When stdout cannot be written.
pub fn respond(response: &Response) -> std::io::Result<()> {
    let mut value = serde_json::to_value(response).map_err(std::io::Error::other)?;
    if let Some(map) = value.as_object_mut() {
        map.insert("protocol".to_owned(), serde_json::Value::from(PROTOCOL));
    }
    let mut out = std::io::stdout().lock();
    serde_json::to_writer(&mut out, &value).map_err(std::io::Error::other)?;
    out.write_all(b"\n")
}

/// Answer requests line by line until stdin closes (for adapters written in Rust against
/// this crate). For each request `new` makes what a [`Request::Cancel`] reaches it by, and
/// `cancel` is called with that from another thread. After the answer it changes nothing.
///
/// # Errors
///
/// When stdout cannot be written.
pub fn serve<T: Clone + Send + 'static>(
    new: impl Fn() -> T + Send + 'static,
    cancel: impl Fn(&T) + Send + 'static,
    mut answer: impl FnMut(&str, &T) -> Response,
) -> std::io::Result<()> {
    // There are no threads in WebAssembly, so nothing can be cancelled there.
    if cfg!(target_family = "wasm") {
        for line in std::io::stdin().lines() {
            respond(&answer(&line?, &new()))?;
        }
        return Ok(());
    }
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let mut last = None;
        for line in std::io::stdin().lines().map_while(Result::ok) {
            if is_cancel(&line) {
                if let Some(request) = &last {
                    cancel(request);
                }
                continue;
            }
            let request = new();
            last = Some(request.clone());
            if tx.send((line, request)).is_err() {
                break;
            }
        }
    });
    for (line, request) in rx {
        respond(&answer(&line, &request))?;
    }
    Ok(())
}

/// Whether a line asks to give up the request that runs.
fn is_cancel(line: &str) -> bool {
    // A long one is a request with a part in it.
    line.len() < 1024
        && serde_json::from_str::<Envelope>(line)
            .is_ok_and(|e| e.protocol == PROTOCOL && e.request == Request::Cancel)
}
