use deepseek_broadcaster_core::knowledge::{
    KnowledgeError, LongTermStore, MemoryKind, MemoryOrigin, MemoryStatus, Proposal, RelationKind,
    install_schema,
};
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use rusqlite::Connection;
use std::fs;
use std::path::PathBuf;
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
        let root = std::env::temp_dir().join(format!(
            "knowledge-{}-{stamp}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        let path = root.join("synthetic.db");
        Connection::open(&path).unwrap().execute_batch(
            "CREATE TABLE conversation_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL,
            channel TEXT NOT NULL, session_id TEXT NOT NULL, question TEXT NOT NULL,
            answer TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE INDEX conversation_scope ON conversation_turns(character_id,channel,session_id,id);
            CREATE TABLE retained_business (value TEXT); INSERT INTO retained_business VALUES ('keep');",
        ).unwrap();
        Self(root)
    }
    fn path(&self) -> PathBuf {
        self.0.join("synthetic.db")
    }
    fn turn(&self, scope: &MemoryScope, text: &str) -> i64 {
        MemoryStore::open(self.path())
            .unwrap()
            .save_turn(scope, text, "已听到。")
            .unwrap()
            .id
    }
    fn store(&self) -> LongTermStore {
        install_schema(self.path()).unwrap();
        LongTermStore::open_existing(self.path()).unwrap()
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn scope(role: &str, channel: &str, viewer: &str) -> MemoryScope {
    MemoryScope::new(role, channel, viewer).unwrap()
}
fn proposal(scope: &MemoryScope, source: i64, content: &str) -> Proposal {
    Proposal {
        scope: scope.clone(),
        kind: MemoryKind::Preference,
        key: "favorite_food".into(),
        content: content.into(),
        source_turn_ids: vec![source],
        origin: MemoryOrigin::UserStatement,
        confidence: 0.9,
    }
}

#[test]
fn migration_is_explicit_idempotent_and_preserves_original_rows() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let source = fixture.turn(&scope, "我喜欢白米饭。");
    assert!(LongTermStore::open_existing(fixture.path()).is_err());
    install_schema(fixture.path()).unwrap();
    install_schema(fixture.path()).unwrap();
    let mut store = LongTermStore::open_existing(fixture.path()).unwrap();
    let id = store
        .save_candidate(proposal(&scope, source, "喜欢白米饭"))
        .unwrap();
    assert_eq!(
        store.get(id, &scope).unwrap().status,
        MemoryStatus::Candidate
    );
    assert!(store.recall_confirmed(&scope, 10).unwrap().is_empty());
    store.confirm(id, &scope).unwrap();
    drop(store);
    let store = LongTermStore::open_existing(fixture.path()).unwrap();
    let nodes = store.recall_confirmed(&scope, 10).unwrap();
    assert_eq!(nodes.len(), 1);
    assert_eq!(nodes[0].id, id);
    assert_eq!(nodes[0].source_turn_ids, vec![source]);
    assert_eq!(nodes[0].content, "喜欢白米饭");
    assert!(nodes[0].created_at > 0.0 && nodes[0].updated_at >= nodes[0].created_at);
    assert_eq!(
        MemoryStore::open(fixture.path())
            .unwrap()
            .count(&scope)
            .unwrap(),
        1
    );
    let retained: String = Connection::open(fixture.path())
        .unwrap()
        .query_row("SELECT value FROM retained_business", [], |row| row.get(0))
        .unwrap();
    assert_eq!(retained, "keep");
}

#[test]
fn source_ids_and_nodes_cannot_cross_role_channel_or_viewer_scopes() {
    let fixture = Fixture::new();
    let scopes = [
        scope("main", "live", "viewer"),
        scope("pet", "live", "viewer"),
        scope("main", "qq:app1", "viewer"),
        scope("main", "live", "other"),
    ];
    let sources: Vec<_> = scopes
        .iter()
        .map(|scope| fixture.turn(scope, "明确用户陈述"))
        .collect();
    let mut store = fixture.store();
    for (index, current) in scopes.iter().enumerate() {
        let id = store
            .save_candidate(proposal(current, sources[index], "各自独立的偏好"))
            .unwrap();
        store.confirm(id, current).unwrap();
        for other in scopes.iter().filter(|other| *other != current) {
            assert!(store.get(id, other).is_err());
            assert!(store.confirm(id, other).is_err());
            assert!(store.forget(id, other).is_err());
            assert!(
                store
                    .save_candidate(proposal(other, sources[index], "跨范围伪造引用"))
                    .is_err()
            );
        }
        assert_eq!(store.recall_confirmed(current, 50).unwrap().len(), 1);
    }
}

#[test]
fn model_inference_is_never_promoted_to_a_confirmed_fact() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let source = fixture.turn(&scope, "只是一句一般聊天。");
    let mut store = fixture.store();
    let mut input = proposal(&scope, source, "模型猜测的推断");
    input.kind = MemoryKind::Fact;
    input.origin = MemoryOrigin::ModelInference;
    input.confidence = 1.0;
    let id = store.save_candidate(input).unwrap();
    assert!(store.confirm(id, &scope).is_err());
    assert_eq!(
        store.get(id, &scope).unwrap().status,
        MemoryStatus::Candidate
    );
    assert!(store.recall_confirmed(&scope, 10).unwrap().is_empty());
}

