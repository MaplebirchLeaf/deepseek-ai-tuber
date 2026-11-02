#[path = "../src/events.rs"]
mod events;

use events::EventSink;
use rusqlite::Connection;
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!(
            "stage-events-{}-{stamp}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }

    fn database(&self) -> PathBuf {
        let path = self.0.join("events.db");
        Connection::open(&path)
            .unwrap()
            .execute_batch(
                "CREATE TABLE runtime_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
            created_at REAL NOT NULL, message TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE conversation_turns (id INTEGER PRIMARY KEY, answer TEXT NOT NULL);
            INSERT INTO conversation_turns VALUES (1, 'synthetic preserved answer');",
            )
            .unwrap();
        path
    }

    fn profile(&self, database: &Path, enabled: Value) -> PathBuf {
        let path = self.0.join("profile.json");
        fs::write(
            &path,
            serde_json::to_vec(&json!({
            "runtime_storage":{"enabled":enabled}, "database":{"path":database},
            "api_key":"SYNTHETIC_SECRET_NOT_FOR_LOGS"}))
            .unwrap(),
        )
        .unwrap();
        path
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn records(path: &Path) -> Vec<(String, f64, String, String)> {
    let connection = Connection::open(path).unwrap();
    let mut statement = connection
        .prepare("SELECT kind,created_at,message,data FROM runtime_records ORDER BY id")
        .unwrap();
    statement
        .query_map([], |row| {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
        })
        .unwrap()
        .map(Result::unwrap)
        .collect()
}

#[test]
fn unicode_and_sql_punctuation_use_the_existing_log_row_contract() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    let text = "中文♪🐋 '); DROP TABLE conversation_turns; --";
    sink.persist(
        &json!({"event":"CAPTION_RECEIVED","id":7,"text":text,"at":12.5,"speaker":"pet",
        "api_key":"MUST_BE_DROPPED"}),
    )
    .unwrap();
    let rows = records(&database);
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].0, "log");
    assert!(rows[0].1 > 0.0);
    assert!(rows[0].2.contains("中文♪🐋"));
    assert!(!rows[0].2.contains("api_key"));
    assert_eq!(rows[0].3, "null");
    assert_eq!(
        serde_json::from_str::<Value>(&rows[0].2).unwrap(),
        json!({"event":"CAPTION_RECEIVED","id":7,"text":text,"at":12.5,"speaker":"pet"})
    );
    let answer: String = Connection::open(database)
        .unwrap()
        .query_row(
            "SELECT answer FROM conversation_turns WHERE id=1",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(answer, "synthetic preserved answer");
}

#[test]
fn thinking_uses_only_the_legacy_on_field_and_effect_uses_fixed_fields() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    sink.persist(&json!({"event":"THINKING","on":true,"actor":"pet","at":42,
        "configuration":{"secret":"not a log"}}))
        .unwrap();
    sink.persist(
        &json!({"event":"EFFECT","name":"live2d:reset","seq":3,"at":12.5,
        "actor":"both","tool_result":"not a log"}),
    )
    .unwrap();
    let rows = records(&database);
    assert_eq!(
        serde_json::from_str::<Value>(&rows[0].2).unwrap(),
        json!({"event":"THINKING","on":true})
    );
    assert_eq!(
        serde_json::from_str::<Value>(&rows[1].2).unwrap(),
        json!({"event":"EFFECT","name":"live2d:reset","seq":3,"at":12.5,"actor":"both"})
    );
}

#[test]
fn ready_and_interaction_events_never_enter_the_log_table() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    sink.persist(&json!({"event":"CAPTION_PRINTER_READY","port":5500}))
        .unwrap();
    sink.persist(&json!({"event":"RENDERER_READY","port":12345}))
        .unwrap();
    sink.persist(&json!({"event":"STAGE_INTERACTION","item":{"text":"not a durable log"}}))
        .unwrap();
    assert!(records(&database).is_empty());
}

#[test]
fn disabled_or_non_boolean_enabled_never_opens_or_creates_a_database() {
    let fixture = Fixture::new();
    let database = fixture.0.join("missing-parent/missing.db");
    for enabled in [json!(false), json!(null), json!("true"), json!(1)] {
        let sink = EventSink::new(&fixture.profile(&database, enabled)).unwrap();
        sink.persist(&json!({"event":"THINKING","on":true}))
            .unwrap();
        assert!(!database.exists());
        assert!(!database.parent().unwrap().exists());
    }
}

