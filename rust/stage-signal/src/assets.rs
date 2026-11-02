//! Loopback renderer for the existing Live2D URLs; no provider or account data API.
use serde_json::{Value, json};
use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

const MAIN_MODEL: &str = "/Live2D/live2d-model/DeepSeekChan/大肥鱼.model3.json";
const PET_MODEL: &str = "/Live2D/live2d-model/DSWhale/DSWhale.model3.json";
const MAX_ASSET: u64 = 32 * 1024 * 1024;
const MAX_JSON: u64 = 4 * 1024 * 1024;
const MAX_MOUTH: u64 = 16 * 1024;
const MAX_HEADERS: usize = 64 * 1024;
const MAX_CONNECTIONS: usize = 32;
const IO_TIMEOUT: Duration = Duration::from_secs(2);
const ANNOUNCEMENT: &str = "欢迎来到直播间，来聊聊今天的小事。";

pub struct Renderer {
    assets: PathBuf,
    models: HashMap<String, Arc<[u8]>>,
    config: PathBuf,
    mouth: PathBuf,
}

impl Renderer {
    pub fn new(
        root: PathBuf,
        manifest: PathBuf,
        config: PathBuf,
        mouth: PathBuf,
    ) -> Result<Self, String> {
        let root = root
            .canonicalize()
            .map_err(|_| "Renderer root unavailable")?;
        let assets = root
            .join("Live2D")
            .canonicalize()
            .map_err(|_| "Live2D directory unavailable")?;
        if !assets.is_dir() || !assets.starts_with(&root) {
            return Err("Live2D directory is outside the project".into());
        }
        let value: Value = serde_json::from_slice(
            &read_small(&manifest, MAX_JSON).map_err(|_| "Model manifest unavailable")?,
        )
        .map_err(|_| "Invalid model manifest JSON")?;
        let object = value
            .as_object()
            .ok_or("Model manifest must be an object")?;
        let mut models = HashMap::new();
        for (url, profile) in object {
            if !matches!(url.as_str(), MAIN_MODEL | PET_MODEL) || !profile.is_object() {
                return Err("Invalid model manifest entry".into());
            }
            let data = serde_json::to_vec(profile).map_err(|_| "Invalid model profile")?;
            models.insert(url.clone(), Arc::from(data));
        }
        Ok(Self {
            assets,
            models,
            config,
            mouth,
        })
    }

    fn resource(&self, path: &str) -> Result<Resource, u16> {
        match path {
            MAIN_MODEL | PET_MODEL => {
                let data = self.models.get(path).ok_or(404u16)?;
                return Ok(Resource::Bytes(
                    data.clone(),
                    "application/json; charset=utf-8",
                ));
            }
            "/Live2D/stage-settings.json" => {
                let data = public_settings(&self.config)?;
                return Ok(Resource::Bytes(
                    Arc::from(data),
                    "application/json; charset=utf-8",
                ));
            }
            "/out/songroom/mouth.json" => {
                let data = read_small(&self.mouth, MAX_MOUTH).map_err(|_| 404u16)?;
                return Ok(Resource::Bytes(Arc::from(data), "application/json"));
            }
            _ => {}
        }
        let relative = path.strip_prefix("/Live2D/").ok_or(404u16)?;
        let resolved = self
            .assets
            .join(relative)
            .canonicalize()
            .map_err(|_| 404u16)?;
        if !resolved.starts_with(&self.assets) {
            return Err(404);
        }
        // Open the resolved name, reject special files, and verify the opened FD too.
        let file = open_regular(&resolved).map_err(|_| 404u16)?;
        let metadata = file.metadata().map_err(|_| 404u16)?;
        if metadata.len() > MAX_ASSET {
            return Err(413);
        }
        #[cfg(target_os = "linux")]
        {
            use std::os::fd::AsRawFd;
            let actual = std::fs::canonicalize(format!("/proc/self/fd/{}", file.as_raw_fd()))
                .map_err(|_| 404u16)?;
            if !actual.starts_with(&self.assets) {
                return Err(404);
            }
        }
        Ok(Resource::File(file, metadata.len(), mime(&resolved)))
    }
}