#[test]
fn typed_kinds_unicode_and_bound_sql_values_roundtrip() {
    let fixture = Fixture::new();
    let scope = scope("pet", "qq:app1", "观众🐋");
    let source = fixture.turn(&scope, "可追溯来源");
    let mut store = fixture.store();
    for kind in [
        MemoryKind::Fact,
        MemoryKind::Preference,
        MemoryKind::Event,
        MemoryKind::Summary,
        MemoryKind::Goal,
    ] {
        let mut input = proposal(
            &scope,
            source,
            "中文🐋'); DROP TABLE conversation_turns; --",
        );
        input.kind = kind;
        input.key = format!("kind_{}", kind.as_str());
        input.origin = MemoryOrigin::ToolObserved;
        let id = store.save_candidate(input.clone()).unwrap();
        store.confirm(id, &scope).unwrap();
        let node = store.get(id, &scope).unwrap();
        assert_eq!(node.kind, kind);
        assert_eq!(node.content, input.content);
    }
    assert_eq!(store.recall_confirmed(&scope, 50).unwrap().len(), 5);
    assert_eq!(
        MemoryStore::open(fixture.path())
            .unwrap()
            .count(&scope)
            .unwrap(),
        1
    );
}

#[test]
fn invalid_proposals_and_invented_sources_leave_no_nodes() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let source = fixture.turn(&scope, "有效来源");
    let mut store = fixture.store();
    for confidence in [f64::NAN, f64::INFINITY, -0.1, 1.1] {
        let mut input = proposal(&scope, source, "候选");
        input.confidence = confidence;
        assert!(store.save_candidate(input).is_err());
    }
    for sources in [vec![], vec![0], vec![-1], vec![99999], (1..=65).collect()] {
        let mut input = proposal(&scope, source, "候选");
        input.source_turn_ids = sources;
        assert!(store.save_candidate(input).is_err());
    }
    for key in [String::new(), " ".into(), "key\n".into(), "a".repeat(129)] {
        let mut input = proposal(&scope, source, "候选");
        input.key = key;
        assert!(store.save_candidate(input).is_err());
    }
    for content in [String::new(), " \n ".into(), "鲸".repeat(8001)] {
        let mut input = proposal(&scope, source, "候选");
        input.content = content;
        assert!(store.save_candidate(input).is_err());
    }
    let count: i64 = Connection::open(fixture.path())
        .unwrap()
        .query_row("SELECT COUNT(*) FROM memory_nodes", [], |row| row.get(0))
        .unwrap();
    assert_eq!(count, 0);
    assert!(store.recall_confirmed(&scope, 0).is_err());
    assert!(store.recall_confirmed(&scope, 51).is_err());
}

#[test]
fn candidate_insert_and_source_failure_roll_back_as_one_transaction() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let source = fixture.turn(&scope, "有效来源");
    let mut store = fixture.store();
    Connection::open(fixture.path())
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER reject_source AFTER INSERT ON memory_sources
        BEGIN SELECT RAISE(FAIL,'synthetic source rejection'); END;",
        )
        .unwrap();
    assert!(
        store
            .save_candidate(proposal(&scope, source, "不应半存的候选"))
            .is_err()
    );
    let connection = Connection::open(fixture.path()).unwrap();
    let count: i64 = connection
        .query_row("SELECT COUNT(*) FROM memory_nodes", [], |row| row.get(0))
        .unwrap();
    assert_eq!(count, 0);
}

