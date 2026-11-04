//! Real Rust binary + Python Mock capability pipes + loopback HTTP only.
//! Profiles/databases are synthetic private fixtures. No provider/TTS/game I/O.
use rusqlite::Connection;
use serde_json::{Value, json};
use std::fs;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::os::unix::fs::{PermissionsExt, symlink};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::thread;
use std::time::{Duration, Instant};

static NEXT: AtomicU64 = AtomicU64::new(1);
struct Host {
    root: PathBuf,
    profile: PathBuf,
    database: PathBuf,
    port: u16,
    child: Option<Child>,
}
impl Host {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "host-process-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .canonicalize()
            .unwrap();
        fs::create_dir(root.join("configs")).unwrap();
        fs::copy(
            repo.join("configs/broadcast_rules.json"),
            root.join("configs/broadcast_rules.json"),
        )
        .unwrap();
        symlink(repo.join("src"), root.join("src")).unwrap();
        let port = free_port();
        let mut callback_port = free_port();
        while callback_port == port {
            callback_port = free_port();
        }
        let database = root.join("events.db");
        let db = Connection::open(&database).unwrap();
        db.execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY, character_id TEXT NOT NULL, channel TEXT NOT NULL, session_id TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL, created_at REAL NOT NULL);
            INSERT INTO conversation_turns VALUES(1,'main','live','观众甲','旧公开问题','旧公开回答',1.25);
            INSERT INTO conversation_turns VALUES(2,'pet','live','观众甲','小鲸鱼旧问题','小鲸鱼旧回答',2.5);
            INSERT INTO conversation_turns VALUES(3,'main','qq','私聊测试','私聊问题标记','私聊回答标记',3.75);
            CREATE TABLE unrelated_history(value TEXT); INSERT INTO unrelated_history VALUES('preserve fixture');").unwrap();
        drop(db);
        fs::set_permissions(&database, fs::Permissions::from_mode(0o600)).unwrap();
        let profile = root.join("profile.json");
        let data = json!({"api_ip":"127.0.0.1","api_port":port,"webui":{"ip":"127.0.0.1","port":callback_port},
            "database":{"path":"events.db"},"runtime_storage":{"enabled":true},
            "runtime_control":{"start_paused":false,"min_interval_seconds":0,"min_speech_interval_seconds":0,"max_pending":8},
            "chatgpt":{"model":"mock","preset":"你是大鲸鱼，使用自己的口吻。","request_limit":20,"max_tokens":128,
                "memory":{"enabled":true,"persist":true,"max_turns":8,"quick_replies":{"你好":"大鲸鱼专属问好。"}}},
            "small_character":{"preset":"你是小鲸鱼，使用独立的口吻。","autonomy":{"enabled":false},
                "memory":{"enabled":true,"persist":true,"max_turns":8,"quick_replies":{"你好":"小鲸鱼专属问好。"}}},
            "game_agent":{"enable":false,"autonomy":{"enabled":false}},
            "openai":{"api_key":"SYNTHETIC_NEVER_USED","api":"https://provider.invalid"}});
        fs::write(&profile, serde_json::to_vec(&data).unwrap()).unwrap();
        fs::set_permissions(&profile, fs::Permissions::from_mode(0o600)).unwrap();
        Self {
            root,
            profile,
            database,
            port,
            child: None,
        }
    }
    fn command(&self) -> Command {
        let mut command = Command::new(env!("CARGO_BIN_EXE_deepseek-broadcaster"));
        command
            .arg("--root")
            .arg(&self.root)
            .arg("--config")
            .arg(&self.profile)
            .arg("--python")
            .arg(python())
            .arg("--port")
            .arg(self.port.to_string())
            .arg("--mock-provider")
            .arg("--no-audio");
        command
    }
    fn migrate(&self) {
        let result = self.command().arg("--migrate-memory").output().unwrap();
        assert!(
            result.status.success(),
            "migration failed: {}",
            String::from_utf8_lossy(&result.stderr)
        );
        let backups: Vec<_> = fs::read_dir(self.root.join("migration")).unwrap().collect();
        assert_eq!(backups.len(), 1);
        let backup = backups[0].as_ref().unwrap().path();
        assert_eq!(
            fs::metadata(&backup).unwrap().permissions().mode() & 0o777,
            0o600
        );
        let db = Connection::open(backup).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            3
        );
    }
    fn start(&mut self) {
        let diagnostics = fs::File::create(self.root.join("process.stderr")).unwrap();
        self.child = Some(
            self.command()
                .stdout(Stdio::null())
                .stderr(Stdio::from(diagnostics))
                .spawn()
                .unwrap(),
        );
        let deadline = Instant::now() + Duration::from_secs(12);
        loop {
            if let Ok((status, body)) =
                self.try_request("GET", "/runtime/status", Value::Null, None)
                && status == 200
                && body["data"]["ready"] == true
            {
                break;
            }
            if let Some(status) = self.child.as_mut().unwrap().try_wait().unwrap() {
                panic!(
                    "host exited {status}: {}",
                    fs::read_to_string(self.root.join("process.stderr")).unwrap()
                );
            }
            assert!(Instant::now() < deadline, "host did not become ready");
            thread::sleep(Duration::from_millis(25));
        }
    }
    fn try_request(
        &self,
        method: &str,
        path: &str,
        body: Value,
        origin: Option<&str>,
    ) -> Result<(u16, Value), std::io::Error> {
        let mut socket = TcpStream::connect_timeout(
            &SocketAddr::from(([127, 0, 0, 1], self.port)),
            Duration::from_millis(100),
        )?;
        socket.set_read_timeout(Some(Duration::from_secs(8)))?;
        let raw = if body.is_null() {
            Vec::new()
        } else {
            serde_json::to_vec(&body).unwrap()
        };
        let origin = origin
            .map(|v| format!("Origin: {v}\r\n"))
            .unwrap_or_default();
        let header = format!(
            "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n{origin}\r\n",
            self.port,
            raw.len()
        );
        socket.write_all(header.as_bytes())?;
        socket.write_all(&raw)?;
        let mut response = Vec::new();
        socket.read_to_end(&mut response)?;
        let split = response
            .windows(4)
            .position(|p| p == b"\r\n\r\n")
            .expect("HTTP headers");
        let headers = std::str::from_utf8(&response[..split]).unwrap();
        let status = headers.split_whitespace().nth(1).unwrap().parse().unwrap();
        Ok((
            status,
            serde_json::from_slice(&response[split + 4..]).unwrap(),
        ))
    }
    fn request(&self, method: &str, path: &str, body: Value) -> (u16, Value) {
        self.try_request(method, path, body, None).unwrap()
    }
    fn control(&self, action: &str) -> (u16, Value) {
        self.request("POST", "/runtime/control", json!({"action":action}))
    }
    fn status(&self) -> Value {
        let (code, value) = self.request("GET", "/runtime/status", Value::Null);
        assert_eq!(code, 200);
        value["data"].clone()
    }
    fn llm(&self, actor: &str, question: &str, username: &str) -> (u16, Value) {
        self.request(
            "POST",
            "/llm",
            json!({"actor":actor,"content":question,"username":username}),
        )
    }
}
impl Drop for Host {
    fn drop(&mut self) {
        if let Some(child) = self.child.as_mut() {
            let _ = child.kill();
            let _ = child.wait();
        }
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn free_port() -> u16 {
    TcpListener::bind(("127.0.0.1", 0))
        .unwrap()
        .local_addr()
        .unwrap()
        .port()
}
fn python() -> PathBuf {
    if let Some(path) = std::env::var_os("DEEPSEEK_TEST_PYTHON") {
        return PathBuf::from(path);
    }
    let local = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../.venv/bin/python");
    if local.exists() {
        return local;
    }
    let result = Command::new("python3")
        .args(["-c", "import sys;print(sys.executable)"])
        .output()
        .unwrap();
    assert!(result.status.success());
    PathBuf::from(String::from_utf8(result.stdout).unwrap().trim())
}

#[test]
fn broadcast_status_is_stage_readonly_and_manual_events_never_become_real() {
    let mut host = Host::new();
    host.migrate();
    host.start();
    let stage = "http://127.0.0.1:12345";
    let (code, initial) = host
        .try_request("GET", "/broadcast/status", Value::Null, Some(stage))
        .unwrap();
    assert_eq!(code, 200, "{initial}");
    assert_eq!(initial["data"]["connection"], "disconnected");
    assert_eq!(initial["data"]["today"], json!({"fish_food":0,"entries":0}));
    assert_eq!(
        host.try_request("POST", "/broadcast/status", json!({}), Some(stage))
            .unwrap()
            .0,
        403
    );
    assert_eq!(
        host.try_request("GET", "/runtime/status", Value::Null, Some(stage))
            .unwrap()
            .0,
        403
    );
    assert_eq!(host.control("resume").0, 200);
    for (kind, quantity) in [("gift", 3), ("entrance", 1), ("comment", 1)] {
        let body = json!({"type":kind,"data":{"event_id":format!("manual-{kind}"),"username":"模拟观众","content":"本地模拟互动","quantity":quantity}});
        assert_eq!(host.request("POST", "/send", body.clone()).0, 200);
        assert_eq!(host.request("POST", "/send", body).0, 200);
    }
    let (_, result) = host
        .try_request("GET", "/broadcast/status", Value::Null, Some(stage))
        .unwrap();
    assert_eq!(result["data"]["today"], json!({"fish_food":0,"entries":0}));
    assert_eq!(
        result["data"]["simulation"],
        json!({"fish_food":3,"entries":1})
    );
    let recent = result["data"]["recent"].as_array().unwrap();
    assert_eq!(recent.len(), 3);
    assert!(
        recent
            .iter()
            .all(|item| item["simulated"] == true && item["status"] == "received")
    );
    assert!(result.to_string().contains("非金额"));
    for fields in [
        json!({"quantity":0}),
        json!({"quantity":10001}),
        json!({"quantity":true}),
        json!({"simulated":false}),
        json!({"source":"official"}),
        json!({"points":999}),
    ] {
        let mut data =
            json!({"event_id":"rejected","username":"模拟观众","content":"本地模拟互动"});
        for (key, value) in fields.as_object().unwrap() {
            data[key] = value.clone();
        }
        assert_eq!(
            host.request("POST", "/send", json!({"type":"gift","data":data}))
                .0,
            422
        );
    }
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM broadcast_events WHERE simulated=0",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE channel='qq'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
    // A broken optional ledger must not stop normal conversation or alter old memory.
    db.execute_batch("DROP INDEX broadcast_events_day").unwrap();
    let (code, accepted) = host.request("POST", "/send", json!({"type":"comment","data":{"event_id":"ledger-down","username":"模拟观众","content":"你好"}}));
    assert_eq!(code, 200);
    assert_eq!(accepted["data"]["interaction_recorded"], false);
    assert_eq!(host.request("GET", "/broadcast/status", Value::Null).0, 503);
    assert_eq!(host.llm("main", "你好", "模拟观众").0, 200);
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(
        db.query_row(
            "SELECT answer FROM conversation_turns WHERE id=3",
            [],
            |r| r.get::<_, String>(0)
        )
        .unwrap(),
        "私聊回答标记"
    );
}

#[test]
fn historical_and_new_public_receipts_are_guarded_and_no_http_real_ingress_exists() {
    let mut host = Host::new();
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["content_safety"] = json!({"private_terms":["PRIVATE_CANARY"]});
    profile["companion_events"] = json!({"enabled":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    let db = Connection::open(&host.database).unwrap();
    db.execute_batch("INSERT INTO broadcast_events(source,event_id,kind,occurred_at,day_key,username,text,quantity,points,simulated) VALUES('manual','historical','comment',1,strftime('%Y-%m-%d','now','+8 hours'),'观众','PRIVATE_CANARY',1,0,1)").unwrap();
    host.start();
    let (code, status) = host.request("GET", "/broadcast/status", Value::Null);
    assert_eq!(code, 200);
    assert_eq!(status["data"]["connection"], "disconnected");
    assert!(!status.to_string().contains("PRIVATE_CANARY"));
    assert_eq!(
        host.request(
            "POST",
            "/broadcast/events",
            json!({"source":"official","simulated":false})
        )
        .0,
        404
    );
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request(
            "POST",
            "/send",
            json!({"type":"comment","data":{"username":"观众","content":"PRIVATE_CANARY"}})
        )
        .0,
        422
    );
    let (_, status) = host.request("GET", "/broadcast/status", Value::Null);
    assert!(!status.to_string().contains("PRIVATE_CANARY"));
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM broadcast_events", [], |row| row
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
    assert_eq!(host.status()["model_requests"], 0);
}

#[test]
fn actual_mock_host_preserves_legacy_memory_and_handles_operator_lifecycle() {
    let mut host = Host::new();
    let profile = fs::read(&host.profile).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.status()["brain_backend"], "rust");
    assert_eq!(host.status()["mode"], "paused");
    assert_eq!(host.llm("main", "这是暂停测试。", "观众甲").0, 409);
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(host.status()["mode"], "running");
    let (code, answer) = host.llm("main", "聊聊今天的小事。", "观众甲");
    assert_eq!(code, 200, "{answer}");
    assert_eq!(answer["data"]["content"], "本地协议测试完成。");
    assert_eq!(host.status()["model_requests"], 1);
    for (actor, expected) in [("main", "大鲸鱼专属问好。"), ("pet", "小鲸鱼专属问好。")]
    {
        let (code, answer) = host.llm(actor, "你好", "观众甲");
        assert_eq!(code, 200, "{answer}");
        assert_eq!(answer["data"]["content"], expected);
    }
    assert_eq!(
        host.status()["model_requests"],
        1,
        "quick replies must not ask a model"
    );
    let (code,answer)=host.request("POST","/send",json!({"type":"reread_top_priority","data":{"actor":"pet","username":"观众甲","content":"人工优先测试。"}}));
    assert_eq!(code, 200, "{answer}");
    assert_eq!(answer["data"]["state"], "dispatched");
    assert_eq!(host.control("pause").0, 200);
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(host.control("estop").0, 200);
    assert_eq!(host.status()["mode"], "estopped");
    assert_eq!(host.control("resume").0, 409);
    assert_eq!(host.control("reset").0, 200);
    assert_eq!(host.status()["mode"], "paused");
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(fs::read(&host.profile).unwrap(), profile);
    let db = Connection::open(&host.database).unwrap();
    let originals:Vec<(i64,String,String,String,String,String,f64)>=db.prepare("SELECT id,character_id,channel,session_id,question,answer,created_at FROM conversation_turns WHERE id<=3 ORDER BY id").unwrap().query_map([],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?,r.get(6)?))).unwrap().map(Result::unwrap).collect();
    assert_eq!(
        originals,
        vec![
            (
                1,
                "main".into(),
                "live".into(),
                "观众甲".into(),
                "旧公开问题".into(),
                "旧公开回答".into(),
                1.25
            ),
            (
                2,
                "pet".into(),
                "live".into(),
                "观众甲".into(),
                "小鲸鱼旧问题".into(),
                "小鲸鱼旧回答".into(),
                2.5
            ),
            (
                3,
                "main".into(),
                "qq".into(),
                "私聊测试".into(),
                "私聊问题标记".into(),
                "私聊回答标记".into(),
                3.75
            ),
        ]
    );
    let main:i64=db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND channel='live' AND session_id='__private_preview__/local_operator' AND answer='大鲸鱼专属问好。'",[],|r|r.get(0)).unwrap();
    let pet:i64=db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='pet' AND channel='live' AND session_id='__private_preview__/local_operator' AND answer='小鲸鱼专属问好。'",[],|r|r.get(0)).unwrap();
    assert_eq!((main, pet), (1, 1));
    assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND answer='小鲸鱼专属问好。' OR character_id='pet' AND answer='大鲸鱼专属问好。'",[],|r|r.get::<_,i64>(0)).unwrap(),0);
    assert_eq!(
        db.query_row("SELECT value FROM unrelated_history", [], |r| r
            .get::<_, String>(0))
            .unwrap(),
        "preserve fixture"
    );
}

