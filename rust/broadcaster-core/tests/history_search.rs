use deepseek_broadcaster_core::history_search::{
    HistorySearch, MAX_SHORT_CANDIDATES, SearchError, SearchStrategy, install_schema,
};
use deepseek_broadcaster_core::memory::MemoryScope;
use rusqlite::{Connection, params};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

static NEXT: AtomicU64 = AtomicU64::new(0);
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!(
            "history-search-{}-{stamp}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
    fn database(&self) -> PathBuf {
        let path = self.0.join("synthetic.db");
        Connection::open(&path).unwrap().execute_batch(
            "CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,
             character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,
             question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);
             CREATE INDEX conversation_scope ON conversation_turns(character_id,channel,session_id,id);
             CREATE TABLE legacy_audit(note TEXT NOT NULL); INSERT INTO legacy_audit VALUES('untouched');
             PRAGMA user_version=71;"
        ).unwrap();
        path
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn scope(character: &str, channel: &str, viewer: &str) -> MemoryScope {
    MemoryScope::new(character, channel, viewer).unwrap()
}
fn own_scope() -> MemoryScope {
    scope("main", "live", "viewer")
}
fn insert(connection: &Connection, scope: &MemoryScope, q: &str, a: &str) -> i64 {
    connection.execute("INSERT INTO conversation_turns(character_id,channel,session_id,question,answer,created_at) VALUES(?1,?2,?3,?4,?5,?6)",
        params![scope.character_id(),scope.channel(),scope.session_id(),q,a,123.5]).unwrap();
    connection.last_insert_rowid()
}

#[test]
fn installation_is_explicit_idempotent_and_preserves_old_rows_schema_and_user_version() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    let id = insert(&c, &own_scope(), "旧的白米饭记忆", "完整旧回答");
    let before: String = c
        .query_row(
            "SELECT sql FROM sqlite_master WHERE name='conversation_turns'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert!(matches!(
        HistorySearch::open_existing(&path),
        Err(SearchError::MissingIndex)
    ));
    install_schema(&path).unwrap();
    install_schema(&path).unwrap();
    let after: String = c
        .query_row(
            "SELECT sql FROM sqlite_master WHERE name='conversation_turns'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(before, after);
    assert_eq!(
        c.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        71
    );
    assert_eq!(
        c.query_row("SELECT note FROM legacy_audit", [], |r| r
            .get::<_, String>(0))
            .unwrap(),
        "untouched"
    );
    let found = HistorySearch::open_existing(&path)
        .unwrap()
        .search(&own_scope(), "白米饭", 10)
        .unwrap();
    assert_eq!(found.strategy, SearchStrategy::TrigramLiteral);
    assert_eq!(found.hits[0].turn.id, id);
    assert_eq!(found.hits[0].turn.question, "旧的白米饭记忆");
    assert_eq!(found.hits[0].turn.answer, "完整旧回答");
    assert_eq!(found.hits[0].turn.created_at, 123.5);
    assert!(found.hits[0].rank.is_finite());
}

#[test]
fn chinese_fts_recalls_old_history_beyond_the_recent_context_window_and_reopens() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    let old = insert(&c, &own_scope(), "最初约好了白米饭", "这条要一直留着");
    for _ in 0..120 {
        insert(&c, &own_scope(), "后来的普通聊天", "清水");
    }
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    assert_eq!(
        search.search(&own_scope(), "白米饭", 1).unwrap().hits[0]
            .turn
            .id,
        old
    );
    drop(search);
    assert_eq!(
        HistorySearch::open_existing(&path)
            .unwrap()
            .search(&own_scope(), "白米饭", 1)
            .unwrap()
            .hits[0]
            .turn
            .id,
        old
    );
    assert_eq!(
        c.query_row("SELECT count(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        121
    );
}

#[test]
fn scope_is_mandatory_and_isolates_characters_channels_viewers_and_qq_accounts() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    let scopes = [
        own_scope(),
        scope("pet", "live", "viewer"),
        scope("main", "qq:one", "viewer"),
        scope("main", "live", "other"),
        scope("main", "qq:two", "viewer"),
    ];
    let mut ids = Vec::new();
    for s in &scopes {
        ids.push(insert(&c, s, "同一条白米饭记忆", "相同长度回答"));
    }
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    for (s, id) in scopes.iter().zip(ids) {
        let result = search.search(s, "白米饭", 50).unwrap();
        assert_eq!(result.hits.len(), 1);
        assert_eq!(result.hits[0].turn.id, id);
        assert_eq!(&result.hits[0].turn.scope, s);
    }
}

