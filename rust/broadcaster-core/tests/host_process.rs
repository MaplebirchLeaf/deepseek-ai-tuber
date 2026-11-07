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
// Host construction drops bind(0) before migration/startup. Keep allocations
// unique for this test process so a parallel fixture cannot answer its probes.
static USED_PORTS: std::sync::LazyLock<std::sync::Mutex<std::collections::HashSet<u16>>> =
    std::sync::LazyLock::new(|| std::sync::Mutex::new(std::collections::HashSet::new()));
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
        self.start_command(self.command());
    }
    fn start_command(&mut self, mut command: Command) {
        let diagnostics = fs::File::create(self.root.join("process.stderr")).unwrap();
        self.child = Some(
            command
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
    let mut used = USED_PORTS.lock().unwrap();
    loop {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        if used.insert(port) {
            return port;
        }
    }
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
    assert_eq!(
        initial["data"]["today"],
        json!({"fish_food":0,"entries":0,"unpriced_gifts":0,"tokens":null,"tokens_partial":true})
    );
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
    assert_eq!(
        result["data"]["today"],
        json!({"fish_food":0,"entries":0,"unpriced_gifts":0,"tokens":null,"tokens_partial":true})
    );
    assert_eq!(
        result["data"]["simulation"],
        json!({"fish_food":0,"entries":0,"unpriced_gifts":0})
    );
    let recent = result["data"]["recent"].as_array().unwrap();
    assert!(recent.is_empty());
    assert!(!result.to_string().contains("本地模拟互动"));
    assert!(result.to_string().contains("1钻=1鱼干"));
    assert_eq!(result["data"]["fish_food_basis"], "platform_diamond");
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
GAME_PROVIDERS=0
LIVE_POLLS=0
CONTEXT_POLLS=0
ACTIVE=False
PLANNING=None
MODE='__FAULT_MODE__'
GAME_MODE=MODE.startswith(('game_state_','game_provider_','game_empty_','game_plan_','game_reference_','game_progress_','public_guard_')) or MODE in ('public_game_preempt','game_capture','game_silent','game_empty_once','game_empty_three','game_observe_failed','game_observe_pause_failed','game_observe_pause_wrong_mode')
GAME_FRAME={'simulated':False,'width':100,'height':100,'game_result':'unverified','image':{'type':'image_url','image_url':{'url':'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==','detail':'original'}}}
def game_session(): return (ROOT/'game-session').read_text() if (ROOT/'game-session').exists() else 'c'*64
def send(request, result=None, error=None, retry_after_seconds=None):
    value={'protocol':1,'rpc_id':request['rpc_id'],'ok':error is None}
    value.update({'result':result} if error is None else {'error':error})
    if retry_after_seconds is not None:value['retry_after_seconds']=retry_after_seconds
    with LOCK:
        sys.stdout.write(json.dumps(value,ensure_ascii=False)+'\n');sys.stdout.flush()
def late(request, operation):
    (ROOT/'blocked').write_text(operation)
    deadline=time.monotonic()+7
    while not (ROOT/'release').exists() and time.monotonic()<deadline: time.sleep(.01)
    if MODE in ('chat_rate_limited','public_rate_queued_social'):send(request,error='provider_rate_limited',retry_after_seconds=5 if MODE=='public_rate_queued_social' else 2)
    elif MODE in ('chat_provider_queued','game_provider_late_failed'):send(request,error='provider_failed')
    elif MODE=='provider_error': send(request,error='cancelled')
    elif operation=='provider.complete': send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':None if MODE=='provider_empty' else '迟到结果不应保存。'}}]}})
    else: send(request,{'accepted':True,'state':'dispatched'})
def slow_public_song(request, result):
    (ROOT/'blocked').write_text(request['op'])
    deadline=time.monotonic()+4.5
    while not (ROOT/'release-song').exists() and time.monotonic()<deadline:time.sleep(.01)
    send(request,result)
    (ROOT/'song-receipt').write_text(request['op'])
def music_after_offline(request):
    (ROOT/'close-live').write_text('owned source transitioned offline')
    deadline=time.monotonic()+7
    while not (ROOT/'release-tool').exists() and time.monotonic()<deadline:time.sleep(.01)
    send(request,{'status':'ok'})
def slow_stage_reaction(request):
    deadline=time.monotonic()+4
    while not (ROOT/'release-stage').exists() and time.monotonic()<deadline:time.sleep(.01)
    (ROOT/'stage-receipt').write_text('sent')
    send(request,{'status':'sent'})
def audience_guard_release(request, result):
    (ROOT/'blocked').write_text(request['op'])
    end=time.monotonic()+4
    while not (ROOT/'release').exists() and time.monotonic()<end:time.sleep(.005)
    send(request,result)
def welcome_timeout_after_release(request):
    (ROOT/'blocked').write_text('welcome-timeout-wait')
    end=time.monotonic()+4
    while not (ROOT/'release').exists() and time.monotonic()<end:time.sleep(.005)
    send(request,error='welcome_timeout')
for line in sys.stdin:
    request=json.loads(line); op=request['op']
    with (ROOT/'operations').open('a') as record: record.write(op+'\n')
    if MODE.startswith('public_'):
        with (ROOT/'public-actors').open('a') as record: record.write(json.dumps({'op':op,'actor':request.get('actor')})+'\n')
    if op=='hello': send(request,{'ready':True,'mode':'mock'})
    elif op=='owner.register': send(request,{'mode':'paused'})
    elif op=='control':
        if MODE=='failed_control' and request['action']=='resume': send(request,error='control_failed')
        else:
            ACTIVE=request['action']=='resume'
            send(request,{'mode':request['action']})
    elif op=='provider.complete':
        PROVIDERS+=1
        if MODE.startswith('public_gift'):
            with (ROOT/'gift-classes').open('a') as record:record.write(json.dumps(request.get('request_class'))+'\n')
        if MODE.startswith('public_welcome_'):
            with (ROOT/'welcome-requests').open('a') as record:record.write(json.dumps(request)+'\n')
        if MODE=='public_game_preempt' or MODE.startswith('public_guard_'):
            with (ROOT/'captured_bodies.jsonl').open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
        if MODE.startswith(('game_provider_','game_plan_','game_reference_','game_progress_')) and request.get('actor')=='main': GAME_PROVIDERS+=1
        if MODE.startswith('public_welcome_'):
            if MODE=='public_welcome_cancel':threading.Thread(target=welcome_timeout_after_release,args=(request,),daemon=True).start()
            elif request.get('request_class')=='welcome' or MODE=='public_welcome_spoof':send(request,error='welcome_timeout')
            else:send(request,error='provider_failed')
        elif MODE.startswith('public_guard_'):
            kind=(ROOT/'audience-kind').read_text()
            text=json.dumps({'commentary':'','action':{'kind':'move','x':2,'y':3}}) if request['actor']=='main' else '观众甲，谢谢你的小心心。' if kind=='gift' else '观众甲，欢迎来坐会儿。'
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':text}}]}})
        elif MODE.startswith('stage_'):
            used=any(message.get('role')=='tool' for message in request['body']['messages'])
            if request.get('actor')=='pet' and not used:
                send(request,{'completion':{'choices':[{'index':0,'finish_reason':'tool_calls','message':{'role':'assistant','content':None,'tool_calls':[{'id':'pet_bubble','type':'function','function':{'name':'stage_perform','arguments':'{"name":"bubble"}'}}]}}]}})
            else:send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'听见啦，接着陪你聊。'}}]}})
        elif MODE=='public_game_preempt' and request.get('actor')=='main':
            PLANNING=request
            (ROOT/'blocked').write_text('planning, not input')
        elif MODE=='provider_failed_after_tool':
            if PROVIDERS==1:send(request,{'completion':{'choices':[{'index':0,'finish_reason':'tool_calls','message':{'role':'assistant','content':None,'tool_calls':[{'id':'call_music','type':'function','function':{'name':'music_volume','arguments':'{"percent":20}'}}]}}]}})
            else:send(request,error='provider_failed')
        elif MODE in ('chat_provider_queued','chat_rate_limited','public_rate_queued_social') and PROVIDERS==1:threading.Thread(target=late,args=(request,op),daemon=True).start()
        elif MODE.startswith('public_rate_limited') and PROVIDERS==1:send(request,error='provider_rate_limited',retry_after_seconds=5 if MODE.endswith('_gift') else 2)
        elif MODE=='chat_rate_mixed' and request.get('actor')=='pet' and PROVIDERS<=3:
            if PROVIDERS<=2:send(request,error='provider_failed')
            else:send(request,error='provider_rate_limited',retry_after_seconds=1)
        elif MODE=='chat_provider_unconfigured' and request.get('actor')=='pet':send(request,error='provider_unconfigured')
        elif MODE in ('public_both_unavailable','public_both_refused') and not (ROOT/'valid').exists():send(request,error='provider_unavailable' if MODE=='public_both_unavailable' else 'provider_failed')
        elif MODE in ('chat_provider_failed','chat_provider_queued','public_degraded') and request.get('actor')=='pet' and not (ROOT/'valid').exists():send(request,error='provider_failed')
        elif MODE=='game_provider_late_failed' and PROVIDERS==1:threading.Thread(target=late,args=(request,op),daemon=True).start()
        elif MODE.startswith('game_progress_') and request.get('actor')=='main':
            with (ROOT/'captured_bodies.jsonl').open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            action={'kind':'move','x':min(90,GAME_PROVIDERS+2),'y':5}
            if MODE=='game_progress_flow':
                if GAME_PROVIDERS in (5,6): action={'kind':'wiki_search','query':'交易规则'}
                elif GAME_PROVIDERS==7: action={'kind':'wiki_read','title':'交易规则'}
            elif MODE=='game_progress_observes_reference' and GAME_PROVIDERS>=4:
                ref=ROOT/'progress-reference'
                if not ref.exists() or json.loads(ref.read_text())['name']!='game_wiki_read': action={'kind':'observe'}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps({'commentary':'','action':action})}}]}})
        elif MODE.startswith('game_reference_') and request.get('actor')=='main':
            with (ROOT/'captured_bodies.jsonl').open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            plan={'commentary':'','action':{'kind':'wiki_search','query':'导师笔记'}} if GAME_PROVIDERS==1 else {'commentary':'','action':{'kind':'move','x':4,'y':5}}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps(plan)}}]}})
        elif MODE.startswith('game_provider_') and request.get('actor')=='main':
            with (ROOT/'captured_bodies.jsonl').open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            if MODE=='game_provider_rate_limited' and GAME_PROVIDERS<=3:send(request,error='provider_rate_limited',retry_after_seconds=1)
            elif GAME_PROVIDERS<=(1 if MODE=='game_provider_once' else 3): send(request,error='provider_failed')
            else: send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps({'commentary':'','action':{'kind':'move','x':4,'y':5}})}}]}})
        elif MODE.startswith('chat_reply_') and request.get('actor')=='pet' and not (ROOT/'valid').exists():
            message={'role':'assistant','content':'PRIVATE_BAD_REPLY'}
            finish='length' if MODE.endswith('_length') else 'stop'
            if MODE.endswith('_empty'):message['content']=None
            if MODE.endswith('_array'):message['content']=[{'PRIVATE':'BAD'}]
            if MODE.endswith('_reasoning'):message['reasoning_content']=7
            if MODE.endswith('_refused'):message['refusal']='PRIVATE_REFUSAL'
            if MODE.endswith(('_unauthorized','_unknown_tool')):
                finish='tool_calls'
                message={'role':'assistant','content':None,'tool_calls':[{'id':'PRIVATE_CALL','type':'function','function':{'name':'music_pause' if MODE.endswith('_unauthorized') else 'fixture_unknown_tool','arguments':'{}'}}]}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':finish,'message':message}]}})
        elif MODE.startswith('game_plan_') and request.get('actor')=='main':
            with (ROOT/'captured_bodies.jsonl').open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            plan={'commentary':'正在看眼前的东西。','action':{'kind':'move','x':4,'y':5}}
            if MODE.startswith('game_plan_malformed') or (MODE=='game_plan_once' and GAME_PROVIDERS==1): content='not a JSON plan'
            else:
                if MODE=='game_plan_once': plan['commentary']=''
                if MODE=='game_plan_coordinates': plan['action']['x']=100
                if MODE=='game_plan_unsupported': plan['action']={'kind':'keypress','key':'x'}
                if MODE=='game_plan_unverified': plan['commentary']='已经成交。'
                if MODE=='game_plan_commentary': plan['commentary']='FIXTURE_PRIVATE_COMMENTARY'
                content=json.dumps(plan,ensure_ascii=False)
            message={'role':'assistant','content':content}
            if MODE=='game_plan_thinking':message['reasoning_content']=7
            if MODE=='game_plan_tool':message={'role':'assistant','content':None,'tool_calls':[{'id':'game_unexecuted_tool','type':'function','function':{'name':'music_volume','arguments':'{"percent":20}'}}]}
            completion={'choices':[{'index':0,'finish_reason':'tool_calls' if MODE=='game_plan_tool' else 'stop','message':message}]}
            if MODE=='game_plan_completion':completion['choices']=[]
            send(request,{} if MODE=='game_plan_receipt' else {'completion':completion})
        elif MODE=='public_autonomy_tool': send(request,{'completion':{'choices':[{'index':0,'finish_reason':'tool_calls','message':{'role':'assistant','content':None,'tool_calls':[{'id':'call_music','type':'function','function':{'name':'music_volume','arguments':'{"percent":20}'}}]}}]}})
        elif MODE.startswith('game_empty_') and request.get('actor')=='main':
            empty=PROVIDERS<=(1 if MODE=='game_empty_once' else 3)
            plan={'commentary':'我先移动看看。','action':{'kind':'move','x':4,'y':5}}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':None if empty else json.dumps(plan,ensure_ascii=False)}}]}})
        elif MODE=='game_silent' and request.get('actor')=='main':
            with (ROOT/'captured_bodies.jsonl').open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            plan={'commentary':'','action':{'kind':'move','x':4,'y':5}}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':None if PROVIDERS==1 else json.dumps(plan)}}]}})
        elif MODE=='thinking_indexed_tool':
            if PROVIDERS==1: message={'role':'assistant','content':'PRIVATE_TOOL_PREFACE','tool_calls':[{'id':'call_music','index':0,'type':'function','function':{'name':'music_volume','arguments':'{"percent":20}'}}]}
            else: message={'role':'assistant','content':'收到，我在听。'}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'tool_calls' if PROVIDERS==1 else 'stop','message':message}]}})
        elif MODE.startswith('thinking_invalid_tool') or MODE=='thinking_unauthorized_tool':
            good=(MODE=='thinking_invalid_tool_recoverable' and (ROOT/'valid').exists())
            initial_tool=MODE in ('thinking_invalid_tool_followup','thinking_invalid_tool_followup_empty') and PROVIDERS==1
            empty=MODE=='thinking_invalid_tool_followup_empty' and PROVIDERS>1
            if good: message={'role':'assistant','content':'本轮正常回复。'}
            elif empty: message={'role':'assistant','content':None}
            else:
                call={'id':f'PRIVATE_CALL_{PROVIDERS}','type':'function','function':{'name':'music_pause' if MODE=='thinking_unauthorized_tool' else 'music_volume','arguments':'{}' if MODE=='thinking_unauthorized_tool' else '{"percent":20}'}}
                if not initial_tool and MODE!='thinking_unauthorized_tool': call['index']=1
                message={'role':'assistant','content':None,'tool_calls':[call]}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop' if good or empty else 'tool_calls','message':message}]}})
        elif MODE.startswith('thinking_'):
            finish='length' if MODE=='thinking_length' else 'PRIVATE_FINISH' if MODE=='thinking_finish' else 'stop'
            reasoning=7 if MODE=='thinking_reasoning' else 'PRIVATE_CHAIN'
            content=' \n\t' if MODE=='thinking_blank' else [{'PRIVATE':'SECRET'}] if MODE=='thinking_array' else 'PRIVATE_RESPONSE\x00' if MODE=='thinking_control' else 'PRIVATE_RESPONSE'
            if MODE=='thinking_recoverable': content='本轮正常回复。' if (ROOT/'valid').exists() else None
            role='PRIVATE_ROLE' if MODE=='thinking_role' else 'assistant'
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':finish,'message':{'role':role,'content':content,'reasoning_content':reasoning}}], 'usage':{'prompt_tokens':7,'completion_tokens':0,'completion_tokens_details':{'reasoning_tokens':25}}}})
        elif MODE=='game_capture' or MODE.startswith('game_state_'):
            path=ROOT/'captured_bodies.jsonl'
            with path.open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            os.chmod(path,0o600)
            plan={'commentary':'我先移动看看。','action':{'kind':'move','x':4,'y':5}}
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps(plan,ensure_ascii=False)}}]}})
        elif MODE=='capture' or MODE.startswith(('public_context','public_identity','public_song_')):
            path=ROOT/'captured_bodies.jsonl'
            with path.open('a') as record: record.write(json.dumps(request['body'],ensure_ascii=False)+'\n')
            os.chmod(path,0o600)
            send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':f'本轮答复编号{PROVIDERS}。'}}]}})
        elif PROVIDERS==1 and MODE.startswith('provider_'): threading.Thread(target=late,args=(request,op),daemon=True).start()
        else: send(request,{'completion':{'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'新一轮回复。'}}]}})
    elif op=='stage.perform':
        with (ROOT/'stage-parameters').open('a') as record:record.write(json.dumps({'actor':request['actor'],'name':request['name']})+'\n')
        if MODE=='stage_failed':send(request,error='stage_unavailable')
        else:send(request,{'status':'sent'})
    elif op=='stage.react':
        with (ROOT/'reactions').open('a') as record:record.write(json.dumps({'actor':request['actor'],'gesture':request['gesture']})+'\n')
        if MODE=='public_gift_stage_failed':send(request,error='stage_unavailable')
        elif MODE=='public_gift_stage_slow':threading.Thread(target=slow_stage_reaction,args=(request,),daemon=True).start()
        else:send(request,{'status':'sent'})
    elif op in ('speech.enqueue','speech.priority','speech.background','speech.gift'):
        if MODE.startswith('public_song_') and request['text'].startswith('好，我给你找') and MODE.endswith('_speech'):
            threading.Thread(target=slow_public_song,args=(request,{'accepted':True,'state':'dispatched'}),daemon=True).start()
            continue
        if MODE.startswith(('public_','game_plan_','chat_reply_')):
            with (ROOT/'speeches').open('a') as record: record.write(json.dumps({'actor':request['actor'],'text':request['text'],'op':op})+'\n')
        if MODE=='public_context_cancelled': send(request,{'accepted':False,'state':'cancelled'})
        elif MODE=='blocked_speech': threading.Thread(target=late,args=(request,op),daemon=True).start()
        else: send(request,{'accepted':True,'state':'dispatched'})
    elif op=='speech.status':
        busy=MODE.startswith('public_gift') and not MODE.startswith('public_gift_stage_')
        value={'speech_active':busy,'queued_speech':1 if busy else 0,'queued_synthesis':1 if busy else 0}
        if MODE=='public_guard_speech' and not (ROOT/'release').exists():threading.Thread(target=audience_guard_release,args=(request,value),daemon=True).start()
        else:send(request,value)
    elif op=='broadcast.poll' and MODE.startswith('public_'):
        now=int(time.time())
        if ACTIVE: LIVE_POLLS+=1
        texts=['你好呀','怎么不回我消息'] if MODE=='public_comments' or MODE.startswith('public_flap_') else ['点歌 测试歌曲'] if MODE=='public_command' else ['小心心']
        events=[{'event_id':f'public-{i}','kind':'gift' if MODE.startswith('public_gift') else 'comment','username':'观众甲','text':text,'quantity':1,'received_at':now,'viewer_key':'b'*64} for i,text in enumerate(texts)] if ACTIVE else []
        if MODE.startswith('public_gift_stage_') and ACTIVE and (ROOT/'emit-followup').exists():
            events.append({'event_id':'post-reaction-comment','kind':'comment','username':'新观众','text':'小鲸鱼，刚才那个小水花可爱','quantity':1,'received_at':now,'viewer_key':'c'*64})
        if MODE.startswith('public_song_'):
            events=[{'event_id':'slow-song','kind':'comment','username':'点歌观众','text':'点歌 let me go','quantity':1,'received_at':now}]
            if (ROOT/'emit-followup').exists():
                events.extend({'event_id':'song-followup-'+str(i),'kind':kind,'username':'新观众','text':text,'quantity':1,'received_at':now,**({'gift_unit_price':1} if kind=='gift' else {})} for i,(kind,text) in enumerate([('comment','点歌 第二首测试'),('comment','小鲸鱼你好'),('gift','小心心'),('entrance','来了')]))
        if MODE=='public_paused':
            events=[{'event_id':'paused-'+str(i),'kind':kind,'username':'观众甲','text':text,'quantity':1,'received_at':now,**({'gift_unit_price':1} if kind=='gift' else {})} for i,(kind,text) in enumerate([('comment','点歌 let me go'),('gift','小心心'),('entrance','来了')])] if (ROOT/'emit').exists() else []
        if MODE in ('public_degraded','public_both_unavailable','public_both_refused'):
            events=[{'event_id':'degraded-'+str(i),'kind':kind,'username':'观众甲','text':text,'quantity':1,'received_at':now,**({'gift_unit_price':1} if kind=='gift' else {})} for i,(kind,text) in enumerate([('comment','点歌 let me go'),('gift','小心心'),('entrance','来了'),('comment','今天有点累')])] if (ROOT/'emit').exists() else []
            if MODE=='public_both_unavailable' and events:
                events.extend({'event_id':'degraded-comment-'+str(i),'kind':'comment','username':'观众乙','text':text,'quantity':1,'received_at':now} for i,text in enumerate(['我先坐一会儿','店里忙不忙']))
        if MODE=='public_game_preempt':
            audience_kind=(ROOT/'audience-kind').read_text() if (ROOT/'audience-kind').exists() else 'comment'
            events=[{'event_id':'preempt-audience','kind':audience_kind,'username':'观众甲','text':'小鲸鱼，先听我说一句。' if audience_kind=='comment' else '来了','quantity':1,'received_at':now}] if ACTIVE and (ROOT/'blocked').exists() else []
        if MODE.startswith('public_guard_'):
            kind=(ROOT/'audience-kind').read_text()
            phase=(ROOT/'emit').read_text() if ACTIVE and (ROOT/'emit').exists() else None
            events=[{'event_id':'guard-'+phase,'kind':kind,'username':'观众甲','text':'小鲸鱼，先听我说一句。' if kind=='comment' else '小心心' if kind=='gift' else '来了','quantity':1,'received_at':now}] if phase else []
        if MODE.startswith('public_welcome_'):
            count=int((ROOT/'welcome-count').read_text())
            events=[{'event_id':'welcome-'+str(i),'kind':'entrance','username':'新观众'+str(i),'text':'来了','quantity':1,'received_at':now} for i in range(count)] if ACTIVE and (ROOT/'emit').exists() else []
        if MODE.startswith('public_context'):
            if ACTIVE and (ROOT/'emit').exists():
                CONTEXT_POLLS=min(1 if MODE.startswith('public_context_single') else 2,CONTEXT_POLLS+1)
                first='大鲸鱼，PUBLIC_FIRST' if MODE.endswith('_main') else '小鲸鱼，PUBLIC_FIRST'
                events=[{'event_id':'context-'+str(CONTEXT_POLLS),'kind':'comment','username':'同名显示','text':first if CONTEXT_POLLS==1 else '小鲸鱼，PUBLIC_SECOND','quantity':1,'received_at':now}]
            else: events=[]
        connection='live'
        room='a'*64
        if MODE.startswith('public_identity'):
            value=json.loads((ROOT/'public-event').read_text()) if ACTIVE and (ROOT/'public-event').exists() else None
            events=[]
            if value is not None:
                room=value['room']
                events=[dict(value['event'],received_at=now)]
        if MODE.startswith('public_song_') and (ROOT/'close-live').exists():
            connection='waiting_live';events=[]
        if MODE=='public_autonomy_tool':
            events=[]
            connection='waiting_live' if (ROOT/'close-live').exists() else 'live'
        if MODE=='public_pet_autonomy':
            events=[]
            connection='live' if (ROOT/'open-live').exists() else 'waiting_live'
        if MODE.startswith('public_rate_limited') and (ROOT/'emit-followup').exists():
            events=[{'event_id':'rate-followup','kind':'gift' if MODE.endswith('_gift') else 'comment','username':'观众甲','text':'小心心' if MODE.endswith('_gift') else '冷却中到来的新留言','quantity':1,'received_at':now}]
        if MODE=='public_rate_queued_social':
            events=[{'event_id':'rate-seed','kind':'comment','username':'观众甲','text':'小鲸鱼，第一条会限流','quantity':1,'received_at':now}]
            if (ROOT/'emit-followup').exists():
                events.extend({'event_id':'queued-social-'+str(i),'kind':kind,'username':'新观众','text':text,'quantity':1,'received_at':now,**({'gift_unit_price':1} if kind=='gift' else {})} for i,(kind,text) in enumerate([('comment','小鲸鱼，冷却后回答这个问题'),('entrance','来了'),('gift','小心心')]))
        # A gift now has a 200ms dwell, so interrupt its source on poll two,
        # before admission; comments remain held by the 3s admission throttle.
        if LIVE_POLLS==(2 if MODE=='public_gift_flap' else 3) and ('flap' in MODE):
            connection=('waiting_live' if MODE.endswith('_offline') else MODE.rsplit('_',1)[-1]) if MODE.startswith('public_flap_') else 'disconnected'
            events=[]
            (ROOT/'flap').write_text(connection)
        send(request,{'connection':connection,'source_instance':'fixture','room_key':room,'heartbeat_at':now,'degraded':False,'batch_id':'synthetic-batch' if events else '', 'events':events})
    elif op=='broadcast.ack' and MODE.startswith('public_'): send(request,{'acknowledged':True})
    elif op=='provider.cancel_plan' and MODE=='public_game_preempt':
        matched=PLANNING is not None and all(request.get(key)==PLANNING.get(key) for key in ('boot_id','epoch','game_generation','planning_id'))
        if matched:
            if (ROOT/'cancel-races-429').exists():send(PLANNING,error='provider_rate_limited',retry_after_seconds=3)
            elif (ROOT/'cancel-races-cooling').exists():send(PLANNING,error='provider_cooling_down')
            else:send(PLANNING,error='provider_preempted')
            PLANNING=None
        send(request,{'requested':matched})
    elif op=='music.play' and MODE.startswith('public_song_'):
        if MODE.endswith('_music'):threading.Thread(target=slow_public_song,args=(request,{'status':'queued'}),daemon=True).start()
        else:send(request,{'status':'queued'})
    elif op=='music.play' and MODE in ('public_command','public_paused','public_degraded','public_both_unavailable','public_both_refused'):
        with (ROOT/'songs').open('a') as record: record.write(json.dumps({'query':request['query']},ensure_ascii=False)+'\n')
        send(request,{'status':'queued'})
    elif op=='music.volume' and MODE=='public_autonomy_tool':threading.Thread(target=music_after_offline,args=(request,),daemon=True).start()
    elif op=='music.volume' and MODE in ('thinking_indexed_tool','thinking_invalid_tool_followup','thinking_invalid_tool_followup_empty','provider_failed_after_tool'):send(request,{'status':'volume','percent':request['percent']})
    elif op=='game.control' and GAME_MODE:
        if (MODE in ('game_observe_pause_failed','game_provider_pause_failed','game_empty_three_pause_failed') or MODE=='game_plan_malformed_pause_failed') and request['action']=='pause':send(request,error='game_failed')
        elif (ROOT/'stale-game-control').exists():send(request,{'mode':'manual','game_generation':request['game_generation']-1})
        elif (ROOT/'wrong-game-control-mode').exists():send(request,{'mode':'manual' if request['action']=='resume' else 'auto','game_generation':request['game_generation']})
        else:send(request,{'mode':'auto' if request['action']=='resume' or MODE in ('game_observe_pause_wrong_mode','game_provider_pause_wrong_mode','game_empty_three_pause_wrong_mode','game_plan_malformed_pause_wrong_mode') else 'manual','simulated':True,'game_generation':request['game_generation']})
    elif op=='game.status' and GAME_MODE: send(request,{'running':True,'ready':True,'degraded':False,'width':100,'height':100,'session_id':game_session()})
    elif op=='game.state' and (MODE=='public_game_preempt' or MODE.startswith(('game_state_','game_provider_','game_plan_','game_reference_','game_progress_','public_guard_'))):
        value={'schema_version':1,'status':'ok','source':'live_process','observed_at_ms':int(time.time()*1000),
            'pid':42,'start_ticks':'100','version':'probably-stolen-100-rev12:d9abc029','consistency':'double_read',
            'session_id':game_session(),'store':{'cash':550+(0 if MODE.startswith('game_progress_') else GAME_PROVIDERS),'store_state':2,'shutter_button_locked':False,
            'day':1,'days_until_rent':6,'days_until_loan':12,'client_present':False,'tutorial_enabled':True,'tutorial_stage':-1}}
        if MODE=='game_state_stale': value['observed_at_ms']-=10000
        if MODE=='game_state_foreign': value['session_id']='d'*64
        if MODE=='public_guard_state':threading.Thread(target=audience_guard_release,args=(request,value),daemon=True).start()
        else:send(request,value)
    elif op in ('game.reference.status','game.reference.search','game.reference.read') and MODE.startswith('game_progress_'):
        scope={'boot_id':request['boot_id'],'runtime_epoch':request['epoch'],'game_generation':request['game_generation'],'session_id':game_session()}
        flags={'ok':True,'untrusted':True,'reference_only':True,'not_for_broadcast':True,'scope':scope}
        if op!='game.reference.status':
            name='game_wiki_search' if op.endswith('search') else 'game_wiki_read'
            args={'query':request['query']} if op.endswith('search') else {'title':request['title']}
            (ROOT/'progress-reference').write_text(json.dumps({'name':name,'args':args,'id':1 if op.endswith('search') else 2}))
            send(request,{**flags,'status':'queued','request_id':1 if op.endswith('search') else 2})
        elif (ROOT/'progress-reference').exists():
            ref=json.loads((ROOT/'progress-reference').read_text())
            result={'ok':True,'untrusted':True,'reference_only':True,'not_for_broadcast':True}
            result.update({'results':[{'title':'交易规则'}]} if ref['name']=='game_wiki_search' else {'excerpt':'SYNTHETIC_PRIVATE_WIKI_REFERENCE'})
            send(request,{**flags,'status':'ready','request_id':ref['id'],'operation':ref['name'],'arguments':ref['args'],'result':result})
        else:send(request,{**flags,'status':'empty'})
    elif op in ('game.reference.status','game.reference.search') and MODE.startswith('game_reference_'):
        scope={'boot_id':request['boot_id'],'runtime_epoch':request['epoch'],'game_generation':request['game_generation'],'session_id':game_session()}
        flags={'ok':True,'untrusted':True,'reference_only':True,'not_for_broadcast':True,'scope':scope}
        if op=='game.reference.search':
            (ROOT/'reference-queued').write_text('queued')
            send(request,{**flags,'status':'queued','request_id':1})
        elif (ROOT/'reference-queued').exists():
            if MODE=='game_reference_foreign':scope['session_id']='d'*64
            send(request,{**flags,'status':'ready','request_id':1,'operation':'game_wiki_search','arguments':{'query':'导师笔记'},'result':{'ok':True,'untrusted':True,'reference_only':True,'not_for_broadcast':True,'excerpt':'REFERENCE_FIXTURE_ONLY_DO_NOT_BROADCAST'}})
        else:send(request,{**flags,'status':'empty'})
    elif op=='game.observe' and GAME_MODE:
        if MODE=='public_guard_observe':threading.Thread(target=audience_guard_release,args=(request,GAME_FRAME),daemon=True).start()
        elif MODE.startswith('game_observe_'):send(request,error='game_failed')
        else:send(request,GAME_FRAME)
    elif op=='game.move' and GAME_MODE:
        send(request,dict(GAME_FRAME,diagnostic={'schema_version':1,'operation':'move','parameters':{'x':request['x'],'y':request['y']},'session_id':game_session(),'before_sha256':'a'*64,'after_sha256':'b'*64,'before_sequence':1,'after_sequence':2,'delivery_synchronized':True,'transport':'gamescope_eis'}))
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
fn configured_game_requires_fresh_current_session_state_before_provider_or_input() {
    for mode in ["game_state_valid", "game_state_stale", "game_state_foreign"] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["chatgpt"]["request_limit"] = json!(1);
        profile["game_agent"] =
            json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察并继续。"}});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        // Real host admission branch; provider/game remain our offline wire fixture.
        let original = host.command();
        let mut command = Command::new(original.get_program());
        command.args(
            original
                .get_args()
                .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
        );
        host.start_command(command);
        assert_eq!(host.control("resume").0, 200);
        assert_eq!(
            host.request("POST", "/game/control", json!({"action":"resume"}))
                .0,
            200
        );
        let deadline = Instant::now() + Duration::from_secs(8);
        loop {
            let status = host.status();
            let operations = fs::read_to_string(host.root.join("operations")).unwrap_or_default();
            let finished = if mode == "game_state_valid" {
                operations.lines().any(|op| op == "game.move") && status["inflight"] == false
            } else {
                operations.lines().any(|op| op == "game.state")
                    && status["last_error"] != ""
                    && status["inflight"] == false
            };
            if finished {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "state case {mode} did not settle: {status}"
            );
            thread::sleep(Duration::from_millis(10));
        }
        host.control("pause");
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        if mode == "game_state_valid" {
            assert_eq!(
                operations
                    .lines()
                    .filter(|op| *op == "provider.complete")
                    .count(),
                1
            );
            let raw = fs::read_to_string(host.root.join("captured_bodies.jsonl")).unwrap();
            assert!(raw.contains("550") && raw.contains("实时只读状态"));
            assert!(
                !raw.contains("start_ticks")
                    && !raw.contains("session_id")
                    && !raw.contains("\"pid\"")
            );
        } else {
            assert!(
                !operations
                    .lines()
                    .any(|op| op == "provider.complete" || op == "game.move")
            );
            // model_requests is the runtime's reserved turn budget, not a
            // provider receipt. Failure releases the active turn only.
            assert_eq!(host.status()["model_requests"], 1);
            assert_eq!(host.status()["token_usage"]["session"]["responses"], 0);
        }
    }
}

#[test]
fn paused_public_events_keep_facts_and_recent_reactions_until_resume_but_clear_revokes_them() {
    for clear in [false, true] {
        let mut host = Host::new();
        host.fault_worker("public_paused");
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.status()["mode"], "paused");
        fs::write(host.root.join("emit"), "synthetic public events").unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let feed = host.request("GET", "/broadcast/status", Value::Null).1;
            if feed["data"]["today"]["fish_food"] == 1 && feed["data"]["today"]["entries"] == 1 {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "paused ingest did not record facts: {feed}"
            );
            thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(host.status()["model_requests"], 0);
        assert!(!host.root.join("songs").exists());
        if clear {
            host.control("clear_chat");
            thread::sleep(Duration::from_millis(1200));
        }
        host.control("resume");
        if clear {
            thread::sleep(Duration::from_millis(2200));
            assert!(!host.root.join("songs").exists());
            assert_eq!(host.status()["model_requests"], 0);
        } else {
            let deadline = Instant::now() + Duration::from_secs(8);
            while !host.root.join("songs").exists()
                || host.status()["model_requests"].as_u64().unwrap() < 2
            {
                assert!(
                    Instant::now() < deadline,
                    "paused reactions did not resume: {}",
                    host.status()
                );
                thread::sleep(Duration::from_millis(20));
            }
            let songs = fs::read_to_string(host.root.join("songs")).unwrap();
            assert_eq!(songs.lines().count(), 1);
            assert!(songs.contains("let me go"));
        }
        let feed = host.request("GET", "/broadcast/status", Value::Null).1;
        assert_eq!(feed["data"]["today"]["fish_food"], 1);
        assert_eq!(feed["data"]["today"]["entries"], 1);
    }
}

#[test]
fn empty_game_final_skips_one_turn_with_fresh_observation_but_three_trip_the_circuit() {
    for (mode, limit, expected_mode) in [
        ("game_empty_once", 2, "running"),
        ("game_empty_three", 3, "running"),
        ("game_empty_three_pause_failed", 3, "paused"),
        ("game_empty_three_pause_wrong_mode", 3, "paused"),
    ] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["chatgpt"]["model"] = json!("deepseek-fixture");
        profile["game_agent"] =
            json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察并继续。"}});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        Connection::open(&host.database).unwrap().execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        assert_eq!(
            host.request("POST", "/game/control", json!({"action":"resume"}))
                .0,
            200
        );
        let end = Instant::now() + Duration::from_secs(8);
        loop {
            let status = host.status();
            if status["model_requests"] == limit
                && status["inflight"] == false
                && (limit == 2 && status["provider_failures"]["main"] == 0
                    || limit == 3
                        && status["provider_circuit_open"]["main"] == true
                        && status["mode"] == expected_mode)
            {
                break;
            }
            assert!(
                Instant::now() < end,
                "did not complete bounded empty-final scenario: {status}"
            );
            assert_ne!(
                status["mode"], "paused",
                "first empty final paused the host: {status}"
            );
            thread::sleep(Duration::from_millis(10));
        }
        let status = host.status();
        assert_eq!(status["mode"], expected_mode);
        assert_eq!(
            status["provider_failures"]["main"],
            if limit == 2 { 0 } else { 3 }
        );
        if limit == 3 {
            thread::sleep(Duration::from_millis(1100));
            if expected_mode == "running" {
                fs::write(
                    host.root.join("wrong-game-control-mode"),
                    "wrong fixture mode",
                )
                .unwrap();
                assert_eq!(
                    host.request("POST", "/game/control", json!({"action":"resume"}))
                        .0,
                    503
                );
                let status = host.status();
                assert_eq!(status["provider_failures"]["main"], 3);
                assert_eq!(status["provider_circuit_open"]["main"], true);
                assert_eq!(
                    status["game_last_error"],
                    "thinking_invalid_completion_message"
                );
                assert_eq!(
                    host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
                    "manual"
                );
                fs::remove_file(host.root.join("wrong-game-control-mode")).unwrap();
            }
        }
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            limit as usize
        );
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "game.observe")
                .count(),
            limit as usize
        );
        assert_eq!(
            operations.lines().filter(|op| *op == "game.move").count(),
            usize::from(limit == 2)
        );
        assert_eq!(host.control("pause").0, 200);
        assert_eq!(host.status()["provider_failures"]["main"], 0);
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            if limit == 2 { 4 } else { 3 }
        );
    }
}