enum Resource {
    Bytes(Arc<[u8]>, &'static str),
    File(File, u64, &'static str),
}

fn open_regular(path: &Path) -> io::Result<File> {
    let before = std::fs::symlink_metadata(path)?;
    if !before.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Not a regular file",
        ));
    }
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::fs::OpenOptionsExt;
        // O_NOFOLLOW blocks a final symlink swap; O_NONBLOCK avoids a FIFO-swap stall.
        options.custom_flags(0x20000 | 0x800);
    }
    let file = options.open(path)?;
    let after = file.metadata()?;
    if !after.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Not a regular file",
        ));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if before.dev() != after.dev() || before.ino() != after.ino() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "File replaced while opening",
            ));
        }
    }
    Ok(file)
}

fn read_small(path: &Path, limit: u64) -> io::Result<Vec<u8>> {
    let file = open_regular(path)?;
    if file.metadata()?.len() > limit {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "File too large"));
    }
    let mut data = Vec::new();
    file.take(limit + 1).read_to_end(&mut data)?;
    if data.len() as u64 > limit {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "File too large"));
    }
    Ok(data)
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64() != Some(0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

fn public_settings(config: &Path) -> Result<Vec<u8>, u16> {
    let data: Value = serde_json::from_slice(&read_small(config, MAX_JSON).map_err(|_| 503u16)?)
        .map_err(|_| 503u16)?;
    let object = data.as_object().ok_or(503u16)?;
    let stage = match object.get("stage") {
        Some(Value::Object(value)) => Some(value),
        Some(value) if truthy(value) => return Err(503),
        _ => None,
    };
    let value = |key| stage.and_then(|stage| stage.get(key));
    let cast = value("cast")
        .and_then(Value::as_str)
        .filter(|cast| matches!(*cast, "main" | "pet" | "both"))
        .unwrap_or("both");
    // Only a string is public announcement text; do not stringify nested private objects.
    let announcement: String = value("announcement")
        .and_then(Value::as_str)
        .unwrap_or(ANNOUNCEMENT)
        .chars()
        .take(120)
        .collect();
    let reactions = value("reactions").map(truthy).unwrap_or(true);
    serde_json::to_vec(&json!({"cast":cast,"announcement":announcement,"reactions":reactions}))
        .map_err(|_| 503)
}

fn decode_target(target: &str) -> Result<String, u16> {
    if target.len() > 8192 {
        return Err(414);
    }
    if !target.starts_with('/') || target.starts_with("//") || target.contains('#') {
        return Err(400);
    }
    let path = target.split('?').next().unwrap_or("").as_bytes();
    let mut decoded = Vec::with_capacity(path.len());
    let mut i = 0;
    while i < path.len() {
        let byte = if path[i] == b'%' {
            let high = path.get(i + 1).copied().and_then(hex).ok_or(400u16)?;
            let low = path.get(i + 2).copied().and_then(hex).ok_or(400u16)?;
            let byte = high * 16 + low;
            if byte == b'/' || byte == b'\\' {
                return Err(400);
            }
            i += 3;
            byte
        } else {
            let byte = path[i];
            i += 1;
            byte
        };
        if byte < 32 || byte == 127 || byte == b'\\' {
            return Err(400);
        }
        decoded.push(byte);
    }
    let path = String::from_utf8(decoded).map_err(|_| 400u16)?;
    if path.chars().any(char::is_control)
        || path.starts_with("//")
        || path.split('/').any(|part| matches!(part, "." | ".."))
    {
        return Err(400);
    }
    // The original Cubism loader appends '/' to a home directory already ending
    // in '/'. Match PurePosixPath for internal separators without accepting a
    // network-path prefix, encoded separators or dot segments.
    Ok(format!(
        "/{}",
        path.split('/')
            .filter(|part| !part.is_empty())
            .collect::<Vec<_>>()
            .join("/")
    ))
}

fn hex(value: u8) -> Option<u8> {
    match value {
        b'0'..=b'9' => Some(value - b'0'),
        b'a'..=b'f' => Some(value - b'a' + 10),
        b'A'..=b'F' => Some(value - b'A' + 10),
        _ => None,
    }
}

fn mime(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|extension| extension.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "html" | "htm" => "text/html; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "json" | "map" => "application/json; charset=utf-8",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "gif" => "image/gif",
        "svg" => "image/svg+xml",
        "ico" => "image/vnd.microsoft.icon",
        "woff" => "font/woff",
        "woff2" => "font/woff2",
        "ttf" => "font/ttf",
        "otf" => "font/otf",
        "wasm" => "application/wasm",
        "txt" | "md" => "text/plain; charset=utf-8",
        "mp3" => "audio/mpeg",
        "wav" => "audio/wav",
        "ogg" => "audio/ogg",
        "mp4" => "video/mp4",
        "webm" => "video/webm",
        _ => "application/octet-stream",
    }
}