#[test]
fn actual_mock_host_rejects_foreign_origin_and_pet_game_control_without_side_effects() {
    let mut host = Host::new();
    host.migrate();
    host.start();
    let (code, body) = host
        .try_request(
            "POST",
            "/runtime/control",
            json!({"action":"resume"}),
            Some("https://foreign.invalid"),
        )
        .unwrap();
    assert_eq!(code, 403, "{body}");
    assert_eq!(host.status()["mode"], "paused");
    assert_eq!(host.status()["model_requests"], 0);
    let origin = format!("http://127.0.0.1:{}", host.port);
    assert_eq!(
        host.try_request(
            "POST",
            "/runtime/control",
            json!({"action":"resume"}),
            Some(&origin)
        )
        .unwrap()
        .0,
        200
    );
    let (code, body) = host.request(
        "POST",
        "/game/control",
        json!({"actor":"pet","action":"resume"}),
    );
    assert_eq!(code, 403, "{body}");
    assert_eq!(
        host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
        "manual"
    );
    assert_eq!(host.status()["model_requests"], 0);
}

// A deliberately uncooperative capability fault fixture. It uses the real JSONL
// wire shape but sends an old provider receipt after cancellation, so the Rust
// host must independently reject it. It has no model/audio/network imports.
const FAULT_WORKER: &str = r#"import json,os,sys,threading,time
from pathlib import Path
ROOT=Path.cwd()
LOCK=threading.Lock()
PROVIDERS=0
MODE='__FAULT_MODE__'
def send(request, result=None, error=None):
    value={'protocol':1,'rpc_id':request['rpc_id'],'ok':error is None}
    value.update({'result':result} if error is None else {'error':error})
    with LOCK:
        sys.stdout.write(json.dumps(value,ensure_ascii=False)+'\n');sys.stdout.flush()
