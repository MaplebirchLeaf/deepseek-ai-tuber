//! Bounded JSONL transport to one owned capability worker. This module selects
//! no provider, reads no configuration and retries no request. A timeout leaves
//! the side effect's outcome unknown, closes the channel and requires host action.
use serde_json::{Map, Value};
use std::collections::HashMap;
use std::fs::File;
use std::io::{self, Read, Write};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex, MutexGuard, mpsc};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

const MAX_FRAME: usize = 2 * 1024 * 1024;
const MAX_PENDING: usize = 32;
const POLL: Duration = Duration::from_millis(2);
const CLOSE_GRACE: Duration = Duration::from_secs(2);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum RpcError {
    SpawnFailed,
    UnsupportedPlatform,
    InvalidRequest,
    FrameTooLarge,
    PendingLimit,
    Timeout,
    Closed,
    EndOfStream,
    InvalidFrame,
    Io,
    WorkerRejected,
    WorkerProviderFailed,
    WorkerProviderUnavailable,
    WorkerProviderCoolingDown,
    WorkerWelcomeTimeout,
    WorkerProviderRateLimited(u16),
    WorkerProviderPreempted,
    WorkerProviderUnconfigured,
    WorkerInvalidProviderRequest,
    WorkerGameFailed,
    WorkerSynthesisFailed,
}
impl RpcError {
    pub fn code(self) -> &'static str {
        match self {
            Self::SpawnFailed => "rpc_spawn_failed",
            Self::UnsupportedPlatform => "rpc_unsupported_platform",
            Self::InvalidRequest => "rpc_invalid_request",
            Self::FrameTooLarge => "rpc_frame_too_large",
            Self::PendingLimit => "rpc_pending_limit",
            Self::Timeout => "rpc_timeout",
            Self::Closed => "rpc_closed",
            Self::EndOfStream => "rpc_end_of_stream",
            Self::InvalidFrame => "rpc_invalid_frame",
            Self::Io => "rpc_io_failed",
            Self::WorkerRejected => "rpc_worker_rejected",
            Self::WorkerProviderFailed => "rpc_provider_failed",
            Self::WorkerProviderUnavailable => "rpc_provider_unavailable",
            Self::WorkerProviderCoolingDown => "rpc_provider_cooling_down",
            Self::WorkerWelcomeTimeout => "rpc_welcome_timeout",
            Self::WorkerProviderRateLimited(_) => "rpc_provider_rate_limited",
            Self::WorkerProviderPreempted => "rpc_provider_preempted",
            Self::WorkerProviderUnconfigured => "rpc_provider_unconfigured",
            Self::WorkerInvalidProviderRequest => "rpc_invalid_provider_request",
            Self::WorkerGameFailed => "rpc_game_failed",
            Self::WorkerSynthesisFailed => "rpc_synthesis_failed",
        }
    }
}
impl std::fmt::Display for RpcError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.code())
    }
}
impl std::error::Error for RpcError {}

type Reply = Result<Value, RpcError>;
struct State {
    healthy: bool,
    next_ticket: u64,
    waiting: HashMap<u64, mpsc::Sender<Reply>>,
    wire: HashMap<String, u64>,
}
struct Shared {
    state: Mutex<State>,
    sender: Mutex<Option<mpsc::SyncSender<Task>>>,
    child: Mutex<Option<Child>>,
}
struct Task {
    ticket: u64,
    op: String,
    payload: Map<String, Value>,
    deadline: Instant,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}
impl Shared {
    fn healthy(&self) -> bool {
        lock(&self.state).healthy
    }
    fn stop(&self, error: RpcError, kill: bool) {
        let waiting = {
            let mut state = lock(&self.state);
            if !state.healthy {
                return;
            }
            state.healthy = false;
            state.wire.clear();
            std::mem::take(&mut state.waiting)
        };
        lock(&self.sender).take();
        for (_, sender) in waiting {
            let _ = sender.send(Err(error));
        }
        if kill && let Some(child) = lock(&self.child).as_mut() {
            let _ = child.kill();
        }
    }
    fn reject(&self, ticket: u64, error: RpcError) {
        if let Some(sender) = lock(&self.state).waiting.remove(&ticket) {
            let _ = sender.send(Err(error));
        }
    }
}