#[test]
fn queued_turn_cannot_bypass_actor_circuit_or_rearm_it_with_a_cached_reply() {
    let mut host = Host::new();
    host.fault_worker("chat_provider_queued");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let send = |actor, text| {
        host.request(
            "POST",
            "/send",
            json!({
                "type":"comment","data":{"speaker":actor,"username":"验证观众","content":text}
            }),
        )
    };
    assert_eq!(send("pet", "故障一").0, 200);
    host.wait_blocked();
    for text in ["故障二", "故障三", "已排队模型不得绕过", "你好"] {
        assert_eq!(send("pet", text).0, 200);
    }
    assert_eq!(send("main", "健康主角色继续回复").0, 200);
    fs::write(
        host.root.join("release"),
        "release synthetic provider failure",
    )
    .unwrap();
    let end = Instant::now() + Duration::from_secs(4);
    loop {
        let state = host.status();
        if state["provider_circuit_open"]["pet"] == true
            && state["pending"] == 0
            && state["inflight"] == false
        {
            break;
        }
        assert!(Instant::now() < end, "queued isolation failed: {state}");
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":3})
    );
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        4
    );
    assert_eq!(host.llm("pet", "熔断之后的新请求", "验证观众").0, 503);
}

#[test]
fn a_main_429_keeps_queued_main_lease_and_lets_pet_reply_until_new_turn_is_eligible() {
    let mut host = Host::new();
    host.fault_worker("chat_rate_limited");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let send = |actor, text| {
        host.request(
            "POST",
            "/send",
            json!({
        "type":"comment","data":{"speaker":actor,"username":"离线观众","content":text}}),
        )
    };
    assert_eq!(send("main", "这一次失败不要重放").0, 200);
    host.wait_blocked();
    assert_eq!(send("main", "提前排队的另一条消息").0, 200);
    assert_eq!(send("pet", "搭档限流时继续回应").0, 200);
    let release = Instant::now();
    fs::write(host.root.join("release"), "release one synthetic 429").unwrap();
    let end = release + Duration::from_secs(5);
    loop {
        let state = host.status();
        if state["model_requests"] == 2 && state["inflight"] == false {
            assert_eq!(state["pending"], 1);
            assert!(
                state["provider_retry_after_seconds"]["main"]
                    .as_u64()
                    .unwrap()
                    > 0
            );
            break;
        }
        assert!(
            Instant::now() < end,
            "Pet blocked behind rate-limited Main: {state}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert!(release.elapsed() < Duration::from_secs(1));
    assert_eq!(host.llm("main", "冷却中不要新增请求", "离线观众").0, 429);
    while host.status()["model_requests"].as_u64().unwrap() < 3
        || host.status()["inflight"] != false
    {
        assert!(Instant::now() < end, "queued Main did not become eligible");
        thread::sleep(Duration::from_millis(10));
    }
    assert!(release.elapsed() >= Duration::from_secs(2));
    let state = host.status();
    assert_eq!(state["provider_failures"], json!({"main":0,"pet":0}));
    assert_eq!(
        state["provider_retry_after_seconds"],
        json!({"main":0,"pet":0})
    );
    assert_eq!(state["mode"], "running");
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE question='这一次失败不要重放'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
    for question in ["提前排队的另一条消息", "搭档限流时继续回应"] {
        assert_eq!(
            db.query_row(
                "SELECT COUNT(*) FROM conversation_turns WHERE question=?1",
                [question],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
            1
        );
    }
    assert_eq!(
        fs::read_to_string(host.root.join("operations"))
            .unwrap()
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        3
    );
}

#[test]
fn an_old_epoch_429_cannot_cool_a_resumed_actor_or_revive_cleared_turns() {
    let mut host = Host::new();
    host.fault_worker("chat_rate_limited");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let send = |text| {
        host.request(
            "POST",
            "/send",
            json!({
        "type":"comment","data":{"speaker":"main","username":"离线观众","content":text}}),
        )
    };
    assert_eq!(send("旧代失败请求").0, 200);
    host.wait_blocked();
    assert_eq!(send("清理掉的未尝试请求").0, 200);
    assert_eq!(host.control("clear_chat").0, 200);
    assert_eq!(host.control("resume").0, 200);
    fs::write(host.root.join("release"), "old reply after a new epoch").unwrap();
    let end = Instant::now() + Duration::from_secs(3);
    while host.status()["inflight"] != false {
        assert!(Instant::now() < end);
        thread::sleep(Duration::from_millis(10));
    }
    let state = host.status();
    assert_eq!(
        state["provider_retry_after_seconds"],
        json!({"main":0,"pet":0})
    );
    assert_eq!(state["pending"], 0);
    assert_eq!(host.llm("main", "新代当前请求", "离线观众").0, 200);
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE question IN ('旧代失败请求','清理掉的未尝试请求')", [], |r|r.get::<_,i64>(0)).unwrap(), 0);
}

#[test]
fn an_unadmitted_public_comment_survives_actor_cooldown_without_replaying_the_failed_event() {
    let mut host = Host::new();
    host.fault_worker("public_rate_limited");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["stage"] = json!({"cast":"pet"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let end = Instant::now() + Duration::from_secs(6);
    loop {
        let state = host.status();
        if state["provider_retry_after_seconds"]["pet"]
            .as_u64()
            .is_some_and(|n| n > 0)
        {
            break;
        }
        assert!(
            Instant::now() < end,
            "public fixture did not reach 429: {state}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    let limited = Instant::now();
    fs::write(
        host.root.join("emit-followup"),
        "a separate real fixture event",
    )
    .unwrap();
    thread::sleep(Duration::from_millis(700));
    assert_eq!(host.status()["model_requests"], 1);
    let db = Connection::open(&host.database).unwrap();
    loop {
        if db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE question LIKE '%冷却中到来的新留言%'", [], |r|r.get::<_,i64>(0)).unwrap() == 1 {
            break;
        }
        assert!(
            Instant::now() < end,
            "unadmitted event was lost during cooldown"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert!(limited.elapsed() >= Duration::from_millis(1800));
    assert_eq!(host.status()["model_requests"], 2);
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
}

#[test]
fn short_429_social_bypass_keeps_a_higher_priority_queued_comment_for_its_original_reply() {
    let mut host = Host::new();
    host.fault_worker("public_rate_queued_social");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["stage"] = json!({"cast":"pet"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    host.wait_blocked();
    fs::write(
        host.root.join("emit-followup"),
        "three separate typed public fixture events",
    )
    .unwrap();
    let until = Instant::now() + Duration::from_secs(6);
    while host.status()["pending"] != 3 {
        assert!(
            Instant::now() < until,
            "fixture did not queue same-actor comment/gift/entry: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(10));
    }
    let release = Instant::now();
    fs::write(host.root.join("release"), "one actual 429").unwrap();
    loop {
        let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
            .unwrap_or_default()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        if speeches
            .iter()
            .any(|v| v["text"].as_str().unwrap().contains("小心心"))
            && speeches
                .iter()
                .any(|v| v["text"].as_str().unwrap().contains("欢迎"))
        {
            break;
        }
        assert!(
            release.elapsed() < Duration::from_secs(3),
            "typed gift/entry waited behind the cooled comment: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        host.status()["provider_retry_after_seconds"]["pet"]
            .as_u64()
            .unwrap()
            > 0
    );
    assert_eq!(
        host.status()["pending"],
        1,
        "the original comment must still be queued"
    );
    let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(
        !speeches
            .iter()
            .any(|v| v["text"].as_str().unwrap().contains("看到你的留言")),
        "short cooldown must not consume the queued question as an ACK"
    );
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE question LIKE '%冷却后回答这个问题%'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
    while db
        .query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE question LIKE '%冷却后回答这个问题%'",
            [],
            |r| r.get::<_, i64>(0),
        )
        .unwrap()
        != 1
    {
        assert!(
            release.elapsed() < Duration::from_secs(7),
            "the held comment never received its normal response"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert!(release.elapsed() >= Duration::from_millis(4800));
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        2,
        "one failed original and one distinct queued question, never a replay"
    );
    assert_eq!(host.status()["mode"], "running");
}

#[test]
fn a_429_neither_counts_toward_nor_clears_real_provider_failure_streaks() {
    let mut host = Host::new();
    host.fault_worker("chat_rate_mixed");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    for expected in 1..=2 {
        assert_ne!(host.llm("pet", "独立失败请求", "离线观众").0, 200);
        assert_eq!(host.status()["provider_failures"]["pet"], expected);
    }
    assert_ne!(host.llm("pet", "供应商受限请求", "离线观众").0, 200);
    assert_eq!(host.status()["provider_failures"]["pet"], 2);
    assert_eq!(host.status()["provider_circuit_open"]["pet"], false);
    assert_eq!(host.llm("main", "主角色仍可回复", "离线观众").0, 200);
    assert_eq!(host.status()["provider_failures"]["pet"], 2);
    thread::sleep(Duration::from_millis(1050));
    assert_eq!(host.llm("pet", "供应商恢复后的新请求", "离线观众").0, 200);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
}

#[test]
fn pet_429_allows_main_to_thank_a_real_mock_gift_before_pet_cooldown_ends() {
    let mut host = Host::new();
    host.fault_worker("public_rate_limited_gift");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let end = Instant::now() + Duration::from_secs(5);
    while !host.status()["provider_retry_after_seconds"]["pet"]
        .as_u64()
        .is_some_and(|n| n > 0)
    {
        assert!(
            Instant::now() < end,
            "Pet did not enter the synthetic 429 window"
        );
        thread::sleep(Duration::from_millis(10));
    }
    fs::write(
        host.root.join("emit-followup"),
        "a fresh gift event, not fabricated speech",
    )
    .unwrap();
    loop {
        let speeches = fs::read_to_string(host.root.join("speeches")).unwrap_or_default();
        let done = speeches.lines().any(|line| {
            let value: Value = serde_json::from_str(line).unwrap();
            value["actor"] == "main"
                && value["op"] == "speech.priority"
                && value["text"]
                    .as_str()
                    .is_some_and(|text| text.contains("观众甲") && text.contains("小心心"))
        });
        if done && host.status()["inflight"] == false {
            break;
        }
        assert!(
            Instant::now() < end,
            "gift waited behind cooled Pet: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        host.status()["provider_retry_after_seconds"]["pet"]
            .as_u64()
            .unwrap()
            > 0
    );
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
    assert_eq!(host.status()["model_requests"], 2);
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations.lines().filter(|op| *op == "stage.react").count(),
        1
    );
    assert_eq!(
        operations.lines().filter(|op| *op == "speech.gift").count(),
        0
    );
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3 AND character_id='main'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
}

#[test]
fn hiding_a_queued_public_actor_skips_provider_io_and_keeps_visible_actor_queue_moving() {
    let mut host = Host::new();
    host.fault_worker("provider_hidden_actor");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["stage"] = json!({"cast":"both"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let send = |actor, text| {
        host.request(
            "POST",
            "/send",
            json!({"type":"comment",
        "data":{"actor":actor,"username":"验证观众","content":text}}),
        )
    };
    assert_eq!(send("main", "第一条可见主角色发言").0, 200);
    host.wait_blocked();
    assert_eq!(send("pet", "隐藏角色不得请求模型或归档").0, 200);
    assert_eq!(send("main", "第二条可见主角色发言").0, 200);
    profile["stage"] = json!({"cast":"main"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    fs::write(host.root.join("release"), "release synthetic provider").unwrap();
    let end = Instant::now() + Duration::from_secs(4);
    loop {
        let status = host.status();
        if status["pending"] == 0 && status["inflight"] == false {
            assert_eq!(status["mode"], "running");
            break;
        }
        assert!(
            Instant::now() < end,
            "hidden actor held the queue: {status}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        2,
        "only the two visible main turns may reach provider I/O"
    );
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "speech.priority")
            .count(),
        2
    );
    // start_turn reserves the local request budget before the host visibility
    // check; a reservation is not a provider call or a Token charge.
    assert_eq!(host.status()["model_requests"], 3);
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3 AND character_id='pet'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
}

#[test]
fn provider_failure_after_a_confirmed_tool_discards_only_reply_and_never_replays_the_tool() {
    let mut host = Host::new();
    host.fault_worker("provider_failed_after_tool");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_ne!(host.llm("pet", "工具后模型故障夹具", "验证观众").0, 200);
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(host.status()["last_error"], "rpc_provider_failed");
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":1})
    );
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        2
    );
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "music.volume")
            .count(),
        1
    );
    assert!(!operations.lines().any(|op| op.starts_with("speech.")));
    assert_eq!(
        Connection::open(&host.database)
            .unwrap()
            .query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        3
    );
}

#[test]
fn stage_tools_use_the_pet_identity_once_and_healthy_stage_errors_keep_both_roles_available() {
    for mode in ["stage_sent", "stage_failed"] {
        let mut host = Host::new();
        host.fault_worker(mode);
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        assert_eq!(host.llm("pet", "给我吹个泡泡吧", "才艺观众").0, 200);
        assert_eq!(host.llm("pet", "再吹一次泡泡", "才艺观众").0, 200);
        assert_eq!(host.llm("main", "今天怎么样", "聊天观众").0, 200);
        let status = host.status();
        assert_eq!(status["mode"], "running");
        assert_eq!(status["last_error"], "");
        let parameters = fs::read_to_string(host.root.join("stage-parameters")).unwrap();
        let calls: Vec<Value> = parameters
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(calls, vec![json!({"actor":"pet","name":"bubble"})]);
        assert!(
            fs::read_to_string(host.root.join("operations"))
                .unwrap()
                .lines()
                .filter(|op| *op == "provider.complete")
                .count()
                >= 5
        );
    }
}

#[test]
fn initial_chat_reply_rejections_trip_only_that_actor_and_keep_peer_speech_and_memory() {
    for (mode, cause) in [
        ("chat_reply_length", "thinking_incomplete_completion"),
        ("chat_reply_refused", "thinking_refused_completion"),
        ("chat_reply_reasoning", "thinking_invalid_reasoning"),
        ("chat_reply_array", "thinking_invalid_completion_message"),
        ("chat_reply_unauthorized", "thinking_unauthorized_tool"),
        ("chat_reply_plain_empty", "provider_response_rejected"),
        ("chat_reply_plain_length", "provider_response_rejected"),
        ("chat_reply_plain_refused", "provider_response_rejected"),
        (
            "chat_reply_plain_unknown_tool",
            "provider_response_rejected",
        ),
    ] {
        let mut host = Host::new();
        host.fault_worker(mode);
        if !mode.starts_with("chat_reply_plain_") {
            let mut profile: Value =
                serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
            profile["chatgpt"]["model"] = json!("deepseek-fixture");
            fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        }
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let epoch = host.status()["epoch"].clone();
        for attempt in 1..=3 {
            assert_ne!(
                host.llm("pet", "纯格式故障新请求", "本地验证").0,
                200,
                "{mode}"
            );
            let status = host.status();
            assert_eq!(status["mode"], "running", "{mode}: {status}");
            assert_eq!(status["epoch"], epoch);
            assert_eq!(status["last_error"], cause);
            assert_eq!(status["provider_failures"], json!({"main":0,"pet":attempt}));
        }
        assert_eq!(host.status()["model_requests"], 3);
        assert_eq!(host.llm("pet", "不能穿透熔断", "本地验证").0, 503);
        let operations = || fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations()
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            3
        );
        assert!(!operations().lines().any(|op| op.starts_with("speech.")
            || op.starts_with("music.")
            || op.starts_with("game.")));
        let (code, response) = host.request("POST", "/send", json!({
            "type":"comment","data":{"actor":"main","content":"健康搭档仍能接话。","username":"本地验证"}
        }));
        assert_eq!(code, 200, "{mode}: {response}");
        let deadline = Instant::now() + Duration::from_secs(4);
        while !host.root.join("speeches").exists() || host.status()["inflight"] != false {
            assert!(
                Instant::now() < deadline,
                "healthy peer did not speak: {mode}"
            );
            thread::sleep(Duration::from_millis(20));
        }
        let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(speeches.len(), 1);
        assert_eq!(speeches[0]["actor"], "main");
        assert_eq!(speeches[0]["op"], "speech.priority");
        assert_eq!(
            host.status()["provider_failures"],
            json!({"main":0,"pet":3})
        );
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |row| row
                .get::<_, i64>(0))
                .unwrap(),
            4
        );
        assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE question='纯格式故障新请求' OR answer LIKE '%PRIVATE%'", [], |row|row.get::<_,i64>(0)).unwrap(), 0);
        assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND question='健康搭档仍能接话。' AND answer='新一轮回复。'", [], |row|row.get::<_,i64>(0)).unwrap(), 1);
        assert!(
            !operations()
                .lines()
                .any(|op| op.starts_with("music.") || op.starts_with("game."))
        );
        assert!(
            !fs::read_to_string(host.root.join("process.stderr"))
                .unwrap()
                .contains("PRIVATE")
        );
        fs::write(
            host.root.join("valid"),
            "operator rearm then a new request, never retry",
        )
        .unwrap();
        assert_eq!(host.control("resume").0, 200);
        assert_eq!(host.llm("pet", "人工恢复后的新请求", "本地验证").0, 200);
        assert_eq!(host.status()["last_error"], "");
        assert_eq!(
            host.status()["provider_failures"],
            json!({"main":0,"pet":0})
        );
        assert_eq!(
            operations()
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            5
        );
    }
}

#[test]
fn chat_provider_failure_isolates_actor_and_requires_manual_rearm_after_three() {
    let mut host = Host::new();
    host.fault_worker("chat_provider_failed");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let epoch = host.status()["epoch"].clone();
    for n in 1..=3 {
        let (code, body) = host.llm("pet", "副角色故障夹具", "验证观众");
        assert_ne!(code, 200, "{body}");
        let state = host.status();
        assert_eq!(
            state["mode"], "running",
            "one role must not silence the other: {state}"
        );
        assert_eq!(state["epoch"], epoch);
        assert_eq!(state["provider_failures"]["pet"], n);
        assert_eq!(state["provider_circuit_open"]["pet"], n == 3);
    }
    assert_eq!(host.status()["model_requests"], 3);
    assert_eq!(host.llm("main", "健康角色新请求", "验证观众").0, 200);
    let (code, body) = host.llm("pet", "不允许绕过熔断", "验证观众");
    assert_eq!(code, 503, "{body}");
    assert_eq!(host.status()["model_requests"], 4);
    assert_eq!(host.status()["provider_failures"]["pet"], 3);
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        4
    );
    assert!(!operations.lines().any(|op| op.starts_with("speech.")));
    fs::write(host.root.join("valid"), "new request after manual resume").unwrap();
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(host.status()["provider_circuit_open"]["pet"], false);
    assert_eq!(host.llm("pet", "人工恢复后的新请求", "验证观众").0, 200);
    assert_eq!(host.status()["model_requests"], 5);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
    assert_eq!(host.status()["last_error"], "");
}

#[test]
fn provider_configuration_failure_does_not_pause_a_healthy_peer() {
    let mut host = Host::new();
    host.fault_worker("chat_provider_unconfigured");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let epoch = host.status()["epoch"].clone();
    assert_ne!(host.llm("pet", "配置故障夹具", "验证观众").0, 200);
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(host.status()["epoch"], epoch);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":1})
    );
    assert_eq!(host.llm("main", "健康搭档仍然可以说话", "验证观众").0, 200);
}

#[test]
fn provider_open_circuit_allows_one_new_turn_after_cooldown_without_operator_rearm() {
    let mut host = Host::new();
    host.fault_worker("chat_provider_failed");
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    for _ in 0..3 {
        assert_ne!(host.llm("pet", "故障夹具", "验证观众").0, 200);
    }
    let state = host.status();
    assert_eq!(state["provider_circuit_open"]["pet"], true);
    assert!(
        state["provider_retry_after_seconds"]["pet"]
            .as_u64()
            .unwrap()
            > 0
    );
    assert_eq!(host.llm("pet", "冷却期间不请求", "验证观众").0, 503);
    assert_eq!(host.status()["model_requests"], 3);
    fs::write(
        host.root.join("valid"),
        "next new turn succeeds, never replay an old turn",
    )
    .unwrap();
    assert_eq!(host.llm("main", "健康角色无须等候", "验证观众").0, 200);
    let until = Instant::now() + Duration::from_secs(32);
    while host.status()["provider_circuit_open"]["pet"] == true {
        assert!(Instant::now() < until, "actor remained permanently blocked");
        thread::sleep(Duration::from_millis(100));
    }
    assert_eq!(host.status()["provider_failures"]["pet"], 3);
    assert_eq!(host.llm("pet", "恢复后只接新问题", "验证观众").0, 200);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
    assert_eq!(host.status()["model_requests"], 5);
    assert_eq!(host.control("pause").0, 200);
    thread::sleep(Duration::from_millis(150));
    assert_eq!(host.status()["mode"], "paused");
}

#[test]
fn provider_failure_streaks_reset_only_the_completed_actor_or_manual_control() {
    let mut host = Host::new();
    host.fault_worker("thinking_recoverable");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["chatgpt"]["model"] = json!("deepseek-fixture");
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_ne!(host.llm("main", "主角色夹具", "观众甲").0, 200);
    assert_ne!(host.llm("pet", "副角色夹具", "观众甲").0, 200);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":1,"pet":1})
    );
    fs::write(host.root.join("valid"), "").unwrap();
    assert_eq!(host.llm("pet", "副角色有效夹具", "观众甲").0, 200);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":1,"pet":0})
    );
    assert_eq!(host.llm("main", "主角色有效夹具", "观众甲").0, 200);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
    fs::remove_file(host.root.join("valid")).unwrap();
    assert_ne!(host.llm("main", "再一轮主角色空回复", "观众甲").0, 200);
    assert_eq!(host.control("pause").0, 200);
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
    assert_eq!(host.status()["model_requests"], 5);
}

#[test]
fn indexed_provider_tool_completes_once_and_keeps_the_final_reply() {
    let mut host = Host::new();
    host.fault_worker("thinking_indexed_tool");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["chatgpt"]["model"] = json!("deepseek-fixture");
    profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(host.llm("pet", "设置音乐音量", "验证观众").0, 200);
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(host.status()["provider_failures"]["pet"], 0);
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        ops.lines().filter(|op| *op == "provider.complete").count(),
        2
    );
    assert_eq!(ops.lines().filter(|op| *op == "music.volume").count(), 1);
    let db = Connection::open(&host.database).unwrap();
    let answer: String = db
        .query_row(
            "SELECT answer FROM conversation_turns WHERE id>3",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(answer, "收到，我在听。");
    assert!(
        !fs::read_to_string(host.root.join("process.stderr"))
            .unwrap()
            .contains("PRIVATE_TOOL_PREFACE")
    );
}

#[test]
fn initial_invalid_and_unauthorized_tools_isolate_actor_but_post_tool_faults_pause() {
    for mode in [
        "thinking_invalid_tool_recoverable",
        "thinking_invalid_tool_three",
        "thinking_invalid_tool_followup",
        "thinking_invalid_tool_followup_empty",
        "thinking_unauthorized_tool",
    ] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["chatgpt"]["model"] = json!("deepseek-fixture");
        profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let epoch = host.status()["epoch"].clone();
        let attempts = if mode == "thinking_invalid_tool_three" {
            3
        } else {
            1
        };
        for n in 1..=attempts {
            assert_ne!(host.llm("pet", "本地格式故障夹具", "验证观众").0, 200);
            let should_pause = mode.starts_with("thinking_invalid_tool_followup");
            assert_eq!(
                host.status()["mode"],
                if should_pause { "paused" } else { "running" },
                "{mode} attempt {n}"
            );
            if !should_pause {
                assert_eq!(host.status()["epoch"], epoch);
                assert_eq!(host.status()["provider_failures"]["pet"], n);
            }
        }
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(!operations.lines().any(|op| op.starts_with("speech.")));
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "music.volume")
                .count(),
            usize::from(mode.starts_with("thinking_invalid_tool_followup"))
        );
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            attempts + usize::from(mode.starts_with("thinking_invalid_tool_followup"))
        );
        let archived = || {
            Connection::open(&host.database)
                .unwrap()
                .query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| {
                    r.get::<_, i64>(0)
                })
                .unwrap()
        };
        assert_eq!(archived(), 3);
        assert!(
            !fs::read_to_string(host.root.join("process.stderr"))
                .unwrap()
                .contains("PRIVATE")
        );
        if mode == "thinking_invalid_tool_recoverable" {
            assert_eq!(host.status()["last_error"], "thinking_invalid_tool_call");
            fs::write(host.root.join("valid"), "new request, no retry").unwrap();
            assert_eq!(host.llm("pet", "新的一轮有效回复", "验证观众").0, 200);
            assert_eq!(host.status()["mode"], "running");
            assert_eq!(host.status()["provider_failures"]["pet"], 0);
            assert_eq!(host.status()["last_error"], "");
            assert_eq!(archived(), 4);
        } else if mode == "thinking_unauthorized_tool" {
            assert_eq!(host.status()["last_error"], "thinking_unauthorized_tool");
        }
    }
}

