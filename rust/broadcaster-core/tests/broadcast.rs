//! Synthetic SQLite only. No production profile/database or platform/provider I/O.
use deepseek_broadcaster_core::{
    broadcast::{BroadcastStore, InteractionKind, ManualEvent, install_schema},
    guard::Policy,
    memory::{MemoryScope, MemoryStore},
};
use rusqlite::{Connection, params};
use serde_json::json;
use std::{
    fs,
    os::unix::fs::symlink,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};
static NEXT: AtomicU64 = AtomicU64::new(0);
struct Fixture {
    root: PathBuf,
    path: PathBuf,
}
impl Fixture {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "broadcast-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let path = root.join("events.db");
        Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY,character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);
            INSERT INTO conversation_turns VALUES(1,'main','qq','synthetic','private fixture question','private fixture answer',2.5);
            CREATE TABLE gift(legacy TEXT); INSERT INTO gift VALUES('untouched'); PRAGMA user_version=71;").unwrap();
        Self { root, path }
    }
    fn store(&self) -> BroadcastStore {
        install_schema(&self.path).unwrap();
        BroadcastStore::open_existing(&self.path).unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn event(id: &str, kind: InteractionKind, quantity: u32) -> ManualEvent<'_> {
    ManualEvent {
        event_id: id,
        kind,
        quantity,
        username: "模拟观众",
        text: "合成互动",
    }
}