def late(request, operation):
    (ROOT/'blocked').write_text(operation)
    deadline=time.monotonic()+7
    while not (ROOT/'release').exists() and time.monotonic()<deadline: time.sleep(.01)
    if MODE=='provider_error': send(request,error='cancelled')
    elif operation=='provider.complete': send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'迟到结果不应保存。'}}]}})
    else: send(request,{'accepted':True,'state':'dispatched'})
for line in sys.stdin:
    request=json.loads(line); op=request['op']
    with (ROOT/'operations').open('a') as record: record.write(op+'\n')
    if op=='hello': send(request,{'ready':True,'mode':'mock'})
    elif op=='owner.register': send(request,{'mode':'paused'})
    elif op=='control':
        if MODE=='failed_control' and request['action']=='resume': send(request,error='control_failed')
        else: send(request,{'mode':request['action']})
    elif op=='provider.complete':
        PROVIDERS+=1
        if MODE=='capture':
            path=ROOT/'captured_bodies.jsonl'
            with path.open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            os.chmod(path,0o600)
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':f'本轮答复编号{PROVIDERS}。'}}]}})
        elif PROVIDERS==1 and MODE.startswith('provider_'): threading.Thread(target=late,args=(request,op),daemon=True).start()
        else: send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'新一轮回复。'}}]}})
    elif op in ('speech.enqueue','speech.priority'):
        if MODE=='blocked_speech': threading.Thread(target=late,args=(request,op),daemon=True).start()
        else: send(request,{'accepted':True,'state':'dispatched'})
    elif op=='speech.status': send(request,{'speech_active':False,'queued_speech':0,'queued_synthesis':0})
    else: send(request,error='unsupported_operation')
