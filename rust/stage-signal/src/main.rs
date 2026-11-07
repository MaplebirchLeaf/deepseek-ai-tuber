//! Loopback presentation signals for the Rust core and existing Python media player.
mod assets;
mod events;

use serde_json::{Value, json};
use std::collections::{HashMap, VecDeque};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

struct State {
    caption: Value,
    captions: Value,
    caption_orders: HashMap<String, u64>,
    thinking: bool,
    thinking_at: f64,
    thinking_actor: String,
    thinking_order: Option<u64>,
    thinking_orders: HashMap<String, u64>,
    effect: Value,
    effect_order: Option<u64>,
    interactions: VecDeque<Value>,
    interaction_seq: u64,
}
impl Default for State {
    fn default() -> Self {
        Self {
            caption: json!({"id":0,"text":"","at":0,"speaker":"main"}),
            captions: json!({"main":{"id":0,"text":"","at":0,"speaker":"main"},
                "pet":{"id":0,"text":"","at":0,"speaker":"pet"}}),
            caption_orders: HashMap::new(),
            thinking: false,
            thinking_at: 0.0,
            thinking_actor: "main".into(),
            thinking_order: None,
            thinking_orders: HashMap::new(),
            effect: json!({"name":"","seq":0,"at":0,"actor":"both"}),
            effect_order: None,
            interactions: VecDeque::new(),
            interaction_seq: 0,
        }
    }
}
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
static EVENT_SINK: OnceLock<events::EventSink> = OnceLock::new();
static EVENT_FAILURE_REPORTED: std::sync::atomic::AtomicBool =
    std::sync::atomic::AtomicBool::new(false);