/// Clones share one bounded channel; they do not keep a dropped worker owner alive.
#[derive(Clone)]
pub struct RpcClient {
    shared: Arc<Shared>,
}
impl RpcClient {
    pub fn is_healthy(&self) -> bool {
        self.shared.healthy()
    }

    /// Payload is an object of top-level fields. Protocol/op/rpc_id are reserved.
    /// A top-level command_id:null is filled by the single writer as cmd-N, with
    /// the same N as rpc_id:rN. Nested body fields are never rewritten.
    pub fn call(&self, op: &str, payload: Value, timeout: Duration) -> Reply {
        self.call_with_queued(op, payload, timeout, || {})
    }

    /// Runs a short synchronous notification after the task enters the writer's
    /// FIFO, with the sender lock released, before waiting for its response.
    /// This is not proof of a successful pipe write or remote operation. A later
    /// encoding/write failure keeps its original result and timeout semantics.
    pub fn call_with_queued(
        &self,
        op: &str,
        payload: Value,
        timeout: Duration,
        on_queued: impl FnOnce(),
    ) -> Reply {
        let deadline = Instant::now()
            .checked_add(timeout)
            .filter(|_| !timeout.is_zero())
            .ok_or(RpcError::InvalidRequest)?;
        if op.is_empty()
            || op.len() > 64
            || !op
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._:-".contains(&b))
        {
            return Err(RpcError::InvalidRequest);
        }
        let Value::Object(payload) = payload else {
            return Err(RpcError::InvalidRequest);
        };
        if ["protocol", "rpc_id", "op"]
            .iter()
            .any(|key| payload.contains_key(*key))
        {
            return Err(RpcError::InvalidRequest);
        }
        let (sender, receiver) = mpsc::channel();
        let ticket = {
            let mut state = lock(&self.shared.state);
            if !state.healthy {
                return Err(RpcError::Closed);
            }
            if state.waiting.len() >= MAX_PENDING {
                return Err(RpcError::PendingLimit);
            }
            let ticket = state.next_ticket;
            state.next_ticket = ticket.checked_add(1).ok_or(RpcError::Closed)?;
            state.waiting.insert(ticket, sender);
            ticket
        };
        let task = Task {
            ticket,
            op: op.into(),
            payload,
            deadline,
        };
        let queued = match lock(&self.shared.sender).as_ref() {
            Some(sender) => sender.try_send(task),
            None => {
                self.shared.reject(ticket, RpcError::Closed);
                return Err(RpcError::Closed);
            }
        };
        if let Err(error) = queued {
            match error {
                mpsc::TrySendError::Full(_) => {
                    self.shared.reject(ticket, RpcError::PendingLimit);
                    return Err(RpcError::PendingLimit);
                }
                mpsc::TrySendError::Disconnected(_) => {
                    self.shared.stop(RpcError::Io, true);
                    return Err(RpcError::Io);
                }
            }
        }
        on_queued();
        let remaining = deadline.saturating_duration_since(Instant::now());
        match receiver.recv_timeout(remaining) {
            Ok(result) => result,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.shared.stop(RpcError::Timeout, true);
                Err(RpcError::Timeout)
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                self.shared.stop(RpcError::EndOfStream, true);
                Err(RpcError::EndOfStream)
            }
        }
    }
}

/// Owns exactly the spawned child. Closing drops stdin for normal EOF cleanup;
/// after two seconds it kills/reaps only that child and joins its pipe threads.
pub struct WorkerRpc {
    shared: Arc<Shared>,
    reader: Option<JoinHandle<()>>,
    writer: Option<JoinHandle<()>>,
}
impl WorkerRpc {
    pub fn spawn(command: Command) -> Result<Self, RpcError> {
        #[cfg(not(target_os = "linux"))]
        {
            let _ = command;
            Err(RpcError::UnsupportedPlatform)
        }
        #[cfg(target_os = "linux")]
        {
            Self::spawn_linux(command)
        }
    }