"#;
impl Host {
    fn fault_worker(&self, mode: &str) {
        fs::remove_file(self.root.join("src")).unwrap(); // Remove only our fixture symlink.
        fs::create_dir_all(self.root.join("src/capabilities")).unwrap();
        fs::write(self.root.join("src/capabilities/__init__.py"), "").unwrap();
        fs::write(
            self.root.join("src/capabilities/__main__.py"),
            FAULT_WORKER.replace("__FAULT_MODE__", mode),
        )
        .unwrap();
    }
    fn wait_blocked(&self) {
        let deadline = Instant::now() + Duration::from_secs(3);
        while !self.root.join("blocked").exists() {
            assert!(
                Instant::now() < deadline,
                "fault worker did not receive command"
            );
            thread::sleep(Duration::from_millis(10));
        }
    }
}

#[test]
fn provider_late_success_and_error_cannot_commit_or_pause_a_resumed_generation() {
    for mode in ["provider_success", "provider_error"] {
        let mut host = Host::new();
        host.fault_worker(mode);
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        thread::scope(|scope| {
            let pending = scope.spawn(|| host.llm("main", "阻塞回合。", "观众甲"));
            host.wait_blocked();
            assert_eq!(host.control("pause").0, 200);
            assert_eq!(host.control("resume").0, 200);
            fs::write(host.root.join("release"), "release stale response").unwrap();
            let (code, body) = pending.join().unwrap();
            assert_eq!(code, 409, "old turn delivered: {body}");
        });
        assert_eq!(host.status()["mode"], "running");
        let (code, answer) = host.llm("main", "新回合。", "观众甲");
        assert_eq!(code, 200, "{answer}");
        assert_eq!(answer["data"]["content"], "新一轮回复。");
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE question='阻塞回合。' OR answer='迟到结果不应保存。'",[],|r|r.get::<_,i64>(0)).unwrap(),0);
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(
            !ops.lines()
                .any(|op| op == "speech.enqueue" || op == "speech.priority"),
            "/llm unexpectedly dispatched speech"
        );
    }
}

