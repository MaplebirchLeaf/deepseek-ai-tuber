//! Cold presentation boot uses neutral local state, never a fake playback session.
use serde_json::{Value, json};
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::PathBuf;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let root = std::env::temp_dir().join(format!(
            "stage-cold-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(root.join("Live2D")).unwrap();
        fs::write(root.join("profiles.json"), b"{}").unwrap();
        fs::write(
            root.join("config.json"),
            b"{\"runtime_storage\":{\"enabled\":false}}",
        )
        .unwrap();
        Self(root)
    }
    fn command(&self) -> Command {
        let mut command = Command::new(env!("CARGO_BIN_EXE_dafeiyu-stage-signal"));
        command
            .current_dir(&self.0)
            .args(["--port", "0", "--renderer-port", "0", "--root"])
            .arg(&self.0)
            .arg("--profiles")
            .arg(self.0.join("profiles.json"))
            .arg("--config")
            .arg(self.0.join("config.json"))
            .arg("--out")
            .arg(self.0.join("signals"));
        command
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
struct Running(Child);
impl Drop for Running {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
fn start(fixture: &Fixture) -> (Running, Vec<u16>) {
    let mut child = Running(
        fixture
            .command()
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap(),
    );
    let output = child.0.stdout.take().unwrap();
    let (send, receive) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for line in BufReader::new(output).lines().take(2) {
            let _ = send.send(line);
        }
    });
    let mut ports = Vec::new();
    for _ in 0..2 {
        let line = receive
            .recv_timeout(Duration::from_secs(5))
            .expect("stage did not become ready")
            .unwrap();
        let value: Value = serde_json::from_str(&line).unwrap();
        assert!(matches!(
            value["event"].as_str(),
            Some("RENDERER_READY" | "CAPTION_PRINTER_READY")
        ));
        ports.push(value["port"].as_u64().unwrap() as u16);
    }
    (child, ports)
}
fn exit_output(mut command: Command) -> (ExitStatus, Vec<u8>) {
    let mut child = Running(
        command
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap(),
    );
    let deadline = Instant::now() + Duration::from_secs(5);
    let status = loop {
        if let Some(status) = child.0.try_wait().unwrap() {
            break status;
        }
        assert!(
            Instant::now() < deadline,
            "inspection/rejected startup did not exit"
        );
        std::thread::sleep(Duration::from_millis(10));
    };
    let mut raw = Vec::new();
    child
        .0
        .stdout
        .take()
        .unwrap()
        .read_to_end(&mut raw)
        .unwrap();
    (status, raw)
}
fn get(port: u16) -> (u16, Value) {
    request(port, "/out/songroom/mouth.json")
}
fn request(port: u16, path: &str) -> (u16, Value) {
    let mut stream = TcpStream::connect(("127.0.0.1", port)).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).unwrap();
    let end = raw.windows(4).position(|p| p == b"\r\n\r\n").unwrap();
    let status = std::str::from_utf8(&raw[..end])
        .unwrap()
        .split_whitespace()
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    (status, serde_json::from_slice(&raw[end + 4..]).unwrap())
}
#[test]
fn isolated_http_keeps_actor_captions_and_mouths_independent_with_legacy_projection() {
    let fixture = Fixture::new();
    fs::create_dir(fixture.0.join("signals")).unwrap();
    let sample = |speaker: &str, id: &str| {
        json!({"updated_at":1,"peak":0.4,"source_pid":42,
        "session_count":1,"speaker":speaker,"playback_id":id})
    };
    let mut signal = sample("pet", &"b".repeat(32));
    signal["actors"] =
        json!({"main":sample("main", &"a".repeat(32)),"pet":sample("pet", &"b".repeat(32))});
    fs::write(fixture.0.join("signals/mouth.json"), signal.to_string()).unwrap();
    let (_child, ports) = start(&fixture);
    for port in &ports {
        assert_eq!(get(*port), (200, signal.clone()));
    }
    // READY messages identify the combined renderer first, then the signal listener.
    let port = ports[1];
    assert_eq!(
        request(
            port,
            &format!(
                "/send_message?content=main&speaker=main&order=10&playback_id={}",
                "a".repeat(32)
            )
        )
        .0,
        200
    );
    assert_eq!(
        request(
            port,
            &format!(
                "/send_message?content=pet&speaker=pet&order=11&playback_id={}",
                "b".repeat(32)
            )
        )
        .0,
        200
    );
    let state = request(port, "/state").1;
    assert_eq!(state["text"], "pet");
    assert_eq!(state["captions"]["main"]["text"], "main");
    assert_eq!(state["captions"]["pet"]["text"], "pet");
    assert_eq!(request(port, "/send_message?clear_all=1&order=20").0, 200);
    assert_eq!(
        request(port, "/send_message?content=old&speaker=pet&order=19").1["applied"],
        false
    );
    let state = request(port, "/state").1;
    for actor in ["main", "pet"] {
        assert_eq!(state["captions"][actor]["text"], "");
    }
}
#[test]
fn cold_boot_exposes_neutral_idle_on_both_ports_before_any_player() {
    let fixture = Fixture::new();
    let (_child, ports) = start(&fixture);
    for port in ports {
        assert_eq!(get(port), (200, json!({"peak":0.0,"session_count":0})));
    }
    let path = fixture.0.join("signals/mouth.json");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }
}
#[test]
fn startup_preserves_existing_active_signal_bytes_and_timestamp() {
    let fixture = Fixture::new();
    fs::create_dir(fixture.0.join("signals")).unwrap();
    let path = fixture.0.join("signals/mouth.json");
    let signal = json!({"peak":0.6,"session_count":1,"speaker":"pet","playback_id":"a".repeat(32)});
    let bytes = serde_json::to_vec(&signal).unwrap();
    fs::write(&path, &bytes).unwrap();
    let modified = fs::metadata(&path).unwrap().modified().unwrap();
    let (_child, ports) = start(&fixture);
    for port in ports {
        assert_eq!(get(port), (200, signal.clone()));
    }
    assert_eq!(fs::read(&path).unwrap(), bytes);
    assert_eq!(fs::metadata(&path).unwrap().modified().unwrap(), modified);
}
#[test]
fn inspection_flags_do_not_create_signal_files() {
    for flag in ["--renderer-capabilities", "--help"] {
        let fixture = Fixture::new();
        let mut command = Command::new(env!("CARGO_BIN_EXE_dafeiyu-stage-signal"));
        command
            .current_dir(&fixture.0)
            .arg(flag)
            .arg("--out")
            .arg(fixture.0.join("signals"));
        let (status, _) = exit_output(command);
        assert_eq!(status.code(), Some(if flag == "--help" { 2 } else { 0 }));
        assert!(!fixture.0.join("signals").exists() && !fixture.0.join("out").exists());
    }
}
#[cfg(unix)]
#[test]
fn a_signal_symlink_is_preserved_and_startup_is_rejected() {
    let fixture = Fixture::new();
    fs::create_dir(fixture.0.join("signals")).unwrap();
    let target = fixture.0.join("existing.json");
    fs::write(&target, b"{\"peak\":0.6}").unwrap();
    let path = fixture.0.join("signals/mouth.json");
    std::os::unix::fs::symlink(&target, &path).unwrap();
    let (status, output) = exit_output(fixture.command());
    assert!(!status.success());
    assert!(path.is_symlink());
    assert_eq!(fs::read(&target).unwrap(), b"{\"peak\":0.6}");
    assert!(!String::from_utf8_lossy(&output).contains("_READY"));
}

#[test]
fn invalid_existing_signal_and_failed_directory_creation_never_report_ready() {
    for invalid_signal in [true, false] {
        let fixture = Fixture::new();
        let path = if invalid_signal {
            fs::create_dir(fixture.0.join("signals")).unwrap();
            fixture.0.join("signals/mouth.json")
        } else {
            fixture.0.join("signals")
        };
        let bytes = b"preserve invalid existing bytes";
        fs::write(&path, bytes).unwrap();
        let (status, output) = exit_output(fixture.command());
        assert!(!status.success());
        assert!(!String::from_utf8_lossy(&output).contains("_READY"));
        assert_eq!(fs::read(path).unwrap(), bytes);
    }
}
