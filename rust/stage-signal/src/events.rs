//! Existing SQLite runtime log sink; HTTP and stdout remain owned by the server.
use rusqlite::{Connection, OpenFlags, params};
use serde_json::{Value, json};
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const PROFILE_LIMIT: u64 = 4 * 1024 * 1024;

pub struct EventSink {
    connection: Option<Mutex<Connection>>,
}

impl EventSink {
    pub fn new(profile: &Path) -> Result<Self, String> {
        let file = File::open(profile).map_err(|_| "stage log profile unavailable")?;
        if !file
            .metadata()
            .map_err(|_| "stage log profile unavailable")?
            .is_file()
        {
            return Err("invalid stage log profile".into());
        }
        let mut raw = Vec::new();
        file.take(PROFILE_LIMIT + 1)
            .read_to_end(&mut raw)
            .map_err(|_| "stage log profile unreadable")?;
        if raw.len() as u64 > PROFILE_LIMIT {
            return Err("stage log profile too large".into());
        }
        let config: Value =
            serde_json::from_slice(&raw).map_err(|_| "invalid stage log profile")?;
        if !config.is_object() {
            return Err("invalid stage log profile".into());
        }
        if config
            .get("runtime_storage")
            .and_then(|value| value.get("enabled"))
            .and_then(Value::as_bool)
            != Some(true)
        {
            return Ok(Self { connection: None });
        }
        let path = config
            .get("database")
            .and_then(|value| value.get("path"))
            .and_then(Value::as_str)
            .filter(|value| !value.trim().is_empty())
            .ok_or("stage log database not configured")?;
        // Relative paths retain the original launcher's project-root cwd semantics.
        let path = Path::new(path);
        if !fs::symlink_metadata(path)
            .map_err(|_| "stage log database unavailable")?
            .is_file()
        {
            return Err("stage log database must be a regular file".into());
        }
        let connection = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )
        .map_err(|_| "stage log database cannot be opened")?;
        connection
            .busy_timeout(Duration::from_millis(500))
            .map_err(|_| "stage log database unavailable")?;
        let kind: String = connection
            .query_row(
                "SELECT type FROM sqlite_schema WHERE name='runtime_records'",
                [],
                |row| row.get(0),
            )
            .map_err(|_| "stage log schema unavailable")?;
        if kind != "table" {
            return Err("stage log schema unavailable".into());
        }
        connection
            .prepare("SELECT kind,created_at,message,data FROM runtime_records LIMIT 0")
            .map_err(|_| "stage log schema incompatible")?;
        let integrity: String = connection
            .query_row("PRAGMA quick_check(1)", [], |row| row.get(0))
            .map_err(|_| "stage log database invalid")?;
        if integrity != "ok" {
            return Err("stage log database invalid".into());
        }
        Ok(Self {
            connection: Some(Mutex::new(connection)),
        })
    }

    pub fn persist(&self, event: &Value) -> Result<(), String> {
        let Some(connection) = self.connection.as_ref() else {
            return Ok(());
        };
        let Some(event) = log_event(event)? else {
            return Ok(());
        };
        let message = serde_json::to_string(&event).map_err(|_| "stage log event invalid")?;
        let created_at = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64();
        let connection = connection
            .lock()
            .map_err(|_| "stage log writer unavailable")?;
        connection.execute("INSERT INTO runtime_records(kind,created_at,message,data) VALUES ('log',?1,?2,'null')",
            params![created_at, message]).map_err(|_| "stage log write failed")?;
        Ok(())
    }
}

fn text<'a>(event: &'a Value, key: &str, limit: usize) -> Result<&'a str, String> {
    event
        .get(key)
        .and_then(Value::as_str)
        .filter(|text| text.chars().count() <= limit)
        .ok_or_else(|| "stage log event invalid".into())
}

fn sequence(event: &Value, key: &str) -> Result<u64, String> {
    event
        .get(key)
        .and_then(Value::as_u64)
        .ok_or_else(|| "stage log event invalid".into())
}

fn timestamp(event: &Value) -> Result<f64, String> {
    event
        .get("at")
        .and_then(Value::as_f64)
        .filter(|value| value.is_finite() && *value >= 0.0)
        .ok_or_else(|| "stage log event invalid".into())
}

fn actor<'a>(event: &'a Value, key: &str, both: bool) -> Result<&'a str, String> {
    let value = text(event, key, 4)?;
    if matches!(value, "main" | "pet") || (both && value == "both") {
        Ok(value)
    } else {
        Err("stage log event invalid".into())
    }
}

fn log_event(event: &Value) -> Result<Option<Value>, String> {
    // Rebuild only the legacy durable fields; extra configuration/tool data is discarded.
    let value = match event.get("event").and_then(Value::as_str) {
        Some("CAPTION_RECEIVED") => json!({"event":"CAPTION_RECEIVED",
            "id":sequence(event,"id")?, "text":text(event,"text",1000)?,
            "at":timestamp(event)?, "speaker":actor(event,"speaker",false)?}),
        Some("THINKING") => json!({"event":"THINKING",
            "on":event.get("on").and_then(Value::as_bool).ok_or("stage log event invalid")?}),
        Some("EFFECT") => json!({"event":"EFFECT", "name":text(event,"name",96)?,
            "seq":sequence(event,"seq")?, "at":timestamp(event)?, "actor":actor(event,"actor",true)?}),
        Some("CAPTION_PRINTER_READY" | "RENDERER_READY" | "STAGE_INTERACTION") => return Ok(None),
        _ => return Err("unsupported stage log event".into()),
    };
    Ok(Some(value))
}