#[test]
fn revision_keeps_history_and_rolls_back_both_statuses_if_relation_write_fails() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let first = fixture.turn(&scope, "我喜欢白米饭。");
    let second = fixture.turn(&scope, "我现在更喜欢面包。");
    let mut store = fixture.store();
    let old = store
        .save_candidate(proposal(&scope, first, "喜欢白米饭"))
        .unwrap();
    store.confirm(old, &scope).unwrap();
    let new = store
        .save_candidate(proposal(&scope, second, "现在更喜欢面包"))
        .unwrap();
    assert!(store.confirm(new, &scope).is_err());
    assert_eq!(
        store
            .current_by_key(&scope, "favorite_food")
            .unwrap()
            .unwrap()
            .id,
        old
    );
    let connection = Connection::open(fixture.path()).unwrap();
    connection.execute_batch("CREATE TRIGGER reject_revision AFTER INSERT ON memory_relations BEGIN SELECT RAISE(FAIL,'synthetic edge rejection'); END;").unwrap();
    assert!(store.supersede(old, new, &scope).is_err());
    assert_eq!(
        store.get(old, &scope).unwrap().status,
        MemoryStatus::Confirmed
    );
    assert_eq!(
        store.get(new, &scope).unwrap().status,
        MemoryStatus::Candidate
    );
    connection
        .execute_batch("DROP TRIGGER reject_revision")
        .unwrap();
    store.supersede(old, new, &scope).unwrap();
    assert_eq!(
        store.get(old, &scope).unwrap().status,
        MemoryStatus::Superseded
    );
    let recalled = store.recall_confirmed(&scope, 50).unwrap();
    assert_eq!(
        recalled.iter().map(|node| node.id).collect::<Vec<_>>(),
        vec![new]
    );
    assert_eq!(
        store
            .current_by_key(&scope, "favorite_food")
            .unwrap()
            .unwrap()
            .id,
        new
    );
    let edges = store.relations(&scope, new).unwrap();
    assert!(
        edges
            .iter()
            .any(|edge| edge.kind == RelationKind::Supersedes
                && edge.from_node_id == new
                && edge.to_node_id == old)
    );
    assert_eq!(
        MemoryStore::open(fixture.path())
            .unwrap()
            .count(&scope)
            .unwrap(),
        2
    );
}

#[test]
fn forgetting_and_missing_or_retagged_sources_immediately_remove_recall() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let sources: Vec<_> = (0..3)
        .map(|n| fixture.turn(&scope, &format!("来源{n}")))
        .collect();
    let mut store = fixture.store();
    let ids: Vec<_> = sources
        .iter()
        .enumerate()
        .map(|(index, source)| {
            let mut input = proposal(&scope, *source, "可撤销记忆");
            input.key = format!("key_{index}");
            let id = store.save_candidate(input).unwrap();
            store.confirm(id, &scope).unwrap();
            id
        })
        .collect();
    store.forget(ids[0], &scope).unwrap();
    store.forget(ids[0], &scope).unwrap();
    assert_eq!(
        store.get(ids[0], &scope).unwrap().status,
        MemoryStatus::Forgotten
    );
    let connection = Connection::open(fixture.path()).unwrap();
    connection
        .execute("DELETE FROM conversation_turns WHERE id=?1", [sources[1]])
        .unwrap();
    connection
        .execute(
            "UPDATE conversation_turns SET channel='qq:private' WHERE id=?1",
            [sources[2]],
        )
        .unwrap();
    assert!(store.recall_confirmed(&scope, 50).unwrap().is_empty());
    assert!(store.get(ids[1], &scope).is_err());
    drop(store);
    assert!(
        LongTermStore::open_existing(fixture.path())
            .unwrap()
            .recall_confirmed(&scope, 50)
            .unwrap()
            .is_empty()
    );
}

#[test]
fn graph_edges_are_typed_and_never_cross_conversation_scope() {
    let fixture = Fixture::new();
    let main = scope("main", "live", "viewer");
    let pet = scope("pet", "live", "viewer");
    let a = fixture.turn(&main, "main source");
    let a_second = fixture.turn(&main, "main second source");
    let b = fixture.turn(&pet, "pet source");
    let mut store = fixture.store();
    let first = store.save_candidate(proposal(&main, a, "甲")).unwrap();
    let second = store
        .save_candidate(proposal(&main, a_second, "乙"))
        .unwrap();
    let other = store.save_candidate(proposal(&pet, b, "丙")).unwrap();
    for kind in [RelationKind::Supports, RelationKind::RelatedTo] {
        store.add_relation(&main, first, second, kind).unwrap();
        assert!(store.add_relation(&main, first, other, kind).is_err());
    }
    assert_eq!(store.relations(&main, first).unwrap().len(), 2);
    assert!(store.relations(&pet, first).is_err());
    assert!(
        store
            .add_relation(&main, first, second, RelationKind::Supersedes)
            .is_err()
    );
}