#[test]
fn rejected_thinking_replies_keep_static_causes_and_finish_summaries_without_raw_content_or_retries()
 {
    for (mode, expected_code, expected_finish) in [
        (
            "thinking_length",
            "thinking_incomplete_completion",
            "length",
        ),
        ("thinking_reasoning", "thinking_invalid_reasoning", "stop"),
        (
            "thinking_finish",
            "thinking_unsupported_finish_reason",
            "other",
        ),
        (
            "thinking_blank",
            "thinking_invalid_completion_message",
            "stop",
        ),
        (
            "thinking_array",
            "thinking_invalid_completion_message",
            "stop",
        ),
        (
            "thinking_role",
            "thinking_invalid_completion_message",
            "stop",
        ),
        (
            "thinking_control",
            "thinking_invalid_completion_message",
            "stop",
        ),
    ] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["thinking"] = json!({"chat":"high"});
        profile["chatgpt"]["model"] = json!("deepseek-fixture");
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let (status, reply) = host.llm("main", "本地诊断夹具。", "观众甲");
        assert_ne!(status, 200, "{reply}");
        assert_eq!(host.status()["last_error"], expected_code);
        assert_eq!(host.status()["mode"], "running");
        assert_eq!(
            host.status()["provider_failures"],
            json!({"main":1,"pet":0})
        );
        assert_eq!(host.status()["model_requests"], 1);
        let log = fs::read_to_string(host.root.join("process.stderr")).unwrap();
        let diagnostic: Value = serde_json::from_str(
            log.lines()
                .find_map(|line| line.strip_prefix("THINKING_REJECTION "))
                .unwrap(),
        )
        .unwrap();
        let mut message = json!({"object":true,"role":"assistant","content_type":"string","content_blank":false,"content_invalid_controls":false,"tool_calls_present":false,"tool_calls_count":null,"tool_calls_count_capped":false});
        match mode {
            "thinking_blank" => message["content_blank"] = json!(true),
            "thinking_array" => {
                message["content_type"] = json!("array");
                message["content_blank"] = Value::Null;
                message["content_invalid_controls"] = Value::Null;
            }
            "thinking_role" => message["role"] = json!("other"),
            "thinking_control" => message["content_invalid_controls"] = json!(true),
            _ => (),
        }
        assert_eq!(
            diagnostic,
            json!({"schema_version":2,"code":expected_code,"finish_reason":expected_finish,"message":message,"usage":{"prompt_tokens":7,"completion_tokens":0,"reasoning_tokens":25}})
        );
        assert!(!log.contains("PRIVATE"));
        let timing: Value = serde_json::from_str(
            log.lines()
                .find_map(|line| line.strip_prefix("TURN_TIMING "))
                .unwrap(),
        )
        .unwrap();
        assert_eq!(timing.as_object().unwrap().len(), 8);
        assert_eq!(timing["phase"], "model");
        assert_eq!(timing["actor"], "main");
        assert_eq!(timing["round"], 0);
        assert_eq!(timing["ok"], true);
        assert_eq!(timing["yielded"], false);
        assert!(timing["epoch"].is_u64() && timing["ticket"].is_u64());
        assert!(timing["elapsed_ms"].as_u64().unwrap() < 20_000);
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            1
        );
        assert!(!operations.lines().any(|op| op.starts_with("speech.")));
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |row| row
                .get::<_, i64>(0))
                .unwrap(),
            3
        );
    }
}

