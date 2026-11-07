#![cfg(target_os = "linux")]

use deepseek_broadcaster_core::rpc::{RpcError, WorkerRpc};
use serde_json::{Value, json};
use std::fs;
use std::path::PathBuf;
use std::process::Command;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    mpsc,
};
use std::thread;
use std::time::{Duration, Instant};

const WAIT: Duration = Duration::from_secs(3);
const LIMIT: usize = 2 * 1024 * 1024;
const FAKE: &str = r#"
import json, os, pathlib, subprocess, sys, threading, time
mode, marker = sys.argv[1:]
lock, release = threading.Lock(), threading.Event()
if marker:
    pathlib.Path(marker+'.ready').write_text('ready')
def emit(value):
    with lock:
        sys.stdout.write(json.dumps(value, separators=(',', ':')) + '\n')
        sys.stdout.flush()
def reply(request):
    emit({'protocol':1,'rpc_id':request['rpc_id'],'ok':True,'result':request})
if mode == 'not_reading':
    pathlib.Path(marker).write_text(str(os.getpid()))
    time.sleep(60)
    sys.exit(0)
for line in sys.stdin:
    request=json.loads(line)
    if marker:
        with open(marker, 'a') as output:
            output.write(request['rpc_id']+'\n')
    if mode == 'concurrent' and request['op'] == 'provider':
        def provider(request=request):
            release.wait(3)
            reply(request)
        threading.Thread(target=provider).start()
    elif mode == 'concurrent':
        reply(request)
        release.set()
    elif mode == 'timeout':
        time.sleep(60)
    elif mode == 'eof':
        sys.exit(0)
    elif mode == 'malformed':
        sys.stdout.write('PRIVATE_BODY_NOT_AN_ERROR\n')
        sys.stdout.flush()
    elif mode == 'bad_id':
        emit({'protocol':1,'rpc_id':'r999','ok':True,'result':{}})
    elif mode == 'bad_protocol':
        emit({'protocol':2,'rpc_id':request['rpc_id'],'ok':True,'result':{}})
    elif mode == 'bad_ok':
        emit({'protocol':1,'rpc_id':request['rpc_id'],'ok':'yes','result':{}})
    elif mode == 'missing_result':
        emit({'protocol':1,'rpc_id':request['rpc_id'],'ok':True})
    elif mode == 'oversize':
        sys.stdout.write('x'*(2*1024*1024+1))
        sys.stdout.flush()
    elif mode == 'exact_limit':
        value={'protocol':1,'rpc_id':request['rpc_id'],'ok':True,'result':''}
        size=len(json.dumps(value, separators=(',', ':')))+1
        value['result']='x'*(2*1024*1024-size)
        emit(value)
    elif mode == 'pending':
        pass
    elif mode == 'classified_error':
        emit({'protocol':1,'rpc_id':request['rpc_id'],'ok':False,'error':request['reason']})
    elif mode == 'custom_reply':
        emit({'protocol':1,'rpc_id':request['rpc_id'],**request['response']})
    elif mode == 'error' and request['op'] == 'reject':
        emit({'protocol':1,'rpc_id':request['rpc_id'],'ok':False,'error':'not_ready'})
    else:
        reply(request)
if mode == 'graceful':
    pathlib.Path(marker).write_text('closed')
"#;

#[test]
fn only_429_accepts_a_bounded_typed_cooldown_without_closing_the_pipe() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("custom_reply", false);
    let client = worker.client();
    for seconds in [1, 300] {
        let error = client
            .call(
                "provider",
                json!({"response":{
            "ok":false,"error":"provider_rate_limited","retry_after_seconds":seconds}}),
                WAIT,
            )
            .unwrap_err();
        assert_eq!(error.code(), "rpc_provider_rate_limited");
        assert_eq!(error, RpcError::WorkerProviderRateLimited(seconds));
        assert!(client.is_healthy());
    }
}

#[test]
fn welcome_deadline_is_a_typed_rejection_on_a_healthy_pipe() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("classified_error", false);
    let client = worker.client();
    let error = client
        .call(
            "provider.complete",
            json!({"reason":"welcome_timeout"}),
            WAIT,
        )
        .unwrap_err();
    assert_eq!(error.code(), "rpc_welcome_timeout");
    assert!(client.is_healthy());
}

