//! Synthetic public UI -> Python poll/ACK -> real Rust contract and temporary DB.
//! This test never connects to Companion, an API provider, or production state.
use deepseek_broadcaster_core::{
    broadcast::{BroadcastStore, FeedBatch, InteractionKind, install_schema},
    guard::Policy,
};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::{fs, path::PathBuf, process::Command};

#[test]
fn visible_rtf_gift_counts_and_typed_entries_survive_the_language_boundary() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
    let output = Command::new("python3")
        .current_dir(&root)
        .env(
            "PYTHONPATH",
            format!("{}:{}", root.display(), root.join("src").display()),
        )
        .arg("tools/companion_events/tests/fixture_for_rust.py")
        .output()
        .unwrap();
    assert!(output.status.success(), "offline Python fixture failed");
    let fixture: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(fixture["simulation"], true);

    let path = std::env::temp_dir().join(format!("visible-contract-{}.sqlite", std::process::id()));
    assert!(!path.exists(), "test must never reuse a database");
    let db = Connection::open(&path).unwrap();
    db.execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY,character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL); PRAGMA user_version=37;").unwrap();
    drop(db);
    install_schema(&path).unwrap();
    let policy = Policy::from_json(
        &json!({"schema_version":1,"private_terms":["PRIVATE_CANARY"],
        "blocked_terms":[],"allowed_terms":[]}),
        None,
    );
    let mut store = BroadcastStore::open_existing(&path).unwrap();
    let batches = fixture["batches"].as_array().unwrap();
    assert_eq!(batches.len(), 6);
    let mut accepted = Vec::new();
    for receipt in batches {
        let batch = FeedBatch::from_worker(receipt, 1000).unwrap();
        let items = store.ingest(&batch, &policy).unwrap();
        assert!(store.ingest(&batch, &policy).unwrap().is_empty());
        accepted.extend(items);
    }
    assert_eq!(accepted.len(), 5);
    // The exact original decimal is beyond JS safe-integer precision. The
    // native boundary hashes it before any feed/storage/model route sees it.
    assert!(!String::from_utf8_lossy(&output.stdout).contains("9007199254740993"));
    let viewer = "c9a027b887d06c59f70453c656cd4954e29c548634f4964d380726b0a81c3fb3";
    assert!(accepted.iter().all(|event| event.session.ends_with(viewer)));
    assert!(
        accepted
            .iter()
            .all(|event| event.session == accepted[0].session)
    );
    assert_eq!(
        accepted
            .iter()
            .filter(|v| v.kind == InteractionKind::Entrance)
            .count(),
        1
    );
    assert!(
        accepted
            .iter()
            .any(|v| v.kind == InteractionKind::Comment && v.text == "来了")
    );
    assert!(
        accepted
            .iter()
            .any(|v| v.kind == InteractionKind::Comment && v.text == "点歌 let me go")
    );
    let status = store.public_status(1000, &policy).unwrap();
    assert_eq!(status["today"]["fish_food"], 2);
    assert_eq!(status["today"]["entries"], 1);
    assert_eq!(status["today"]["unpriced_gifts"], 0);
    assert!(!status.to_string().contains("PRIVATE_CANARY"));
    drop(store);
    fs::remove_file(path).unwrap();
}