#[test]
fn provider_late_success_and_error_cannot_commit_or_pause_a_resumed_generation() {
    for mode in ["provider_success", "provider_error", "provider_empty"] {
        let mut host = Host::new();
        host.fault_worker(mode);
        if mode == "provider_empty" {
            let mut profile: Value =
                serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
            profile["chatgpt"]["model"] = json!("deepseek-fixture");
            fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        }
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
        assert_eq!(
            host.status()["provider_failures"],
            json!({"main":0,"pet":0})
        );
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
fn public_cohost_follows_one_viewer_reply_without_tools_or_self_excitation() {
    for (enabled, source) in [(true, "pet"), (true, "main"), (false, "pet")] {
        let mut host = Host::new();
        host.fault_worker(if source == "main" {
            "public_context_single_main"
        } else {
            "public_context_single"
        });
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        profile["game_agent"]["autonomy"] = json!({"enabled":enabled,"interval_seconds":300});
        profile["small_character"]["autonomy"] = json!({"enabled":enabled,"interval_seconds":300});
        profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
        profile["chatgpt"]["max_tokens"] = json!(1024);
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        fs::write(
            host.root.join("emit"),
            "one synthetic real-source viewer comment",
        )
        .unwrap();
        let expected_requests = if enabled { 2 } else { 1 };
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let state = host.status();
            if state["model_requests"] == expected_requests
                && state["inflight"] == false
                && state["pending"] == 0
            {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "cohost did not follow {source}, enabled={enabled}: {state}"
            );
            thread::sleep(Duration::from_millis(10));
        }
        let db = Connection::open(&host.database).unwrap();
        let rows: Vec<(String, String)> = db
            .prepare(
                "SELECT character_id,session_id FROM conversation_turns WHERE id>3 ORDER BY id",
            )
            .unwrap()
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .unwrap()
            .map(Result::unwrap)
            .collect();
        assert_eq!(rows.len(), expected_requests as usize);
        assert_eq!(rows[0].0, source);
        assert!(rows[0].1.starts_with("companion_event:"));
        let bodies = host.captured_bodies();
        assert_eq!(bodies[0]["max_tokens"], 1024);
        assert!(bodies[0].get("tools").is_some());
        if enabled {
            let partner = if source == "pet" { "main" } else { "pet" };
            assert_eq!(rows[1], (partner.into(), "__cohost__".into()));
            assert_eq!(bodies[1]["max_tokens"], 256);
            for field in ["tools", "tool_choice", "parallel_tool_calls"] {
                assert!(bodies[1].get(field).is_none(), "cohost advertised {field}");
            }
            let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
                .unwrap()
                .lines()
                .map(|line| serde_json::from_str(line).unwrap())
                .collect();
            assert_eq!(speeches.len(), 2);
            assert_eq!(speeches[0]["actor"], source);
            assert_eq!(speeches[0]["op"], "speech.priority");
            assert_eq!(speeches[1]["actor"], partner);
            assert_eq!(speeches[1]["op"], "speech.enqueue");
        }
        thread::sleep(Duration::from_secs(2));
        let state = host.status();
        assert_eq!(state["mode"], "running");
        assert_eq!(
            state["model_requests"], expected_requests,
            "cohost repeated itself"
        );
        assert_eq!(
            db.query_row(
                "SELECT count(*) FROM conversation_turns WHERE session_id='__cohost__'",
                [],
                |row| row.get::<_, i64>(0)
            )
            .unwrap(),
            i64::from(enabled)
        );
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(
            !operations
                .lines()
                .any(|op| matches!(op, "music.play" | "music.skip" | "stage.perform"))
        );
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
fn a_real_audience_admission_yields_only_waiting_game_planning_without_input_or_model_retry() {
    check_audience_preemption("comment");
}

fn audience_guard_host(mode: &str, kind: &str) -> Host {
    let mut host = Host::new();
    host.fault_worker(mode);
    fs::write(host.root.join("audience-kind"), kind).unwrap();
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["chatgpt"]["model"] = json!("deepseek-test");
    profile["chatgpt"]["max_tokens"] = json!(4096);
    profile["thinking"] = json!({"chat":"max"});
    profile["game_agent"] = json!({"autonomy":{"enabled":true,"interval_seconds":2,"goal":"观察现有存档。"},"broadcast_tools":{"enable":true}});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    Connection::open(&host.database).unwrap().execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    if mode == "public_guard_state" {
        let original = host.command();
        let mut command = Command::new(original.get_program());
        command.args(
            original
                .get_args()
                .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
        );
        host.start_command(command);
    } else {
        host.start();
    }
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    host
}

fn wait_guard_rows(host: &Host, count: i64) {
    let until = Instant::now() + Duration::from_secs(3);
    loop {
        let db = Connection::open(&host.database).unwrap();
        let rows: i64 = db
            .query_row(
                "SELECT COUNT(*) FROM broadcast_events WHERE simulated=0",
                [],
                |row| row.get(0),
            )
            .unwrap();
        if rows == count {
            return;
        }
        assert!(
            Instant::now() < until,
            "synthetic owned feed was not committed"
        );
        thread::sleep(Duration::from_millis(5));
    }
}

fn wait_guard_speech(host: &Host) {
    let until = Instant::now() + Duration::from_secs(3);
    while !host.root.join("speeches").exists() {
        assert!(
            Instant::now() < until,
            "audience did not speak: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(10));
    }
}

fn welcome_timeout_host(mode: &str, count: u8) -> Host {
    let mut host = Host::new();
    host.fault_worker(mode);
    fs::write(host.root.join("welcome-count"), count.to_string()).unwrap();
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["chatgpt"]["model"] = json!("deepseek-test");
    profile["chatgpt"]["max_tokens"] = json!(4096);
    profile["thinking"] = json!({"chat":"max"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    // Configured host accounting, still only the synthetic capability pipe.
    let original = host.command();
    let mut command = Command::new(original.get_program());
    command.args(
        original
            .get_args()
            .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
    );
    host.start_command(command);
    assert_eq!(host.control("resume").0, 200);
    host
}

#[test]
fn welcome_deadline_falls_back_once_without_retry_or_resetting_provider_failures() {
    for count in [1, 2] {
        let host = welcome_timeout_host("public_welcome_timeout", count);
        if count == 1 {
            for number in 0..2 {
                assert_ne!(
                    host.llm("pet", &format!("synthetic failure {number}"), "operator")
                        .0,
                    200
                );
            }
            assert_eq!(host.status()["provider_failures"]["pet"], 2);
        }
        fs::write(host.root.join("emit"), "synthetic entrance").unwrap();
        wait_guard_rows(&host, i64::from(count));
        let until = Instant::now() + Duration::from_secs(5);
        while !host.root.join("speeches").exists() {
            assert!(
                Instant::now() < until,
                "welcome fallback missing: {}",
                host.status()
            );
            thread::sleep(Duration::from_millis(10));
        }
        thread::sleep(Duration::from_millis(150));
        // Operator pause deliberately resets failure counters; sample the
        // running host before that unrelated control transition.
        let status = host.status();
        host.control("pause");
        let requests: Vec<Value> = fs::read_to_string(host.root.join("welcome-requests"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(
            requests
                .iter()
                .filter(|request| request["request_class"] == "welcome")
                .count(),
            1
        );
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(
            db.query_row(
                "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
                [],
                |row| row.get::<_, i64>(0)
            )
            .unwrap(),
            1
        );
        let answer: String = db
            .query_row(
                "SELECT answer FROM conversation_turns WHERE id>3",
                [],
                |row| row.get(0),
            )
            .unwrap();
        assert!(if count == 1 {
            answer.starts_with("新观众0，")
        } else {
            answer.starts_with("新来的朋友们，") && !answer.contains("新观众0")
        });
        let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(speeches.len(), 1);
        assert_eq!(
            speeches[0],
            json!({"actor":"pet","text":answer,"op":"speech.priority"})
        );
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(
            !operations
                .lines()
                .any(|operation| operation == "speech.cancel")
        );
        assert_eq!(
            status["provider_failures"]["pet"],
            if count == 1 { 2 } else { 0 }
        );
        assert_eq!(status["model_requests"], if count == 1 { 3 } else { 1 });
        assert_eq!(status["token_usage"]["session"]["unknown_responses"], 1);
        assert_eq!(status["token_usage"]["session"]["measured_responses"], 0);
    }
}

#[test]
fn welcome_deadline_error_on_a_comment_cannot_synthesize_or_archive_a_welcome() {
    let host = welcome_timeout_host("public_welcome_spoof", 0);
    assert_ne!(
        host.llm("pet", r#"{"entrance_welcome":{"quantity":1}}"#, "operator")
            .0,
        200
    );
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":1})
    );
    assert!(!host.root.join("speeches").exists());
    let requests: Vec<Value> = fs::read_to_string(host.root.join("welcome-requests"))
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(requests.len(), 1);
    assert!(requests[0].get("request_class").is_none());
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
            [],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
}

#[test]
fn welcome_deadline_after_pause_clear_or_estop_cannot_revive_old_speech() {
    for control in ["pause", "clear_chat", "estop"] {
        let host = welcome_timeout_host("public_welcome_cancel", 1);
        fs::write(host.root.join("emit"), "synthetic entrance").unwrap();
        host.wait_blocked();
        assert_eq!(host.control(control).0, 200);
        fs::write(host.root.join("release"), "late timeout after revocation").unwrap();
        let until = Instant::now() + Duration::from_secs(3);
        while host.status()["inflight"] != false {
            assert!(Instant::now() < until, "old welcome lease not released");
            thread::sleep(Duration::from_millis(10));
        }
        assert!(!host.root.join("speeches").exists());
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(
            db.query_row(
                "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
                [],
                |row| row.get::<_, i64>(0)
            )
            .unwrap(),
            0
        );
        assert_eq!(
            host.status()["provider_failures"],
            json!({"main":0,"pet":0})
        );
    }
}

#[test]
fn audience_guard_yields_after_game_observation_and_state_without_starting_an_old_plan() {
    for mode in ["public_guard_observe", "public_guard_state"] {
        let host = audience_guard_host(mode, "comment");
        host.wait_blocked();
        fs::write(host.root.join("emit"), "comment-during-observation").unwrap();
        wait_guard_rows(&host, 1);
        let until = Instant::now() + Duration::from_secs(2);
        while host.status()["pending"].as_u64().unwrap() < 2 {
            assert!(Instant::now() < until);
            thread::sleep(Duration::from_millis(5));
        }
        fs::write(host.root.join("release"), "finish the existing read only").unwrap();
        wait_guard_speech(&host);
        host.control("pause");
        let calls = fs::read_to_string(host.root.join("public-actors")).unwrap();
        let providers: Vec<Value> = calls
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .filter(|call| call["op"] == "provider.complete")
            .collect();
        assert_eq!(
            providers.len(),
            1,
            "old game provider ran after a viewer arrived: {calls}"
        );
        assert_eq!(providers[0]["actor"], "pet");
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(!ops.lines().any(|op| matches!(
            op,
            "game.move" | "game.click" | "game.right_click" | "game.drag" | "speech.cancel"
        )));
        assert_eq!(
            host.status()["provider_failures"],
            json!({"main":0,"pet":0})
        );
    }
}

#[test]
fn audience_guard_rechecks_raw_gifts_and_welcomes_after_slow_speech_status() {
    for kind in ["gift", "entrance"] {
        let host = audience_guard_host("public_guard_speech", kind);
        host.wait_blocked();
        fs::write(host.root.join("emit"), "arrived-during-speech-status").unwrap();
        wait_guard_rows(&host, 1);
        fs::write(
            host.root.join("release"),
            "empty audio is not empty audience",
        )
        .unwrap();
        wait_guard_speech(&host);
        host.control("pause");
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(
            !ops.lines()
                .any(|op| matches!(op, "game.observe" | "speech.cancel")),
            "autonomy stole the settled audience slot: {ops}"
        );
        if kind == "entrance" {
            let bodies = host.captured_bodies();
            assert_eq!(bodies.len(), 1);
            assert_eq!(bodies[0]["max_tokens"], 256);
            assert_eq!(bodies[0]["thinking"], json!({"type":"disabled"}));
            assert!(bodies[0].get("tools").is_none());
        }
    }
}

#[test]
fn audience_guard_uses_welcome_cooldown_for_game_but_yields_before_the_next_welcome_is_due() {
    let host = audience_guard_host("public_guard_settle", "entrance");
    fs::write(host.root.join("emit"), "first").unwrap();
    wait_guard_speech(&host);
    let before = fs::read_to_string(host.root.join("operations")).unwrap();
    let probes = before.lines().filter(|op| *op == "speech.status").count();
    fs::write(host.root.join("emit"), "second-during-welcome-cooldown").unwrap();
    wait_guard_rows(&host, 2);
    thread::sleep(Duration::from_secs(4));
    host.control("pause");
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        ops.lines().filter(|op| *op == "speech.status").count(),
        probes + 1,
        "game may use the long welcome cooldown, but not its final three seconds"
    );
    assert_eq!(ops.lines().filter(|op| *op == "game.observe").count(), 1);
    assert_eq!(ops.lines().filter(|op| *op == "game.move").count(), 1);
    assert_eq!(host.status()["model_requests"], 2);
}

#[test]
fn a_quiet_entrance_is_not_delayed_by_game_planning_or_a_three_second_batch() {
    check_audience_preemption("entrance");
}

#[test]
fn a_429_racing_audience_preemption_still_cools_main_while_pet_replies_first() {
    check_audience_preemption_with_rate_limit("comment", true);
}

#[test]
fn no_http_cooling_racing_game_yield_does_not_invent_unknown_token_usage() {
    check_audience_preemption_with_cooling("comment", false, true);
}

fn check_audience_preemption(kind: &str) {
    check_audience_preemption_with_rate_limit(kind, false);
}

fn check_audience_preemption_with_rate_limit(kind: &str, rate_limited: bool) {
    check_audience_preemption_with_cooling(kind, rate_limited, false);
}

fn check_audience_preemption_with_cooling(kind: &str, rate_limited: bool, cooling_down: bool) {
    let mut host = Host::new();
    host.fault_worker("public_game_preempt");
    if rate_limited {
        fs::write(
            host.root.join("cancel-races-429"),
            "the actual provider error wins the cancel race",
        )
        .unwrap();
    }
    if cooling_down {
        fs::write(
            host.root.join("cancel-races-cooling"),
            "this plan performed no HTTP",
        )
        .unwrap();
    }
    fs::write(host.root.join("audience-kind"), kind).unwrap();
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察现有存档。"}});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    Connection::open(&host.database).unwrap().execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    if cooling_down {
        let original = host.command();
        let mut command = Command::new(original.get_program());
        command.args(
            original
                .get_args()
                .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
        );
        host.start_command(command);
    } else {
        host.start();
    }
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    host.wait_blocked();
    let arrived = Instant::now();
    let end = arrived + Duration::from_secs(if kind == "entrance" { 2 } else { 3 });
    loop {
        let ops = fs::read_to_string(host.root.join("operations")).unwrap_or_default();
        if ops.lines().any(|s| s == "speech.priority") && host.status()["inflight"] == false {
            break;
        }
        assert!(
            Instant::now() < end,
            "Pet did not escape the stalled game plan: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(10));
    }
    let state = host.status();
    assert_eq!(state["mode"], "running");
    if cooling_down {
        assert_eq!(
            state["token_usage"]["session"]["unknown_responses"], 1,
            "only Pet's actual completion lacks usage; the zero-HTTP yielded plan adds none"
        );
    }
    if rate_limited {
        assert_eq!(state["last_error"], "rpc_provider_rate_limited");
        assert!(
            state["provider_retry_after_seconds"]["main"]
                .as_u64()
                .unwrap()
                > 0
        );
    } else {
        assert_eq!(state["last_error"], "");
    }
    assert_eq!(state["provider_failures"], json!({"main":0,"pet":0}));
    assert_eq!(state["model_requests"], 2);
    assert_eq!(state["game_planning_yields"], 1);
    assert_eq!(
        host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
        "auto"
    );
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"pause"}))
            .0,
        200
    );
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        ops.lines()
            .filter(|op| *op == "provider.cancel_plan")
            .count(),
        1
    );
    assert!(!ops.lines().any(|op| matches!(
        op,
        "game.move" | "game.click" | "game.right_click" | "game.drag" | "speech.background"
    )));
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
    let (actor, question): (String, String) = db
        .query_row(
            "SELECT character_id,question FROM conversation_turns WHERE id>3",
            [],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .unwrap();
    assert_eq!(actor, "pet");
    if kind == "entrance" {
        let notice: Value = serde_json::from_str(&question).unwrap();
        assert_eq!(notice["viewer_display_name"], "观众甲");
        assert_eq!(notice["entrance_welcome"]["style"], "single_low_frequency");
        assert_eq!(notice["entrance_welcome"]["quantity"], 1);
        assert!(host.captured_bodies().iter().any(|body| {
            body["messages"].as_array().unwrap().iter().any(|message| {
                message["role"] == "system"
                    && message["content"]
                        .as_str()
                        .is_some_and(|text| text.contains("通常20至40"))
            })
        }));
    } else {
        assert_eq!(question, "小鲸鱼，先听我说一句。");
    }
}

#[test]
fn game_observation_failure_stops_only_game_when_worker_acknowledges_pause() {
    for (fault, expected_mode) in [
        ("game_observe_failed", "running"),
        ("game_observe_pause_failed", "paused"),
        ("game_observe_pause_wrong_mode", "paused"),
    ] {
        let mut host = Host::new();
        host.fault_worker(fault);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["game_agent"] =
            json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察现有存档。"}});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let epoch = host.status()["epoch"].clone();
        assert_eq!(
            host.request("POST", "/game/control", json!({"action":"resume"}))
                .0,
            200
        );
        let deadline = Instant::now() + Duration::from_secs(8);
        loop {
            let status = host.status();
            if status["last_error"] != "" {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "game failure was not reported: {status}"
            );
            thread::sleep(Duration::from_millis(20));
        }
        // The pause ACK is an independent RPC; wait for its outcome as well.
        thread::sleep(Duration::from_millis(150));
        assert_eq!(host.status()["mode"], expected_mode);
        assert_eq!(
            host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
            "manual"
        );
        thread::sleep(Duration::from_millis(1100));
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "game.observe")
                .count(),
            1
        );
        assert!(!operations.lines().any(|op| matches!(
            op,
            "provider.complete" | "game.move" | "speech.enqueue" | "speech.background"
        )));
        if expected_mode == "running" {
            assert_eq!(host.status()["epoch"], epoch);
            assert_eq!(host.status()["last_error"], "rpc_game_failed");
            let (code, reply) = host.llm("pet", "游戏暂停后仍可接话", "本地验证");
            assert_eq!(code, 200, "{reply}");
        } else {
            assert_eq!(host.status()["last_error"], "game_pause_failed");
        }
    }
}

#[test]
fn rejected_game_data_is_discarded_before_input_and_protocol_faults_keep_immediate_protection() {
    for (fault, cause, expected_mode) in [
        ("game_plan_malformed", "game_invalid_plan", "running"),
        (
            "game_plan_coordinates",
            "game_invalid_coordinates",
            "running",
        ),
        (
            "game_plan_unsupported",
            "game_unsupported_action",
            "running",
        ),
        ("game_plan_unverified", "game_unverified_claim", "running"),
        (
            "game_plan_commentary",
            "game_commentary_rejected",
            "running",
        ),
        ("game_plan_tool", "game_plan_expected", "running"),
        (
            "game_plan_thinking",
            "thinking_invalid_reasoning",
            "running",
        ),
        (
            "game_plan_completion",
            "provider_response_rejected",
            "running",
        ),
        ("game_plan_receipt", "invalid_provider_receipt", "running"),
        (
            "game_plan_malformed_pause_failed",
            "game_invalid_plan",
            "paused",
        ),
        (
            "game_plan_malformed_pause_wrong_mode",
            "game_invalid_plan",
            "paused",
        ),
    ] {
        let attempts = if matches!(
            cause,
            "game_invalid_plan"
                | "game_invalid_coordinates"
                | "game_unsupported_action"
                | "game_unverified_claim"
        ) {
            3
        } else {
            1
        };
        let mut host = Host::new();
        host.fault_worker(fault);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["game_agent"] = json!({
            "autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察现有存档。"},
            "broadcast_tools":{"enable":true}
        });
        profile["content_safety"] = json!({"private_terms":["FIXTURE_PRIVATE_COMMENTARY"]});
        if fault == "game_plan_thinking" {
            profile["chatgpt"]["model"] = json!("deepseek-fixture");
        }
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let epoch = host.status()["epoch"].clone();
        assert_eq!(
            host.request("POST", "/game/control", json!({"action":"resume"}))
                .0,
            200
        );
        let deadline = Instant::now() + Duration::from_secs(8);
        loop {
            let status = host.status();
            if status["model_requests"] == attempts
                && status["game_last_error"] == cause
                && status["mode"] == expected_mode
                && status["inflight"] == false
            {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "game plan was not rejected: {fault}: {status}"
            );
            thread::sleep(Duration::from_millis(20));
        }
        // Once stopped, no extra planning occurs after the confirmed pause receipt.
        thread::sleep(Duration::from_millis(1200));
        let status = host.status();
        assert_eq!(status["mode"], expected_mode, "{fault}: {status}");
        assert_eq!(status["game_last_error"], cause, "{fault}");
        assert_eq!(
            host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
            "manual"
        );
        let db = Connection::open(&host.database).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            3
        );
        let operations = || fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations()
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            attempts as usize
        );
        assert_eq!(
            operations()
                .lines()
                .filter(|op| *op == "game.observe")
                .count(),
            attempts as usize
        );
        assert_eq!(
            status["provider_failures"]["main"],
            if attempts == 3 { 3 } else { 0 }
        );
        assert!(!operations().lines().any(|op| matches!(
            op,
            "game.move"
                | "game.click"
                | "game.drag"
                | "game.right_click"
                | "music.volume"
                | "speech.priority"
                | "speech.background"
        )));
        if expected_mode == "running" {
            assert_eq!(status["epoch"], epoch);
            let (code, response) = host.request("POST", "/send", json!({
                "type":"comment","data":{"actor":"pet","content":"游戏暂停后请听我这一句。","username":"本地验证"}
            }));
            assert_eq!(code, 200, "{fault}: {response}");
            let deadline = Instant::now() + Duration::from_secs(4);
            loop {
                if host.root.join("speeches").exists() && host.status()["inflight"] == false {
                    break;
                }
                assert!(
                    Instant::now() < deadline,
                    "pet did not dispatch speech: {fault}"
                );
                thread::sleep(Duration::from_millis(20));
            }
            let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
                .unwrap()
                .lines()
                .map(|line| serde_json::from_str(line).unwrap())
                .collect();
            assert_eq!(speeches.len(), 1, "{fault}");
            assert_eq!(speeches[0]["actor"], "pet");
            assert_eq!(speeches[0]["op"], "speech.priority");
            assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='pet' AND question='游戏暂停后请听我这一句。' AND answer='新一轮回复。'", [], |r|r.get::<_, i64>(0)).unwrap(), 1);
            assert_eq!(host.status()["game_last_error"], cause);
            assert_eq!(host.status()["mode"], "running");
            assert_eq!(
                operations()
                    .lines()
                    .filter(|op| *op == "provider.complete")
                    .count(),
                attempts as usize + 1
            );
        } else {
            assert_eq!(status["last_error"], "game_pause_failed");
        }
        assert!(!operations().lines().any(|op| matches!(
            op,
            "game.move" | "game.click" | "game.drag" | "game.right_click" | "music.volume"
        )));
    }
}