#[test]
fn retry_metadata_is_rejected_for_missing_extra_or_unbounded_error_shapes() {
    for response in [
        json!({"ok":false,"error":"provider_rate_limited"}),
        json!({"ok":false,"error":"provider_rate_limited","retry_after_seconds":0}),
        json!({"ok":false,"error":"provider_rate_limited","retry_after_seconds":301}),
        json!({"ok":false,"error":"provider_rate_limited","retry_after_seconds":true}),
        json!({"ok":false,"error":"provider_rate_limited","retry_after_seconds":"30"}),
        json!({"ok":false,"error":"provider_rate_limited","retry_after_seconds":30.5}),
        json!({"ok":false,"error":"provider_rate_limited","retry_after_seconds":30,"other":1}),
        json!({"ok":false,"error":"provider_failed","retry_after_seconds":30}),
        json!({"ok":true,"result":{},"retry_after_seconds":30}),
    ] {
        let fixture = Fixture::new();
        let worker = fixture.spawn("custom_reply", false);
        let client = worker.client();
        assert_eq!(
            client.call("provider", json!({"response":response}), WAIT),
            Err(RpcError::InvalidFrame)
        );
        assert!(!client.is_healthy());
    }
}

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        let path = std::env::temp_dir().join(format!(
            "rust-rpc-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
    fn marker(&self) -> PathBuf {
        self.0.join("fake-worker-marker")
    }
    fn spawn(&self, mode: &str, marker: bool) -> WorkerRpc {
        let mut command = Command::new("python3");
        command.args(["-u", "-c", FAKE, mode]);
        command.arg(if marker {
            self.marker().into_os_string()
        } else {
            "".into()
        });
        let worker = WorkerRpc::spawn(command).unwrap();
        if marker {
            let end = Instant::now() + WAIT;
            while !self.0.join("fake-worker-marker.ready").exists() {
                assert!(Instant::now() < end, "fake worker did not initialize");
                thread::sleep(Duration::from_millis(2));
            }
        }
        worker
    }
    fn wait_for_lines(&self, lines: usize) {
        let end = Instant::now() + WAIT;
        loop {
            let count = fs::read_to_string(self.marker())
                .unwrap_or_default()
                .lines()
                .count();
            if count >= lines {
                return;
            }
            assert!(Instant::now() < end, "fake worker did not receive requests");
            thread::sleep(Duration::from_millis(2));
        }
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn queued_notification_precedes_cancellation_in_the_single_pipe_fifo() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("concurrent", true);
    let client = worker.client();
    let cancel_client = client.clone();
    let (queued, observed) = mpsc::channel();
    let cancel = thread::spawn(move || {
        observed.recv_timeout(WAIT).unwrap();
        cancel_client
            .call("cancel", json!({"target":"unique-planning-id"}), WAIT)
            .unwrap()
    });
    let plan = client
        .call_with_queued(
            "provider",
            json!({"planning_id":"unique-planning-id"}),
            WAIT,
            || {
                queued.send(()).unwrap();
            },
        )
        .unwrap();
    let cancelled = cancel.join().unwrap();
    assert_eq!(plan["rpc_id"], "r1");
    assert_eq!(cancelled["rpc_id"], "r2");
    assert_eq!(fs::read_to_string(fixture.marker()).unwrap(), "r1\nr2\n");
    assert!(client.is_healthy());
}

#[test]
fn invalid_or_closed_requests_never_publish_a_queued_notification() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("echo", true);
    let client = worker.client();
    let mut notified = false;
    assert_eq!(
        client.call_with_queued("bad\noperation", json!({}), WAIT, || notified = true),
        Err(RpcError::InvalidRequest)
    );
    assert!(!notified);
    assert_eq!(
        client.call_with_queued("echo", Value::Null, WAIT, || notified = true),
        Err(RpcError::InvalidRequest)
    );
    assert!(!notified);
    drop(worker);
    assert_eq!(
        client.call_with_queued("echo", json!({}), WAIT, || notified = true),
        Err(RpcError::Closed)
    );
    assert!(!notified);
}

#[test]
fn real_pipes_match_out_of_order_replies_without_blocking_control() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("concurrent", true);
    let client = worker.client();
    let provider = client.clone();
    let pending = thread::spawn(move || provider.call("provider", json!({"value":"slow"}), WAIT));
    fixture.wait_for_lines(1);
    let control = client
        .call("control", json!({"value":"fast"}), WAIT)
        .unwrap();
    let provider = pending.join().unwrap().unwrap();
    assert_eq!(control["value"], "fast");
    assert_eq!(provider["value"], "slow");
    assert_eq!(provider["rpc_id"], "r1");
    assert_eq!(control["rpc_id"], "r2");
    assert!(client.is_healthy());
}