fn emit(event: &Value) {
    // Legacy Python parents drain stdout; combined mode persists the same events here.
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "{event}");
    if let Some(sink) = EVENT_SINK.get()
        && sink.persist(event).is_err()
        && !EVENT_FAILURE_REPORTED.swap(true, Ordering::Relaxed)
    {
        eprintln!("stage event storage failed; HTTP state remains available");
    }
}
fn origin_allowed(origin: &str) -> bool {
    if origin.is_empty() {
        return true;
    }
    let authority = if let Some((_, value)) = origin.split_once("://") {
        value
    } else if let Some(value) = origin.strip_prefix("//") {
        value
    } else {
        return false;
    };
    let authority = authority
        .split(['/', '?', '#'])
        .next()
        .unwrap_or("")
        .rsplit('@')
        .next()
        .unwrap_or("");
    let host = authority
        .split(':')
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    matches!(host.as_str(), "127.0.0.1" | "localhost")
}
fn query(raw: &str) -> HashMap<String, String> {
    let mut result = HashMap::new();
    for (key, value) in form_urlencoded::parse(raw.as_bytes()) {
        // Match parse_qs defaults: drop empty values, take the first remaining value.
        if !value.is_empty() {
            result.entry(key.into_owned()).or_insert(value.into_owned());
        }
    }
    result
}
fn field(query: &HashMap<String, String>, key: &str, default: &str, limit: usize) -> String {
    query
        .get(key)
        .map(String::as_str)
        .unwrap_or(default)
        .chars()
        .take(limit)
        .collect()
}
fn valid_playback_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}
fn respond(stream: &mut TcpStream, status: u16, data: Value, origin: &str, head: bool) {
    let raw = serde_json::to_vec(&data).unwrap();
    let label = match status {
        200 => "OK",
        400 => "Bad Request",
        403 => "Forbidden",
        404 => "Not Found",
        414 => "URI Too Long",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        503 => "Service Unavailable",
        _ => "Error",
    };
    let cors = if status == 200 && !origin.is_empty() {
        format!("Access-Control-Allow-Origin: {origin}\r\n")
    } else {
        String::new()
    };
    let header = format!(
        "HTTP/1.0 {status} {label}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nVary: Origin\r\nConnection: close\r\n{cors}\r\n",
        raw.len()
    );
    if stream.write_all(header.as_bytes()).is_ok() && !head {
        let _ = stream.write_all(&raw);
    }
}
fn mouth_snapshot(output: &Path) -> Result<Value, u16> {
    let path = output.join("mouth.json");
    let metadata = std::fs::symlink_metadata(&path).map_err(|_| 503u16)?;
    if !metadata.is_file() || metadata.len() > 16384 {
        return Err(503);
    }
    let mut raw = Vec::new();
    std::fs::File::open(path)
        .map_err(|_| 503u16)?
        .take(16385)
        .read_to_end(&mut raw)
        .map_err(|_| 503u16)?;
    if raw.len() > 16384 {
        return Err(503);
    }
    let value: Value = serde_json::from_slice(&raw).map_err(|_| 503u16)?;
    validate_mouth(&value, true)?;
    Ok(value)
}
fn validate_mouth(value: &Value, allow_actors: bool) -> Result<(), u16> {
    let object = value.as_object().ok_or(503u16)?;
    if !object.contains_key("peak") {
        return Err(503);
    }
    for (key, value) in object {
        match key.as_str() {
            "updated_at" | "peak" | "source_pid" | "session_count" => {
                let number = value.as_f64().ok_or(503u16)?;
                if !number.is_finite() || number < 0.0 || (key == "peak" && number > 1.0) {
                    return Err(503);
                }
            }
            "speaker" if matches!(value.as_str(), Some("main" | "pet")) => {}
            "playback_id" if value.as_str().is_some_and(valid_playback_id) => {}
            "actors" if allow_actors => {
                let actors = value.as_object().ok_or(503u16)?;
                if actors.len() > 2 {
                    return Err(503);
                }
                for (actor, sample) in actors {
                    if !matches!(actor.as_str(), "main" | "pet") || sample["speaker"] != *actor {
                        return Err(503);
                    }
                    validate_mouth(sample, false)?;
                }
            }
            "source"
                if matches!(
                    value.as_str(),
                    Some("linux-pygame-pcm-estimate" | "isolated-demo")
                ) => {}
            _ => return Err(503),
        }
    }
    Ok(())
}
fn initialize_mouth(output: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(output)?;
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    match options.open(output.join("mouth.json")) {
        Ok(mut file) => file.write_all(br#"{"peak":0.0,"session_count":0}"#),
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => mouth_snapshot(output)
            .map(|_| ())
            .map_err(|_| std::io::Error::other("existing mouth signal rejected")),
        Err(error) => Err(error),
    }
}
fn route(
    path: &str,
    params: &HashMap<String, String>,
    state: &Mutex<State>,
) -> Result<(Value, Option<Value>), u16> {
    let actor_field = if path == "/send_message" {
        "speaker"
    } else {
        "actor"
    };
    let actor = field(
        params,
        actor_field,
        if path == "/effect" { "both" } else { "main" },
        usize::MAX,
    );
    if matches!(path, "/send_message" | "/thinking" | "/effect")
        && actor != "main"
        && actor != "pet"
        && !(path == "/effect" && actor == "both")
    {
        return Err(400);
    }
    let mut state = state.lock().unwrap();
    let timestamp = now();
    let result = match path {
        "/send_message" => {
            let playback_id = params.get("playback_id");
            if playback_id.is_some_and(|value| !valid_playback_id(value)) {
                return Err(400);
            }
            let order = params
                .get("order")
                .map(|value| {
                    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
                        return Err(400u16);
                    }
                    value.parse::<u64>().map_err(|_| 400u16)
                })
                .transpose()?;
            let content = field(params, "content", "", 1000);
            // Legacy media used an unordered empty Main message as its global
            // pause clear. Ordered senders can clear one actor explicitly.
            let clear_all = params.get("clear_all").is_some_and(|value| value == "1")
                || order.is_none() && content.is_empty() && playback_id.is_none();
            if clear_all && (!content.is_empty() || playback_id.is_some()) {
                return Err(400);
            }
            let actors = if clear_all {
                vec!["main", "pet"]
            } else {
                vec![actor.as_str()]
            };
            if actors.iter().any(|who| {
                state
                    .caption_orders
                    .get(*who)
                    .is_some_and(|last| order.is_none_or(|order| order <= *last))
            }) {
                return Ok((
                    json!({"code":200,"id":state.caption["id"],"applied":false}),
                    None,
                ));
            }
            let id = state.caption["id"].as_u64().unwrap() + 1;
            state.caption = json!({"id":id,"text":content,"at":timestamp,"speaker":actor});
            if let Some(playback_id) = playback_id {
                state.caption["playback_id"] = json!(playback_id);
            }
            if let Some(order) = order {
                state.caption["order"] = json!(order.to_string());
            }
            for who in actors {
                let mut caption = state.caption.clone();
                caption["speaker"] = json!(who);
                state.captions[who] = caption;
                if let Some(order) = order {
                    state.caption_orders.insert(who.to_string(), order);
                }
            }
            let mut event = state.caption.clone();
            event["event"] = json!("CAPTION_RECEIVED");
            (
                json!({"code":200,"message":"字幕已接收","id":id}),
                Some(event),
            )
        }
        "/thinking" => {
            let order = params
                .get("order")
                .map(|value| {
                    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
                        return Err(400u16);
                    }
                    value.parse::<u64>().map_err(|_| 400u16)
                })
                .transpose()?;
            // Late HTTP requests must not undo a newer owner/epoch, including a
            // switch to the other actor. Legacy senders cannot overwrite an
            // actor once its owned worker has entered ordered mode.
            if (order.is_none() && state.thinking_orders.contains_key(&actor))
                || order
                    .is_some_and(|order| state.thinking_orders.values().any(|seen| order <= *seen))
            {
                return Ok((
                    json!({"code":200,"thinking":state.thinking,"applied":false}),
                    None,
                ));
            }
            if let Some(order) = order {
                state.thinking_orders.insert(actor.clone(), order);
            }
            let on = matches!(
                params.get("on").map(String::as_str).unwrap_or("0"),
                "1" | "true" | "True"
            );
            state.thinking = on;
            state.thinking_at = timestamp;
            state.thinking_actor = actor;
            state.thinking_order = order;
            let mut event =
                json!({"event":"THINKING","on":on,"at":timestamp,"actor":state.thinking_actor});
            if let Some(order) = order {
                event["order"] = json!(order.to_string());
            }
            (json!({"code":200,"thinking":on}), Some(event))
        }
        "/effect" => {
            let name = field(params, "name", "clap", 96);
            let order = params
                .get("order")
                .map(|value| {
                    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
                        return Err(400u16);
                    }
                    value.parse::<u64>().map_err(|_| 400u16)
                })
                .transpose()?;
            let expires = params
                .get("expires_at_ms")
                .map(|value| {
                    if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
                        return Err(400u16);
                    }
                    value.parse::<u64>().map_err(|_| 400u16)
                })
                .transpose()?;
            let now_ms = (timestamp * 1000.0) as u64;
            if expires.is_some_and(|value| value <= now_ms) {
                return Ok((json!({"code":200,"applied":false}), None));
            }
            if expires.is_some_and(|value| value.saturating_sub(now_ms) > 2000)
                || matches!(
                    name.as_str(),
                    "talent:spray" | "talent:bubble" | "talent:selfie"
                ) && expires.is_none()
                || name == "talent:cancel" && (order.is_none() || expires.is_some())
            {
                return Err(400);
            }
            if order
                .is_some_and(|value| state.effect_order.is_some_and(|previous| value <= previous))
            {
                return Ok((json!({"code":200,"applied":false}), None));
            }
            if order.is_some() {
                state.effect_order = order;
            }
            let seq = state.effect["seq"].as_u64().unwrap() + 1;
            state.effect =
                json!({"name":name,"seq":seq,"at":timestamp,"actor":actor,"expires_at_ms":expires});
            let mut data = state.effect.clone();
            data["code"] = json!(200);
            let mut event = state.effect.clone();
            event["event"] = json!("EFFECT");
            (data, Some(event))
        }
        "/interaction" => {
            let kind = field(params, "kind", "", usize::MAX);
            if !matches!(kind.as_str(), "comment" | "gift" | "entrance" | "status") {
                return Err(400);
            }
            state.interaction_seq += 1;
            let id = state.interaction_seq;
            let item = json!({"id":id,"at":timestamp,"kind":kind,
                "username":field(params,"username","",24),"text":field(params,"text","",160)});
            state.interactions.push_back(item.clone());
            if state.interactions.len() > 12 {
                state.interactions.pop_front();
            }
            (
                json!({"code":200}),
                Some(json!({"event":"STAGE_INTERACTION","item":item})),
            )
        }
        "/state" => {
            let mut data = state.caption.clone();
            data["captions"] = state.captions.clone();
            data["thinking"] = json!(state.thinking && timestamp - state.thinking_at < 25.0);
            data["thinking_actor"] = json!(state.thinking_actor);
            data["thinking_order"] = json!(state.thinking_order.map(|order| order.to_string()));
            data["thinking_age"] = if state.thinking_at == 0.0 {
                Value::Null
            } else {
                json!(((timestamp - state.thinking_at) * 100.0).round_ties_even() / 100.0)
            };
            data["effect"] = state.effect["name"].clone();
            data["effect_seq"] = state.effect["seq"].clone();
            data["effect_at"] = state.effect["at"].clone();
            data["effect_actor"] = state.effect["actor"].clone();
            data["effect_expires_at_ms"] = state.effect["expires_at_ms"].clone();
            data["interactions"] = json!(
                state
                    .interactions
                    .iter()
                    .filter(|item| timestamp - item["at"].as_f64().unwrap() < 15.0)
                    .collect::<Vec<_>>()
            );
            (data, None)
        }
        "/health" => (json!({"code":200,"service":"local-caption-printer"}), None),
        _ => return Err(404),
    };
    Ok(result)
}
fn handle(
    mut stream: TcpStream,
    state: Arc<Mutex<State>>,
    output: Arc<PathBuf>,
    publication: Arc<Mutex<()>>,
) {
    let deadline = Instant::now() + Duration::from_secs(2);
    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
    let mut raw = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        let Some(remaining) = deadline.checked_duration_since(Instant::now()) else {
            return;
        };
        if remaining.is_zero() {
            return;
        }
        let _ = stream.set_read_timeout(Some(remaining));
        match stream.read(&mut chunk) {
            Ok(0) | Err(_) => return,
            Ok(size) => raw.extend_from_slice(&chunk[..size]),
        }
        if raw.len() > 65536 {
            let code = if raw
                .iter()
                .position(|byte| *byte == b'\n')
                .is_none_or(|end| end > 65536)
            {
                414
            } else {
                431
            };
            respond(&mut stream, code, json!({"code":code}), "", false);
            return;
        }
        if raw.windows(4).any(|window| window == b"\r\n\r\n") {
            break;
        }
    }
    let mut headers = [httparse::EMPTY_HEADER; 100];
    let mut request = httparse::Request::new(&mut headers);
    match request.parse(&raw) {
        Ok(httparse::Status::Complete(_)) => {}
        Err(httparse::Error::TooManyHeaders) => {
            respond(&mut stream, 431, json!({"code":431}), "", false);
            return;
        }
        _ => {
            respond(&mut stream, 400, json!({"code":400}), "", false);
            return;
        }
    };
    let method = request.method.unwrap_or("");
    if method != "GET" {
        respond(&mut stream, 501, json!({"code":501}), "", method == "HEAD");
        return;
    }
    let origin = match request
        .headers
        .iter()
        .find(|header| header.name.eq_ignore_ascii_case("origin"))
    {
        Some(header) => match std::str::from_utf8(header.value) {
            Ok(value) => value,
            Err(_) => {
                respond(&mut stream, 403, json!({"code":403}), "", false);
                return;
            }
        },
        None => "",
    };
    if !origin_allowed(origin) {
        respond(&mut stream, 403, json!({"code":403}), "", false);
        return;
    }
    let target = request.path.unwrap_or("").split('#').next().unwrap_or("");
    let target = if let Some((_, authority)) = target.split_once("://") {
        authority
            .find('/')
            .map(|index| &authority[index..])
            .unwrap_or("")
    } else {
        target
    };
    let (path, raw_query) = target.split_once('?').unwrap_or((target, ""));
    let path = match path.rfind(';') {
        Some(index) if path.rfind('/').is_none_or(|slash| index > slash) => &path[..index],
        _ => path,
    };
    if path == "/out/songroom/mouth.json" {
        match mouth_snapshot(&output) {
            Ok(value) => respond(&mut stream, 200, value, origin, false),
            Err(code) => respond(&mut stream, code, json!({"code":code}), "", false),
        }
        return;
    }
    match route(path, &query(raw_query), &state) {
        Ok((data, event)) => {
            if let Some(event) = event {
                if event["event"] == "CAPTION_RECEIVED" {
                    // Serialize only disk publication, never state polling. Skip superseded ids.
                    let _writer = publication.lock().unwrap();
                    if event["id"] == state.lock().unwrap().caption["id"] {
                        let mut caption = event.clone();
                        caption.as_object_mut().unwrap().remove("event");
                        let temporary = output.join(format!(
                            "caption-{}-{}.tmp",
                            std::process::id(),
                            event["id"]
                        ));
                        let written = std::fs::create_dir_all(output.as_ref())
                            .and_then(|_| std::fs::write(&temporary, caption.to_string()))
                            .and_then(|_| {
                                std::fs::rename(&temporary, output.join("caption-last.json"))
                            });
                        if written.is_err() {
                            let _ = std::fs::remove_file(temporary);
                            respond(&mut stream, 500, json!({"code":500}), "", false);
                            return;
                        }
                    }
                }
                emit(&event);
            }
            respond(&mut stream, 200, data, origin, false);
        }
        Err(code) => respond(&mut stream, code, json!({"code":code}), "", false),
    }
}
fn main() {
    if std::env::args().nth(1).as_deref() == Some("--renderer-capabilities") {
        println!("{{\"renderer\":1}}");
        return;
    }
    let mut port = 5500u16;
    let mut output = PathBuf::from("out/songroom");
    let mut watch_stdin = false;
    let mut renderer_port = None;
    let mut root = None;
    let mut profiles = None;
    let mut config = None;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--port" => {
                port = args
                    .next()
                    .expect("missing port")
                    .parse()
                    .expect("invalid port")
            }
            "--out" => output = PathBuf::from(args.next().expect("missing output directory")),
            "--watch-stdin" => watch_stdin = true,
            "--renderer-port" => {
                renderer_port = Some(
                    args.next()
                        .expect("missing renderer port")
                        .parse::<u16>()
                        .expect("invalid renderer port"),
                )
            }
            "--root" => root = args.next().map(PathBuf::from),
            "--profiles" => profiles = args.next().map(PathBuf::from),
            "--config" => config = args.next().map(PathBuf::from),
            _ => {
                eprintln!(
                    "usage: dafeiyu-stage-signal [--port N] [--out PATH] [--watch-stdin] [--renderer-port N --root PATH --profiles PATH --config PATH]"
                );
                std::process::exit(2);
            }
        }
    }
    let renderer = renderer_port.map(|renderer_port| {
        if renderer_port != 0 && renderer_port == port {
            eprintln!("renderer and signal ports must differ");
            std::process::exit(2);
        }
        let config = config.as_ref().unwrap_or_else(|| {
            eprintln!("combined renderer requires an existing profile");
            std::process::exit(2)
        });
        let result = assets::Renderer::new(
            root.clone().unwrap_or_default(),
            profiles.clone().unwrap_or_default(),
            config.clone(),
            output.join("mouth.json"),
        );
        let renderer = result.unwrap_or_else(|_| {
            eprintln!("renderer configuration or model inventory unavailable");
            std::process::exit(1)
        });
        let sink = events::EventSink::new(config).unwrap_or_else(|_| {
            eprintln!("existing stage event database unavailable; no empty database created");
            std::process::exit(1)
        });
        let _ = EVENT_SINK.set(sink);
        (renderer_port, renderer)
    });
    initialize_mouth(&output).unwrap_or_else(|_| {
        eprintln!("stage mouth signal initialization failed");
        std::process::exit(1)
    });
    if watch_stdin {
        std::thread::spawn(|| {
            let mut input = std::io::stdin().lock();
            let mut byte = [0u8; 1];
            loop {
                match input.read(&mut byte) {
                    Ok(0) | Err(_) => std::process::exit(0),
                    Ok(_) => {}
                }
            }
        });
    }
    let listener = TcpListener::bind(("127.0.0.1", port)).unwrap_or_else(|error| {
        eprintln!("stage bind failed: {error}");
        std::process::exit(1)
    });
    if let Some((renderer_port, renderer)) = renderer {
        let renderer_listener =
            TcpListener::bind(("127.0.0.1", renderer_port)).unwrap_or_else(|_| {
                eprintln!("renderer port unavailable");
                std::process::exit(1)
            });
        let actual_port = renderer_listener.local_addr().unwrap().port();
        std::thread::Builder::new()
            .name("stage-assets".into())
            .spawn(move || {
                let _ = assets::serve(renderer_listener, renderer);
                eprintln!("renderer listener stopped");
                std::process::exit(1);
            })
            .expect("cannot start renderer listener");
        emit(&json!({"event":"RENDERER_READY","port":actual_port}));
    }
    emit(&json!({"event":"CAPTION_PRINTER_READY","port":listener.local_addr().unwrap().port()}));
    let state = Arc::new(Mutex::new(State::default()));
    let output = Arc::new(output);
    let active = Arc::new(AtomicUsize::new(0));
    let publication = Arc::new(Mutex::new(()));
    struct Peer(Arc<AtomicUsize>);
    impl Drop for Peer {
        fn drop(&mut self) {
            self.0.fetch_sub(1, Ordering::Relaxed);
        }
    }
    for incoming in listener.incoming() {
        match incoming {
            Ok(mut stream) => {
                if active.fetch_add(1, Ordering::Relaxed) >= 32 {
                    active.fetch_sub(1, Ordering::Relaxed);
                    respond(&mut stream, 503, json!({"code":503}), "", false);
                    continue;
                }
                let peer = Peer(active.clone());
                let state = state.clone();
                let output = output.clone();
                let publication = publication.clone();
                let _ = std::thread::Builder::new().spawn(move || {
                    let _peer = peer;
                    handle(stream, state, output, publication);
                });
            }
            Err(error) => eprintln!("stage accept failed: {error}"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ordered_effect_cancellation_rejects_late_talent_without_hiding_manual_controls() {
        let state = Mutex::new(State::default());
        let expiry = (now() * 1000.0) as u64 + 1500;
        route(
            "/effect",
            &query(&format!(
                "name=talent%3Aselfie&actor=pet&order=100&expires_at_ms={expiry}"
            )),
            &state,
        )
        .unwrap();
        route(
            "/effect",
            &query("name=talent%3Acancel&actor=both&order=102"),
            &state,
        )
        .unwrap();
        let (reply, event) = route(
            "/effect",
            &query(&format!(
                "name=talent%3Abubble&actor=pet&order=101&expires_at_ms={expiry}"
            )),
            &state,
        )
        .unwrap();
        assert_eq!(reply["applied"], false);
        assert!(event.is_none());
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["effect"],
            "talent:cancel"
        );
        route("/effect", &query("name=live2d%3Areset&actor=pet"), &state).unwrap();
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["effect"],
            "live2d:reset"
        );
        for invalid in ["-1", "true", "18446744073709551616"] {
            assert!(
                route(
                    "/effect",
                    &query(&format!("name=talent%3Aselfie&order={invalid}")),
                    &state
                )
                .is_err()
            );
        }
    }
    #[test]
    fn automatic_effect_expiry_is_bounded_and_expired_commands_never_write_the_sequence() {
        let state = Mutex::new(State::default());
        let now_ms = (now() * 1000.0) as u64;
        let (expired, event) = route(
            "/effect",
            &query(&format!(
                "name=talent%3Aselfie&actor=pet&order=20&expires_at_ms={}",
                now_ms - 1
            )),
            &state,
        )
        .unwrap();
        assert_eq!(expired["applied"], false);
        assert!(event.is_none());
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["effect_seq"],
            0
        );
        for value in [
            "-1".to_owned(),
            "true".to_owned(),
            (now_ms + 10000).to_string(),
        ] {
            assert!(
                route(
                    "/effect",
                    &query(&format!(
                        "name=talent%3Abubble&actor=pet&order=21&expires_at_ms={value}"
                    )),
                    &state
                )
                .is_err()
            );
        }
        assert!(
            route(
                "/effect",
                &query("name=talent%3Aselfie&actor=pet&order=22"),
                &state
            )
            .is_err()
        );
        route(
            "/effect",
            &query(&format!(
                "name=talent%3Aspray&actor=pet&order=21&expires_at_ms={}",
                now_ms + 1500
            )),
            &state,
        )
        .unwrap();
        let value = route("/state", &query(""), &state).unwrap().0;
        assert_eq!(value["effect_expires_at_ms"], now_ms + 1500);
        route(
            "/effect",
            &query("name=talent%3Acancel&actor=both&order=23"),
            &state,
        )
        .unwrap();
        assert!(route("/state", &query(""), &state).unwrap().0["effect_expires_at_ms"].is_null());
    }
    #[test]
    fn legacy_unordered_empty_caption_keeps_the_original_global_clear_semantics() {
        let state = Mutex::new(State::default());
        route("/send_message", &query("content=pet&speaker=pet"), &state).unwrap();
        route("/send_message", &query("speaker=main"), &state).unwrap();
        let data = route("/state", &query(""), &state).unwrap().0;
        assert_eq!(data["captions"]["main"]["text"], "");
        assert_eq!(data["captions"]["pet"]["text"], "");
    }
    #[test]
    fn actor_mouth_envelope_retains_legacy_and_rejects_cross_actor_nested_or_private_fields() {
        let sample = |actor: &str| {
            json!({"updated_at":1,"peak":0.5,"source_pid":8,
            "session_count":1,"speaker":actor,"playback_id":"a".repeat(32)})
        };
        let mut value = sample("pet");
        value["actors"] = json!({"main":sample("main"),"pet":sample("pet")});
        assert!(validate_mouth(&value, true).is_ok());
        for invalid in [
            json!({"main":sample("pet")}),
            json!({"private":sample("main")}),
            json!({"main":{"peak":0.2,"speaker":"main","actors":{}}}),
            json!({"main":{"peak":0.2,"speaker":"main","question":"PRIVATE"}}),
        ] {
            let mut bad = value.clone();
            bad["actors"] = invalid;
            assert_eq!(validate_mouth(&bad, true), Err(503));
        }
        assert!(validate_mouth(&json!({"peak":0.0,"session_count":0}), true).is_ok());
    }
    #[test]
    fn actor_captions_keep_independent_playback_and_ordered_clears_reject_late_notifications() {
        let state = Mutex::new(State::default());
        route(
            "/send_message",
            &query(&format!(
                "content=main-line&speaker=main&order=10&playback_id={}",
                "a".repeat(32)
            )),
            &state,
        )
        .unwrap();
        route(
            "/send_message",
            &query(&format!(
                "content=pet-line&speaker=pet&order=11&playback_id={}",
                "b".repeat(32)
            )),
            &state,
        )
        .unwrap();
        let data = route("/state", &query(""), &state).unwrap().0;
        assert_eq!(data["text"], "pet-line");
        assert_eq!(data["captions"]["main"]["text"], "main-line");
        assert_eq!(data["captions"]["pet"]["playback_id"], "b".repeat(32));
        assert_eq!(data["captions"].as_object().unwrap().len(), 2);
        route("/send_message", &query("speaker=main&order=12"), &state).unwrap();
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["captions"]["pet"]["text"],
            "pet-line"
        );
        route("/send_message", &query("clear_all=1&order=20"), &state).unwrap();
        for old in [
            "content=old&speaker=pet&order=19",
            "content=old&speaker=main",
            "clear_all=1&order=20",
        ] {
            assert!(
                route("/send_message", &query(old), &state)
                    .unwrap()
                    .1
                    .is_none()
            );
        }
        let data = route("/state", &query(""), &state).unwrap().0;
        assert_eq!(data["captions"]["main"]["text"], "");
        assert_eq!(data["captions"]["pet"]["text"], "");
        assert_eq!(data["captions"]["pet"]["order"], "20");
        for invalid in [
            "content=not-empty&clear_all=1&order=21",
            "order=-1",
            "order=18446744073709551616",
        ] {
            assert_eq!(
                route("/send_message", &query(invalid), &state).unwrap_err(),
                400
            );
        }
        assert_eq!(route("/state", &query(""), &state).unwrap().0, data);
    }
    #[test]
    fn ordered_thinking_rejects_late_completion_and_legacy_overwrite() {
        let state = Mutex::new(State::default());
        assert!(
            route("/thinking", &query("on=1&actor=main"), &state)
                .unwrap()
                .1
                .is_some()
        );
        let event = route("/thinking", &query("on=0&actor=main&order=20"), &state)
            .unwrap()
            .1
            .unwrap();
        assert_eq!(event["order"], "20");
        for params in [
            "on=1&actor=main&order=19",
            "on=1&actor=main&order=20",
            "on=1&actor=main",
        ] {
            assert!(
                route("/thinking", &query(params), &state)
                    .unwrap()
                    .1
                    .is_none()
            );
            assert_eq!(
                route("/state", &query(""), &state).unwrap().0["thinking"],
                false
            );
        }
        route("/thinking", &query("on=1&actor=pet&order=22"), &state).unwrap();
        assert!(
            route("/thinking", &query("on=0&actor=main&order=21"), &state)
                .unwrap()
                .1
                .is_none()
        );
        let snapshot = route("/state", &query(""), &state).unwrap().0;
        assert_eq!(snapshot["thinking_actor"], "pet");
        assert_eq!(snapshot["thinking"], true);
        assert_eq!(snapshot["thinking_order"], "22");
    }
    #[test]
    fn ordered_thinking_u64_is_lossless_and_invalid_orders_have_no_side_effects() {
        let state = Mutex::new(State::default());
        for order in ["true", "false", "-1", "+1", "1.5", "18446744073709551616"] {
            assert_eq!(
                route(
                    "/thinking",
                    &query(&format!("on=1&actor=main&order={order}")),
                    &state
                )
                .unwrap_err(),
                400
            );
        }
        assert_eq!(
            route("/thinking", &query("on=1&actor=both&order=1"), &state).unwrap_err(),
            400
        );
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["thinking"],
            false
        );
        route(
            "/thinking",
            &query("on=1&actor=main&order=18446744073709551615"),
            &state,
        )
        .unwrap();
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["thinking_order"],
            "18446744073709551615"
        );
    }
    #[test]
    fn thinking_timestamp_is_captured_after_acquiring_state_lock() {
        let state = Arc::new(Mutex::new(State::default()));
        let guard = state.lock().unwrap();
        let (sender, receiver) = std::sync::mpsc::channel();
        let worker_state = state.clone();
        let worker = std::thread::spawn(move || {
            sender.send(()).unwrap();
            route("/thinking", &query("on=1&actor=pet"), &worker_state)
                .unwrap()
                .1
                .unwrap()
        });
        receiver.recv().unwrap();
        std::thread::sleep(Duration::from_millis(50));
        let unlocked_at = now();
        drop(guard);
        let event = worker.join().unwrap();
        assert!(event["at"].as_f64().unwrap() >= unlocked_at);
    }
    #[test]
    fn query_values_match_legacy_blank_repeated_and_unicode_rules() {
        let values = query("speaker=&speaker=pet&content=%E9%B1%BC%F0%9F%90%B3+ok&name=%ZZ");
        assert_eq!(values["speaker"], "pet");
        assert_eq!(values["content"], "鱼🐳 ok");
        assert_eq!(values["name"], "%ZZ");
        assert_eq!(field(&values, "content", "", 2), "鱼🐳");
    }
    #[test]
    fn local_origins_only_without_ipv4_normalization() {
        for origin in [
            "",
            "http://127.0.0.1:12345",
            "https://LOCALHOST",
            "//localhost",
        ] {
            assert!(origin_allowed(origin));
        }
        for origin in [
            "null",
            "https://evil.test",
            "http://localhost.evil.test",
            "http://127.1",
            "http://0x7f000001",
            "http://[::1]",
        ] {
            assert!(!origin_allowed(origin));
        }
    }
    #[test]
    fn thinking_expires_and_invalid_actor_has_no_side_effect() {
        let state = Mutex::new(State::default());
        route("/thinking", &query("on=True&actor=pet"), &state).unwrap();
        assert_eq!(
            route("/state", &query(""), &state).unwrap().0["thinking"],
            true
        );
        assert_eq!(
            route("/effect", &query("actor=unknown"), &state).unwrap_err(),
            400
        );
        state.lock().unwrap().thinking_at = now() - 26.0;
        let value = route("/state", &query(""), &state).unwrap().0;
        assert_eq!(value["thinking"], false);
        assert_eq!(value["thinking_actor"], "pet");
        assert_eq!(value["effect_seq"], 0);
    }
    #[test]
    fn interaction_count_age_and_text_limits_are_preserved() {
        let state = Mutex::new(State::default());
        let params = query(&format!(
            "kind=gift&username={}&text={}",
            "鱼".repeat(30),
            "鲸".repeat(170)
        ));
        for _ in 0..14 {
            route("/interaction", &params, &state).unwrap();
        }
        let value = route("/state", &query(""), &state).unwrap().0;
        let items = value["interactions"].as_array().unwrap();
        assert_eq!(items.len(), 12);
        assert_eq!(items[0]["id"], 3);
        assert_eq!(items[0]["username"].as_str().unwrap().chars().count(), 24);
        assert_eq!(items[0]["text"].as_str().unwrap().chars().count(), 160);
        for item in &mut state.lock().unwrap().interactions {
            item["at"] = json!(now() - 16.0);
        }
        assert!(
            route("/state", &query(""), &state).unwrap().0["interactions"]
                .as_array()
                .unwrap()
                .is_empty()
        );
    }
}