#[test]
fn one_game_provider_failure_waits_for_a_fresh_scheduled_observation_without_stopping_game_or_pet()
{
    assert_one_game_attempt_recovers("game_provider_once", "rpc_provider_failed");
}

#[test]
fn three_game_429s_only_cool_main_then_a_fresh_plan_recovers_without_manual_rearm() {
    let mut host = Host::new();
    host.fault_worker("game_provider_rate_limited");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["chatgpt"]["request_limit"] = json!(5);
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察当前状态。"}});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    Connection::open(&host.database).unwrap().execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    let original = host.command();
    let mut command = Command::new(original.get_program());
    command.args(
        original
            .get_args()
            .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
    );
    host.start_command(command);
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let end = Instant::now() + Duration::from_secs(8);
    while host.status()["last_error"] != "rpc_provider_rate_limited" {
        assert!(Instant::now() < end);
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(host.llm("pet", "受限时搭档仍可回应", "离线观众").0, 200);
    loop {
        let state = host.status();
        assert_eq!(state["provider_failures"], json!({"main":0,"pet":0}));
        assert_eq!(state["game_last_error"], "");
        assert_eq!(
            host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
            "auto"
        );
        if state["model_requests"] == 5 && state["inflight"] == false {
            assert_eq!(state["last_error"], "");
            break;
        }
        assert!(Instant::now() < end, "429 recovery stopped: {state}");
        thread::sleep(Duration::from_millis(10));
    }
    let bodies = host.captured_bodies();
    assert_eq!(bodies.len(), 4);
    for (index, body) in bodies.iter().enumerate() {
        assert!(body["messages"].as_array().unwrap().iter().any(|message| {
            message["content"].as_str().is_some_and(|text| {
                text.contains(&format!("\\\"cash\\\":{}", 550 + index))
                    || text.contains(&format!("\"cash\":{}", 550 + index))
            })
        }));
    }
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(ops.lines().filter(|op| *op == "game.control").count(), 1);
    assert_eq!(ops.lines().filter(|op| *op == "game.move").count(), 1);
    assert_eq!(ops.lines().filter(|op| *op == "game.state").count(), 4);
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id>3 AND character_id='main'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
}

#[test]
fn one_bad_game_plan_waits_for_fresh_state_without_stopping_game_or_pet() {
    assert_one_game_attempt_recovers("game_plan_once", "game_invalid_plan");
}

fn assert_one_game_attempt_recovers(fault: &str, cause: &str) {
    let mut host = Host::new();
    host.fault_worker(fault);
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["chatgpt"]["request_limit"] = json!(3);
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":2,"goal":"观察并继续。"}});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    let db = Connection::open(&host.database).unwrap();
    db.execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    // Exercise real frame/state admission with the offline JSONL fault worker.
    let original = host.command();
    let mut command = Command::new(original.get_program());
    command.args(
        original
            .get_args()
            .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
    );
    host.start_command(command);
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let state = host.status();
        if state["last_error"] == cause && state["inflight"] == false {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "first failure did not finish: {state}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    let state = host.status();
    assert_eq!(state["mode"], "running");
    assert_eq!(state["model_requests"], 1);
    assert_eq!(state["provider_failures"], json!({"main":1,"pet":0}));
    assert_eq!(
        host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
        "auto"
    );
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "game.control")
            .count(),
        1,
        "one remote provider failure must not pause game control"
    );
    assert!(!operations.lines().any(|op| matches!(
        op,
        "game.move"
            | "game.click"
            | "game.drag"
            | "game.right_click"
            | "speech.background"
            | "speech.priority"
            | "speech.enqueue"
    )));
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |row| row
            .get::<_, i64>(0))
            .unwrap(),
        3
    );
    assert_eq!(host.llm("pet", "搭档故障时也能接话", "离线验证").0, 200);
    loop {
        let state = host.status();
        if state["model_requests"] == 3 && state["inflight"] == false {
            assert_eq!(state["provider_failures"], json!({"main":0,"pet":0}));
            assert_eq!(state["last_error"], "");
            assert_eq!(state["game_last_error"], "");
            break;
        }
        assert!(
            Instant::now() < deadline,
            "next scheduled plan did not recover: {state}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(
        host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
        "auto"
    );
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"pause"}))
            .0,
        200
    );
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    let planning: Vec<_> = operations
        .lines()
        .filter(|op| {
            matches!(
                *op,
                "game.observe" | "game.state" | "provider.complete" | "game.move"
            )
        })
        .collect();
    assert_eq!(
        planning,
        [
            "game.observe",
            "game.state",
            "provider.complete",
            "provider.complete",
            "game.observe",
            "game.state",
            "provider.complete",
            "game.move"
        ]
    );
    let bodies = host.captured_bodies();
    assert_eq!(bodies.len(), 2);
    for (body, cash) in bodies.iter().zip([550, 551]) {
        assert!(
            body["messages"]
                .as_array()
                .unwrap()
                .iter()
                .filter_map(|message| message["content"].as_str())
                .any(|content| content.contains(&format!("\"cash\":{cash}")))
        );
    }
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND id>3",
            [],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
}

