use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use deepseek_broadcaster_core::runtime::{
    Character, CommitError, ControlAction, Event, EventKind, Runtime, RuntimeConfig, RuntimeError,
};
use rusqlite::{Connection, ErrorCode};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

static NEXT: AtomicU64 = AtomicU64::new(0);

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "broadcaster-memory-{}-{stamp}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        Self(root)
    }

    fn database(&self) -> PathBuf {
        let path = self.0.join("synthetic.db");
        Connection::open(&path)
            .unwrap()
            .execute_batch(
                "CREATE TABLE conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    character_id TEXT NOT NULL, channel TEXT NOT NULL,
                    session_id TEXT NOT NULL, question TEXT NOT NULL,
                    answer TEXT NOT NULL, created_at REAL NOT NULL);
                CREATE INDEX conversation_scope ON
                    conversation_turns(character_id,channel,session_id,id);",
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

fn scope(character: &str, channel: &str, session: &str) -> MemoryScope {
    MemoryScope::new(character, channel, session).unwrap()
}

#[test]
fn role_channel_and_viewer_scopes_remain_separate() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scopes = [
        scope("main", "live", "viewer:1"),
        scope("pet", "live", "viewer:1"),
        scope("main", "qq:app1", "viewer:1"),
        scope("main", "live", "viewer:2"),
        scope("main", "qq:app2", "viewer:1"),
    ];
    for (index, scope) in scopes.iter().enumerate() {
        store
            .save_turn(scope, &format!("问题{index}"), &format!("回答{index}"))
            .unwrap();
    }
    for (index, scope) in scopes.iter().enumerate() {
        let turns = store.history(scope, 50).unwrap();
        assert_eq!(turns.len(), 1);
        assert_eq!(turns[0].scope, *scope);
        assert_eq!(turns[0].question, format!("问题{index}"));
        assert_eq!(turns[0].answer, format!("回答{index}"));
        assert_eq!(store.count(scope).unwrap(), 1);
    }
    assert_eq!(
        store.count(&scope("pet", "qq:app1", "viewer:1")).unwrap(),
        0
    );
}

#[test]
fn reopening_restores_complete_unicode_turns_with_persistent_ids_and_timestamps() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let scope = scope("main", "live", "观众：🐋");
    let question = "白米饭呢？\n'); DROP TABLE conversation_turns; --";
    let answer = "给你留了半碗。♪🐋\n第二行完整保留。";
    let saved = {
        let mut store = MemoryStore::open(&database).unwrap();
        let saved = store.save_turn(&scope, question, answer).unwrap();
        assert!(saved.id > 0);
        assert!(saved.created_at.is_finite() && saved.created_at > 0.0);
        saved
    };
    let store = MemoryStore::open(&database).unwrap();
    assert_eq!(store.history(&scope, 1).unwrap(), vec![saved]);
    assert_eq!(store.count(&scope).unwrap(), 1);
}

#[test]
fn history_matches_python_insertion_order_even_when_timestamps_go_backwards() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let connection = Connection::open(&database).unwrap();
    for (question, timestamp) in [("first", 30.0), ("second", 20.0), ("third", 10.0)] {
        connection
            .execute(
                "INSERT INTO conversation_turns
                (character_id,channel,session_id,question,answer,created_at)
                VALUES ('main','live','viewer',?1,'answer',?2)",
                rusqlite::params![question, timestamp],
            )
            .unwrap();
    }
    let store = MemoryStore::open(&database).unwrap();
    let turns = store.history(&scope("main", "live", "viewer"), 2).unwrap();
    assert_eq!(
        turns
            .iter()
            .map(|turn| turn.question.as_str())
            .collect::<Vec<_>>(),
        vec!["second", "third"]
    );
    assert_eq!(
        turns.iter().map(|turn| turn.created_at).collect::<Vec<_>>(),
        vec![20.0, 10.0]
    );
}