#[test]
fn writer_assigns_command_ids_from_the_actual_wire_order_only() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("echo", true);
    let client = worker.client();
    let threads: Vec<_> = (0..24)
        .map(|value| {
            let client = client.clone();
            thread::spawn(move || {
                client
                    .call(
                        "effect",
                        json!({"command_id":null,"value":value,"body":{"command_id":null}}),
                        WAIT,
                    )
                    .unwrap()
            })
        })
        .collect();
    for task in threads {
        let result = task.join().unwrap();
        let sequence = result["rpc_id"]
            .as_str()
            .unwrap()
            .strip_prefix('r')
            .unwrap();
        assert_eq!(result["command_id"], format!("cmd-{sequence}"));
        assert!(result["body"]["command_id"].is_null());
    }
    assert_eq!(
        fs::read_to_string(fixture.marker())
            .unwrap()
            .lines()
            .collect::<Vec<_>>(),
        (1..=24)
            .map(|number| format!("r{number}"))
            .collect::<Vec<_>>()
    );
}

#[test]
fn request_validation_cannot_overwrite_protocol_or_write_oversized_frames() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("echo", true);
    let client = worker.client();
    for key in ["protocol", "rpc_id", "op"] {
        assert_eq!(
            client.call("echo", json!({key:"overridden"}), WAIT),
            Err(RpcError::InvalidRequest)
        );
    }
    assert_eq!(
        client.call("echo", Value::Null, WAIT),
        Err(RpcError::InvalidRequest)
    );
    assert_eq!(
        client.call("bad\noperation", json!({}), WAIT),
        Err(RpcError::InvalidRequest)
    );
    assert_eq!(
        client.call("echo", json!({}), Duration::ZERO),
        Err(RpcError::InvalidRequest)
    );
    assert_eq!(
        client.call("echo", json!({"value":"x".repeat(LIMIT)}), WAIT),
        Err(RpcError::FrameTooLarge)
    );
    assert!(client.call("echo", json!({"value":"ok"}), WAIT).is_ok());
    assert_eq!(fs::read_to_string(fixture.marker()).unwrap(), "r1\n");
}

#[test]
fn timeout_closes_all_pending_calls_and_never_retries_or_accepts_new_calls() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("timeout", true);
    let client = worker.client();
    assert_eq!(
        client.call("provider", json!({}), Duration::from_millis(100)),
        Err(RpcError::Timeout)
    );
    assert!(!client.is_healthy());
    assert_eq!(
        client.call("provider", json!({}), WAIT),
        Err(RpcError::Closed)
    );
    assert_eq!(fs::read_to_string(fixture.marker()).unwrap(), "r1\n");
}

#[test]
fn one_timeout_wakes_another_pending_call_with_no_new_request() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("timeout", true);
    let client = worker.client();
    let first = client.clone();
    let pending =
        thread::spawn(move || first.call("provider", json!({}), Duration::from_millis(200)));
    fixture.wait_for_lines(1);
    assert_eq!(
        client.call("control", json!({}), WAIT),
        Err(RpcError::Timeout)
    );
    assert_eq!(pending.join().unwrap(), Err(RpcError::Timeout));
    assert!(!client.is_healthy());
    assert_eq!(client.call("new", json!({}), WAIT), Err(RpcError::Closed));
    assert_eq!(fs::read_to_string(fixture.marker()).unwrap(), "r1\n");
}

#[test]
fn a_stalled_pipe_writer_cannot_hold_the_caller_past_its_timeout() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("not_reading", true);
    fixture.wait_for_lines(1);
    let client = worker.client();
    let start = Instant::now();
    assert_eq!(
        client.call(
            "provider",
            json!({"value":"x".repeat(LIMIT/2)}),
            Duration::from_millis(100)
        ),
        Err(RpcError::Timeout)
    );
    assert!(start.elapsed() < WAIT);
    assert_eq!(
        client.call("control", json!({}), WAIT),
        Err(RpcError::Closed)
    );
}