#[test]
fn explicit_idempotent_migration_preserves_original_schema_rows_and_version() {
    let f = Fixture::new();
    let db = Connection::open(&f.path).unwrap();
    let before: String = db
        .query_row(
            "SELECT sql FROM sqlite_schema WHERE name='conversation_turns'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert!(BroadcastStore::open_existing(&f.path).is_err());
    install_schema(&f.path).unwrap();
    install_schema(&f.path).unwrap();
    assert_eq!(
        before,
        db.query_row::<String, _, _>(
            "SELECT sql FROM sqlite_schema WHERE name='conversation_turns'",
            [],
            |r| r.get(0)
        )
        .unwrap()
    );
    assert_eq!(
        db.query_row("SELECT legacy FROM gift", [], |r| r.get::<_, String>(0))
            .unwrap(),
        "untouched"
    );
    assert_eq!(
        db.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        71
    );
    assert_eq!(
        db.query_row(
            "SELECT answer FROM conversation_turns WHERE id=1",
            [],
            |r| r.get::<_, String>(0)
        )
        .unwrap(),
        "private fixture answer"
    );
}

#[test]
fn missing_database_symlink_directory_or_wrong_source_schema_never_creates_a_database() {
    let f = Fixture::new();
    let missing = f.root.join("missing.db");
    assert!(install_schema(&missing).is_err());
    assert!(!missing.exists());
    let link = f.root.join("link.db");
    symlink(&f.path, &link).unwrap();
    assert!(install_schema(&link).is_err());
    assert!(install_schema(&f.root).is_err());
    let wrong = f.root.join("wrong.db");
    Connection::open(&wrong)
        .unwrap()
        .execute_batch("CREATE TABLE preserved(value TEXT)")
        .unwrap();
    assert!(install_schema(&wrong).is_err());
    let db = Connection::open(wrong).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name='broadcast_events'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
}

#[test]
fn duplicate_source_id_is_immutable_and_survives_reopening() {
    let f = Fixture::new();
    let mut store = f.store();
    assert!(
        store
            .record_manual(event("one", InteractionKind::Gift, 3), 0)
            .unwrap()
    );
    assert!(
        !store
            .record_manual(event("one", InteractionKind::Gift, 100), 90000)
            .unwrap()
    );
    drop(store);
    let store = BroadcastStore::open_existing(&f.path).unwrap();
    let status = store.status(0).unwrap();
    assert_eq!(status["simulation"]["fish_food"], 0);
    assert_eq!(status["simulation"]["unpriced_gifts"], 3);
    assert_eq!(
        status["today"],
        json!({"fish_food":0,"entries":0,"unpriced_gifts":0})
    );
    assert!(!status.to_string().contains("private fixture"));
    assert_eq!(store.status(90000).unwrap()["simulation"]["fish_food"], 0);
}

#[test]
fn shanghai_midnight_changes_both_totals_without_reclassifying_simulated_events() {
    let f = Fixture::new();
    let mut store = f.store();
    // 1970-01-01 15:59:59 UTC and 16:00:00 UTC bracket Shanghai midnight.
    store
        .record_manual(event("before", InteractionKind::Gift, 2), 57599)
        .unwrap();
    store
        .record_manual(event("after", InteractionKind::Entrance, 1), 57600)
        .unwrap();
    let first = store.status(57599).unwrap();
    assert_eq!(first["date"], "1970-01-01");
    assert_eq!(
        first["simulation"],
        json!({"fish_food":0,"entries":0,"unpriced_gifts":2})
    );
    let second = store.status(57600).unwrap();
    assert_eq!(second["date"], "1970-01-02");
    assert_eq!(
        second["simulation"],
        json!({"fish_food":0,"entries":1,"unpriced_gifts":0})
    );
    assert_eq!(second["timezone"], "Asia/Shanghai");
    assert_eq!(second["connection"], "disconnected");
    assert_eq!(second["recent"].as_array().unwrap().len(), 1);
}

#[test]
fn future_trusted_source_and_manual_ids_aggregate_in_separate_buckets() {
    let f = Fixture::new();
    let mut store = f.store();
    store
        .record_manual(event("shared-id", InteractionKind::Gift, 3), 0)
        .unwrap();
    let db = Connection::open(&f.path).unwrap();
    // A synthetic future-adapter row, not an exposed real-event ingestion API.
    db.execute("INSERT INTO broadcast_events(source,event_id,kind,occurred_at,day_key,username,text,quantity,points,simulated) VALUES('fixture-platform','shared-id','gift',0,'1970-01-01','synthetic','synthetic',8,8,0)",[]).unwrap();
    assert!(db.execute("INSERT INTO broadcast_events(source,event_id,kind,occurred_at,day_key,username,text,quantity,points,simulated) VALUES('manual','forged','gift',0,'1970-01-01','synthetic','synthetic',8,8,0)",[]).is_err());
    let status = store.status(0).unwrap();
    assert_eq!(status["today"]["fish_food"], 0);
    assert_eq!(status["today"]["unpriced_gifts"], 8);
    assert_eq!(status["simulation"]["fish_food"], 0);
    assert_eq!(status["simulation"]["unpriced_gifts"], 3);
    assert_eq!(status["connection"], "disconnected");
}

#[test]
fn invalid_input_and_impossible_clock_do_not_mutate_statistics() {
    let f = Fixture::new();
    let mut store = f.store();
    for quantity in [0, 10001] {
        assert!(
            store
                .record_manual(event("bad", InteractionKind::Gift, quantity), 0)
                .is_err()
        );
    }
    assert!(
        store
            .record_manual(event("bad", InteractionKind::Entrance, 2), 0)
            .is_err()
    );
    for id in ["", "\n", &"a".repeat(129)] {
        assert!(
            store
                .record_manual(event(id, InteractionKind::Gift, 1), 0)
                .is_err()
        );
    }
    assert!(
        store
            .record_manual(event("clock", InteractionKind::Gift, 1), u64::MAX)
            .is_err()
    );
    assert_eq!(store.status(0).unwrap()["recent"], json!([]));
}

#[test]
fn bounded_recent_receipts_do_not_fabricate_completed_actions_or_leak_ids() {
    let f = Fixture::new();
    let mut store = f.store();
    for i in 0..10 {
        store
            .record_manual(
                event(
                    &format!("hidden-internal-id-{i}"),
                    InteractionKind::Comment,
                    1,
                ),
                i,
            )
            .unwrap();
    }
    let status = store.status(10).unwrap();
    let recent = status["recent"].as_array().unwrap();
    assert_eq!(recent.len(), 5);
    assert_eq!(recent[0]["id"], 10);
    assert_eq!(recent[0]["at"], 9);
    assert_eq!(store.status(10).unwrap()["recent"][0]["id"], 10);
    assert!(
        recent
            .iter()
            .all(|r| r["status"] == "received" && r["simulated"] == true)
    );
    assert!(!status.to_string().contains("hidden-internal-id"));
    assert!(!status.to_string().contains("completed"));
    assert!(
        status["rules"]
            .as_array()
            .unwrap()
            .iter()
            .all(|rule| rule["enabled"] == true)
    );
}

#[test]
fn partial_or_tampered_schema_is_rejected_without_changing_original_memory() {
    let f = Fixture::new();
    let db = Connection::open(&f.path).unwrap();
    db.execute_batch("CREATE TABLE broadcast_events(wrong TEXT)")
        .unwrap();
    assert!(install_schema(&f.path).is_err());
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name='broadcast_events_day'",
            [],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        0
    );
    db.execute_batch("DROP TABLE broadcast_events").unwrap();
    let mut store = f.store();
    db.execute_batch("DROP INDEX broadcast_events_day; CREATE INDEX broadcast_events_day ON broadcast_events(username)").unwrap();
    assert!(
        store
            .record_manual(event("bad", InteractionKind::Gift, 1), 0)
            .is_err()
    );
    assert!(store.status(0).is_err());
    let mut memory = MemoryStore::open(&f.path).unwrap();
    memory
        .save_turn(
            &MemoryScope::new("main", "live", "synthetic").unwrap(),
            "safe question",
            "safe answer",
        )
        .unwrap();
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        2
    );
}