#[test]
fn blocked_speech_rpc_does_not_hold_the_operator_emergency_stop_lock() {
    let mut host = Host::new();
    host.fault_worker("blocked_speech");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    thread::scope(|scope| {
        let pending = scope.spawn(|| {
            host.request(
                "POST",
                "/send",
                json!({"type":"reread","data":{"content":"阻塞语音派发。","username":"观众甲"}}),
            )
        });
        host.wait_blocked();
        let start = Instant::now();
        let (code, response) = host.control("estop");
        assert_eq!(code, 200, "{response}");
        assert!(
            start.elapsed() < Duration::from_secs(1),
            "emergency stop blocked behind speech RPC"
        );
        assert_eq!(host.status()["mode"], "estopped");
        fs::write(host.root.join("release"), "release old speech receipt").unwrap();
        let _ = pending.join().unwrap();
    });
}

#[test]
fn rejected_worker_control_stops_the_owner_instead_of_advertising_false_muting() {
    let mut host = Host::new();
    host.fault_worker("failed_control");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 409);
    let deadline = Instant::now() + Duration::from_secs(3);
    loop {
        if host.child.as_mut().unwrap().try_wait().unwrap().is_some() {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "host retained an unsynchronized capability worker"
        );
        thread::sleep(Duration::from_millis(20));
    }
}