fn label(status: u16) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        413 => "Content Too Large",
        414 => "URI Too Long",
        431 => "Request Header Fields Too Large",
        501 => "Not Implemented",
        503 => "Service Unavailable",
        _ => "Error",
    }
}

fn send_header(stream: &mut TcpStream, status: u16, length: u64, mime: &str) -> io::Result<()> {
    write!(
        stream,
        "HTTP/1.0 {status} {}\r\nContent-Type: {mime}\r\nContent-Length: {length}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        label(status)
    )
}

fn send_error(stream: &mut TcpStream, status: u16, head: bool) {
    let data = format!("{{\"code\":{status}}}");
    if send_header(
        stream,
        status,
        data.len() as u64,
        "application/json; charset=utf-8",
    )
    .is_ok()
        && !head
    {
        let _ = stream.write_all(data.as_bytes());
    }
}

fn read_request(stream: &mut TcpStream, deadline: Instant) -> Result<(String, String), u16> {
    let mut raw = Vec::with_capacity(4096);
    let mut chunk = [0u8; 4096];
    loop {
        let remaining = deadline
            .checked_duration_since(Instant::now())
            .filter(|time| !time.is_zero())
            .ok_or(408u16)?;
        stream
            .set_read_timeout(Some(remaining))
            .map_err(|_| 400u16)?;
        let scan_from = raw.len().saturating_sub(3);
        match stream.read(&mut chunk) {
            Ok(0) => return Err(400),
            Ok(size) => raw.extend_from_slice(&chunk[..size]),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error)
                if matches!(
                    error.kind(),
                    io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock
                ) =>
            {
                return Err(408);
            }
            Err(_) => return Err(400),
        }
        if let Some(end) = raw[scan_from..]
            .windows(4)
            .position(|part| part == b"\r\n\r\n")
            .map(|end| scan_from + end)
        {
            if end + 4 > MAX_HEADERS {
                return Err(431);
            }
            raw.truncate(end + 4);
            break;
        }
        if raw.len() >= MAX_HEADERS {
            return Err(431);
        }
    }
    let mut headers = [httparse::EMPTY_HEADER; 128];
    let mut request = httparse::Request::new(&mut headers);
    match request.parse(&raw) {
        Ok(httparse::Status::Complete(_)) => Ok((
            request.method.unwrap_or("").into(),
            request.path.unwrap_or("").into(),
        )),
        Err(httparse::Error::TooManyHeaders) => Err(431),
        _ => Err(400),
    }
}

fn handle(mut stream: TcpStream, renderer: &Renderer) {
    let _ = stream.set_write_timeout(Some(IO_TIMEOUT));
    let (method, target) = match read_request(&mut stream, Instant::now() + IO_TIMEOUT) {
        Ok(request) => request,
        Err(status) => return send_error(&mut stream, status, false),
    };
    if method != "GET" {
        return send_error(
            &mut stream,
            if method == "HEAD" { 405 } else { 501 },
            method == "HEAD",
        );
    }
    let resource = decode_target(&target).and_then(|path| renderer.resource(&path));
    match resource {
        Ok(Resource::Bytes(data, mime)) => {
            if send_header(&mut stream, 200, data.len() as u64, mime).is_ok() {
                let _ = stream.write_all(&data);
            }
        }
        Ok(Resource::File(file, length, mime)) => {
            if send_header(&mut stream, 200, length, mime).is_ok() {
                // Never allocate a full model/texture buffer, and never send beyond its declared size.
                let _ = io::copy(&mut file.take(length), &mut stream);
            }
        }
        Err(status) => send_error(&mut stream, status, false),
    }
}