#[test]
fn missing_database_is_rejected_without_creating_it() {
    let fixture = Fixture::new();
    let database = fixture.0.join("absent.db");
    assert!(EventSink::new(&fixture.profile(&database, json!(true))).is_err());
    assert!(!database.exists());
}

#[test]
fn invalid_database_and_missing_schema_are_rejected_without_changing_bytes() {
    for content in [b"not a SQLite database".as_slice(), b"".as_slice()] {
        let fixture = Fixture::new();
        let database = fixture.0.join("invalid.db");
        fs::write(&database, content).unwrap();
        assert!(EventSink::new(&fixture.profile(&database, json!(true))).is_err());
        assert_eq!(fs::read(&database).unwrap(), content);
    }
    let fixture = Fixture::new();
    let database = fixture.0.join("wrong-schema.db");
    Connection::open(&database)
        .unwrap()
        .execute_batch("CREATE TABLE preserved (id INTEGER)")
        .unwrap();
    let before = fs::read(&database).unwrap();
    assert!(EventSink::new(&fixture.profile(&database, json!(true))).is_err());
    assert_eq!(fs::read(database).unwrap(), before);
}

#[test]
fn initialization_does_not_replace_or_alter_an_existing_database() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let before = fs::read(&database).unwrap();
    let _sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    assert_eq!(fs::read(&database).unwrap(), before);
    assert!(records(&database).is_empty());
}

#[test]
fn unknown_and_malformed_events_are_rejected_without_logging_their_payload() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    for event in [
        json!({"event":"PRIVATE_CONFIG","api_key":"NEVER_PRINT_THIS"}),
        json!({"event":"THINKING","on":"true"}),
        json!({"event":"CAPTION_RECEIVED","id":1,"text":"caption","at":1,"speaker":"unknown"}),
        json!({"event":"EFFECT","name":"clap","seq":-1,"at":1,"actor":"both"}),
    ] {
        let error = sink.persist(&event).unwrap_err();
        assert!(!error.contains("NEVER_PRINT_THIS"));
    }
    assert!(records(&database).is_empty());
}

#[test]
fn a_failed_insert_returns_a_generic_error_and_later_writes_still_work() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    let connection = Connection::open(&database).unwrap();
    connection
        .execute_batch(
            "CREATE TRIGGER reject_log BEFORE INSERT ON runtime_records
        BEGIN SELECT RAISE(ABORT, 'SYNTHETIC_PRIVATE_DATABASE_DETAIL'); END",
        )
        .unwrap();
    let error = sink
        .persist(&json!({"event":"THINKING","on":true}))
        .unwrap_err();
    assert!(!error.contains("SYNTHETIC_PRIVATE_DATABASE_DETAIL"));
    connection.execute_batch("DROP TRIGGER reject_log").unwrap();
    sink.persist(&json!({"event":"THINKING","on":false}))
        .unwrap();
    assert_eq!(records(&database).len(), 1);
}

#[test]
fn concurrent_sink_calls_preserve_each_accepted_event() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = Arc::new(EventSink::new(&fixture.profile(&database, json!(true))).unwrap());
    let workers: Vec<_> = (0..12)
        .map(|_| {
            let sink = Arc::clone(&sink);
            std::thread::spawn(move || {
                sink.persist(&json!({"event":"THINKING","on":true}))
                    .unwrap()
            })
        })
        .collect();
    for worker in workers {
        worker.join().unwrap();
    }
    assert_eq!(records(&database).len(), 12);
}

#[test]
fn busy_database_has_a_bounded_wait_and_keeps_existing_rows() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let sink = EventSink::new(&fixture.profile(&database, json!(true))).unwrap();
    let connection = Connection::open(&database).unwrap();
    connection.execute_batch("BEGIN IMMEDIATE").unwrap();
    let start = Instant::now();
    assert!(
        sink.persist(&json!({"event":"THINKING","on":true}))
            .is_err()
    );
    assert!(start.elapsed().as_secs_f64() < 3.0);
    connection.execute_batch("ROLLBACK").unwrap();
    assert!(records(&database).is_empty());
}

#[cfg(unix)]
#[test]
fn a_database_symlink_is_rejected_without_touching_the_target() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let link = fixture.0.join("linked.db");
    std::os::unix::fs::symlink(&database, &link).unwrap();
    assert!(EventSink::new(&fixture.profile(&link, json!(true))).is_err());
    assert!(records(&database).is_empty());
}