#[test]
fn three_game_provider_failures_stop_main_only_after_confirmed_game_pause_and_keep_pet_available() {
    for (fault, expected_mode) in [
        ("game_provider_failed", "running"),
        ("game_provider_pause_failed", "paused"),
        ("game_provider_pause_wrong_mode", "paused"),
    ] {
        let mut host = Host::new();
        host.fault_worker(fault);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["game_agent"] =
            json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察现有存档。"}});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let epoch = host.status()["epoch"].clone();
        assert_eq!(
            host.request("POST", "/game/control", json!({"action":"resume"}))
                .0,
            200
        );
        let deadline = Instant::now() + Duration::from_secs(8);
        loop {
            let status = host.status();
            if status["model_requests"] == 3
                && status["provider_failures"]["main"] == 3
                && status["mode"] == expected_mode
                && !status["inflight"].as_bool().unwrap()
            {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "game provider failure was not reported: {status}"
            );
            thread::sleep(Duration::from_millis(20));
        }
        // Allow the independently acknowledged game pause to finish, then prove
        // autonomy stays stopped rather than silently retrying this provider call.
        thread::sleep(Duration::from_millis(1200));
        assert_eq!(host.status()["mode"], expected_mode, "{fault}");
        assert_eq!(
            host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
            "manual"
        );
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "provider.complete")
                .count(),
            3
        );
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "game.observe")
                .count(),
            3
        );
        assert!(!operations.lines().any(|op| matches!(
            op,
            "game.move"
                | "game.click"
                | "game.drag"
                | "game.right_click"
                | "speech.enqueue"
                | "speech.background"
                | "speech.priority"
        )));
        let archived: i64 = Connection::open(&host.database)
            .unwrap()
            .query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r.get(0))
            .unwrap();
        assert_eq!(
            archived, 3,
            "failed plans must not create a conversation or learned success"
        );
        if expected_mode == "running" {
            assert_eq!(host.status()["epoch"], epoch);
            assert_eq!(host.status()["last_error"], "rpc_provider_failed");
            let (code, reply) = host.llm("pet", "游戏暂停后仍可接话", "本地验证");
            assert_eq!(code, 200, "{reply}");
            // A healthy peer does not clear Main's open circuit or its cause.
            let status = host.status();
            assert_eq!(status["last_error"], "rpc_provider_failed");
            assert_eq!(status["provider_failures"], json!({"main":3,"pet":0}));
            assert_eq!(status["game_last_error"], "rpc_provider_failed");
            let game = host.request("GET", "/game/status", Value::Null).1;
            assert_eq!(game["data"]["mode"], "manual");
            assert_eq!(game["data"]["autonomy_last_error"], "rpc_provider_failed");
            fs::write(
                host.root.join("stale-game-control"),
                "old fixture generation",
            )
            .unwrap();
            assert_eq!(
                host.request("POST", "/game/control", json!({"action":"pause"}))
                    .0,
                503
            );
            assert_eq!(host.status()["game_last_error"], "rpc_provider_failed");
            fs::remove_file(host.root.join("stale-game-control")).unwrap();
            fs::write(
                host.root.join("wrong-game-control-mode"),
                "wrong fixture mode",
            )
            .unwrap();
            for action in ["resume", "pause"] {
                assert_eq!(
                    host.request("POST", "/game/control", json!({"action":action}))
                        .0,
                    503
                );
                assert_eq!(host.status()["game_last_error"], "rpc_provider_failed");
                assert_eq!(
                    host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
                    "manual"
                );
            }
            fs::remove_file(host.root.join("wrong-game-control-mode")).unwrap();
            assert_eq!(
                host.request("POST", "/game/control", json!({"action":"pause"}))
                    .0,
                200
            );
            assert_eq!(host.status()["game_last_error"], "");
            assert_eq!(
                host.request("GET", "/game/status", Value::Null).1["data"]["autonomy_last_error"],
                ""
            );
        } else {
            assert_eq!(host.status()["last_error"], "game_pause_failed");
            assert_eq!(host.status()["game_last_error"], "rpc_provider_failed");
            let code = host
                .request("POST", "/game/control", json!({"action":"pause"}))
                .0;
            assert_eq!(code, if fault.ends_with("failed") { 409 } else { 503 });
            assert_eq!(
                host.status()["game_last_error"],
                "rpc_provider_failed",
                "failed or mismatching-mode acknowledgements erased the game fault"
            );
        }
    }
}

#[test]
fn an_old_game_provider_failure_cannot_overwrite_operator_recovery() {
    let mut host = Host::new();
    host.fault_worker("game_provider_late_failed");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察现有存档。"}});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    host.wait_blocked();
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"pause"}))
            .0,
        200
    );
    fs::write(host.root.join("release"), "release old fixture failure").unwrap();
    let deadline = Instant::now() + Duration::from_secs(3);
    while host.status()["inflight"] == true {
        assert!(Instant::now() < deadline, "old game lease did not finish");
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(host.status()["game_last_error"], "");
    assert_eq!(host.status()["last_error"], "");
    let game = host.request("GET", "/game/status", Value::Null).1;
    assert_eq!(game["data"]["mode"], "manual");
    assert_eq!(game["data"]["autonomy_last_error"], "");
    assert_eq!(host.status()["model_requests"], 1);
}

#[test]
fn successful_silent_game_actions_keep_feedback_clear_transient_failure_and_leave_pet_available() {
    let mut host = Host::new();
    host.fault_worker("game_silent");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["chatgpt"]["model"] = json!("deepseek-fixture");
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察并继续。"}});
    let callbacks = TcpListener::bind((
        "127.0.0.1",
        profile["webui"]["port"].as_u64().unwrap() as u16,
    ))
    .unwrap();
    callbacks.set_nonblocking(true).unwrap();
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    Connection::open(&host.database).unwrap().execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let end = Instant::now() + Duration::from_secs(8);
    loop {
        let status = host.status();
        assert_eq!(status["mode"], "running", "silent plan failed: {status}");
        if status["model_requests"] == 3 && status["inflight"] == false {
            assert_eq!(status["provider_failures"]["main"], 0);
            assert_eq!(status["last_error"], "");
            break;
        }
        assert!(
            Instant::now() < end,
            "silent actions did not finish: {status}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(
        host.request("GET", "/game/status", Value::Null).1["data"]["mode"],
        "auto"
    );
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations.lines().filter(|op| *op == "game.move").count(),
        2
    );
    assert!(
        !operations
            .lines()
            .any(|op| op.starts_with("speech.") && op != "speech.status")
    );
    let bodies = host.captured_bodies();
    assert!(
        bodies[2]
            .to_string()
            .contains("上一轮经本机校验的游戏工具记录")
    );
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        3
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM runtime_records WHERE message LIKE 'GAME_ACTION %'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    assert!(
        matches!(callbacks.accept(), Err(error) if error.kind() == std::io::ErrorKind::WouldBlock),
        "silent game published a chat callback"
    );
    let (code, reply) = host.request(
        "POST",
        "/send",
        json!({"type":"comment","data":{
        "speaker":"pet","content":"小鲸鱼，听得见吗","username":"静默后的观众"}}),
    );
    assert_eq!(code, 200, "{reply}");
    let end = Instant::now() + Duration::from_secs(3);
    while !fs::read_to_string(host.root.join("operations"))
        .unwrap()
        .lines()
        .any(|op| op == "speech.priority")
    {
        assert!(Instant::now() < end, "Pet speech did not dispatch");
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"pause"}))
            .0,
        200
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE character_id='main'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE character_id='pet'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE answer=''",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
    assert!(
        !fs::read_to_string(host.root.join("operations"))
            .unwrap()
            .lines()
            .any(|op| op == "speech.background")
    );
}

#[test]
fn game_narration_cools_down_without_delaying_actions_or_archiving_silence() {
    let mut host = Host::new();
    host.fault_worker("game_capture");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察并继续游戏。"}});
    profile["chatgpt"]["request_limit"] = json!(3);
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    let db = Connection::open(&host.database).unwrap();
    db.execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let state = host.status();
        if state["model_requests"] == 3 && state["inflight"] == false {
            assert_eq!(state["provider_failures"]["main"], 0);
            assert_eq!(state["last_error"], "");
            break;
        }
        assert!(
            Instant::now() < deadline,
            "game planning was slowed: {state}"
        );
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"pause"}))
            .0,
        200
    );
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations.lines().filter(|op| *op == "game.move").count(),
        3
    );
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "speech.background")
            .count(),
        1
    );
    assert_eq!(host.captured_bodies().len(), 3);
    assert_eq!(db.query_row("SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND session_id='__autonomous__'", [], |r| r.get::<_, i64>(0)).unwrap(), 1);
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE answer=''",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM runtime_records WHERE message LIKE 'GAME_ACTION %'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        3
    );
}