#[test]
fn context_limits_do_not_delete_the_archive_or_accept_out_of_range_limits() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("pet", "live", "viewer");
    for number in 0..55 {
        store
            .save_turn(&scope, &number.to_string(), "answer")
            .unwrap();
    }
    let history = store.history(&scope, 50).unwrap();
    assert_eq!(history.len(), 50);
    assert_eq!(history[0].question, "5");
    assert_eq!(history[49].question, "54");
    assert!(store.history(&scope, 0).is_err());
    assert!(store.history(&scope, 51).is_err());
    assert_eq!(store.count(&scope).unwrap(), 55);
}

#[test]
fn scope_validation_preserves_exact_ids_without_trimming_or_unicode_normalization() {
    let exact = scope(" main ", "qq:app1", "观众 e\u{301}");
    assert_eq!(exact.character_id(), " main ");
    assert_eq!(exact.channel(), "qq:app1");
    assert_eq!(exact.session_id(), "观众 e\u{301}");
    assert_ne!(exact, scope("main", "qq:app1", "观众 é"));
    assert_ne!(
        scope("main", "live", "e\u{301}"),
        scope("main", "live", "é")
    );
    for invalid in ["", "   ", "main\n", "x\0y", "\u{7f}"] {
        assert!(MemoryScope::new(invalid, "live", "viewer").is_err());
        assert!(MemoryScope::new("main", invalid, "viewer").is_err());
        assert!(MemoryScope::new("main", "live", invalid).is_err());
    }
    assert!(MemoryScope::new("a".repeat(65), "live", "viewer").is_err());
    assert!(MemoryScope::new("main", "a".repeat(65), "viewer").is_err());
    assert!(MemoryScope::new("main", "live", "a".repeat(257)).is_err());
    assert!(MemoryScope::new("鲸".repeat(64), "渠".repeat(64), "观".repeat(256)).is_ok());
}

#[test]
fn a_failed_insert_rolls_back_trigger_side_effects_and_leaves_prior_history_unchanged() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    let saved = store
        .save_turn(&scope, "old question", "old answer")
        .unwrap();
    let connection = Connection::open(&database).unwrap();
    connection
        .execute_batch(
            "CREATE TRIGGER synthetic_write_failure AFTER INSERT ON conversation_turns
        WHEN NEW.answer='reject'
        BEGIN
            UPDATE conversation_turns SET answer='must roll back' WHERE id=1;
            SELECT RAISE(FAIL, 'synthetic memory failure');
        END;",
        )
        .unwrap();
    assert!(store.save_turn(&scope, "new question", "reject").is_err());
    assert_eq!(store.history(&scope, 50).unwrap(), vec![saved]);
    assert_eq!(store.count(&scope).unwrap(), 1);
    store
        .save_turn(&scope, "retry question", "complete answer")
        .unwrap();
    assert_eq!(store.count(&scope).unwrap(), 2);
}

#[test]
fn a_sqlite_trigger_ignoring_the_insert_cannot_report_an_old_id_as_a_new_turn() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    let prior = store
        .save_turn(&scope, "old question", "kept answer")
        .unwrap();
    Connection::open(&database)
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER ignore_new_turn BEFORE INSERT ON conversation_turns
        BEGIN SELECT RAISE(IGNORE); END;",
        )
        .unwrap();
    assert!(
        store
            .save_turn(&scope, "ignored question", "not saved")
            .is_err()
    );
    assert_eq!(store.history(&scope, 50).unwrap(), vec![prior]);
    assert_eq!(store.count(&scope).unwrap(), 1);
}

#[test]
fn empty_or_unfinished_turns_do_not_enter_durable_memory() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    for (question, answer) in [("", "answer"), ("question", ""), ("question", " \n ")] {
        assert!(store.save_turn(&scope, question, answer).is_err());
    }
    assert_eq!(store.count(&scope).unwrap(), 0);
}

