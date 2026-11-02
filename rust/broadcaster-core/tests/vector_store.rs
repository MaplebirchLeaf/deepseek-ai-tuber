//! Synthetic local SQLite fixtures and explicit hand-designed semantic axes.
use deepseek_broadcaster_core::memory::MemoryScope;
use deepseek_broadcaster_core::vector_store::{
    MAX_CANDIDATES, VectorError, VectorNamespace, VectorStore, install_schema,
};
use rusqlite::{Connection, params};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

static NEXT: AtomicU64 = AtomicU64::new(0);
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let folder = std::env::temp_dir().join(format!(
            "vector-store-{}-{stamp}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&folder).unwrap();
        Self(folder)
    }
    fn database(&self) -> PathBuf {
        let path = self.0.join("synthetic.db");
        Connection::open(&path)
            .unwrap()
            .execute_batch(
                "CREATE TABLE conversation_turns(
            id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL,
            channel TEXT NOT NULL, session_id TEXT NOT NULL, question TEXT NOT NULL,
            answer TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE legacy_knowledge(id INTEGER PRIMARY KEY, body TEXT);
            INSERT INTO legacy_knowledge VALUES(1,'keep knowledge');
            CREATE TABLE conversation_history_fts(body TEXT);
            INSERT INTO conversation_history_fts VALUES('keep history');",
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
fn scoped(actor: &str, channel: &str, viewer: &str) -> MemoryScope {
    MemoryScope::new(actor, channel, viewer).unwrap()
}
fn standard_scope() -> MemoryScope {
    scoped("main", "live", "viewer")
}
fn ns(model: &str, dimensions: usize) -> VectorNamespace {
    VectorNamespace::new(model, dimensions).unwrap()
}
fn source(path: &Path, scope: &MemoryScope, question: &str, answer: &str) -> i64 {
    let connection = Connection::open(path).unwrap();
    connection.execute("INSERT INTO conversation_turns(character_id,channel,session_id,question,answer,created_at)
        VALUES(?1,?2,?3,?4,?5,1.0)",params![scope.character_id(),scope.channel(),scope.session_id(),question,answer]).unwrap();
    connection.last_insert_rowid()
}
fn row_count(path: &Path, table: &str) -> i64 {
    let connection = Connection::open(path).unwrap();
    connection
        .query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |row| {
            row.get(0)
        })
        .unwrap()
}

#[test]
fn installer_is_explicit_idempotent_and_preserves_conversations_knowledge_and_history() {
    let fixture = Fixture::new();
    let path = fixture.database();
    source(&path, &standard_scope(), "原问题", "原回答");
    assert!(VectorStore::open_existing(&path).is_err());
    install_schema(&path).unwrap();
    install_schema(&path).unwrap();
    VectorStore::open_existing(&path).unwrap();
    assert_eq!(row_count(&path, "conversation_turns"), 1);
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
    assert_eq!(row_count(&path, "conversation_history_fts"), 1);
    assert_eq!(row_count(&path, "memory_vectors"), 0);
    assert_eq!(row_count(&path, "vector_meta"), 0);
    let connection = Connection::open(&path).unwrap();
    let answer: String = connection
        .query_row("SELECT answer FROM conversation_turns", [], |r| r.get(0))
        .unwrap();
    assert_eq!(answer, "原回答");
}

#[test]
fn missing_directory_symlink_and_invalid_source_schema_are_rejected_without_creation() {
    let fixture = Fixture::new();
    let missing = fixture.0.join("missing.db");
    assert!(install_schema(&missing).is_err());
    assert!(!missing.exists());
    assert!(VectorStore::open_existing(&fixture.0).is_err());
    let path = fixture.database();
    #[cfg(unix)]
    {
        let linked = fixture.0.join("linked.db");
        std::os::unix::fs::symlink(&path, &linked).unwrap();
        assert!(install_schema(&linked).is_err());
        assert!(VectorStore::open_existing(linked).is_err());
    }
    let connection = Connection::open(&path).unwrap();
    connection
        .execute("ALTER TABLE conversation_turns RENAME TO preserved", [])
        .unwrap();
    assert!(matches!(
        install_schema(&path),
        Err(VectorError::InvalidSchema)
    ));
    assert_eq!(
        connection
            .query_row(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='memory_vectors'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        0
    );
}

#[test]
fn installer_rolls_back_its_partial_schema_on_name_collision() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let connection = Connection::open(&path).unwrap();
    connection
        .execute(
            "CREATE VIEW memory_vectors AS SELECT id FROM conversation_turns",
            [],
        )
        .unwrap();
    assert!(install_schema(&path).is_err());
    assert_eq!(
        connection
            .query_row(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='vector_meta'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        0
    );
    assert_eq!(
        connection
            .query_row(
                "SELECT type FROM sqlite_master WHERE name='memory_vectors'",
                [],
                |r| r.get::<_, String>(0)
            )
            .unwrap(),
        "view"
    );
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
}

#[test]
fn persisted_f32_vectors_use_exact_cosine_for_supplied_manual_semantic_axes() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    // Axes are explicitly supplied: [food, shop prices, exploration], not text hashes.
    let rice = source(&path, &scope, "米饭呢", "留了半碗");
    let prices = source(&path, &scope, "这个卖多少", "三十信用点");
    let mixed = source(&path, &scope, "买米饭多少钱", "十信用点");
    let namespace = ns("manual-semantic-demo", 3);
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    store
        .upsert(&scope, rice, &namespace, &[2., 0., 0.])
        .unwrap();
    store
        .upsert(&scope, prices, &namespace, &[0., 1., 0.])
        .unwrap();
    store
        .upsert(&scope, mixed, &namespace, &[1., 1., 0.])
        .unwrap();
    drop(store);
    let store = VectorStore::open_existing(&path).unwrap();
    let hits = store.search(&scope, &namespace, &[1., 0., 0.], 3).unwrap();
    assert_eq!(
        hits.iter().map(|h| h.id).collect::<Vec<_>>(),
        vec![rice, mixed, prices]
    );
    assert!((hits[0].score - 1.).abs() < 1e-12);
    assert!((hits[1].score - std::f64::consts::FRAC_1_SQRT_2).abs() < 1e-12);
    assert!(hits[2].score.abs() < 1e-12);
    let blob: Vec<u8> = Connection::open(&path)
        .unwrap()
        .query_row(
            "SELECT vector FROM memory_vectors WHERE source_turn_id=?1",
            [rice],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(
        blob,
        [2f32.to_le_bytes(), 0f32.to_le_bytes(), 0f32.to_le_bytes()].concat()
    );
}

#[test]
fn role_channel_viewer_model_and_dimension_namespaces_never_mix() {
    let fixture = Fixture::new();
    let path = fixture.database();
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let scopes = [
        standard_scope(),
        scoped("pet", "live", "viewer"),
        scoped("main", "qq", "viewer"),
        scoped("main", "live", "other"),
    ];
    let mut ids = vec![];
    for scope in &scopes {
        let id = source(&path, scope, "问题", "回答");
        store
            .upsert(scope, id, &ns("model-A", 2), &[1., 0.])
            .unwrap();
        ids.push(id);
    }
    for (index, scope) in scopes.iter().enumerate() {
        let hits = store
            .search(scope, &ns("model-A", 2), &[1., 0.], 50)
            .unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].id, ids[index]);
    }
    assert!(
        store
            .search(&scopes[0], &ns("model-a", 2), &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
    assert!(
        store
            .search(&scopes[0], &ns("model-A", 3), &[1., 0., 0.], 50)
            .unwrap()
            .is_empty()
    );
    store
        .upsert(&scopes[0], ids[0], &ns("model-A", 3), &[1., 0., 0.])
        .unwrap();
    store
        .upsert(&scopes[0], ids[0], &ns("model-B", 2), &[0., 1.])
        .unwrap();
    assert!(
        store
            .search(&scopes[0], &ns("model-B", 2), &[1., 0.], 50)
            .unwrap()[0]
            .score
            .abs()
            < 1e-12
    );
    assert!(
        (store
            .search(&scopes[0], &ns("model-A", 2), &[1., 0.], 50)
            .unwrap()[0]
            .score
            - 1.)
            .abs()
            < 1e-12
    );
}

#[test]
fn upsert_replaces_one_vector_and_delete_is_immediate_and_scoped() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let a = ns("A", 2);
    let b = ns("B", 2);
    store.upsert(&scope, id, &a, &[1., 0.]).unwrap();
    store.upsert(&scope, id, &a, &[0., 1.]).unwrap();
    store.upsert(&scope, id, &b, &[1., 0.]).unwrap();
    assert_eq!(row_count(&path, "memory_vectors"), 2);
    assert!(
        store.search(&scope, &a, &[1., 0.], 1).unwrap()[0]
            .score
            .abs()
            < 1e-12
    );
    assert!(
        !store
            .delete(&scoped("pet", "live", "viewer"), id, &a)
            .unwrap()
    );
    assert!(store.delete(&scope, id, &a).unwrap());
    assert!(store.search(&scope, &a, &[1., 0.], 50).unwrap().is_empty());
    assert_eq!(store.search(&scope, &b, &[1., 0.], 50).unwrap().len(), 1);
    assert!(!store.delete(&scope, id, &a).unwrap());
    assert_eq!(row_count(&path, "conversation_turns"), 1);
}

#[test]
fn missing_wrong_scope_and_incomplete_sources_never_create_a_namespace_or_vector() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let other = source(&path, &scoped("pet", "live", "viewer"), "问题", "回答");
    let incomplete = source(&path, &scope, "问题", "  ");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    for id in [999_999, other, incomplete] {
        assert!(matches!(
            store.upsert(&scope, id, &namespace, &[1., 0.]),
            Err(VectorError::SourceMissing)
        ));
    }
    assert_eq!(row_count(&path, "memory_vectors"), 0);
    assert_eq!(row_count(&path, "vector_meta"), 0);
}

#[test]
fn invalid_namespaces_vectors_and_limits_are_rejected_before_writing() {
    for (model, dimensions) in [("", 2), (" ", 2), ("A", 0), ("A", 4097), ("a\0b", 2)] {
        assert!(VectorNamespace::new(model, dimensions).is_err());
    }
    assert!(VectorNamespace::new("a".repeat(129), 2).is_err());
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    for values in [
        vec![],
        vec![1.],
        vec![1., 0., 0.],
        vec![0., 0.],
        vec![f32::NAN, 0.],
        vec![f32::INFINITY, 1.],
        vec![f32::NEG_INFINITY, 1.],
    ] {
        assert!(matches!(
            store.upsert(&scope, id, &namespace, &values),
            Err(VectorError::InvalidVector)
        ));
        assert!(matches!(
            store.search(&scope, &namespace, &values, 1),
            Err(VectorError::InvalidVector)
        ));
    }
    for limit in [0, 51] {
        assert!(matches!(
            store.search(&scope, &namespace, &[1., 0.], limit),
            Err(VectorError::InvalidLimit)
        ));
    }
    assert_eq!(row_count(&path, "vector_meta"), 0);
}

#[test]
fn extreme_finite_f32_values_keep_f64_cosine_finite_and_stable_ties_use_id() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let first = source(&path, &scope, "先", "回答");
    let second = source(&path, &scope, "后", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    store
        .upsert(&scope, second, &namespace, &[f32::MAX, 0.])
        .unwrap();
    store
        .upsert(&scope, first, &namespace, &[f32::MIN_POSITIVE, 0.])
        .unwrap();
    let hits = store
        .search(&scope, &namespace, &[f32::MAX, 0.], 2)
        .unwrap();
    assert_eq!(
        hits.iter().map(|h| h.id).collect::<Vec<_>>(),
        vec![first, second]
    );
    assert!(
        hits.iter()
            .all(|h| h.score.is_finite() && (h.score - 1.).abs() < 1e-12)
    );
}

#[test]
fn sqlite_failure_rolls_back_vector_metadata_and_trigger_side_effects() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    Connection::open(&path)
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER reject_vector BEFORE INSERT ON memory_vectors BEGIN
        INSERT INTO legacy_knowledge VALUES(2,'must roll back'); SELECT RAISE(IGNORE); END;",
        )
        .unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    assert!(matches!(
        store.upsert(&scope, id, &ns("new-model", 2), &[1., 0.]),
        Err(VectorError::WriteRejected)
    ));
    assert_eq!(row_count(&path, "vector_meta"), 0);
    assert_eq!(row_count(&path, "memory_vectors"), 0);
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
}