    #[cfg(target_os = "linux")]
    fn spawn_linux(mut command: Command) -> Result<Self, RpcError> {
        use std::os::fd::AsRawFd;
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .map_err(|_| RpcError::SpawnFailed)?;
        let stdin = child.stdin.take().ok_or(RpcError::Io)?;
        let stdout = child.stdout.take().ok_or(RpcError::Io)?;
        let (sender, receiver) = mpsc::sync_channel(MAX_PENDING);
        let shared = Arc::new(Shared {
            state: Mutex::new(State {
                healthy: true,
                next_ticket: 1,
                waiting: HashMap::new(),
                wire: HashMap::new(),
            }),
            sender: Mutex::new(Some(sender)),
            child: Mutex::new(Some(child)),
        });
        let mut owner = Self {
            shared: shared.clone(),
            reader: None,
            writer: None,
        };
        let pipes = (|| {
            Ok::<_, RpcError>((
                nonblocking_pipe(stdin.as_raw_fd(), true)?,
                nonblocking_pipe(stdout.as_raw_fd(), false)?,
            ))
        })();
        drop(stdin);
        drop(stdout);
        let (stdin, stdout) = match pipes {
            Ok(pipes) => pipes,
            Err(error) => {
                shared.stop(error, true);
                return Err(error);
            }
        };
        let writer_shared = shared.clone();
        owner.writer = Some(
            thread::Builder::new()
                .name("capability-rpc-writer".into())
                .spawn(move || writer_loop(stdin, receiver, writer_shared))
                .map_err(|_| {
                    shared.stop(RpcError::Io, true);
                    RpcError::Io
                })?,
        );
        owner.reader = Some(
            thread::Builder::new()
                .name("capability-rpc-reader".into())
                .spawn(move || reader_loop(stdout, shared.clone()))
                .map_err(|_| {
                    owner.shared.stop(RpcError::Io, true);
                    RpcError::Io
                })?,
        );
        Ok(owner)
    }

    pub fn client(&self) -> RpcClient {
        RpcClient {
            shared: self.shared.clone(),
        }
    }
    pub fn is_healthy(&self) -> bool {
        self.shared.healthy()
    }
    pub fn close(&mut self) {
        self.shared.stop(RpcError::Closed, false);
        let deadline = Instant::now() + CLOSE_GRACE;
        loop {
            let exited = {
                let mut child = lock(&self.shared.child);
                match child.as_mut() {
                    None => true,
                    Some(child) => match child.try_wait() {
                        Ok(Some(_)) => true,
                        Ok(None) => false,
                        Err(_) => {
                            let _ = child.kill();
                            let _ = child.wait();
                            true
                        }
                    },
                }
            };
            if exited {
                break;
            }
            if Instant::now() >= deadline {
                if let Some(child) = lock(&self.shared.child).as_mut() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
                break;
            }
            thread::sleep(POLL);
        }
        lock(&self.shared.child).take();
        if let Some(writer) = self.writer.take() {
            let _ = writer.join();
        }
        if let Some(reader) = self.reader.take() {
            let _ = reader.join();
        }
    }
}
impl Drop for WorkerRpc {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(target_os = "linux")]
fn nonblocking_pipe(fd: std::os::fd::RawFd, write: bool) -> Result<File, RpcError> {
    use std::os::unix::fs::OpenOptionsExt;
    // Reopen only our own pipe FD. Nonblocking I/O lets both threads exit even if
    // another process inherited a pipe end; no unsafe fcntl or global process kill.
    let mut options = std::fs::OpenOptions::new();
    options.read(!write).write(write).custom_flags(0x800); // Linux O_NONBLOCK.
    options
        .open(format!("/proc/self/fd/{fd}"))
        .map_err(|_| RpcError::Io)
}