#[test]
fn triggers_keep_insert_update_delete_id_changes_and_scope_changes_consistent() {
    let f = Fixture::new();
    let path = f.database();
    install_schema(&path).unwrap();
    let c = Connection::open(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    let id = insert(&c, &own_scope(), "现在吃白米饭", "好呀");
    assert_eq!(
        search
            .search(&own_scope(), "白米饭", 50)
            .unwrap()
            .hits
            .len(),
        1
    );
    c.execute(
        "UPDATE conversation_turns SET question='后来吃小米粥',id=100 WHERE id=?",
        [id],
    )
    .unwrap();
    assert!(
        search
            .search(&own_scope(), "白米饭", 50)
            .unwrap()
            .hits
            .is_empty()
    );
    assert_eq!(
        search.search(&own_scope(), "小米粥", 50).unwrap().hits[0]
            .turn
            .id,
        100
    );
    c.execute(
        "UPDATE conversation_turns SET channel='qq:one' WHERE id=100",
        [],
    )
    .unwrap();
    assert!(
        search
            .search(&own_scope(), "小米粥", 50)
            .unwrap()
            .hits
            .is_empty()
    );
    assert_eq!(
        search
            .search(&scope("main", "qq:one", "viewer"), "小米粥", 50)
            .unwrap()
            .hits
            .len(),
        1
    );
    c.execute("DELETE FROM conversation_turns WHERE id=100", [])
        .unwrap();
    assert!(
        search
            .search(&scope("main", "qq:one", "viewer"), "小米粥", 50)
            .unwrap()
            .hits
            .is_empty()
    );
}

#[test]
fn short_queries_scan_the_whole_bounded_scope_instead_of_only_the_latest_rows() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    let old = insert(&c, &own_scope(), "最早的一碗米饭", "珍惜");
    for _ in 0..120 {
        insert(&c, &own_scope(), "后续的话题", "清水");
    }
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    for query in ["饭", "米饭"] {
        let found = search.search(&own_scope(), query, 50).unwrap();
        assert_eq!(found.strategy, SearchStrategy::ExactSubstring);
        assert_eq!(found.hits.len(), 1);
        assert_eq!(found.hits[0].turn.id, old);
        assert_eq!(found.hits[0].rank, 1.0);
    }
}

#[test]
fn overly_broad_short_queries_fail_explicitly_without_a_partial_recent_result() {
    let f = Fixture::new();
    let path = f.database();
    let mut c = Connection::open(&path).unwrap();
    let tx = c.transaction().unwrap();
    for _ in 0..=MAX_SHORT_CANDIDATES {
        insert(&tx, &own_scope(), "字", "答");
    }
    insert(&tx, &scope("pet", "live", "viewer"), "字", "答");
    tx.commit().unwrap();
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    assert_eq!(
        search.search(&own_scope(), "字", 50),
        Err(SearchError::ShortQueryTooBroad)
    );
    assert_eq!(
        search
            .search(&scope("pet", "live", "viewer"), "字", 50)
            .unwrap()
            .hits
            .len(),
        1
    );
    assert!(
        search
            .search(&own_scope(), "白米饭", 50)
            .unwrap()
            .hits
            .is_empty()
    );
}

#[test]
fn caller_match_operators_quotes_and_sql_are_only_literal_text() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    insert(&c, &own_scope(), "alpha", "beta");
    let literal = insert(&c, &own_scope(), "alpha OR beta", "literal");
    let quoted = insert(&c, &own_scope(), "alpha\" OR beta", "literal");
    let wild = insert(&c, &own_scope(), "answer:needle*", "literal");
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    for (query, id) in [
        ("alpha OR beta", literal),
        ("alpha\" OR beta", quoted),
        ("answer:needle*", wild),
    ] {
        let result = search.search(&own_scope(), query, 50).unwrap();
        assert_eq!(result.hits.len(), 1);
        assert_eq!(result.hits[0].turn.id, id);
    }
    assert!(
        search
            .search(&own_scope(), "\";DROP TABLE conversation_turns;--", 50)
            .unwrap()
            .hits
            .is_empty()
    );
    assert_eq!(
        c.query_row("SELECT count(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        4
    );
}