#[test]
fn replay_is_canonical_idempotent_and_cannot_resurrect_a_forgotten_node() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let a = fixture.turn(&scope, "来源甲");
    let b = fixture.turn(&scope, "来源乙");
    let mut store = fixture.store();
    let mut input = proposal(&scope, a, "稳定的偏好");
    input.source_turn_ids = vec![b, a, b];
    let id = store.save_candidate(input.clone()).unwrap();
    assert_eq!(store.get(id, &scope).unwrap().source_turn_ids, vec![a, b]);
    input.source_turn_ids = vec![a, b];
    assert_eq!(store.save_candidate(input.clone()).unwrap(), id);
    let mut conflict = input.clone();
    conflict.content = "同来源组合不同内容".into();
    assert!(store.save_candidate(conflict).is_err());
    store.confirm(id, &scope).unwrap();
    store.forget(id, &scope).unwrap();
    drop(store);
    let mut store = LongTermStore::open_existing(fixture.path()).unwrap();
    assert!(matches!(
        store.save_candidate(input),
        Err(KnowledgeError::SourceWithdrawn)
    ));
    assert_eq!(
        store.get(id, &scope).unwrap().status,
        MemoryStatus::Forgotten
    );
    assert!(store.confirm(id, &scope).is_err());
    assert!(
        store
            .current_by_key(&scope, "favorite_food")
            .unwrap()
            .is_none()
    );
}

#[test]
fn source_getter_only_returns_the_actual_complete_scoped_turn() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let id = fixture.turn(&scope, "实际原问题");
    let store = fixture.store();
    let turn = store.source_turn(&scope, id).unwrap();
    assert_eq!(turn.id, id);
    assert_eq!(turn.scope, scope);
    assert_eq!(turn.question, "实际原问题");
    assert_eq!(turn.answer, "已听到。");
    let other = MemoryScope::new("pet", "live", "viewer").unwrap();
    assert!(store.source_turn(&other, id).is_err());
    assert!(store.source_turn(&scope, 99999).is_err());
}

#[test]
fn nonstandard_nocase_source_columns_cannot_merge_scope_identities() {
    let fixture = Fixture::new();
    let connection = Connection::open(fixture.path()).unwrap();
    connection
        .execute_batch(
            "DROP TABLE conversation_turns;
        CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id TEXT COLLATE NOCASE NOT NULL, channel TEXT COLLATE NOCASE NOT NULL,
        session_id TEXT COLLATE NOCASE NOT NULL, question TEXT NOT NULL,
        answer TEXT NOT NULL, created_at REAL NOT NULL);",
        )
        .unwrap();
    let original = scope("main", "live", "viewer");
    let source = fixture.turn(&original, "仅属于精确scope的来源");
    let mut store = fixture.store();
    for other in [
        scope("MAIN", "live", "viewer"),
        scope("main", "LIVE", "viewer"),
        scope("main", "live", "VIEWER"),
    ] {
        assert!(store.source_turn(&other, source).is_err());
        assert!(
            store
                .save_candidate(proposal(&other, source, "不应越界"))
                .is_err()
        );
    }
    let id = store
        .save_candidate(proposal(&original, source, "精确范围偏好"))
        .unwrap();
    store.confirm(id, &original).unwrap();
    connection
        .execute(
            "UPDATE conversation_turns SET session_id='VIEWER' WHERE id=?1",
            [source],
        )
        .unwrap();
    assert!(store.source_turn(&original, source).is_err());
    assert!(store.recall_confirmed(&original, 10).unwrap().is_empty());
    assert!(
        store
            .current_by_key(&original, "favorite_food")
            .unwrap()
            .is_none()
    );
}

#[test]
fn orphaned_current_key_can_be_explicitly_forgotten_before_replacement() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let old_source = fixture.turn(&scope, "旧来源");
    let new_source = fixture.turn(&scope, "新来源");
    let mut store = fixture.store();
    let old = store
        .save_candidate(proposal(&scope, old_source, "旧偏好"))
        .unwrap();
    store.confirm(old, &scope).unwrap();
    let replacement = store
        .save_candidate(proposal(&scope, new_source, "新偏好"))
        .unwrap();
    Connection::open(fixture.path())
        .unwrap()
        .execute("DELETE FROM conversation_turns WHERE id=?1", [old_source])
        .unwrap();
    assert!(
        store
            .current_by_key(&scope, "favorite_food")
            .unwrap()
            .is_none()
    );
    assert!(store.confirm(replacement, &scope).is_err());
    store.forget(old, &scope).unwrap();
    store.confirm(replacement, &scope).unwrap();
    assert_eq!(
        store
            .current_by_key(&scope, "favorite_food")
            .unwrap()
            .unwrap()
            .id,
        replacement
    );
}