#[test]
fn shared_event_id_is_exact_case_sensitive_and_sql_metacharacters_are_data() {
    let f = Fixture::new();
    let mut store = f.store();
    for id in ["One", "one", "x'); DROP TABLE conversation_turns; --"] {
        store
            .record_manual(event(id, InteractionKind::Gift, 1), 0)
            .unwrap();
    }
    assert_eq!(store.status(0).unwrap()["simulation"]["fish_food"], 0);
    assert_eq!(store.status(0).unwrap()["simulation"]["unpriced_gifts"], 3);
    let db = Connection::open(&f.path).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT COUNT(*) FROM conversation_turns WHERE session_id=?1",
            params!["synthetic"],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
}

fn context_policy() -> Policy {
    Policy::from_json(
        &json!({"schema_version":1,"private_terms":["PRIVATE_CANARY"],"blocked_terms":["BLOCKED_CANARY"],"allowed_terms":[]}),
        None,
    )
}

fn context_row(db: &Connection, row: (&str, &str, u64, &str, &str, bool, &str)) {
    let (id, source, at, name, text, simulated, kind) = row;
    db.execute("INSERT INTO broadcast_events(source,event_id,kind,occurred_at,day_key,username,text,quantity,points,simulated) VALUES(?1,?2,?3,?4,'1970-01-01',?5,?6,1,0,?7)", params![source,id,kind,at as i64,name,text,simulated]).unwrap();
}

#[test]
fn autonomous_received_context_expires_at_45_seconds_while_direct_replies_keep_600() {
    let f = Fixture::new();
    let store = f.store();
    let db = Connection::open(&f.path).unwrap();
    let room = "a".repeat(64);
    context_row(
        &db,
        (
            "only",
            &format!("official_companion:{room}"),
            1000,
            "合成观众",
            "一次已收到的旧留言",
            false,
            "comment",
        ),
    );
    let policy = context_policy();
    assert_eq!(
        store
            .recent_autonomous_comments(&room, 1044, &policy)
            .unwrap()
            .len(),
        1
    );
    assert!(
        store
            .recent_autonomous_comments(&room, 1045, &policy)
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        store.recent_comments(&room, 1045, &policy).unwrap().len(),
        1
    );
    assert_eq!(
        store.recent_comments(&room, 1599, &policy).unwrap().len(),
        1
    );
    assert!(
        store
            .recent_comments(&room, 1600, &policy)
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM broadcast_events", [], |row| row
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |row| row
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
}

#[test]
fn autonomous_context_keeps_public_room_policy_time_and_capacity_bounds() {
    let f = Fixture::new();
    let store = f.store();
    let db = Connection::open(&f.path).unwrap();
    let room = "a".repeat(64);
    let source = format!("official_companion:{room}");
    context_row(
        &db,
        (
            "old",
            &source,
            955,
            "合成观众",
            "过期留言",
            false,
            "comment",
        ),
    );
    for index in 0..6 {
        context_row(
            &db,
            (
                &format!("valid-{index}"),
                &source,
                990 + index,
                "合成观众",
                &format!("有效留言{index}"),
                false,
                "comment",
            ),
        );
    }
    for (id, at, name, text, simulated, kind) in [
        ("future", 1001, "合成观众", "未来留言", false, "comment"),
        ("simulated", 999, "合成观众", "模拟留言", true, "comment"),
        (
            "private-name",
            999,
            "PRIVATE_CANARY",
            "普通留言",
            false,
            "comment",
        ),
        (
            "blocked-text",
            999,
            "合成观众",
            "BLOCKED_CANARY",
            false,
            "comment",
        ),
        ("gift", 999, "合成观众", "不是评论", false, "gift"),
    ] {
        context_row(&db, (id, &source, at, name, text, simulated, kind));
    }
    context_row(
        &db,
        (
            "manual",
            "manual",
            999,
            "合成观众",
            "手工留言",
            true,
            "comment",
        ),
    );
    for index in 0..40 {
        context_row(
            &db,
            (
                &format!("foreign-{index}"),
                &format!("official_companion:{}", "b".repeat(64)),
                999,
                "合成观众",
                "他房留言",
                false,
                "comment",
            ),
        );
    }
    let policy = context_policy();
    assert_eq!(
        store
            .recent_autonomous_comments(&room, 1000, &policy)
            .unwrap(),
        (2..6)
            .map(|index| ("合成观众".into(), format!("有效留言{index}")))
            .collect::<Vec<_>>()
    );
    assert!(
        store
            .recent_autonomous_comments(&room, 954, &policy)
            .unwrap()
            .is_empty()
    );
    assert!(
        store
            .recent_autonomous_comments("bad room", 1000, &policy)
            .is_err()
    );
    assert!(
        store
            .recent_autonomous_comments(&room, u64::MAX, &policy)
            .is_err()
    );
    assert!(
        store
            .recent_autonomous_comments(&room, 1000, &Policy::from_json(&json!({}), None))
            .is_err()
    );
}