struct Frame(Vec<u8>);
impl Write for Frame {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if self.0.len().saturating_add(bytes.len()) >= MAX_FRAME {
            return Err(io::Error::new(io::ErrorKind::FileTooLarge, "frame limit"));
        }
        self.0.extend_from_slice(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}
fn encode(task: &mut Task, sequence: u64) -> Result<Vec<u8>, RpcError> {
    let mut payload = std::mem::take(&mut task.payload);
    payload.insert("protocol".into(), Value::from(1));
    payload.insert("rpc_id".into(), Value::from(format!("r{sequence}")));
    payload.insert("op".into(), Value::from(std::mem::take(&mut task.op)));
    if payload.get("command_id") == Some(&Value::Null) {
        payload.insert("command_id".into(), Value::from(format!("cmd-{sequence}")));
    }
    let mut frame = Frame(Vec::with_capacity(4096));
    serde_json::to_writer(&mut frame, &payload).map_err(|_| RpcError::FrameTooLarge)?;
    frame.0.push(b'\n');
    Ok(frame.0)
}

fn writer_loop(mut stdin: File, receiver: mpsc::Receiver<Task>, shared: Arc<Shared>) {
    let mut sequence = 1u64;
    while let Ok(mut task) = receiver.recv() {
        if !shared.healthy() {
            return;
        }
        if Instant::now() >= task.deadline {
            shared.stop(RpcError::Timeout, true);
            return;
        }
        let frame = match encode(&mut task, sequence) {
            Ok(frame) => frame,
            Err(error) => {
                shared.reject(task.ticket, error);
                continue;
            }
        };
        {
            let mut state = lock(&shared.state);
            if !state.healthy {
                return;
            }
            state.wire.insert(format!("r{sequence}"), task.ticket);
        }
        sequence = match sequence.checked_add(1) {
            Some(next) => next,
            None => {
                shared.stop(RpcError::Closed, true);
                return;
            }
        };
        let mut offset = 0;
        while offset < frame.len() {
            if !shared.healthy() {
                return;
            }
            if Instant::now() >= task.deadline {
                shared.stop(RpcError::Timeout, true);
                return;
            }
            match stdin.write(&frame[offset..]) {
                Ok(0) => {
                    shared.stop(RpcError::Io, true);
                    return;
                }
                Ok(length) => offset += length,
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => thread::sleep(POLL),
                Err(_) => {
                    shared.stop(RpcError::Io, true);
                    return;
                }
            }
        }
    }
}

fn dispatch(line: &[u8], shared: &Shared) -> Result<(), RpcError> {
    let Value::Object(mut frame) =
        serde_json::from_slice(line).map_err(|_| RpcError::InvalidFrame)?
    else {
        return Err(RpcError::InvalidFrame);
    };
    let rate_limited = frame.get("ok").and_then(Value::as_bool) == Some(false)
        && frame.get("error").and_then(Value::as_str) == Some("provider_rate_limited");
    if frame.len() != if rate_limited { 5 } else { 4 }
        || frame.get("protocol").and_then(Value::as_u64) != Some(1)
    {
        return Err(RpcError::InvalidFrame);
    }
    let id = frame
        .get("rpc_id")
        .and_then(Value::as_str)
        .ok_or(RpcError::InvalidFrame)?
        .to_string();
    let digits = id.strip_prefix('r').ok_or(RpcError::InvalidFrame)?;
    if digits.is_empty()
        || digits.starts_with('0')
        || !digits.bytes().all(|b| b.is_ascii_digit())
        || digits.parse::<u64>().is_err()
    {
        return Err(RpcError::InvalidFrame);
    }
    let result = match frame.get("ok").and_then(Value::as_bool) {
        Some(true) => Ok(frame.remove("result").ok_or(RpcError::InvalidFrame)?),
        Some(false) => {
            let error = frame
                .get("error")
                .and_then(Value::as_str)
                .ok_or(RpcError::InvalidFrame)?;
            if error.is_empty()
                || error.len() > 64
                || !error
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
            {
                return Err(RpcError::InvalidFrame);
            }
            // Only fixed capability categories are exposed to status/logging.
            // Unknown worker text is never echoed, even if syntactically valid.
            Err(match error {
                "provider_failed" => RpcError::WorkerProviderFailed,
                "provider_unavailable" => RpcError::WorkerProviderUnavailable,
                "provider_cooling_down" => RpcError::WorkerProviderCoolingDown,
                "welcome_timeout" => RpcError::WorkerWelcomeTimeout,
                "provider_rate_limited" => {
                    let seconds = frame
                        .get("retry_after_seconds")
                        .and_then(Value::as_u64)
                        .filter(|seconds| (1..=300).contains(seconds))
                        .ok_or(RpcError::InvalidFrame)?;
                    RpcError::WorkerProviderRateLimited(seconds as u16)
                }
                "provider_preempted" => RpcError::WorkerProviderPreempted,
                "provider_unconfigured" => RpcError::WorkerProviderUnconfigured,
                "invalid_provider_request" => RpcError::WorkerInvalidProviderRequest,
                "game_failed" => RpcError::WorkerGameFailed,
                "synthesis_failed" => RpcError::WorkerSynthesisFailed,
                _ => RpcError::WorkerRejected,
            })
        }
        None => return Err(RpcError::InvalidFrame),
    };
    let sender = {
        let mut state = lock(&shared.state);
        if !state.healthy {
            return Ok(());
        }
        let ticket = state.wire.remove(&id).ok_or(RpcError::InvalidFrame)?;
        state
            .waiting
            .remove(&ticket)
            .ok_or(RpcError::InvalidFrame)?
    };
    let _ = sender.send(result);
    Ok(())
}

fn reader_loop(mut stdout: File, shared: Arc<Shared>) {
    let mut chunk = [0; 8192];
    let mut line = Vec::with_capacity(4096);
    while shared.healthy() {
        match stdout.read(&mut chunk) {
            Ok(0) => {
                shared.stop(
                    if line.is_empty() {
                        RpcError::EndOfStream
                    } else {
                        RpcError::InvalidFrame
                    },
                    true,
                );
                return;
            }
            Ok(length) => {
                for byte in &chunk[..length] {
                    if *byte == b'\n' {
                        if line.len() >= MAX_FRAME {
                            shared.stop(RpcError::FrameTooLarge, true);
                            return;
                        }
                        if let Err(error) = dispatch(&line, &shared) {
                            shared.stop(error, true);
                            return;
                        }
                        line.clear();
                    } else {
                        if line.len() >= MAX_FRAME {
                            shared.stop(RpcError::FrameTooLarge, true);
                            return;
                        }
                        line.push(*byte);
                    }
                }
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => thread::sleep(POLL),
            Err(_) => {
                shared.stop(RpcError::Io, true);
                return;
            }
        }
    }
}

#[cfg(test)]
mod queued_tests {
    use super::*;
    use serde_json::json;

    fn client(sender: mpsc::SyncSender<Task>) -> RpcClient {
        RpcClient {
            shared: Arc::new(Shared {
                state: Mutex::new(State {
                    healthy: true,
                    next_ticket: 1,
                    waiting: HashMap::new(),
                    wire: HashMap::new(),
                }),
                sender: Mutex::new(Some(sender)),
                child: Mutex::new(None),
            }),
        }
    }

    #[test]
    fn failed_enqueue_does_not_publish_a_notification_or_leave_a_waiter() {
        for disconnected in [false, true] {
            let (sender, receiver) = mpsc::sync_channel(0);
            let mut receiver = Some(receiver);
            if disconnected {
                drop(receiver.take());
            }
            let client = client(sender);
            let mut notified = false;
            let result = client.call_with_queued("plan", json!({}), Duration::from_secs(1), || {
                notified = true
            });
            assert_eq!(
                result,
                Err(if disconnected {
                    RpcError::Io
                } else {
                    RpcError::PendingLimit
                })
            );
            assert!(!notified);
            assert!(lock(&client.shared.state).waiting.is_empty());
            assert_eq!(client.is_healthy(), !disconnected);
        }
    }

    #[test]
    fn queued_callback_runs_outside_the_sender_lock() {
        let (sender, _receiver) = mpsc::sync_channel(1);
        let client = client(sender);
        let result = client.call_with_queued("plan", json!({}), Duration::from_secs(1), || {
            assert!(client.shared.sender.try_lock().is_ok());
            client.shared.reject(1, RpcError::WorkerRejected);
        });
        assert_eq!(result, Err(RpcError::WorkerRejected));
    }
}