#[test]
fn withdrawn_sources_cannot_be_relearned_or_recalled_through_a_different_node() {
    let fixture = Fixture::new();
    let scope = scope("main", "live", "viewer");
    let source = fixture.turn(&scope, "未来可能明确撤回的来源");
    let mut store = fixture.store();
    let first = store
        .save_candidate(proposal(&scope, source, "主偏好"))
        .unwrap();
    store.confirm(first, &scope).unwrap();
    let mut other = proposal(&scope, source, "另一条同来源事实");
    other.key = "other_fact".into();
    let second = store.save_candidate(other).unwrap();
    store.confirm(second, &scope).unwrap();
    store.forget(first, &scope).unwrap();
    assert!(store.recall_confirmed(&scope, 50).unwrap().is_empty());
    assert!(
        store
            .current_by_key(&scope, "other_fact")
            .unwrap()
            .is_none()
    );
    assert!(matches!(
        store.source_turn(&scope, source),
        Err(KnowledgeError::SourceWithdrawn)
    ));
    let mut replay = proposal(&scope, source, "不能换key重新学习");
    replay.key = "new_key".into();
    assert!(matches!(
        store.save_candidate(replay),
        Err(KnowledgeError::SourceWithdrawn)
    ));
    // The scoped operator audit archive is preserved separately from recall.
    assert_eq!(
        store.get(second, &scope).unwrap().status,
        MemoryStatus::Confirmed
    );
}

#[test]
fn an_index_name_cannot_impersonate_the_required_unique_partial_contract() {
    for (name, replacement) in [
        (
            "memory_current_key",
            "CREATE INDEX memory_current_key ON memory_nodes(content)",
        ),
        (
            "memory_candidate_identity",
            "CREATE UNIQUE INDEX memory_candidate_identity ON memory_nodes(id)",
        ),
        (
            "memory_sources_by_turn",
            "CREATE INDEX memory_sources_by_turn ON memory_sources(node_id)",
        ),
    ] {
        let fixture = Fixture::new();
        let _store = fixture.store();
        let connection = Connection::open(fixture.path()).unwrap();
        connection
            .execute_batch(&format!("DROP INDEX {name}; {replacement};"))
            .unwrap();
        assert!(
            LongTermStore::open_existing(fixture.path()).is_err(),
            "accepted wrong index {name}"
        );
        assert!(install_schema(fixture.path()).is_err());
    }
}

#[test]
fn canonical_indexes_cannot_hide_case_insensitive_scope_columns() {
    let fixture = Fixture::new();
    drop(fixture.store());
    let connection = Connection::open(fixture.path()).unwrap();
    let table_sql: String = connection
        .query_row(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='memory_nodes'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    let indexes: Vec<String> = connection
        .prepare("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='memory_nodes'")
        .unwrap()
        .query_map([], |row| row.get(0))
        .unwrap()
        .collect::<Result<_, _>>()
        .unwrap();
    connection.execute_batch("DROP TABLE memory_nodes").unwrap();
    connection
        .execute_batch(&table_sql.replace(
            "character_id TEXT NOT NULL",
            "character_id TEXT COLLATE NOCASE NOT NULL",
        ))
        .unwrap();
    for sql in indexes {
        connection.execute_batch(&sql).unwrap();
    }
    assert!(LongTermStore::open_existing(fixture.path()).is_err());
    assert!(install_schema(fixture.path()).is_err());
}

#[test]
fn schema_install_refuses_missing_bad_partial_and_future_version_databases() {
    let fixture = Fixture::new();
    let missing = fixture.0.join("missing/subdir/db");
    assert!(install_schema(&missing).is_err());
    assert!(!missing.parent().unwrap().exists());
    let invalid = fixture.0.join("invalid.db");
    fs::write(&invalid, b"not SQLite").unwrap();
    assert!(install_schema(&invalid).is_err());
    let connection = Connection::open(fixture.path()).unwrap();
    connection
        .execute_batch(
            "CREATE TABLE memory_nodes (sentinel TEXT); INSERT INTO memory_nodes VALUES ('keep');",
        )
        .unwrap();
    assert!(install_schema(fixture.path()).is_err());
    let value: String = connection
        .query_row("SELECT sentinel FROM memory_nodes", [], |row| row.get(0))
        .unwrap();
    assert_eq!(value, "keep");
    connection.execute_batch("DROP TABLE memory_nodes").unwrap();
    install_schema(fixture.path()).unwrap();
    connection
        .execute_batch("UPDATE memory_schema SET version=2 WHERE id=1")
        .unwrap();
    assert!(LongTermStore::open_existing(fixture.path()).is_err());
    assert!(install_schema(fixture.path()).is_err());
}