#[test]
fn protocol_eof_and_bad_frames_fail_closed_with_fixed_errors() {
    for (mode, expected) in [
        ("eof", RpcError::EndOfStream),
        ("malformed", RpcError::InvalidFrame),
        ("bad_id", RpcError::InvalidFrame),
        ("bad_protocol", RpcError::InvalidFrame),
        ("bad_ok", RpcError::InvalidFrame),
        ("missing_result", RpcError::InvalidFrame),
        ("oversize", RpcError::FrameTooLarge),
    ] {
        let fixture = Fixture::new();
        let worker = fixture.spawn(mode, false);
        let client = worker.client();
        let error = client.call("provider", json!({}), WAIT).unwrap_err();
        assert_eq!(error, expected, "{mode}");
        assert!(!error.to_string().contains("PRIVATE_BODY"));
        assert!(!client.is_healthy());
        assert_eq!(client.call("echo", json!({}), WAIT), Err(RpcError::Closed));
    }
}

#[test]
fn a_complete_response_at_the_two_mib_inclusive_limit_is_accepted() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("exact_limit", false);
    let result = worker.client().call("echo", json!({}), WAIT).unwrap();
    assert!(result.as_str().unwrap().len() > LIMIT - 256);
}

#[test]
fn remote_rejection_is_bounded_and_does_not_corrupt_the_channel() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("error", false);
    let client = worker.client();
    assert_eq!(
        client.call("reject", json!({}), WAIT),
        Err(RpcError::WorkerRejected)
    );
    assert!(client.is_healthy());
    assert!(client.call("echo", json!({}), WAIT).is_ok());
}

#[test]
fn pending_calls_are_bounded_and_owner_drop_wakes_every_waiter() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("pending", true);
    let client = worker.client();
    let tasks: Vec<_> = (0..32)
        .map(|_| {
            let client = client.clone();
            thread::spawn(move || client.call("pending", json!({}), WAIT))
        })
        .collect();
    fixture.wait_for_lines(32);
    assert_eq!(
        client.call("overflow", json!({}), WAIT),
        Err(RpcError::PendingLimit)
    );
    drop(worker);
    for task in tasks {
        assert_eq!(task.join().unwrap(), Err(RpcError::Closed));
    }
    assert_eq!(client.call("echo", json!({}), WAIT), Err(RpcError::Closed));
}

#[test]
fn drop_closes_stdin_for_cleanup_or_reaps_its_own_unresponsive_child() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("graceful", true);
    worker.client().call("echo", json!({}), WAIT).unwrap();
    drop(worker);
    assert_eq!(fs::read_to_string(fixture.marker()).unwrap(), "closed");

    let fixture = Fixture::new();
    let worker = fixture.spawn("not_reading", true);
    fixture.wait_for_lines(1);
    let pid = fs::read_to_string(fixture.marker()).unwrap();
    let start = Instant::now();
    drop(worker);
    assert!(start.elapsed() < Duration::from_secs(4));
    assert!(!PathBuf::from(format!("/proc/{pid}")).exists());
}

#[test]
fn spawn_errors_do_not_disclose_the_worker_path() {
    let command = Command::new("/NONEXISTENT_PRIVATE_WORKER_PATH");
    let error = match WorkerRpc::spawn(command) {
        Ok(_) => panic!("missing executable was accepted"),
        Err(error) => error,
    };
    assert_eq!(error, RpcError::SpawnFailed);
    assert!(!error.to_string().contains("PRIVATE_WORKER"));
}

#[test]
fn known_worker_failure_codes_remain_diagnostic_without_echoing_arbitrary_text() {
    let fixture = Fixture::new();
    let worker = fixture.spawn("classified_error", false);
    let client = worker.client();
    for (reason, expected) in [
        ("provider_failed", "rpc_provider_failed"),
        ("provider_unavailable", "rpc_provider_unavailable"),
        ("provider_cooling_down", "rpc_provider_cooling_down"),
        ("provider_unconfigured", "rpc_provider_unconfigured"),
        ("invalid_provider_request", "rpc_invalid_provider_request"),
        ("game_failed", "rpc_game_failed"),
        ("synthesis_failed", "rpc_synthesis_failed"),
        ("private_body", "rpc_worker_rejected"),
    ] {
        let error = client
            .call("reject", json!({"reason":reason}), WAIT)
            .unwrap_err();
        assert_eq!(error.code(), expected);
        assert!(client.is_healthy());
    }
}