#[test]
fn autonomous_game_sends_actual_previous_move_to_the_next_planner_and_logs_private_metadata() {
    let mut host = Host::new();
    host.fault_worker("game_capture");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察并继续游戏。"}});
    profile["chatgpt"]["request_limit"] = json!(4);
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    let db = Connection::open(&host.database).unwrap();
    db.execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let deadline = Instant::now() + Duration::from_secs(8);
    loop {
        if host.root.join("captured_bodies.jsonl").exists() && host.captured_bodies().len() >= 2 {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "second game planner did not run: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(host.control("pause").0, 200);
    let bodies = host.captured_bodies();
    assert_eq!(bodies.len(), 2);
    assert!(
        !bodies[0]
            .to_string()
            .contains("上一轮经本机校验的游戏工具记录")
    );
    let feedback = bodies[1]["messages"]
        .as_array()
        .unwrap()
        .iter()
        .find_map(|m| {
            m["content"]
                .as_str()
                .filter(|t| t.starts_with("上一轮经本机校验的游戏工具记录"))
        })
        .unwrap();
    assert!(feedback.contains("\"operation\":\"move\""));
    assert!(feedback.contains("\"parameters\":{\"x\":4,\"y\":5}"));
    assert!(feedback.contains("delivered_unverified"));
    assert!(!feedback.contains("session_id"));
    assert!(!feedback.contains("image_url"));
    assert!(!feedback.contains("reasoning_content"));
    let logged:String=db.query_row("SELECT message FROM runtime_records WHERE message LIKE 'GAME_ACTION %' ORDER BY id LIMIT 1",[],|r|r.get(0)).unwrap();
    let record: Value = serde_json::from_str(logged.strip_prefix("GAME_ACTION ").unwrap()).unwrap();
    assert_eq!(record["operation"], "move");
    assert_eq!(record["parameters"], json!({"x":4,"y":5}));
    assert_eq!(record["game_result"], "unverified");
    assert!(!logged.contains("image_url"));
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let deadline = Instant::now() + Duration::from_secs(8);
    while host.captured_bodies().len() < 3 || host.status()["inflight"] != false {
        assert!(
            Instant::now() < deadline,
            "resumed planner did not complete"
        );
        thread::sleep(Duration::from_millis(10));
    }
    fs::write(host.root.join("game-session"), "d".repeat(64)).unwrap();
    while host.captured_bodies().len() < 4 {
        assert!(Instant::now() < deadline, "new-session planner did not run");
        thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(host.control("pause").0, 200);
    let bodies = host.captured_bodies();
    assert!(
        !bodies[2]
            .to_string()
            .contains("上一轮经本机校验的游戏工具记录"),
        "manual pause/resume leaked old action"
    );
    assert!(
        !bodies[3]
            .to_string()
            .contains("上一轮经本机校验的游戏工具记录"),
        "new game session leaked old action"
    );
    assert_eq!(host.status()["model_requests"], 4);
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert!(ops.lines().any(|op| op == "speech.background"));
    assert!(
        !ops.lines()
            .any(|op| op == "speech.enqueue" || op == "speech.priority")
    );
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

#[test]
fn real_public_comments_survive_admission_rate_limit_without_provider_replay() {
    let mut host = Host::new();
    host.fault_worker("public_comments");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["runtime_control"]["min_interval_seconds"] = json!(2);
    profile["companion_events"] = json!({"enabled":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let end = Instant::now() + Duration::from_secs(9);
    loop {
        let state = host.status();
        if state["model_requests"] == 2 && state["inflight"] == false {
            break;
        }
        assert!(Instant::now() < end, "comments not both answered: {state}");
        thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(host.control("pause").0, 200);
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE session_id LIKE 'companion_viewer:%'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM broadcast_events WHERE simulated=0",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        ops.lines().filter(|op| *op == "provider.complete").count(),
        2
    );
    assert_eq!(ops.lines().filter(|op| *op == "speech.priority").count(), 2);
}

#[test]
fn gift_can_be_scheduled_while_existing_audio_is_busy() {
    let mut host = Host::new();
    host.fault_worker("public_gift_busy");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let end = Instant::now() + Duration::from_secs(7);
    loop {
        let state = host.status();
        if state["model_requests"] == 1 && state["inflight"] == false {
            assert_eq!(state["last_error"], "");
            assert_eq!(state["mode"], "running");
            break;
        }
        assert!(Instant::now() < end, "busy speech starved gift: {state}");
        thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(host.control("pause").0, 200);
    let classes: Vec<Value> = fs::read_to_string(host.root.join("gift-classes"))
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(
        classes,
        vec![json!("gift")],
        "only the trusted gift lease grants the short deadline"
    );
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM broadcast_events WHERE kind='gift' AND simulated=0",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
}

#[test]
fn gift_visual_is_once_even_with_slow_or_unavailable_stage_and_thanks_keep_the_facts() {
    for mode in [
        "public_gift_stage_sent",
        "public_gift_stage_slow",
        "public_gift_stage_failed",
    ] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let speeches = fs::read_to_string(host.root.join("speeches")).unwrap_or_default();
            let thanked = speeches.lines().any(|line| {
                let speech: Value = serde_json::from_str(line).unwrap();
                speech["actor"] == "pet"
                    && speech["op"] == "speech.priority"
                    && speech["text"]
                        .as_str()
                        .is_some_and(|text| text.contains("观众甲") && text.contains("小心心"))
            });
            if thanked {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "gift did not speak while stage was {mode}: {}",
                host.status()
            );
            thread::sleep(Duration::from_millis(10));
        }
        if mode == "public_gift_stage_slow" {
            assert!(
                !host.root.join("stage-receipt").exists(),
                "thanks waited for visual HTTP receipt"
            );
            fs::write(
                host.root.join("release-stage"),
                "release only the owned mock reaction",
            )
            .unwrap();
        }
        fs::write(
            host.root.join("emit-followup"),
            "synthetic audience comment",
        )
        .unwrap();
        let db = Connection::open(&host.database).unwrap();
        loop {
            let count: i64 = db.query_row("SELECT count(*) FROM conversation_turns WHERE question='小鲸鱼，刚才那个小水花可爱'", [], |row| row.get(0)).unwrap();
            if count == 1 {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "follow-up comment stopped with stage {mode}: {}",
                host.status()
            );
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(host.status()["mode"], "running");
        let reactions: Vec<Value> = fs::read_to_string(host.root.join("reactions"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(reactions, vec![json!({"actor":"pet","gesture":"nod"})]);
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations.lines().filter(|op| *op == "stage.react").count(),
            1
        );
        assert_eq!(
            operations.lines().filter(|op| *op == "speech.gift").count(),
            0
        );
    }
}

#[test]
fn accepted_public_song_command_uses_existing_enabled_music_without_a_model_or_duplicate() {
    for enabled in [true, false] {
        let mut host = Host::new();
        host.fault_worker("public_command");
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["game_agent"]["broadcast_tools"] = json!({"enable":enabled});
        profile["companion_events"] = json!({"enabled":true});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let end = Instant::now() + Duration::from_secs(6);
        loop {
            let state = host.status();
            let songs = fs::read_to_string(host.root.join("songs")).unwrap_or_default();
            if (enabled && !songs.is_empty())
                || (!enabled && state["model_requests"] == 1 && state["inflight"] == false)
            {
                break;
            }
            assert!(Instant::now() < end, "song command not handled: {state}");
            thread::sleep(Duration::from_millis(20));
        }
        // Duplicate durable batches remain polled; no duplicate song/provider dispatch.
        thread::sleep(Duration::from_millis(1100));
        assert_eq!(host.control("pause").0, 200);
        let state = host.status();
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            ops.lines().filter(|op| *op == "music.play").count(),
            usize::from(enabled)
        );
        assert_eq!(state["model_requests"], if enabled { 0 } else { 1 });
        if enabled {
            let songs = fs::read_to_string(host.root.join("songs")).unwrap();
            assert_eq!(songs.lines().count(), 1);
            assert_eq!(
                serde_json::from_str::<Value>(songs.lines().next().unwrap()).unwrap()["query"],
                "测试歌曲"
            );
        }
    }
}

#[test]
fn transient_source_flaps_retain_accepted_comments_and_gifts_without_dispatching_offline() {
    for mode in [
        "public_flap_disconnected",
        "public_flap_attached",
        "public_gift_flap",
    ] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        profile["runtime_control"]["min_interval_seconds"] = json!(3);
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let expected = if mode == "public_gift_flap" { 1 } else { 2 };
        let end = Instant::now() + Duration::from_secs(9);
        while !host.root.join("flap").exists() {
            assert!(Instant::now() < end, "source never flapped");
            thread::sleep(Duration::from_millis(10));
        }
        // Neither comments awaiting admission nor a gift finishing its dwell may
        // dispatch during a loss of Live freshness.
        thread::sleep(Duration::from_millis(150));
        assert_eq!(host.status()["model_requests"], expected - 1);
        loop {
            let state = host.status();
            if state["model_requests"] == expected && state["inflight"] == false {
                break;
            }
            assert!(
                Instant::now() < end,
                "accepted event lost across {mode}: {state}"
            );
            thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(host.control("pause").0, 200);
        let operations = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(
            operations
                .lines()
                .filter(|op| *op == "provider.complete")
                .count() as u64,
            expected
        );
    }
}

#[test]
fn confirmed_waiting_live_clears_pending_reactions_instead_of_replaying_them_next_stream() {
    let mut host = Host::new();
    host.fault_worker("public_flap_offline");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["runtime_control"]["min_interval_seconds"] = json!(3);
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let end = Instant::now() + Duration::from_secs(6);
    while !host.root.join("flap").exists() {
        assert!(Instant::now() < end, "waiting_live transition missing");
        thread::sleep(Duration::from_millis(10));
    }
    thread::sleep(Duration::from_millis(1300));
    assert_eq!(host.status()["model_requests"], 1);
    assert_eq!(host.control("pause").0, 200);
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM broadcast_events WHERE simulated=0",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        2
    );
}

#[test]
fn distinct_public_event_sessions_share_only_accepted_same_room_context_with_speaker_labels() {
    for cancelled in [false, true] {
        let mut host = Host::new();
        host.fault_worker(if cancelled {
            "public_context_cancelled"
        } else {
            "public_context"
        });
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        assert_eq!(host.llm("main", "PREVIEWONLYCANARY", "相同显示名").0, 200);
        // Even an operator-forged canonical-looking session is not public provenance.
        host.public_turn(
            &format!("companion_event:{}:FORGED", "a".repeat(64)),
            "MANUALONLYCANARY",
            2,
        );
        fs::write(host.root.join("emit"), "owned fixture starts live events").unwrap();
        let end = Instant::now() + Duration::from_secs(7);
        loop {
            let status = host.status();
            if status["model_requests"] == 4 && status["inflight"] == false {
                break;
            }
            assert!(Instant::now() < end, "room context round missing: {status}");
            thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(host.control("pause").0, 200);
        let bodies = host.captured_bodies();
        assert_eq!(bodies.len(), 4);
        let first_public = bodies[2].to_string();
        assert!(first_public.contains("current_viewer_display_name"));
        assert!(
            !first_public.contains("PREVIEWONLYCANARY")
                && !first_public.contains("MANUALONLYCANARY")
        );
        let final_body = bodies[3].to_string();
        assert!(
            !final_body.contains("PREVIEWONLYCANARY") && !final_body.contains("MANUALONLYCANARY")
        );
        if cancelled {
            // Current verified nickname is still available, but cancelled speech
            // must not be remembered as a previous answer.
            assert!(final_body.contains("current_viewer_display_name"));
            let quoted = bodies[3]["messages"]
                .as_array()
                .unwrap()
                .iter()
                .find_map(|m| {
                    m["content"]
                        .as_str()
                        .filter(|s| s.contains("public_room_context"))
                })
                .unwrap();
            let context: Value = serde_json::from_str(quoted.rsplit_once('：').unwrap().1).unwrap();
            assert_eq!(context["public_room_context"], json!([]));
            // The received ledger fact survives; it must not turn into a spoken answer.
            assert!(
                context["recent_audience_messages"]
                    .to_string()
                    .contains("PUBLIC_FIRST")
            );
        } else {
            let quoted = bodies[3]["messages"]
                .as_array()
                .unwrap()
                .iter()
                .find_map(|m| {
                    m["content"]
                        .as_str()
                        .filter(|s| s.contains("public_room_context"))
                })
                .unwrap();
            assert!(quoted.contains("PUBLIC_FIRST") && quoted.contains("\"speaker\":\"pet\""));
            assert!(quoted.contains("viewer_display_name") && quoted.contains("同名显示"));
            assert!(quoted.contains("不代表已经播出"));
        }
        let db = Connection::open(&host.database).unwrap();
        // Explicitly address the same role: this test proves public-session
        // isolation independently of the nearby-comment host rotation policy.
        assert_eq!(db.query_row("SELECT COUNT(DISTINCT session_id) FROM conversation_turns WHERE question IN ('小鲸鱼，PUBLIC_FIRST','小鲸鱼，PUBLIC_SECOND') AND character_id='pet'",[],|r|r.get::<_,i64>(0)).unwrap(),2);
    }
}

#[test]
fn failed_pet_circuit_keeps_gifts_welcomes_and_comments_on_main_and_song_requests_without_model() {
    let mut host = Host::new();
    host.fault_worker("public_degraded");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["stage"] = json!({"cast":"both"});
    profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    for _ in 0..3 {
        assert_ne!(host.llm("pet", "本地故障注入", "验证观众").0, 200);
    }
    assert_eq!(host.status()["provider_circuit_open"]["pet"], true);
    fs::write(
        host.root.join("emit"),
        "synthetic public events, never a real platform",
    )
    .unwrap();
    let deadline = Instant::now() + Duration::from_secs(7);
    loop {
        let state = host.status();
        if state["model_requests"] == 6 && state["pending"] == 0 && state["inflight"] == false {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "healthy role did not serve audience: {state}"
        );
        thread::sleep(Duration::from_millis(20));
    }
    let state = host.status();
    assert_eq!(state["mode"], "running");
    assert_eq!(state["provider_failures"], json!({"main":0,"pet":3}));
    let calls: Vec<Value> = fs::read_to_string(host.root.join("public-actors"))
        .unwrap()
        .lines()
        .map(|s| serde_json::from_str(s).unwrap())
        .collect();
    assert_eq!(
        calls
            .iter()
            .filter(|v| v["op"] == "provider.complete" && v["actor"] == "main")
            .count(),
        3
    );
    assert!(
        calls
            .iter()
            .any(|v| v["op"] == "stage.react" && v["actor"] == "pet")
    );
    assert_eq!(calls.iter().filter(|v| v["op"] == "stage.react").count(), 1);
    assert!(!calls.iter().any(|v| v["op"] == "speech.gift"));
    let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(speeches.iter().any(|speech| {
        speech["actor"] == "main"
            && speech["op"] == "speech.priority"
            && speech["text"]
                .as_str()
                .is_some_and(|text| text.contains("观众甲") && text.contains("小心心"))
    }));
    assert!(
        calls
            .iter()
            .any(|v| v["op"] == "speech.priority" && v["actor"] == "pet")
    );
    let songs: Vec<Value> = fs::read_to_string(host.root.join("songs"))
        .unwrap()
        .lines()
        .map(|s| serde_json::from_str(s).unwrap())
        .collect();
    assert_eq!(songs, vec![json!({"query":"let me go"})]);
    let stats = host.request("GET", "/broadcast/status", Value::Null).1;
    assert_eq!(stats["data"]["today"]["fish_food"], 1);
    assert_eq!(stats["data"]["today"]["entries"], 1);
}

#[test]
fn both_transient_provider_outages_keep_typed_gift_welcome_and_bounded_comment_ack_available() {
    let mut host = Host::new();
    host.fault_worker("public_both_unavailable");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["stage"] = json!({"cast":"both"});
    profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    for actor in ["pet", "main"] {
        for _ in 0..3 {
            assert_ne!(host.llm(actor, "瞬态故障夹具", "本机验证").0, 200);
        }
    }
    assert_eq!(
        host.status()["provider_circuit_open"],
        json!({"main":true,"pet":true})
    );
    fs::write(
        host.root.join("emit"),
        "synthetic public fixture, no live platform",
    )
    .unwrap();
    let until = Instant::now() + Duration::from_secs(13);
    loop {
        let speeches = fs::read_to_string(host.root.join("speeches")).unwrap_or_default();
        let values: Vec<Value> = speeches
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        if values
            .iter()
            .any(|v| v["text"].as_str().is_some_and(|s| s.contains("小心心")))
            && values
                .iter()
                .any(|v| v["text"].as_str().is_some_and(|s| s.contains("欢迎")))
            && values.iter().any(|v| {
                v["text"]
                    .as_str()
                    .is_some_and(|s| s.contains("看到你的留言"))
            })
            && host.status()["model_requests"] == 11
            && host.status()["inflight"] == false
        {
            break;
        }
        assert!(
            Instant::now() < until,
            "degraded social chain stalled: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(20));
    }
    let state = host.status();
    assert_eq!(state["mode"], "running");
    assert_eq!(state["provider_failures"], json!({"main":3,"pet":3}));
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        6,
        "local outage responses must not call either provider"
    );
    let speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(speeches.len(), 4); // SongLane also confirms its one actual admission.
    assert_eq!(
        speeches
            .iter()
            .filter(|v| v["text"].as_str().unwrap().contains("看到你的留言"))
            .count(),
        1
    );
    assert_eq!(
        speeches
            .iter()
            .filter(|v| v["text"].as_str().unwrap().contains("小心心"))
            .count(),
        1
    );
    assert!(speeches.iter().all(|v| v["actor"] == "pet"));
    let stats = host.request("GET", "/broadcast/status", Value::Null).1;
    assert_eq!(stats["data"]["today"]["fish_food"], 1);
    assert_eq!(stats["data"]["today"]["entries"], 1);
    let songs: Vec<Value> = fs::read_to_string(host.root.join("songs"))
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(songs, vec![json!({"query":"let me go"})]);
    assert_eq!(
        state["token_usage"]["session"]["unknown_responses"], 0,
        "no HTTP means no invented partial usage receipt"
    );
    assert!(!operations.lines().any(|op| op == "speech.cancel"));
    assert_eq!(host.control("pause").0, 200);
    assert_eq!(host.status()["mode"], "paused");
}

#[test]
fn content_refusal_cannot_grant_outage_reply_permissions() {
    let mut host = Host::new();
    host.fault_worker("public_both_refused");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    for actor in ["pet", "main"] {
        for _ in 0..3 {
            assert_ne!(host.llm(actor, "拒绝夹具", "本机验证").0, 200);
        }
    }
    fs::write(
        host.root.join("emit"),
        "synthetic refusal, no external platform",
    )
    .unwrap();
    thread::sleep(Duration::from_secs(4));
    assert!(
        !host.root.join("speeches").exists(),
        "a refusal is not a model outage"
    );
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(host.control("pause").0, 200);
}

#[test]
fn real_public_comments_have_independent_owners_and_respect_the_visible_cast() {
    for (cast, actors) in [
        ("both", ["pet", "main"]),
        ("pet", ["pet", "pet"]),
        ("main", ["main", "main"]),
    ] {
        let mut host = Host::new();
        host.fault_worker("public_comments");
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        profile["stage"] = json!({"cast":cast});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        assert_eq!(host.control("resume").0, 200);
        let end = Instant::now() + Duration::from_secs(5);
        while host.status()["model_requests"] != 2 || host.status()["inflight"] != false {
            assert!(Instant::now() < end, "public role routing missing");
            thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(host.control("pause").0, 200);
        let actions = fs::read_to_string(host.root.join("public-actors")).unwrap();
        let records: Vec<Value> = actions
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        for operation in ["provider.complete", "speech.priority"] {
            let actual: Vec<_> = records
                .iter()
                .filter(|value| value["op"] == operation)
                .map(|value| value["actor"].as_str().unwrap())
                .collect();
            assert_eq!(
                actual, actors,
                "one owner and one speech per comment, cast={cast}"
            );
        }
        let db = Connection::open(&host.database).unwrap();
        let mut statement = db
            .prepare("SELECT character_id,question FROM conversation_turns WHERE id>3 ORDER BY id")
            .unwrap();
        let rows: Vec<(String, String)> = statement
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .unwrap()
            .map(Result::unwrap)
            .collect();
        assert_eq!(rows.len(), 2);
        for ((actor, question), (expected_actor, expected_text)) in rows
            .iter()
            .zip(actors.into_iter().zip(["你好呀", "怎么不回我消息"]))
        {
            assert_eq!(actor, expected_actor);
            assert_eq!(question, expected_text);
        }
    }
}

#[test]
fn pet_autonomous_topics_require_fresh_live_room_and_stop_on_offline() {
    // Slow integration: exercise the production 30s floor without a test bypass.
    let mut host = Host::new();
    host.fault_worker("public_pet_autonomy");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["small_character"]["autonomy"] =
        json!({"enabled":true,"interval_seconds":1,"goal":"自然接上公开互动"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    let idle_started = Instant::now();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    while idle_started.elapsed() < Duration::from_secs(31) {
        thread::sleep(Duration::from_millis(100));
    }
    assert_eq!(
        host.status()["model_requests"],
        0,
        "waiting-live source cannot authorize an idle provider call"
    );
    fs::write(host.root.join("open-live"), "owned fresh live fixture").unwrap();
    let end = Instant::now() + Duration::from_secs(3);
    while host.status()["model_requests"] == 0 || host.status()["inflight"] != false {
        assert!(Instant::now() < end, "pet did not join fresh room");
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        idle_started.elapsed() >= Duration::from_secs(30),
        "idle chat bypassed the production floor"
    );
    fs::remove_file(host.root.join("open-live")).unwrap();
    // The source poll may still hold one previously fresh snapshot for <=1s.
    thread::sleep(Duration::from_millis(1300));
    assert_eq!(
        host.request("GET", "/broadcast/status", Value::Null).1["data"]["source_state"],
        "waiting_live"
    );
    let after_offline = host.status()["model_requests"].as_u64().unwrap();
    thread::sleep(Duration::from_millis(1400));
    assert_eq!(host.status()["model_requests"], after_offline);
    assert_eq!(host.control("pause").0, 200);
    let actions = fs::read_to_string(host.root.join("public-actors")).unwrap();
    assert!(
        actions
            .lines()
            .map(|l| serde_json::from_str::<Value>(l).unwrap())
            .filter(|v| v["op"] == "provider.complete")
            .all(|v| v["actor"] == "pet")
    );
}

#[test]
fn autonomous_tool_followup_cannot_call_provider_after_source_goes_offline() {
    // Slow integration: keep the real idle delay before testing source revocation.
    let mut host = Host::new();
    host.fault_worker("public_autonomy_tool");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
    profile["small_character"]["autonomy"] =
        json!({"enabled":true,"interval_seconds":1,"goal":"按实际需要调整音乐音量"});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let deadline = Instant::now() + Duration::from_secs(35);
    while !host.root.join("close-live").exists()
        || host.request("GET", "/broadcast/status", Value::Null).1["data"]["source_state"]
            != "waiting_live"
    {
        assert!(
            Instant::now() < deadline,
            "source did not go offline during tool: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(20));
    }
    fs::write(
        host.root.join("release-tool"),
        "return the actual fixture tool result",
    )
    .unwrap();
    while host.status()["inflight"] != false {
        assert!(Instant::now() < deadline, "offline followup did not finish");
        thread::sleep(Duration::from_millis(20));
    }
    thread::sleep(Duration::from_millis(1100));
    let operations = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "provider.complete")
            .count(),
        1
    );
    assert_eq!(
        operations
            .lines()
            .filter(|op| *op == "music.volume")
            .count(),
        1
    );
    assert_eq!(host.status()["mode"], "running");
}

#[test]
fn verified_viewer_memory_survives_room_change_and_restart_without_merging_names_or_roles() {
    let mut host = Host::new();
    host.fault_worker("public_identity");
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["companion_events"] = json!({"enabled":true});
    profile["small_character"]["memory"]["max_turns"] = json!(1);
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    host.migrate();
    host.start();
    assert_eq!(host.control("resume").0, 200);
    let first = "我今天加班很累，想说说橘子汽水的事。";
    let mut spoken = 0;
    for (index, room, viewer, nickname, actor, text, recalls) in [
        (0, 'a', Some('b'), "观众甲", "pet", first, false),
        (
            1,
            'c',
            Some('b'),
            "改过的名字",
            "pet",
            "刚才那段先歇会儿，换个话题。",
            true,
        ),
        (
            2,
            'd',
            Some('b'),
            "改过的名字",
            "pet",
            "说说上次的心情吧。",
            true,
        ),
        (
            3,
            'e',
            Some('e'),
            "改过的名字",
            "pet",
            "你好，我刚到。",
            false,
        ),
        (
            4,
            'f',
            Some('b'),
            "改过的名字",
            "main",
            "你好，跟我说句话。",
            false,
        ),
        (5, '0', None, "改过的名字", "pet", "你好，我也来啦。", false),
    ] {
        if index == 1 {
            // Same private fixture DB, fresh Rust and worker processes; no alias/backfill.
            host.child.as_mut().unwrap().kill().unwrap();
            host.child.as_mut().unwrap().wait().unwrap();
            host.child = None;
            fs::remove_file(host.root.join("public-event")).unwrap();
            host.start();
            assert_eq!(host.control("resume").0, 200);
        }
        profile["stage"] = json!({"cast":actor});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        let mut event = json!({"event_id":format!("identity-{index}"),"kind":"comment",
            "username":nickname,"text":text,"quantity":1});
        if let Some(id) = viewer {
            event["viewer_key"] = json!(id.to_string().repeat(64));
        }
        let staged = host.root.join("public-event.pending");
        fs::write(
            &staged,
            serde_json::to_vec(&json!({"room":room.to_string().repeat(64),"event":event})).unwrap(),
        )
        .unwrap();
        fs::rename(staged, host.root.join("public-event")).unwrap();
        spoken += 1;
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            let speeches = fs::read_to_string(host.root.join("speeches")).unwrap_or_default();
            if speeches.lines().count() == spoken && host.status()["inflight"] == false {
                let speech: Value = serde_json::from_str(speeches.lines().last().unwrap()).unwrap();
                assert_eq!(speech["actor"], actor);
                assert_eq!(speech["op"], "speech.priority");
                break;
            }
            assert!(
                Instant::now() < deadline,
                "public fixture did not speak: {}",
                host.status()
            );
            thread::sleep(Duration::from_millis(10));
        }
        let bodies = host.captured_bodies();
        let current = bodies.last().unwrap().to_string();
        if index == 2 {
            // The original Q/A is outside the one-pair short-term window;
            // the sourced Event quote, not a nickname match, supplies it.
            assert!(current.contains("观众过去的自述，不是当前状态"));
        }
        if index > 0 {
            assert_eq!(
                current.contains(first),
                recalls,
                "viewer/role boundary failed at {index}"
            );
        }
    }
    assert_eq!(host.control("pause").0, 200);
    let db = Connection::open(&host.database).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE character_id='pet' AND session_id=?1",
            [format!("companion_viewer:{}", "b".repeat(64))],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        3
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE character_id='main' AND session_id=?1",
            [format!("companion_viewer:{}", "b".repeat(64))],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE session_id LIKE 'companion_event:%'",
            [],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE id<=3",
            [],
            |row| row.get::<_, i64>(0)
        )
        .unwrap(),
        3
    );
    assert_eq!(db.query_row("SELECT COUNT(*) FROM memory_nodes WHERE character_id='pet' AND session_id=?1 AND kind='event' AND status='confirmed'",[format!("companion_viewer:{}", "b".repeat(64))],|row|row.get::<_,i64>(0)).unwrap(),1);
    for kind in ["comment", "entrance", "gift"] {
        let (status, _) = host.request("POST", "/send", json!({"type":kind,"data":{"speaker":"pet","username":"操作者","session_id":format!("companion_viewer:{}", "b".repeat(64)),"content":"不能写入平台观众范围"}}));
        assert_eq!(status, 422);
    }
}

#[test]
fn a_slow_song_receipt_cannot_block_polling_or_other_audience_reactions() {
    for stage in ["music", "speech"] {
        let mut host = Host::new();
        host.fault_worker(&format!("public_song_{stage}"));
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["companion_events"] = json!({"enabled":true});
        profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        host.start();
        host.control("resume");
        host.wait_blocked();
        let before = fs::read_to_string(host.root.join("operations"))
            .unwrap()
            .lines()
            .filter(|s| *s == "broadcast.poll")
            .count();
        fs::write(
            host.root.join("emit-followup"),
            "synthetic public arrivals during delayed song receipt",
        )
        .unwrap();
        let arrivals_at = Instant::now();
        let deadline = arrivals_at + Duration::from_secs(3);
        loop {
            let state = host.status();
            if state["model_requests"] == 2 && state["inflight"] == false && state["pending"] == 0 {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "slow {stage} receipt blocked comments/gifts: {state}"
            );
            thread::sleep(Duration::from_millis(10));
        }
        assert!(!host.root.join("song-receipt").exists());
        // Welcomes deliberately collect arrivals for 3s; fast replies above
        // remain independent of that batch window and the blocked music lane.
        let deadline = arrivals_at + Duration::from_secs(4);
        loop {
            let state = host.status();
            if state["model_requests"] == 3 && state["inflight"] == false && state["pending"] == 0 {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "batched welcome did not finish: {state}"
            );
            thread::sleep(Duration::from_millis(10));
        }
        assert!(arrivals_at.elapsed() >= Duration::from_secs(3));
        assert!(!host.root.join("song-receipt").exists());
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        assert!(ops.lines().filter(|s| *s == "broadcast.poll").count() >= before + 2);
        assert_eq!(ops.lines().filter(|s| *s == "music.play").count(), 1);
        assert_eq!(ops.lines().filter(|s| *s == "provider.complete").count(), 3);
        assert_eq!(ops.lines().filter(|s| *s == "stage.react").count(), 1);
        assert_eq!(ops.lines().filter(|s| *s == "speech.gift").count(), 0);
        let gift_speeches: Vec<Value> = fs::read_to_string(host.root.join("speeches"))
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .filter(|speech: &Value| {
                speech["text"]
                    .as_str()
                    .is_some_and(|text| text.contains("新观众") && text.contains("小心心"))
            })
            .collect();
        assert_eq!(gift_speeches.len(), 1);
        assert_eq!(gift_speeches[0]["actor"], "pet");
        assert_eq!(gift_speeches[0]["op"], "speech.priority");
        let feed = host.request("GET", "/broadcast/status", Value::Null).1;
        assert_eq!(feed["data"]["today"]["fish_food"], 1);
        assert_eq!(feed["data"]["today"]["entries"], 1);
        fs::write(
            host.root.join("release-song"),
            "release owned delayed fixture",
        )
        .unwrap();
        let deadline = Instant::now() + Duration::from_secs(2);
        while !host.root.join("song-receipt").exists()
            || fs::read_to_string(host.root.join("operations"))
                .unwrap()
                .lines()
                .filter(|s| *s == "speech.priority")
                .count()
                < 5
            || fs::read_to_string(host.root.join("operations"))
                .unwrap()
                .lines()
                .filter(|s| *s == "music.play")
                .count()
                < 2
        {
            assert!(
                Instant::now() < deadline,
                "song acknowledgement did not finish"
            );
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(host.status()["mode"], "running");
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        assert_eq!(ops.lines().filter(|s| *s == "music.play").count(), 2);
        assert_eq!(ops.lines().filter(|s| *s == "provider.complete").count(), 3);
        host.control("pause");
    }
}

#[test]
fn a_delayed_song_acknowledgement_is_revoked_by_control_or_offline_without_retry() {
    for stage in ["music", "speech"] {
        for action in ["pause", "estop", "offline"] {
            let mut host = Host::new();
            host.fault_worker(&format!("public_song_{stage}"));
            let mut profile: Value =
                serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
            profile["companion_events"] = json!({"enabled":true});
            profile["game_agent"]["broadcast_tools"] = json!({"enable":true});
            fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
            host.migrate();
            host.start();
            host.control("resume");
            host.wait_blocked();
            if action == "offline" {
                fs::write(
                    host.root.join("close-live"),
                    "owned source finished before receipt",
                )
                .unwrap();
                let deadline = Instant::now() + Duration::from_secs(2);
                while host.status()["public_source_state"] != "waiting_live" {
                    assert!(
                        Instant::now() < deadline,
                        "offline source was not observed during media wait"
                    );
                    thread::sleep(Duration::from_millis(10));
                }
            } else {
                let started = Instant::now();
                assert_eq!(host.control(action).0, 200);
                assert!(
                    started.elapsed() < Duration::from_secs(1),
                    "media wait held operator control"
                );
            }
            fs::write(
                host.root.join("release-song"),
                "late success from synthetic uncooperative worker",
            )
            .unwrap();
            let deadline = Instant::now() + Duration::from_secs(2);
            while !host.root.join("song-receipt").exists() {
                assert!(Instant::now() < deadline, "fixture receipt did not finish");
                thread::sleep(Duration::from_millis(10));
            }
            if action == "offline" {
                // Observe two more bounded poll cycles while the owned delayed
                // receipt is released; no fresh room permits a late TTS ack.
                let before = fs::read_to_string(host.root.join("operations"))
                    .unwrap()
                    .lines()
                    .filter(|s| *s == "broadcast.poll")
                    .count();
                let deadline = Instant::now() + Duration::from_secs(3);
                while fs::read_to_string(host.root.join("operations"))
                    .unwrap()
                    .lines()
                    .filter(|s| *s == "broadcast.poll")
                    .count()
                    < before + 2
                {
                    assert!(Instant::now() < deadline, "offline poller stopped");
                    thread::sleep(Duration::from_millis(10));
                }
            }
            let ops = fs::read_to_string(host.root.join("operations")).unwrap();
            assert_eq!(ops.lines().filter(|s| *s == "music.play").count(), 1);
            assert_eq!(
                ops.lines().filter(|s| *s == "speech.priority").count(),
                usize::from(stage == "speech")
            );
            if action == "offline" {
                assert_eq!(host.status()["mode"], "running");
                assert_eq!(host.status()["public_source_state"], "waiting_live");
                continue;
            }
            if action == "estop" {
                host.control("reset");
            }
            host.control("resume");
            fs::write(
                host.root.join("emit-followup"),
                "fresh public events after explicit recovery",
            )
            .unwrap();
            let deadline = Instant::now() + Duration::from_secs(4);
            loop {
                let state = host.status();
                if state["model_requests"] == 3
                    && state["pending"] == 0
                    && state["inflight"] == false
                {
                    break;
                }
                assert!(
                    Instant::now() < deadline,
                    "recovery did not answer new audience: {state}"
                );
                thread::sleep(Duration::from_millis(10));
            }
            // An accepted-but-stale speech receipt is not shared as an answer
            // in the new epoch, even when the fake worker ignores cancellation.
            assert!(
                !host
                    .captured_bodies()
                    .iter()
                    .any(|body| body.to_string().contains("好，我给你找《let me go》。"))
            );
            let ops = fs::read_to_string(host.root.join("operations")).unwrap();
            assert_eq!(ops.lines().filter(|s| *s == "music.play").count(), 2);
            host.control("pause");
        }
    }
}

#[test]
fn wiki_lookup_is_silent_one_turn_then_only_scoped_reference_informs_a_fresh_frame() {
    for mode in ["game_reference_current", "game_reference_foreign"] {
        let mut host = Host::new();
        host.fault_worker(mode);
        let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
        profile["chatgpt"]["request_limit"] = json!(2);
        profile["game_agent"] = json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"观察眼前并查一条攻略。"}});
        fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
        host.migrate();
        let original = host.command();
        let mut command = Command::new(original.get_program());
        command.args(
            original
                .get_args()
                .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
        );
        host.start_command(command);
        assert_eq!(host.control("resume").0, 200);
        assert_eq!(
            host.request("POST", "/game/control", json!({"action":"resume"}))
                .0,
            200
        );
        let deadline = Instant::now() + Duration::from_secs(8);
        loop {
            let ops = fs::read_to_string(host.root.join("operations")).unwrap_or_default();
            if ops.lines().any(|op| op == "game.move") && host.status()["inflight"] == false {
                break;
            }
            assert!(
                Instant::now() < deadline,
                "wiki host did not reach second fresh plan: {}",
                host.status()
            );
            thread::sleep(Duration::from_millis(10));
        }
        host.control("pause");
        let ops = fs::read_to_string(host.root.join("operations")).unwrap();
        let operations: Vec<_> = ops.lines().collect();
        assert_eq!(
            operations
                .iter()
                .filter(|op| **op == "provider.complete")
                .count(),
            2
        );
        assert_eq!(
            operations
                .iter()
                .filter(|op| **op == "game.observe")
                .count(),
            2
        );
        assert_eq!(
            operations.iter().filter(|op| **op == "game.state").count(),
            2
        );
        assert_eq!(
            operations
                .iter()
                .filter(|op| **op == "game.reference.search")
                .count(),
            1
        );
        assert_eq!(
            operations.iter().filter(|op| **op == "game.move").count(),
            1
        );
        assert!(
            !operations.iter().any(|op| matches!(
                *op,
                "speech.enqueue"
                    | "speech.priority"
                    | "speech.gift"
                    | "speech.background"
                    | "speech.synthesize"
                    | "speech.replay"
            )),
            "unexpected public audio: {operations:?}"
        );
        let lookup = operations
            .iter()
            .position(|op| *op == "game.reference.search")
            .unwrap();
        let second_provider = operations
            .iter()
            .enumerate()
            .filter(|(_, op)| **op == "provider.complete")
            .nth(1)
            .unwrap()
            .0;
        assert!(operations[lookup + 1..second_provider].contains(&"game.observe"));
        assert!(operations[lookup + 1..second_provider].contains(&"game.state"));
        let bodies = host.captured_bodies();
        assert_eq!(bodies.len(), 2);
        let reference = "REFERENCE_FIXTURE_ONLY_DO_NOT_BROADCAST";
        assert!(!bodies[0].to_string().contains(reference));
        let messages = bodies[1]["messages"].as_array().unwrap();
        assert_eq!(
            messages.iter().any(|m| m.to_string().contains(reference)),
            mode == "game_reference_current"
        );
        assert!(
            !messages
                .iter()
                .any(|m| m["role"] == "system" && m.to_string().contains(reference))
        );
        let db = Connection::open(&host.database).unwrap();
        let count: i64 = db
            .query_row(
                "SELECT COUNT(*) FROM conversation_turns WHERE id>3",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(
            count, 0,
            "lookup text and silent game actions must not enter public memory"
        );
    }
}

#[test]
fn configured_game_stagnation_reads_returned_wiki_title_without_blocking_pet_or_memory() {
    check_configured_stagnation_recovery("game_progress_flow");
}

#[test]
fn configured_game_ignoring_reference_recovers_with_bounded_readonly_lookup_and_pet_keeps_replying()
{
    check_configured_stagnation_recovery("game_progress_ignores_reference");
}

#[test]
fn configured_game_idle_observation_recovers_with_bounded_readonly_lookup() {
    check_configured_stagnation_recovery("game_progress_observes_reference");
}

fn check_configured_stagnation_recovery(mode: &str) {
    let mut host = Host::new();
    host.fault_worker(mode);
    let mut profile: Value = serde_json::from_slice(&fs::read(&host.profile).unwrap()).unwrap();
    profile["game_agent"] =
        json!({"autonomy":{"enabled":true,"interval_seconds":1,"goal":"继续经营，卡住查攻略。"}});
    fs::write(&host.profile, serde_json::to_vec(&profile).unwrap()).unwrap();
    Connection::open(&host.database).unwrap().execute_batch("CREATE TABLE runtime_records(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,created_at REAL NOT NULL,message TEXT NOT NULL,data TEXT NOT NULL)").unwrap();
    host.migrate();
    let original = host.command();
    let mut command = Command::new(original.get_program());
    command.args(
        original
            .get_args()
            .filter(|arg| !matches!(arg.to_str(), Some("--mock-provider" | "--no-audio"))),
    );
    host.start_command(command);
    assert_eq!(host.control("resume").0, 200);
    assert_eq!(
        host.request("POST", "/game/control", json!({"action":"resume"}))
            .0,
        200
    );
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let ops = fs::read_to_string(host.root.join("operations")).unwrap_or_default();
        let operations: Vec<_> = ops.lines().collect();
        if let Some(read) = operations
            .iter()
            .position(|op| *op == "game.reference.read")
            && operations[read + 1..].contains(&"game.move")
        {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "stagnation did not recover: {}",
            host.status()
        );
        thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(
        host.llm("pet", "我今天有点累，想坐一会。", "离线观众").0,
        200
    );
    assert_eq!(host.status()["mode"], "running");
    assert_eq!(
        host.status()["provider_failures"],
        json!({"main":0,"pet":0})
    );
    host.control("pause");
    let ops = fs::read_to_string(host.root.join("operations")).unwrap();
    assert_eq!(
        ops.lines()
            .filter(|op| *op == "game.reference.search")
            .count(),
        1
    );
    assert_eq!(
        ops.lines()
            .filter(|op| *op == "game.reference.read")
            .count(),
        1
    );
    let bodies = fs::read_to_string(host.root.join("captured_bodies.jsonl")).unwrap();
    assert!(bodies.contains("SYNTHETIC_PRIVATE_WIKI_REFERENCE"));
    assert!(bodies.contains("lookup_required") && bodies.contains("recent_actions"));
    let db = Connection::open(&host.database).unwrap();
    let originals: i64 = db
        .query_row(
            "SELECT count(*) FROM conversation_turns WHERE id<=3",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(originals, 3);
    let spoken: i64=db.query_row("SELECT count(*) FROM conversation_turns WHERE answer LIKE '%SYNTHETIC_PRIVATE_WIKI_REFERENCE%'",[],|r|r.get(0)).unwrap();
    assert_eq!(spoken, 0);
}
