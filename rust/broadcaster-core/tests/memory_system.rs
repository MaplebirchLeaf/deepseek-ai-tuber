//! Real SQLite interoperability: no mock database, provider, embedding or private data.
use deepseek_broadcaster_core::{
    extraction::MemoryEngine,
    history_search::{self, HistorySearch},
    knowledge::{self, LongTermStore},
    memory::{MemoryScope, MemoryStore},
    vector_store::{self, VectorNamespace, VectorStore},
};
use rusqlite::Connection;

struct Fixture(std::path::PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path =
            std::env::temp_dir().join(format!("memory-system-{}-{stamp}.db", std::process::id()));
        Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);").unwrap();
        Self(path)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}
fn scope(actor: &str, channel: &str) -> MemoryScope {
    MemoryScope::new(actor, channel, "viewer1").unwrap()
}
fn snapshot(path: &std::path::Path) -> Vec<(i64, String, String, f64)> {
    let c = Connection::open(path).unwrap();
    let mut q = c
        .prepare("SELECT id,question,answer,created_at FROM conversation_turns ORDER BY id")
        .unwrap();
    q.query_map([], |row| {
        Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
    })
    .unwrap()
    .collect::<Result<Vec<_>, _>>()
    .unwrap()
}
#[test]
fn structured_history_and_vectors_share_provenance_and_forgetting_without_erasing_archive() {
    let f = Fixture::new();
    let public = scope("main", "live");
    let private = scope("main", "qq:owner");
    let pet = scope("pet", "live");
    let mut memory = MemoryStore::open(&f.0).unwrap();
    let a = memory.save_turn(&public, "我爱吃白米饭", "好").unwrap();
    let b = memory
        .save_turn(&private, "我爱吃白米饭，私聊", "好")
        .unwrap();
    let c = memory.save_turn(&pet, "白米饭很好吃", "好").unwrap();
    let archive = snapshot(&f.0);
    vector_store::install_schema(&f.0).unwrap();
    knowledge::install_schema(&f.0).unwrap();
    history_search::install_schema(&f.0).unwrap();
    // Each explicit installer is idempotent, with no destructive rebuild.
    knowledge::install_schema(&f.0).unwrap();
    vector_store::install_schema(&f.0).unwrap();
    history_search::install_schema(&f.0).unwrap();
    assert_eq!(snapshot(&f.0), archive);
    let history = HistorySearch::open_existing(&f.0).unwrap();
    let mut engine = MemoryEngine::new(LongTermStore::open_existing(&f.0).unwrap())
        .with_history_search(HistorySearch::open_existing(&f.0).unwrap());
    engine.process_turn(&a, |_| true).unwrap();
    assert_eq!(
        engine
            .recall_related_history(&public, "白米饭", &[], |_| true)
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        engine.recall_for_context(&public, |_| true).unwrap().len(),
        1
    );
    assert!(engine.recall_for_context(&private, |_| true).is_err());
    let ns = VectorNamespace::new("manual-axis-test-v1", 3).unwrap();
    let mut vectors = VectorStore::open_existing(&f.0).unwrap();
    for turn in [&a, &b, &c] {
        vectors
            .upsert(&turn.scope, turn.id, &ns, &[1.0, 0.0, 0.0])
            .unwrap();
    }
    assert_eq!(
        history
            .search(&public, "白米饭", 10)
            .unwrap()
            .hits
            .iter()
            .map(|h| h.turn.id)
            .collect::<Vec<_>>(),
        vec![a.id]
    );
    assert_eq!(
        vectors
            .search(&public, &ns, &[1.0, 0.0, 0.0], 10)
            .unwrap()
            .iter()
            .map(|h| h.id)
            .collect::<Vec<_>>(),
        vec![a.id]
    );
    let mut graph = LongTermStore::open_existing(&f.0).unwrap();
    let node = graph
        .current_by_key(&public, "preference:白米饭")
        .unwrap()
        .unwrap();
    graph.forget(node.id, &public).unwrap();
    assert!(memory.history(&public, 50).unwrap().is_empty());
    assert!(
        history
            .search(&public, "白米饭", 10)
            .unwrap()
            .hits
            .is_empty()
    );
    assert!(
        vectors
            .search(&public, &ns, &[1.0, 0.0, 0.0], 10)
            .unwrap()
            .is_empty()
    );
    assert!(
        engine
            .recall_for_context(&public, |_| true)
            .unwrap()
            .is_empty()
    );
    assert!(
        engine
            .recall_related_history(&public, "白米饭", &[], |_| true)
            .unwrap()
            .is_empty()
    );
    // Other character/private histories and persistent source rows are untouched.
    assert_eq!(memory.history(&pet, 50).unwrap().len(), 1);
    assert_eq!(memory.history(&private, 50).unwrap().len(), 1);
    assert_eq!(snapshot(&f.0), archive);
    assert_eq!(
        Connection::open(&f.0)
            .unwrap()
            .query_row("SELECT COUNT(*) FROM memory_vectors", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        3
    );
    drop(engine);
    drop(vectors);
    drop(history);
    drop(memory);
    assert!(
        HistorySearch::open_existing(&f.0)
            .unwrap()
            .search(&public, "白米饭", 10)
            .unwrap()
            .hits
            .is_empty()
    );
    assert!(
        VectorStore::open_existing(&f.0)
            .unwrap()
            .search(&public, &ns, &[1.0, 0.0, 0.0], 10)
            .unwrap()
            .is_empty()
    );
    assert_eq!(snapshot(&f.0), archive);
}