impl Host {
    fn public_turn(&self, session: &str, question: &str, expected_requests: u64) {
        let (code, body) = self.request(
            "POST",
            "/send",
            json!({"type":"comment","data":{
            "actor":"main","username":"同名观众","session_id":session,"content":question}}),
        );
        assert_eq!(code, 200, "public input rejected: {body}");
        let deadline = Instant::now() + Duration::from_secs(3);
        loop {
            let status = self.status();
            if status["model_requests"] == expected_requests
                && status["pending"] == 0
                && status["inflight"] == false
            {
                break;
            }
            assert!(Instant::now() < deadline, "public turn did not finish");
            thread::sleep(Duration::from_millis(10));
        }
    }
    fn captured_bodies(&self) -> Vec<Value> {
        fs::read_to_string(self.root.join("captured_bodies.jsonl"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect()
    }
}

#[test]
fn private_preview_and_same_display_names_never_cross_public_stable_sessions() {
    let mut host = Host::new();
    host.fault_worker("capture");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let private_question = "青石拱桥下面放着纸鸢九号。";
    let (code, private_answer) = host.request(
        "POST",
        "/llm",
        json!({"actor":"main","username":"同名观众",
        "session_id":"viewer-a","content":private_question}),
    );
    assert_eq!(code, 200, "private preview rejected");
    assert_eq!(private_answer["data"]["content"], "本轮答复编号1。");
    host.public_turn("viewer-a", "橙色风铃挂在南窗。", 2);
    host.public_turn("viewer-b", "蓝色铅笔放在木盒。", 3);
    host.public_turn("viewer-a", "请接着聊刚才的话题。", 4);
    let bodies = host.captured_bodies();
    assert_eq!(bodies.len(), 4);
    for body in &bodies[1..] {
        let text = body.to_string();
        assert!(
            !text.contains(private_question),
            "private question crossed into public model context"
        );
        assert!(
            !text.contains("本轮答复编号1。"),
            "private answer crossed into public model context"
        );
    }
    let second_viewer = bodies[2].to_string();
    assert!(
        !second_viewer.contains("橙色风铃挂在南窗。"),
        "same display name shared another session question"
    );
    assert!(
        !second_viewer.contains("本轮答复编号2。"),
        "same display name shared another session answer"
    );
    let first_viewer_again = bodies[3].to_string();
    assert!(
        first_viewer_again.contains("橙色风铃挂在南窗。"),
        "same stable session lost its own context"
    );
    assert!(first_viewer_again.contains("本轮答复编号2。"));
    assert!(!first_viewer_again.contains("蓝色铅笔放在木盒。"));
    assert!(!first_viewer_again.contains("本轮答复编号3。"));
    for reserved in ["__private_preview__/viewer-a", "__autonomous__"] {
        let (code, body) = host.request(
            "POST",
            "/send",
            json!({"type":"comment","data":{
            "username":"同名观众","session_id":reserved,"content":"尝试使用保留身份。"}}),
        );
        assert_eq!(code, 422, "reserved session accepted: {body}");
        assert_eq!(body["message"], "reserved_session");
    }
    assert_eq!(
        host.captured_bodies().len(),
        4,
        "rejected prefix still asked a model"
    );
    assert_eq!(host.status()["model_requests"], 4);
    assert_eq!(
        fs::metadata(host.root.join("captured_bodies.jsonl"))
            .unwrap()
            .permissions()
            .mode()
            & 0o777,
        0o600
    );
    let db = Connection::open(&host.database).unwrap();
    for (session, question) in [
        ("__private_preview__/viewer-a", private_question),
        ("viewer-a", "橙色风铃挂在南窗。"),
        ("viewer-b", "蓝色铅笔放在木盒。"),
    ] {
        assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND channel='live' AND session_id=?1 AND question=?2",[session,question],|r|r.get::<_,i64>(0)).unwrap(),1);
    }
}

#[test]
fn saved_cast_hot_switch_routes_public_defaults_and_keeps_private_preview_available() {
    let mut host = Host::new();
    let profile_path = host.profile.clone();
    let save_cast = |cast: &str| {
        let mut profile: Value = serde_json::from_slice(&fs::read(&profile_path).unwrap()).unwrap();
        profile["stage"] = json!({"cast":cast});
        fs::write(&profile_path, serde_json::to_vec(&profile).unwrap()).unwrap();
    };
    save_cast("main");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let wait_rows = |expected: i64| {
        let db = Connection::open(&host.database).unwrap();
        let deadline = Instant::now() + Duration::from_secs(3);
        loop {
            let rows: i64 = db
                .query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r.get(0))
                .unwrap();
            let state = host.status();
            if rows == expected && state["pending"] == 0 && state["inflight"] == false {
                break;
            }
            assert!(Instant::now() < deadline, "cast-routed turn did not finish");
            thread::sleep(Duration::from_millis(10));
        }
    };
    let send = |actor: Option<&str>| {
        let mut data = json!({"content":"你好","username":"本机测试"});
        if let Some(actor) = actor {
            data["actor"] = json!(actor);
        }
        host.request("POST", "/send", json!({"type":"comment","data":data}))
    };
    assert_eq!(send(None).0, 200);
    wait_rows(4);
    save_cast("pet");
    assert_eq!(send(None).0, 200);
    wait_rows(5);
    let (code, rejected) = send(Some("main"));
    assert_eq!(code, 409);
    assert_eq!(rejected["message"], "character_not_visible");
    let (code, preview) = host.llm("main", "你好", "本机测试");
    assert_eq!(code, 200);
    assert_eq!(preview["data"]["content"], "大鲸鱼专属问好。");
    wait_rows(6);
    save_cast("both");
    assert_eq!(send(Some("pet")).0, 200);
    wait_rows(7);
    assert_eq!(send(None).0, 200);
    wait_rows(8);
    save_cast("invalid");
    let (code, rejected) = send(None);
    assert_eq!(code, 503);
    assert_eq!(rejected["message"], "cast_unavailable");
    assert_eq!(
        host.status()["model_requests"],
        0,
        "quick replies unexpectedly called a model"
    );
    let db = Connection::open(&host.database).unwrap();
    let turns: Vec<(String, String, String)> = db
        .prepare(
            "SELECT character_id,session_id,answer FROM conversation_turns WHERE id>3 ORDER BY id",
        )
        .unwrap()
        .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
        .unwrap()
        .map(Result::unwrap)
        .collect();
    assert_eq!(
        turns,
        vec![
            (
                "main".into(),
                "local_operator".into(),
                "大鲸鱼专属问好。".into()
            ),
            (
                "pet".into(),
                "local_operator".into(),
                "小鲸鱼专属问好。".into()
            ),
            (
                "main".into(),
                "__private_preview__/local_operator".into(),
                "大鲸鱼专属问好。".into()
            ),
            (
                "pet".into(),
                "local_operator".into(),
                "小鲸鱼专属问好。".into()
            ),
            (
                "main".into(),
                "local_operator".into(),
                "大鲸鱼专属问好。".into()
            ),
        ]
    );
}

#[test]
fn actual_stage_origin_reads_music_but_cannot_control_the_host() {
    let mut host = Host::new();
    host.migrate();
    host.start();
    let stage = "http://127.0.0.1:12345";
    assert_eq!(
        host.try_request("GET", "/music/status", Value::Null, Some(stage))
            .unwrap()
            .0,
        200
    );
    for (method, path, body) in [
        ("POST", "/runtime/control", json!({"action":"resume"})),
        (
            "POST",
            "/send",
            json!({"type":"comment","data":{"content":"不要调用模型","username":"观众"}}),
        ),
        ("POST", "/music/control", json!({"action":"stop"})),
        ("GET", "/runtime/status", Value::Null),
        ("GET", "/game/status", Value::Null),
    ] {
        assert_eq!(
            host.try_request(method, path, body, Some(stage)).unwrap().0,
            403,
            "{method} {path}"
        );
    }
    assert_eq!(host.status()["mode"], "paused");
    assert_eq!(host.status()["model_requests"], 0);
}

#[test]
fn typed_gift_runs_through_real_rust_worker_and_archives_only_the_spoken_reply() {
    let mut host = Host::new();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let (status, accepted) = host.request(
        "POST",
        "/send",
        json!({"type":"gift","data":{
        "username":"星河", "content":"奶茶", "quantity":2,
        "session_id":"gift-preview-viewer", "event_id":"gift-reaction-preview"}}),
    );
    assert_eq!(status, 200, "{accepted}");
    assert_eq!(accepted["data"]["simulated"], true);
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let state = host.status();
        if state["model_requests"] == 1 && state["inflight"] == false && state["pending"] == 0 {
            assert_eq!(state["last_error"], "");
            assert_eq!(state["mode"], "running");
            break;
        }
        assert!(Instant::now() < deadline, "gift did not complete: {state}");
        thread::sleep(Duration::from_millis(25));
    }
    let db = Connection::open(&host.database).unwrap();
    let (question, answer): (String, String) = db
        .query_row(
            "SELECT question,answer FROM conversation_turns WHERE session_id='gift-preview-viewer'",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    let notice: Value = serde_json::from_str(&question).unwrap();
    assert_eq!(notice["quantity"], 2);
    assert_eq!(notice["gift_name"], "奶茶");
    assert!(answer.contains("星河") && answer.contains("奶茶") && answer.contains("休息"));
    assert!(!answer.contains("本地协议测试完成"));
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id BETWEEN 1 AND 3",
            [],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        3
    );
    assert_eq!(db.query_row("SELECT COUNT(*) FROM broadcast_events WHERE event_id='gift-reaction-preview' AND simulated=1",[],|row|row.get::<_,i64>(0)).unwrap(),1);
}