struct Connection(Arc<AtomicUsize>);
impl Drop for Connection {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

pub fn serve(listener: TcpListener, renderer: Renderer) -> io::Result<()> {
    if !listener.local_addr()?.ip().is_loopback() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Renderer must bind loopback",
        ));
    }
    let renderer = Arc::new(renderer);
    let active = Arc::new(AtomicUsize::new(0));
    for incoming in listener.incoming() {
        let mut stream = match incoming {
            Ok(stream) => stream,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error),
        };
        if !stream.peer_addr()?.ip().is_loopback() {
            continue;
        }
        if active
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |count| {
                (count < MAX_CONNECTIONS).then_some(count + 1)
            })
            .is_err()
        {
            let _ = stream.set_write_timeout(Some(Duration::from_millis(100)));
            send_error(&mut stream, 503, false);
            continue;
        }
        let connection = Connection(active.clone());
        let renderer = renderer.clone();
        std::thread::Builder::new()
            .name("stage-asset".into())
            .spawn(move || {
                let _connection = connection;
                handle(stream, &renderer);
            })?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fixture {
        root: PathBuf,
    }
    impl Fixture {
        fn new() -> Self {
            static SEQ: AtomicUsize = AtomicUsize::new(0);
            let root = std::env::temp_dir().join(format!(
                "stage-assets-{}-{}",
                std::process::id(),
                SEQ.fetch_add(1, Ordering::Relaxed)
            ));
            std::fs::create_dir(&root).unwrap();
            std::fs::create_dir_all(root.join("Live2D/js")).unwrap();
            std::fs::write(root.join("Live2D/index.html"), b"<h1>stage</h1>").unwrap();
            std::fs::write(root.join("Live2D/js/鲸鱼.js"), b"window.loaded=true;").unwrap();
            std::fs::write(
                root.join("manifest.json"),
                serde_json::to_vec(
                    &json!({MAIN_MODEL:{"Version":3,"LocalControls":{}},PET_MODEL:{"Version":3}}),
                )
                .unwrap(),
            )
            .unwrap();
            std::fs::write(root.join("config.json"), serde_json::to_vec(&json!({"openai":{"api_key":"PRIVATE_CANARY"},"stage":{"cast":"pet","announcement":"欢迎鲸鱼","reactions":false,"private":"PRIVATE_STAGE"}})).unwrap()).unwrap();
            std::fs::write(root.join("mouth.json"), br#"{"peak":0.7,"speaker":"pet"}"#).unwrap();
            Self { root }
        }
        fn renderer(&self) -> Renderer {
            Renderer::new(
                self.root.clone(),
                self.root.join("manifest.json"),
                self.root.join("config.json"),
                self.root.join("mouth.json"),
            )
            .unwrap()
        }
        fn exchange(&self, raw: &[u8]) -> Vec<u8> {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
            client
                .set_read_timeout(Some(Duration::from_secs(3)))
                .unwrap();
            let renderer = self.renderer();
            let worker = std::thread::spawn(move || {
                handle(listener.accept().unwrap().0, &renderer);
            });
            client.write_all(raw).unwrap();
            let mut response = Vec::new();
            loop {
                if let Some(end) = response.windows(4).position(|part| part == b"\r\n\r\n") {
                    let header = String::from_utf8_lossy(&response[..end]);
                    let length: usize = header
                        .lines()
                        .find_map(|line| line.strip_prefix("Content-Length: "))
                        .unwrap()
                        .parse()
                        .unwrap();
                    let expected = end + 4 + if raw.starts_with(b"HEAD ") { 0 } else { length };
                    if response.len() >= expected {
                        assert_eq!(response.len(), expected);
                        break;
                    }
                }
                // A complete HTTP response does not require waiting for socket EOF.
                let mut chunk = [0u8; 4096];
                let size = client.read(&mut chunk).unwrap();
                assert!(size > 0, "Truncated HTTP response");
                response.extend_from_slice(&chunk[..size]);
            }
            worker.join().unwrap();
            response
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.root);
        }
    }
    fn data(resource: Resource) -> Vec<u8> {
        match resource {
            Resource::Bytes(bytes, _) => bytes.to_vec(),
            Resource::File(mut file, _, _) => {
                let mut bytes = Vec::new();
                file.read_to_end(&mut bytes).unwrap();
                bytes
            }
        }
    }

    #[test]
    fn uri_decoding_preserves_chinese_and_rejects_ambiguous_or_escaping_paths() {
        assert_eq!(
            decode_target("/Live2D/js/%E9%B2%B8%E9%B1%BC.js?v=1").unwrap(),
            "/Live2D/js/鲸鱼.js"
        );
        for bad in [
            "https://localhost/Live2D/index.html",
            "//host/Live2D/index.html",
            "/Live2D/../config.json",
            "/Live2D/%2e%2e/config.json",
            "/Live2D/./index.html",
            "/Live2D/a%2fb",
            "/Live2D/a%5Cb",
            "/Live2D/%00",
            "/Live2D/%zz",
            "/Live2D/%",
            "/Live2D/%ff",
            "/Live2D/a\\b",
            "/Live2D/index.html#x",
        ] {
            assert_eq!(decode_target(bad), Err(400), "{bad}");
        }
        assert_eq!(decode_target(&format!("/{}", "a".repeat(8192))), Err(414));
    }

    #[test]
    fn original_cubism_double_separator_model_urls_match_existing_profiles() {
        let fixture = Fixture::new();
        let renderer = fixture.renderer();
        for (url, expected) in [
            (
                "/Live2D/live2d-model/DeepSeekChan//%E5%A4%A7%E8%82%A5%E9%B1%BC.model3.json",
                MAIN_MODEL,
            ),
            (
                "/Live2D/live2d-model/DSWhale//DSWhale.model3.json",
                PET_MODEL,
            ),
        ] {
            assert_eq!(decode_target(url).unwrap(), expected);
            assert_eq!(
                data(renderer.resource(&decode_target(url).unwrap()).unwrap()),
                data(renderer.resource(expected).unwrap())
            );
        }
        assert_eq!(decode_target("/Live2D//../config.json"), Err(400));
        assert_eq!(decode_target("//Live2D/index.html"), Err(400));
    }

    #[test]
    fn settings_project_only_public_fields_and_bound_unicode_announcements() {
        let fixture = Fixture::new();
        let renderer = fixture.renderer();
        let value: Value = serde_json::from_slice(&data(
            renderer.resource("/Live2D/stage-settings.json").unwrap(),
        ))
        .unwrap();
        assert_eq!(
            value,
            json!({"cast":"pet","announcement":"欢迎鲸鱼","reactions":false})
        );
        assert!(!value.to_string().contains("PRIVATE"));
        std::fs::write(
            fixture.root.join("config.json"),
            serde_json::to_vec(
                &json!({"stage":{"cast":"../../secret","announcement":"鲸".repeat(150)}}),
            )
            .unwrap(),
        )
        .unwrap();
        let value: Value =
            serde_json::from_slice(&public_settings(&fixture.root.join("config.json")).unwrap())
                .unwrap();
        assert_eq!(value["cast"], "both");
        assert_eq!(value["announcement"].as_str().unwrap().chars().count(), 120);
        assert_eq!(value["reactions"], true);
    }

    #[test]
    fn nested_announcement_objects_do_not_become_public_config_dumps() {
        let fixture = Fixture::new();
        std::fs::write(
            fixture.root.join("config.json"),
            br#"{"stage":{"announcement":{"api_key":"PRIVATE"}}}"#,
        )
        .unwrap();
        let value: Value =
            serde_json::from_slice(&public_settings(&fixture.root.join("config.json")).unwrap())
                .unwrap();
        assert_eq!(value["announcement"], ANNOUNCEMENT);
        assert!(!value.to_string().contains("PRIVATE"));
    }

    #[test]
    fn static_files_virtual_models_and_mouth_keep_their_existing_urls() {
        let fixture = Fixture::new();
        let renderer = fixture.renderer();
        assert_eq!(
            data(renderer.resource("/Live2D/index.html").unwrap()),
            b"<h1>stage</h1>"
        );
        assert_eq!(
            data(
                renderer
                    .resource(&decode_target("/Live2D/js/%E9%B2%B8%E9%B1%BC.js").unwrap())
                    .unwrap()
            ),
            b"window.loaded=true;"
        );
        let profile: Value =
            serde_json::from_slice(&data(renderer.resource(MAIN_MODEL).unwrap())).unwrap();
        assert_eq!(profile["Version"], 3);
        assert!(profile.get("LocalControls").is_some());
        assert_eq!(
            data(renderer.resource("/out/songroom/mouth.json").unwrap()),
            br#"{"peak":0.7,"speaker":"pet"}"#
        );
        for path in [
            "/",
            "/Live2D/",
            "/Live2D",
            "/config.json",
            "/manifest.json",
            "/out/other.json",
            "/Live2D/missing",
        ] {
            assert!(matches!(renderer.resource(path), Err(404)), "{path}");
        }
    }

    #[test]
    fn model_manifests_may_omit_models_but_not_add_arbitrary_urls_or_scalar_profiles() {
        let fixture = Fixture::new();
        for valid in [json!({}), json!({PET_MODEL:{"Version":3}})] {
            std::fs::write(fixture.root.join("manifest.json"), valid.to_string()).unwrap();
            assert!(matches!(fixture.renderer().resource(MAIN_MODEL), Err(404)));
        }
        for invalid in [
            json!([]),
            json!({"/config.json":{}}),
            json!({MAIN_MODEL:"bad"}),
        ] {
            std::fs::write(fixture.root.join("manifest.json"), invalid.to_string()).unwrap();
            assert!(
                Renderer::new(
                    fixture.root.clone(),
                    fixture.root.join("manifest.json"),
                    fixture.root.join("config.json"),
                    fixture.root.join("mouth.json")
                )
                .is_err()
            );
        }
        std::fs::write(fixture.root.join("manifest.json"), b"{").unwrap();
        assert!(
            Renderer::new(
                fixture.root.clone(),
                fixture.root.join("manifest.json"),
                fixture.root.join("config.json"),
                fixture.root.join("mouth.json")
            )
            .is_err()
        );
    }

    #[test]
    fn asset_and_mouth_size_limits_are_checked_before_sending() {
        let fixture = Fixture::new();
        let renderer = fixture.renderer();
        File::create(fixture.root.join("Live2D/large.bin"))
            .unwrap()
            .set_len(MAX_ASSET + 1)
            .unwrap();
        assert!(matches!(renderer.resource("/Live2D/large.bin"), Err(413)));
        std::fs::write(
            fixture.root.join("mouth.json"),
            vec![b' '; MAX_MOUTH as usize + 1],
        )
        .unwrap();
        assert!(matches!(
            renderer.resource("/out/songroom/mouth.json"),
            Err(404)
        ));
    }

    #[cfg(unix)]
    #[test]
    fn symlinks_must_stay_inside_assets_and_mouth_itself_must_not_be_a_symlink() {
        use std::os::unix::fs::symlink;
        let fixture = Fixture::new();
        let renderer = fixture.renderer();
        symlink(
            fixture.root.join("config.json"),
            fixture.root.join("Live2D/escape.json"),
        )
        .unwrap();
        symlink(
            fixture.root.join("Live2D/index.html"),
            fixture.root.join("Live2D/alias.html"),
        )
        .unwrap();
        assert!(matches!(renderer.resource("/Live2D/escape.json"), Err(404)));
        assert_eq!(
            data(renderer.resource("/Live2D/alias.html").unwrap()),
            b"<h1>stage</h1>"
        );
        std::fs::remove_file(fixture.root.join("mouth.json")).unwrap();
        symlink(
            fixture.root.join("config.json"),
            fixture.root.join("mouth.json"),
        )
        .unwrap();
        assert!(matches!(
            renderer.resource("/out/songroom/mouth.json"),
            Err(404)
        ));
    }

    #[test]
    fn http_serves_mime_no_store_and_rejects_head_post_and_bad_urls() {
        let fixture = Fixture::new();
        let reply = fixture.exchange(b"GET /Live2D/index.html HTTP/1.1\r\nHost: localhost\r\n\r\n");
        let reply = String::from_utf8(reply).unwrap();
        assert!(reply.starts_with("HTTP/1.0 200 OK\r\n"));
        assert!(reply.contains("Content-Type: text/html; charset=utf-8\r\n"));
        assert!(reply.contains("Cache-Control: no-store\r\n"));
        assert!(reply.ends_with("<h1>stage</h1>"));
        for (method, status) in [("HEAD", 405), ("POST", 501)] {
            let reply = fixture.exchange(
                format!("{method} /Live2D/index.html HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    .as_bytes(),
            );
            let reply = String::from_utf8(reply).unwrap();
            assert!(reply.starts_with(&format!("HTTP/1.0 {status} ")));
            if method == "HEAD" {
                assert!(reply.ends_with("\r\n\r\n"));
            }
        }
        let reply =
            fixture.exchange(b"GET /Live2D/%2e%2e/config.json HTTP/1.1\r\nHost: localhost\r\n\r\n");
        assert!(reply.starts_with(b"HTTP/1.0 400 "));
    }

    #[test]
    fn request_headers_have_a_size_limit_and_an_absolute_deadline() {
        for extra in [0, 1] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
            let mut stream = listener.accept().unwrap().0;
            let mut request = b"GET /Live2D/index.html HTTP/1.1\r\nX-Large: ".to_vec();
            request.resize(MAX_HEADERS + extra - 4, b'a');
            request.extend(b"\r\n\r\n");
            client.write_all(&request).unwrap();
            let result = read_request(&mut stream, Instant::now() + IO_TIMEOUT);
            // At the byte limit a complete header is accepted; one byte over is
            // rejected without requiring the remaining TCP input to be consumed.
            // Closing with unread input may reset TCP before an HTTP error arrives.
            if extra == 0 {
                assert_eq!(result, Ok(("GET".into(), "/Live2D/index.html".into())));
            } else {
                assert_eq!(result, Err(431));
            }
        }
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let _client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        assert_eq!(read_request(&mut stream, Instant::now()), Err(408));
    }

    #[test]
    fn completely_read_header_count_overflow_returns_an_http_431_response() {
        let fixture = Fixture::new();
        let mut request = b"GET /Live2D/index.html HTTP/1.1\r\n".to_vec();
        for _ in 0..129 {
            request.extend(b"X: a\r\n");
        }
        request.extend(b"\r\n");
        // This request is read in full, so there is no unread-input TCP reset.
        let response = fixture.exchange(&request);
        assert!(response.starts_with(b"HTTP/1.0 431 "));
        assert!(response.ends_with(br#"{"code":431}"#));
    }

    #[test]
    fn renderer_refuses_a_listener_bound_to_all_interfaces() {
        let fixture = Fixture::new();
        let listener = TcpListener::bind("0.0.0.0:0").unwrap();
        assert_eq!(
            serve(listener, fixture.renderer()).unwrap_err().kind(),
            io::ErrorKind::InvalidInput
        );
    }

    #[test]
    fn partial_header_writes_cannot_restart_the_absolute_deadline() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        let writer = std::thread::spawn(move || {
            for _ in 0..8 {
                std::thread::sleep(Duration::from_millis(20));
                if client.write_all(b"G").is_err() {
                    break;
                }
            }
        });
        assert_eq!(
            read_request(&mut stream, Instant::now() + Duration::from_millis(80)),
            Err(408)
        );
        drop(stream);
        writer.join().unwrap();
    }
}