#[test]
fn query_and_limit_validation_are_bounded_and_do_not_leak_query_text_in_errors() {
    let f = Fixture::new();
    let path = f.database();
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    for query in [
        "".to_owned(),
        "  ".to_owned(),
        "private-sentinel\n".to_owned(),
        "字".repeat(257),
        "x\0y".to_owned(),
    ] {
        let error = search.search(&own_scope(), &query, 1).unwrap_err();
        assert_eq!(error, SearchError::InvalidQuery);
        assert!(!format!("{error:?} {error}").contains("private-sentinel"));
    }
    for limit in [0, 51] {
        assert_eq!(
            search.search(&own_scope(), "白米饭", limit),
            Err(SearchError::InvalidLimit)
        );
    }
}

#[test]
fn equal_rank_is_stably_ordered_by_descending_turn_id() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    let first = insert(&c, &own_scope(), "一起吃白米饭", "相同答案");
    let second = insert(&c, &own_scope(), "一起吃白米饭", "相同答案");
    install_schema(&path).unwrap();
    let found = HistorySearch::open_existing(&path)
        .unwrap()
        .search(&own_scope(), "白米饭", 2)
        .unwrap();
    assert_eq!(
        found.hits.iter().map(|h| h.turn.id).collect::<Vec<_>>(),
        vec![second, first]
    );
    assert_eq!(found.hits[0].rank, found.hits[1].rank);
}