#[test]
fn missing_corrupt_or_incompatible_databases_are_rejected_without_creating_a_schema() {
    let fixture = Fixture::new();
    let missing = fixture.0.join("missing/subdir/memory.db");
    assert!(MemoryStore::open(&missing).is_err());
    assert!(!missing.parent().unwrap().exists());
    let corrupt = fixture.0.join("corrupt.db");
    let bytes = b"synthetic bytes, not a SQLite database";
    fs::write(&corrupt, bytes).unwrap();
    assert!(MemoryStore::open(&corrupt).is_err());
    assert_eq!(fs::read(&corrupt).unwrap(), bytes);
    let incompatible = fixture.0.join("incompatible.db");
    let connection = Connection::open(&incompatible).unwrap();
    connection
        .execute_batch(
            "CREATE TABLE retained_data (answer TEXT); INSERT INTO retained_data VALUES ('keep');",
        )
        .unwrap();
    assert!(MemoryStore::open(&incompatible).is_err());
    let created: i64 = connection
        .query_row(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='conversation_turns'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(created, 0);
    let retained: String = connection
        .query_row("SELECT answer FROM retained_data", [], |row| row.get(0))
        .unwrap();
    assert_eq!(retained, "keep");
    assert!(MemoryStore::open(&fixture.0).is_err());
}

#[cfg(unix)]
#[test]
fn database_and_parent_directory_symlinks_are_not_followed() {
    use std::os::unix::fs::symlink;
    let fixture = Fixture::new();
    let database = fixture.database();
    let link = fixture.0.join("linked.db");
    symlink(&database, &link).unwrap();
    assert!(MemoryStore::open(&link).is_err());
    let parent_link = fixture.0.join("linked-parent");
    symlink(&fixture.0, &parent_link).unwrap();
    assert!(MemoryStore::open(parent_link.join("synthetic.db")).is_err());
}

#[test]
fn a_competing_writer_times_out_without_inserting_or_resetting_old_memory() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("pet", "qq:app1", "viewer");
    let prior = store.save_turn(&scope, "old", "kept").unwrap();
    let writer = Connection::open(&database).unwrap();
    writer.execute_batch("BEGIN IMMEDIATE").unwrap();
    let started = Instant::now();
    let failure = store.save_turn(&scope, "new", "not committed").unwrap_err();
    let elapsed = started.elapsed();
    assert!(
        elapsed < Duration::from_secs(3),
        "busy wait was {elapsed:?}"
    );
    assert_eq!(failure.sqlite_error_code(), Some(ErrorCode::DatabaseBusy));
    writer.execute_batch("ROLLBACK").unwrap();
    assert_eq!(store.history(&scope, 50).unwrap(), vec![prior]);
    assert_eq!(store.count(&scope).unwrap(), 1);
}

#[test]
fn a_failed_commit_rolls_back_the_insert_and_allows_a_later_clean_turn() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    let prior = store
        .save_turn(&scope, "old question", "kept answer")
        .unwrap();
    // A shared reader permits the INSERT's RESERVED lock but blocks COMMIT's
    // EXCLUSIVE lock in this fixture's default rollback-journal mode.
    let reader = Connection::open(&database).unwrap();
    reader
        .execute_batch("BEGIN; SELECT COUNT(*) FROM conversation_turns;")
        .unwrap();
    let failure = store
        .save_turn(&scope, "failed commit", "must roll back")
        .unwrap_err();
    assert_eq!(failure.sqlite_error_code(), Some(ErrorCode::DatabaseBusy));
    reader.execute_batch("ROLLBACK").unwrap();
    assert_eq!(store.history(&scope, 50).unwrap(), vec![prior]);
    store
        .save_turn(&scope, "later question", "complete answer")
        .unwrap();
    assert_eq!(store.count(&scope).unwrap(), 2);
}

fn runtime_event(question: &str) -> Event<String> {
    Event {
        character: Character::Main,
        kind: EventKind::Comment,
        priority: 0,
        payload: question.to_owned(),
    }
}