#[test]
fn source_foreign_key_and_read_join_prevent_orphan_or_reassigned_recall() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    store.upsert(&scope, id, &namespace, &[1., 0.]).unwrap();
    let connection = Connection::open(&path).unwrap();
    connection.execute_batch("PRAGMA foreign_keys=ON").unwrap();
    assert!(connection.execute("INSERT INTO memory_vectors(character_id,channel,session_id,source_turn_id,model_id,dimensions,vector)
        VALUES('main','live','viewer',999999,'A',2,?1)",[vec![0u8;8]]).is_err());
    connection
        .execute("DELETE FROM conversation_turns WHERE id=?1", [id])
        .unwrap();
    assert_eq!(row_count(&path, "memory_vectors"), 0);
    let id = source(&path, &scope, "第二个问题", "回答");
    store.upsert(&scope, id, &namespace, &[1., 0.]).unwrap();
    connection.execute_batch("PRAGMA foreign_keys=OFF").unwrap();
    connection
        .execute(
            "UPDATE conversation_turns SET character_id='pet' WHERE id=?1",
            [id],
        )
        .unwrap();
    assert!(
        store
            .search(&scope, &namespace, &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
    assert!(
        store
            .search(&scoped("pet", "live", "viewer"), &namespace, &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
    connection
        .execute("DELETE FROM conversation_turns WHERE id=?1", [id])
        .unwrap();
    assert!(
        store
            .search(&scope, &namespace, &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
}

#[test]
fn scan_limit_is_explicit_instead_of_silently_losing_older_candidates() {
    let fixture = Fixture::new();
    let path = fixture.database();
    install_schema(&path).unwrap();
    let mut connection = Connection::open(&path).unwrap();
    let transaction = connection.transaction().unwrap();
    transaction
        .execute(
            "INSERT INTO vector_meta(model_id,dimensions,encoding) VALUES('A',1,'f32le-v1')",
            [],
        )
        .unwrap();
    for index in 0..=MAX_CANDIDATES {
        transaction.execute("INSERT INTO conversation_turns(character_id,channel,session_id,question,answer,created_at) VALUES('main','live','viewer','q','a',1.0)",[]).unwrap();
        let id = transaction.last_insert_rowid();
        transaction.execute("INSERT INTO memory_vectors(character_id,channel,session_id,source_turn_id,model_id,dimensions,vector) VALUES('main','live','viewer',?1,'A',1,?2)",params![id,(index as f32+1.).to_le_bytes().as_slice()]).unwrap();
    }
    transaction.commit().unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    assert!(matches!(
        store.search(&standard_scope(), &ns("A", 1), &[1.], 1),
        Err(VectorError::LimitExceeded)
    ));
    assert!(
        store
            .search(&standard_scope(), &ns("other", 1), &[1.], 1)
            .unwrap()
            .is_empty()
    );
    let last: i64 = connection
        .query_row("SELECT MAX(id) FROM conversation_turns", [], |row| {
            row.get(0)
        })
        .unwrap();
    assert!(store.delete(&standard_scope(), last, &ns("A", 1)).unwrap());
    let at_limit = store
        .search(&standard_scope(), &ns("A", 1), &[1.], 1)
        .unwrap();
    assert_eq!(at_limit.len(), 1);
    assert!((at_limit[0].score - 1.).abs() < 1e-12);
}

#[test]
fn namespace_and_scope_text_are_parameters_not_sql() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = scoped("main", "live", "viewer'; DROP TABLE legacy_knowledge;--");
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("model'; DROP TABLE conversation_turns;--", 2);
    store.upsert(&scope, id, &namespace, &[1., 0.]).unwrap();
    assert_eq!(
        store.search(&scope, &namespace, &[1., 0.], 1).unwrap()[0].id,
        id
    );
    assert_eq!(row_count(&path, "conversation_turns"), 1);
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
}

#[test]
fn malformed_persistent_vectors_fail_closed_without_partial_rankings() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    store.upsert(&scope, id, &namespace, &[1., 0.]).unwrap();
    let connection = Connection::open(&path).unwrap();
    connection
        .execute_batch("PRAGMA ignore_check_constraints=ON")
        .unwrap();
    for blob in [
        vec![0u8; 8],
        [f32::NAN.to_le_bytes(), 0f32.to_le_bytes()].concat(),
        vec![0u8; 4],
    ] {
        connection
            .execute("UPDATE memory_vectors SET vector=?1", [blob])
            .unwrap();
        assert!(matches!(
            store.search(&scope, &namespace, &[1., 0.], 50),
            Err(VectorError::CorruptVector)
        ));
    }
}

#[test]
fn rejected_delete_rolls_back_trigger_effects_and_does_not_claim_removal() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    store.upsert(&scope, id, &namespace, &[1., 0.]).unwrap();
    Connection::open(&path)
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER reject_delete BEFORE DELETE ON memory_vectors BEGIN
        INSERT INTO legacy_knowledge VALUES(2,'must roll back'); SELECT RAISE(IGNORE); END;",
        )
        .unwrap();
    assert!(matches!(
        store.delete(&scope, id, &namespace),
        Err(VectorError::WriteRejected)
    ));
    assert_eq!(row_count(&path, "memory_vectors"), 1);
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
}

#[test]
fn existing_nocase_namespace_primary_keys_are_not_adopted() {
    let fixture = Fixture::new();
    let path = fixture.database();
    install_schema(&path).unwrap();
    let connection = Connection::open(&path).unwrap();
    let meta: String = connection
        .query_row(
            "SELECT sql FROM sqlite_master WHERE name='vector_meta'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    let vectors: String = connection
        .query_row(
            "SELECT sql FROM sqlite_master WHERE name='memory_vectors'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    connection
        .execute_batch("DROP TABLE memory_vectors; DROP TABLE vector_meta;")
        .unwrap();
    connection
        .execute_batch(&meta.replace("model_id TEXT", "model_id TEXT COLLATE NOCASE"))
        .unwrap();
    connection
        .execute_batch(&vectors.replace("model_id TEXT", "model_id TEXT COLLATE NOCASE"))
        .unwrap();
    assert!(matches!(
        VectorStore::open_existing(&path),
        Err(VectorError::InvalidSchema)
    ));
    assert!(matches!(
        install_schema(&path),
        Err(VectorError::InvalidSchema)
    ));
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
}

#[test]
fn source_scope_checks_and_read_joins_remain_exact_even_with_legacy_nocase_columns() {
    let fixture = Fixture::new();
    let path = fixture.0.join("nocase-source.db");
    Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id TEXT COLLATE NOCASE NOT NULL,channel TEXT COLLATE NOCASE NOT NULL,
        session_id TEXT COLLATE NOCASE NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);").unwrap();
    let proper = scoped("main", "live", "Viewer");
    let wrong = scoped("MAIN", "live", "Viewer");
    let id = source(&path, &proper, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("A", 2);
    assert!(matches!(
        store.upsert(&wrong, id, &namespace, &[1., 0.]),
        Err(VectorError::SourceMissing)
    ));
    store.upsert(&proper, id, &namespace, &[1., 0.]).unwrap();
    Connection::open(&path)
        .unwrap()
        .execute("UPDATE conversation_turns SET session_id='viewer'", [])
        .unwrap();
    assert!(
        store
            .search(&proper, &namespace, &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
    assert!(
        store
            .search(&scoped("main", "live", "viewer"), &namespace, &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
}

#[test]
fn maximum_dimensions_and_nonzero_subnormal_vectors_are_supported() {
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let id = source(&path, &scope, "问题", "回答");
    install_schema(&path).unwrap();
    let mut store = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("manual-max-dimension", 4096);
    let vector = vec![1f32; 4096];
    store.upsert(&scope, id, &namespace, &vector).unwrap();
    assert!((store.search(&scope, &namespace, &vector, 1).unwrap()[0].score - 1.).abs() < 1e-12);
    let namespace = ns("manual-subnormal", 1);
    store
        .upsert(&scope, id, &namespace, &[f32::from_bits(1)])
        .unwrap();
    assert!((store.search(&scope, &namespace, &[1.], 1).unwrap()[0].score - 1.).abs() < 1e-12);
}

#[test]
fn knowledge_forgetting_and_superseding_hide_vectors_without_deleting_originals() {
    use deepseek_broadcaster_core::knowledge::{
        self, LongTermStore, MemoryKind, MemoryOrigin, Proposal,
    };
    let fixture = Fixture::new();
    let path = fixture.database();
    let scope = standard_scope();
    let old = source(&path, &scope, "喜欢米饭", "记住了");
    let new = source(&path, &scope, "现在喜欢面条", "更新了");
    install_schema(&path).unwrap();
    knowledge::install_schema(&path).unwrap();
    let mut vectors = VectorStore::open_existing(&path).unwrap();
    let namespace = ns("manual-food", 2);
    vectors.upsert(&scope, old, &namespace, &[1., 0.]).unwrap();
    vectors.upsert(&scope, new, &namespace, &[0., 1.]).unwrap();
    let mut knowledge = LongTermStore::open_existing(&path).unwrap();
    let proposal = |turn_id, content: &str| Proposal {
        scope: scope.clone(),
        kind: MemoryKind::Preference,
        key: "favorite_food".into(),
        content: content.into(),
        source_turn_ids: vec![turn_id],
        origin: MemoryOrigin::UserStatement,
        confidence: 1.,
    };
    let old_node = knowledge.save_candidate(proposal(old, "米饭")).unwrap();
    knowledge.confirm(old_node, &scope).unwrap();
    let new_node = knowledge.save_candidate(proposal(new, "面条")).unwrap();
    assert_eq!(
        vectors
            .search(&scope, &namespace, &[1., 0.], 50)
            .unwrap()
            .len(),
        2
    );
    knowledge.supersede(old_node, new_node, &scope).unwrap();
    let hits = vectors.search(&scope, &namespace, &[1., 0.], 50).unwrap();
    assert_eq!(hits.len(), 1);
    assert_eq!(hits[0].id, new);
    knowledge.forget(new_node, &scope).unwrap();
    assert!(
        vectors
            .search(&scope, &namespace, &[1., 0.], 50)
            .unwrap()
            .is_empty()
    );
    assert_eq!(row_count(&path, "conversation_turns"), 2);
    assert_eq!(row_count(&path, "memory_vectors"), 2);
    assert_eq!(row_count(&path, "memory_nodes"), 2);
    assert_eq!(row_count(&path, "legacy_knowledge"), 1);
}

#[test]
fn partial_or_invalid_visibility_schema_fails_closed_even_for_an_empty_namespace() {
    let fixture = Fixture::new();
    let path = fixture.database();
    install_schema(&path).unwrap();
    let connection = Connection::open(&path).unwrap();
    connection
        .execute(
            "CREATE TABLE memory_nodes(id INTEGER PRIMARY KEY,status TEXT)",
            [],
        )
        .unwrap();
    let store = VectorStore::open_existing(&path).unwrap();
    assert!(
        store
            .search(&standard_scope(), &ns("A", 2), &[1., 0.], 50)
            .is_err()
    );
    connection
        .execute("CREATE TABLE memory_sources(id INTEGER)", [])
        .unwrap();
    assert!(
        store
            .search(&standard_scope(), &ns("A", 2), &[1., 0.], 50)
            .is_err()
    );
}
