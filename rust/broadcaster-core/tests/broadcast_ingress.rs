//! Synthetic owned-worker receipts and temporary SQLite only; not a real live feed.
use deepseek_broadcaster_core::{
    broadcast::{
        BroadcastStore, FeedBatch, FeedConnection, InteractionKind, ManualEvent, install_schema,
    },
    guard::Policy,
};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
};
static NEXT: AtomicU64 = AtomicU64::new(0);
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!(
            "feed-{}-{}.sqlite",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY,character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL); INSERT INTO conversation_turns VALUES(1,'main','qq','fixture','original question','original answer',1.5); PRAGMA user_version=37;").unwrap();
        install_schema(&path).unwrap();
        Self(path)
    }
    fn store(&self) -> BroadcastStore {
        BroadcastStore::open_existing(&self.0).unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
fn policy() -> Policy {
    Policy::from_json(
        &json!({"schema_version":1,"private_terms":["PRIVATE_CANARY"],"blocked_terms":["BLOCKED_CANARY"],"allowed_terms":[]}),
        None,
    )
}
fn event(id: &str, kind: &str, quantity: u32, at: u64) -> Value {
    json!({"event_id":id,"kind":kind,"username":"合成观众","text":"普通互动","quantity":quantity,"received_at":at,"viewer_key":"b".repeat(64)})
}
fn receipt(events: Vec<Value>, now: u64) -> Value {
    json!({"connection":"live","source_instance":"fixture-instance","room_key":"a".repeat(64),"heartbeat_at":now,"degraded":false,"batch_id":if events.is_empty(){""}else{"batch-1"},"events":events})
}
fn ingest(store: &mut BroadcastStore, events: Vec<Value>, now: u64) -> usize {
    store
        .ingest(
            &FeedBatch::from_worker(&receipt(events, now), now).unwrap(),
            &policy(),
        )
        .unwrap()
        .len()
}

#[test]
fn live_source_is_fresh_room_bound_and_attachment_never_implies_live() {
    let f = Fixture::new();
    let mut store = f.store();
    for state in ["disconnected", "attached", "waiting_live"] {
        let mut value = receipt(vec![], 1000);
        value["connection"] = json!(state);
        let batch = FeedBatch::from_worker(&value, 1000).unwrap();
        assert_ne!(batch.connection(), FeedConnection::Live);
        assert!(store.ingest(&batch, &policy()).unwrap().is_empty());
    }
    for (heartbeat, degraded) in [(994, false), (1000, true)] {
        let mut value = receipt(vec![event("held", "gift", 3, 1000)], 1000);
        value["heartbeat_at"] = json!(heartbeat);
        value["degraded"] = json!(degraded);
        let batch = FeedBatch::from_worker(&value, 1000).unwrap();
        assert_eq!(
            batch.connection(),
            if degraded {
                FeedConnection::WaitingLive
            } else {
                FeedConnection::Disconnected
            }
        );
        assert!(store.ingest(&batch, &policy()).unwrap().is_empty());
    }
    let mut bridge_only = receipt(vec![], 1000);
    bridge_only["connection"] = json!("waiting_live");
    bridge_only["heartbeat_at"] = json!(0);
    assert_eq!(
        FeedBatch::from_worker(&bridge_only, 1000)
            .unwrap()
            .connection(),
        FeedConnection::Attached
    );
    assert_eq!(store.status(1000).unwrap()["today"]["fish_food"], 0);
    let mut invalid = receipt(vec![], 1000);
    invalid["room_key"] = Value::Null;
    assert!(FeedBatch::from_worker(&invalid, 1000).is_err());
}

#[test]
fn gift_combos_count_only_durable_positive_deltas_across_restart_and_reconnect() {
    let f = Fixture::new();
    let mut store = f.store();
    let mut gift = event("gift-1", "gift", 3, 1000);
    gift["combo_key"] = json!("c".repeat(64));
    assert_eq!(ingest(&mut store, vec![gift.clone()], 1000), 1);
    assert_eq!(ingest(&mut store, vec![gift.clone()], 1000), 0);
    gift["event_id"] = json!("gift-2");
    gift["quantity"] = json!(5);
    assert_eq!(ingest(&mut store, vec![gift.clone()], 1000), 1);
    gift["event_id"] = json!("gift-lower");
    gift["quantity"] = json!(4);
    assert_eq!(ingest(&mut store, vec![gift.clone()], 1000), 0);
    // Even a previously ignored stale receipt ID cannot later change its meaning.
    gift["quantity"] = json!(100);
    assert_eq!(ingest(&mut store, vec![gift.clone()], 1000), 0);
    drop(store);
    let mut store = f.store();
    gift["event_id"] = json!("gift-3");
    gift["quantity"] = json!(7);
    let mut value = receipt(vec![gift], 1000);
    value["source_instance"] = json!("new-attachment");
    assert_eq!(
        store
            .ingest(&FeedBatch::from_worker(&value, 1000).unwrap(), &policy())
            .unwrap()
            .len(),
        1
    );
    assert_eq!(store.status(1000).unwrap()["today"]["fish_food"], 7);
    store
        .record_manual(
            ManualEvent {
                event_id: "manual",
                kind: InteractionKind::Gift,
                username: "模拟观众",
                text: "模拟礼物",
                quantity: 4,
            },
            1000,
        )
        .unwrap();
    let status = store.status(1000).unwrap();
    assert_eq!(status["simulation"]["fish_food"], 4);
    assert_eq!(status["today"]["fish_food"], 7);
}

#[test]
fn original_received_time_keeps_midnight_backlog_in_its_actual_day() {
    let f = Fixture::new();
    let mut store = f.store();
    assert_eq!(
        ingest(
            &mut store,
            vec![
                event("before", "entrance", 1, 57599),
                event("after", "entrance", 1, 57600)
            ],
            57600
        ),
        2
    );
    assert_eq!(store.status(57599).unwrap()["today"]["entries"], 1);
    assert_eq!(store.status(57600).unwrap()["today"]["entries"], 1);
}

#[test]
fn full_public_strings_are_guarded_before_truncation_and_filtered_events_never_reply() {
    let f = Fixture::new();
    let mut store = f.store();
    let mut gift = event("unsafe", "gift", 3, 1000);
    gift["text"] = json!(format!("{}PRIVATE_CANARY", "安".repeat(170)));
    gift["username"] = json!("PRIVATE_CANARY");
    assert_eq!(ingest(&mut store, vec![gift], 1000), 0);
    let public = store.public_status(1000, &policy()).unwrap();
    assert_eq!(public["today"]["fish_food"], 3);
    assert!(!public.to_string().contains("PRIVATE_CANARY"));
    assert_eq!(public["recent"][0]["text"], "");
    assert_eq!(public["recent"][0]["username"], "");
    // Policy changes also filter old, previously accepted manual receipts at read time.
    store
        .record_manual(
            ManualEvent {
                event_id: "old",
                kind: InteractionKind::Comment,
                username: "旧名字",
                text: "PRIVATE_CANARY",
                quantity: 1,
            },
            1000,
        )
        .unwrap();
    assert!(
        !store
            .public_status(1000, &policy())
            .unwrap()
            .to_string()
            .contains("PRIVATE_CANARY")
    );
}

#[test]
fn stable_viewer_ids_are_not_nicknames_and_missing_ids_get_event_isolation() {
    let f = Fixture::new();
    let mut store = f.store();
    let first = event("one", "comment", 1, 1000);
    let mut second = event("two", "comment", 1, 1000);
    second["viewer_key"] = json!("c".repeat(64));
    let batch = FeedBatch::from_worker(&receipt(vec![first, second], 1000), 1000).unwrap();
    let accepted = store.ingest(&batch, &policy()).unwrap();
    assert_eq!(accepted[0].username, accepted[1].username);
    assert_ne!(accepted[0].session, accepted[1].session);
    let mut missing = event("three", "comment", 1, 1000);
    missing.as_object_mut().unwrap().remove("viewer_key");
    let mut other = missing.clone();
    other["event_id"] = json!("four");
    let accepted = store
        .ingest(
            &FeedBatch::from_worker(&receipt(vec![missing, other], 1000), 1000).unwrap(),
            &policy(),
        )
        .unwrap();
    assert_ne!(accepted[0].session, accepted[1].session);
    assert!(
        accepted
            .iter()
            .all(|v| v.session.starts_with("companion_event:"))
    );
}

#[test]
fn invalid_or_unbounded_worker_data_fails_without_leaking_fields_or_creating_events() {
    let now = 1000;
    let original = receipt(vec![event("one", "comment", 1, now)], now);
    for (field, value) in [
        ("token", json!("PRIVATE_CANARY")),
        ("degraded", json!(0)),
        ("heartbeat_at", json!(1000.5)),
        ("room_key", json!("not-a-hash")),
        ("connection", json!("connected")),
    ] {
        let mut bad = original.clone();
        bad[field] = value;
        let error = FeedBatch::from_worker(&bad, now).err().unwrap();
        assert!(!error.to_string().contains("PRIVATE_CANARY"));
    }
    for (field, value) in [
        ("quantity", json!(true)),
        ("quantity", json!(10001)),
        ("received_at", json!(1003)),
        ("received_at", json!(0)),
        ("viewer_key", json!("nickname")),
        ("combo_key", json!("a".repeat(64))),
        ("text", json!("字".repeat(4001))),
    ] {
        let mut bad = original.clone();
        bad["events"][0][field] = value;
        assert!(FeedBatch::from_worker(&bad, now).is_err());
    }
    let mut bad = original.clone();
    bad["events"] = json!(vec![event("one", "comment", 1, now); 33]);
    assert!(FeedBatch::from_worker(&bad, now).is_err());
}

#[test]
fn failed_transaction_cannot_advance_seen_or_combo_watermarks_or_touch_old_qa() {
    let f = Fixture::new();
    let mut store = f.store();
    let db = Connection::open(&f.0).unwrap();
    db.execute_batch("BEGIN IMMEDIATE").unwrap();
    let batch = FeedBatch::from_worker(&receipt(vec![event("retry", "gift", 3, 1000)], 1000), 1000)
        .unwrap();
    assert!(store.ingest(&batch, &policy()).is_err());
    db.execute_batch("ROLLBACK").unwrap();
    assert_eq!(store.ingest(&batch, &policy()).unwrap().len(), 1);
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM broadcast_ingress_seen", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
    assert_eq!(
        db.query_row(
            "SELECT answer FROM conversation_turns WHERE id=1",
            [],
            |r| r.get::<_, String>(0)
        )
        .unwrap(),
        "original answer"
    );
    assert_eq!(
        db.query_row("PRAGMA user_version", [], |r| r.get::<_, u32>(0))
            .unwrap(),
        37
    );
}

#[test]
fn migration_rejects_fake_highwater_schema_without_modifying_legacy_tables() {
    let f = Fixture::new();
    let db = Connection::open(&f.0).unwrap();
    db.execute_batch(
        "DROP TABLE broadcast_combo_totals; CREATE TABLE broadcast_combo_totals(wrong TEXT)",
    )
    .unwrap();
    assert!(install_schema(&f.0).is_err());
    assert!(BroadcastStore::open_existing(&f.0).is_err());
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
}