#[test]
fn cancelled_runtime_leases_cannot_commit_to_the_real_temporary_database() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    for action in [
        ControlAction::Pause,
        ControlAction::ClearChat,
        ControlAction::Estop,
    ] {
        let mut runtime = Runtime::new(RuntimeConfig {
            min_input_interval: Duration::ZERO,
            ..Default::default()
        })
        .unwrap();
        runtime
            .admit(runtime_event("cancelled question"), Duration::ZERO)
            .unwrap();
        let old = runtime.start_next(Duration::ZERO).unwrap();
        runtime.reserve_model_request(&old).unwrap();
        runtime.control(action).unwrap();
        if action == ControlAction::Estop {
            runtime.control(ControlAction::Reset).unwrap();
        }
        runtime.control(ControlAction::Resume).unwrap();
        let mut called = false;
        let result = runtime.commit_with(&old, |event| {
            called = true;
            store.save_turn(&scope, &event.payload, "late answer")
        });
        assert!(matches!(
            result,
            Err(CommitError::Rejected(RuntimeError::StaleLease))
        ));
        assert!(!called);
        assert!(!runtime.status().inflight);
        assert_eq!(runtime.status().model_requests, 1);
        assert_eq!(store.count(&scope).unwrap(), 0);
    }
}

#[test]
fn a_current_runtime_lease_persists_exactly_one_complete_pair() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    let mut runtime = Runtime::new(RuntimeConfig::default()).unwrap();
    runtime
        .admit(runtime_event("current question"), Duration::ZERO)
        .unwrap();
    let current = runtime.start_next(Duration::ZERO).unwrap();
    let saved = runtime
        .commit_with(&current, |event| {
            store.save_turn(&scope, &event.payload, "complete answer")
        })
        .unwrap();
    assert_eq!(store.history(&scope, 50).unwrap(), vec![saved]);
    let duplicate = runtime.commit_with(&current, |event| {
        store.save_turn(&scope, &event.payload, "must not be saved twice")
    });
    assert!(matches!(
        duplicate,
        Err(CommitError::Rejected(RuntimeError::StaleLease))
    ));
    assert_eq!(store.count(&scope).unwrap(), 1);
}

#[test]
fn runtime_database_callback_failure_is_not_reported_as_completion() {
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut store = MemoryStore::open(&database).unwrap();
    let scope = scope("main", "live", "viewer");
    let prior = store.save_turn(&scope, "old", "keep").unwrap();
    Connection::open(&database)
        .unwrap()
        .execute_batch(
            "CREATE TRIGGER reject_runtime_turn BEFORE INSERT ON conversation_turns
        BEGIN SELECT RAISE(ABORT, 'synthetic rejected completion'); END;",
        )
        .unwrap();
    let mut runtime = Runtime::new(RuntimeConfig::default()).unwrap();
    runtime
        .admit(runtime_event("failed completion"), Duration::ZERO)
        .unwrap();
    let current = runtime.start_next(Duration::ZERO).unwrap();
    let result = runtime.commit_with(&current, |event| {
        store.save_turn(&scope, &event.payload, "complete but rejected answer")
    });
    assert!(matches!(result, Err(CommitError::Callback(_))));
    assert!(!runtime.status().inflight);
    assert_eq!(store.history(&scope, 50).unwrap(), vec![prior]);
}

#[test]
fn scope_identity_stays_exact_even_if_an_existing_table_uses_nocase_collation() {
    let fixture = Fixture::new();
    let path = fixture.0.join("nocase.db");
    Connection::open(&path).unwrap().execute_batch("CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,character_id TEXT COLLATE NOCASE NOT NULL,channel TEXT COLLATE NOCASE NOT NULL,session_id TEXT COLLATE NOCASE NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);").unwrap();
    let mut memory = MemoryStore::open(&path).unwrap();
    for actor in ["main", "Main"] {
        for channel in ["live", "Live"] {
            for viewer in ["v", "V"] {
                let s = scope(actor, channel, viewer);
                memory
                    .save_turn(&s, &format!("{actor}/{channel}/{viewer}"), "合成回答")
                    .unwrap();
            }
        }
    }
    for actor in ["main", "Main"] {
        for channel in ["live", "Live"] {
            for viewer in ["v", "V"] {
                let s = scope(actor, channel, viewer);
                assert_eq!(memory.count(&s).unwrap(), 1);
                assert_eq!(
                    memory.history(&s, 50).unwrap()[0].question,
                    format!("{actor}/{channel}/{viewer}")
                );
            }
        }
    }
}