#[test]
fn missing_changed_trigger_or_version_is_rejected_including_after_open() {
    let f = Fixture::new();
    let path = f.database();
    install_schema(&path).unwrap();
    let c = Connection::open(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    c.execute_batch("DROP TRIGGER conversation_history_fts_ai")
        .unwrap();
    assert_eq!(
        search.search(&own_scope(), "白米饭", 1),
        Err(SearchError::InvalidIndexSchema)
    );
    assert!(matches!(
        HistorySearch::open_existing(&path),
        Err(SearchError::InvalidIndexSchema)
    ));
    assert_eq!(install_schema(&path), Err(SearchError::InvalidIndexSchema));
    c.execute_batch("CREATE TRIGGER conversation_history_fts_ai AFTER INSERT ON conversation_turns BEGIN SELECT 1; END").unwrap();
    assert!(HistorySearch::open_existing(&path).is_err());
    let version_fixture = Fixture::new();
    let version_path = version_fixture.database();
    install_schema(&version_path).unwrap();
    let version_connection = Connection::open(&version_path).unwrap();
    let version_search = HistorySearch::open_existing(&version_path).unwrap();
    version_connection
        .execute(
            "UPDATE conversation_history_search_meta SET schema_version=2",
            [],
        )
        .unwrap();
    assert_eq!(
        version_search.search(&own_scope(), "白米饭", 1),
        Err(SearchError::InvalidIndexSchema)
    );
    assert_eq!(
        install_schema(&version_path),
        Err(SearchError::InvalidIndexSchema)
    );
    assert_eq!(
        version_connection
            .query_row(
                "SELECT schema_version FROM conversation_history_search_meta",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        2
    );
}

#[test]
fn absent_corrupt_incompatible_and_symlink_databases_are_never_created_or_replaced() {
    let f = Fixture::new();
    let missing = f.0.join("missing.db");
    assert_eq!(install_schema(&missing), Err(SearchError::InvalidPath));
    assert!(!missing.exists());
    assert!(HistorySearch::open_existing(&missing).is_err());
    assert!(!missing.exists());
    let corrupt = f.0.join("bad.db");
    fs::write(&corrupt, b"synthetic-corrupt").unwrap();
    assert!(install_schema(&corrupt).is_err());
    assert_eq!(fs::read(&corrupt).unwrap(), b"synthetic-corrupt");
    let empty = f.0.join("empty.db");
    let c = Connection::open(&empty).unwrap();
    assert_eq!(install_schema(&empty), Err(SearchError::InvalidBaseSchema));
    assert_eq!(
        c.query_row("SELECT count(*) FROM sqlite_master", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        0
    );
    #[cfg(unix)]
    {
        let good = f.database();
        let link = f.0.join("link.db");
        std::os::unix::fs::symlink(&good, &link).unwrap();
        assert!(install_schema(&link).is_err());
        assert!(HistorySearch::open_existing(&link).is_err());
        let directory = f.0.join("directory-link");
        std::os::unix::fs::symlink(&f.0, &directory).unwrap();
        assert!(install_schema(directory.join("synthetic.db")).is_err());
    }
}

#[test]
fn migration_commit_lock_failure_rolls_back_every_new_object_and_preserves_original_rows() {
    let f = Fixture::new();
    let path = f.database();
    let reader = Connection::open(&path).unwrap();
    insert(&reader, &own_scope(), "旧的白米饭", "不要丢");
    reader
        .execute_batch("BEGIN;SELECT * FROM conversation_turns;")
        .unwrap();
    let started = Instant::now();
    assert!(install_schema(&path).is_err());
    assert!(
        started.elapsed() >= Duration::from_millis(350)
            && started.elapsed() < Duration::from_secs(3)
    );
    reader.execute_batch("ROLLBACK").unwrap();
    assert_eq!(
        reader
            .query_row(
                "SELECT count(*) FROM sqlite_master WHERE name LIKE 'conversation_history_%'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        0
    );
    assert_eq!(
        reader
            .query_row("SELECT question FROM conversation_turns", [], |r| r
                .get::<_, String>(0))
            .unwrap(),
        "旧的白米饭"
    );
    install_schema(&path).unwrap();
    assert_eq!(
        HistorySearch::open_existing(&path)
            .unwrap()
            .search(&own_scope(), "白米饭", 1)
            .unwrap()
            .hits
            .len(),
        1
    );
}

#[test]
fn other_scope_corpus_statistics_never_change_rank_or_order() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    insert(&c, &own_scope(), "先前吃白米饭", "短答案");
    insert(&c, &own_scope(), "后来吃白米饭", "长一点的答案");
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    let before = search.search(&own_scope(), "白米饭", 50).unwrap();
    for _ in 0..100 {
        insert(
            &c,
            &scope("pet", "qq:private", "other"),
            &"白米饭".repeat(20),
            "私聊合成哨兵",
        );
    }
    assert_eq!(search.search(&own_scope(), "白米饭", 50).unwrap(), before);
    assert!(before.hits.iter().all(|hit| hit.rank == 1.0));
}

#[test]
fn original_nocase_columns_do_not_fold_different_identity_scopes() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    c.execute_batch(
        "DROP TABLE conversation_turns;CREATE TABLE conversation_turns(
        id INTEGER PRIMARY KEY, character_id TEXT COLLATE NOCASE NOT NULL,
        channel TEXT COLLATE NOCASE NOT NULL, session_id TEXT COLLATE NOCASE NOT NULL,
        question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);",
    )
    .unwrap();
    let scopes = [
        scope("main", "live", "Alice"),
        scope("MAIN", "live", "Alice"),
        scope("main", "LIVE", "Alice"),
        scope("main", "live", "alice"),
    ];
    let ids: Vec<_> = scopes
        .iter()
        .map(|s| insert(&c, s, "白米饭", "合成相同回答"))
        .collect();
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    for (s, id) in scopes.iter().zip(ids) {
        for query in ["白米饭", "饭"] {
            let result = search.search(s, query, 50).unwrap();
            assert_eq!(result.hits.len(), 1);
            assert_eq!(result.hits[0].turn.id, id);
        }
    }
    assert!(
        search
            .search(&scope("main", "live", "Alice' OR 1=1 --"), "白米饭", 50)
            .unwrap()
            .hits
            .is_empty()
    );
}

#[test]
fn short_scan_cap_is_inclusive_and_wildcards_remain_exact_characters() {
    let f = Fixture::new();
    let path = f.database();
    let mut c = Connection::open(&path).unwrap();
    let tx = c.transaction().unwrap();
    for _ in 0..MAX_SHORT_CANDIDATES {
        insert(&tx, &own_scope(), "字", "答");
    }
    let escaped = scope("main", "live", "wildcard");
    let id = insert(&tx, &escaped, "literal%_characters", "字");
    insert(&tx, &escaped, "ordinary characters", "字");
    tx.commit().unwrap();
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    assert_eq!(
        search.search(&own_scope(), "字", 50).unwrap().hits.len(),
        50
    );
    let result = search.search(&escaped, "%_", 50).unwrap();
    assert_eq!(result.hits.len(), 1);
    assert_eq!(result.hits[0].turn.id, id);
}

#[test]
fn explicit_reinstall_detects_external_content_drift_without_rewriting_old_turns() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    insert(&c, &own_scope(), "旧白米饭", "旧回答");
    install_schema(&path).unwrap();
    let trigger: String = c
        .query_row(
            "SELECT sql FROM sqlite_master WHERE name='conversation_history_fts_ai'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    c.execute_batch("DROP TRIGGER conversation_history_fts_ai")
        .unwrap();
    insert(&c, &own_scope(), "漏索引小米粥", "原问答必须保留");
    c.execute_batch(&trigger).unwrap();
    assert_eq!(install_schema(&path), Err(SearchError::InvalidIndexSchema));
    assert_eq!(
        c.query_row("SELECT count(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        2
    );
    assert_eq!(
        c.query_row(
            "SELECT answer FROM conversation_turns WHERE id=2",
            [],
            |r| r.get::<_, String>(0)
        )
        .unwrap(),
        "原问答必须保留"
    );
}

fn proposal_for(
    scope: &MemoryScope,
    turn: i64,
    content: &str,
) -> deepseek_broadcaster_core::knowledge::Proposal {
    use deepseek_broadcaster_core::knowledge::{MemoryKind, MemoryOrigin, Proposal};
    Proposal {
        scope: scope.clone(),
        kind: MemoryKind::Fact,
        key: "food".into(),
        content: content.into(),
        source_turn_ids: vec![turn],
        origin: MemoryOrigin::UserStatement,
        confidence: 1.0,
    }
}

#[test]
fn forgotten_and_superseded_sources_never_reappear_via_fts_or_short_substrings() {
    use deepseek_broadcaster_core::knowledge::{self, LongTermStore};
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    let old = insert(&c, &own_scope(), "以前爱吃白米饭", "旧回答");
    let new = insert(&c, &own_scope(), "后来爱吃小米粥", "新回答");
    install_schema(&path).unwrap();
    knowledge::install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    let mut knowledge = LongTermStore::open_existing(&path).unwrap();
    let a = knowledge
        .save_candidate(proposal_for(&own_scope(), old, "以前的偏好"))
        .unwrap();
    knowledge.confirm(a, &own_scope()).unwrap();
    let b = knowledge
        .save_candidate(proposal_for(&own_scope(), new, "更正后的偏好"))
        .unwrap();
    assert_eq!(
        search.search(&own_scope(), "白米饭", 1).unwrap().hits.len(),
        1
    );
    knowledge.supersede(a, b, &own_scope()).unwrap();
    for query in ["白米饭", "米饭"] {
        assert!(
            search
                .search(&own_scope(), query, 50)
                .unwrap()
                .hits
                .is_empty()
        );
    }
    assert_eq!(
        search.search(&own_scope(), "小米粥", 50).unwrap().hits[0]
            .turn
            .id,
        new
    );
    knowledge.forget(b, &own_scope()).unwrap();
    for query in ["小米粥", "米"] {
        assert!(
            search
                .search(&own_scope(), query, 50)
                .unwrap()
                .hits
                .is_empty()
        );
    }
    assert_eq!(
        c.query_row("SELECT count(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        2
    );
}

#[test]
fn short_query_candidate_budget_counts_only_visible_sources() {
    use deepseek_broadcaster_core::knowledge::{self, LongTermStore};
    let f = Fixture::new();
    let path = f.database();
    let mut c = Connection::open(&path).unwrap();
    let tx = c.transaction().unwrap();
    let hidden = insert(&tx, &own_scope(), "字", "答");
    for _ in 0..MAX_SHORT_CANDIDATES {
        insert(&tx, &own_scope(), "字", "答");
    }
    tx.commit().unwrap();
    install_schema(&path).unwrap();
    knowledge::install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    assert_eq!(
        search.search(&own_scope(), "字", 1),
        Err(SearchError::ShortQueryTooBroad)
    );
    let mut knowledge = LongTermStore::open_existing(&path).unwrap();
    let node = knowledge
        .save_candidate(proposal_for(&own_scope(), hidden, "不再召回"))
        .unwrap();
    knowledge.forget(node, &own_scope()).unwrap();
    let result = search.search(&own_scope(), "字", 50).unwrap();
    assert_eq!(result.hits.len(), 50);
    assert!(result.hits.iter().all(|hit| hit.turn.id != hidden));
    assert_eq!(
        c.query_row("SELECT count(*) FROM conversation_turns", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        (MAX_SHORT_CANDIDATES + 1) as i64
    );
}

#[test]
fn half_installed_knowledge_visibility_schema_fails_closed() {
    let f = Fixture::new();
    let path = f.database();
    let c = Connection::open(&path).unwrap();
    insert(&c, &own_scope(), "白米饭", "原话");
    install_schema(&path).unwrap();
    let search = HistorySearch::open_existing(&path).unwrap();
    c.execute_batch("CREATE TABLE memory_nodes(id INTEGER PRIMARY KEY,status TEXT)")
        .unwrap();
    assert!(search.search(&own_scope(), "白米饭", 1).is_err());
    assert!(search.search(&own_scope(), "饭", 1).is_err());
}
