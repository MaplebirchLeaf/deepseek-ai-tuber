//! Explicit, scoped conversation-history indexing. No automatic database creation.
//! Queries are literal phrases, never FTS expressions supplied by a caller.
//! Forgotten/superseded sources remain in the archive but are excluded from all
//! recall strategies and from the short-query candidate budget in one snapshot.
use crate::memory::{ConversationTurn, MemoryScope};
use crate::recall_visibility::visible_clause;
use rusqlite::{Connection, ErrorCode, OpenFlags, OptionalExtension, TransactionBehavior, params};
use std::{fmt, fs, path::Path, time::Duration};

pub const MAX_SHORT_CANDIDATES: usize = 10_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SearchStrategy {
    TrigramLiteral,
    ExactSubstring,
}

#[derive(Debug, Clone, PartialEq)]
pub struct HistoryHit {
    pub turn: ConversationTurn,
    /// Literal matches are equally relevant (1.0), ordered by newest turn ID.
    /// Scores never depend on other characters or private-channel corpus statistics.
    pub rank: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SearchResult {
    pub strategy: SearchStrategy,
    pub hits: Vec<HistoryHit>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SearchError {
    InvalidPath,
    InvalidBaseSchema,
    MissingIndex,
    InvalidIndexSchema,
    CorruptDatabase,
    FtsUnavailable,
    InvalidQuery,
    InvalidLimit,
    ShortQueryTooBroad,
    Storage(ErrorCode),
}

impl fmt::Display for SearchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidPath => "history_search_invalid_path",
            Self::InvalidBaseSchema => "history_search_invalid_base_schema",
            Self::MissingIndex => "history_search_index_not_installed",
            Self::InvalidIndexSchema => "history_search_invalid_index_schema",
            Self::CorruptDatabase => "history_search_corrupt_database",
            Self::FtsUnavailable => "history_search_fts_unavailable",
            Self::InvalidQuery => "history_search_invalid_query",
            Self::InvalidLimit => "history_search_invalid_limit",
            Self::ShortQueryTooBroad => "history_search_short_query_too_broad",
            Self::Storage(_) => "history_search_storage_error",
        })
    }
}
impl std::error::Error for SearchError {}

impl From<rusqlite::Error> for SearchError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Storage(error.sqlite_error_code().unwrap_or(ErrorCode::Unknown))
    }
}

const META_SQL: &str = "CREATE TABLE conversation_history_search_meta(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),schema_version INTEGER NOT NULL)";
const FTS_SQL: &str = "CREATE VIRTUAL TABLE conversation_history_fts USING fts5(
    question,answer,content='conversation_turns',content_rowid='id',tokenize='trigram')";
const INSERT_TRIGGER: &str = "CREATE TRIGGER conversation_history_fts_ai AFTER INSERT ON conversation_turns BEGIN
    INSERT INTO conversation_history_fts(rowid,question,answer) VALUES(new.id,new.question,new.answer); END";
const DELETE_TRIGGER: &str =
    "CREATE TRIGGER conversation_history_fts_ad AFTER DELETE ON conversation_turns BEGIN
    INSERT INTO conversation_history_fts(conversation_history_fts,rowid,question,answer)
    VALUES('delete',old.id,old.question,old.answer); END";
const UPDATE_TRIGGER: &str = "CREATE TRIGGER conversation_history_fts_au AFTER UPDATE ON conversation_turns BEGIN
    INSERT INTO conversation_history_fts(conversation_history_fts,rowid,question,answer)
    VALUES('delete',old.id,old.question,old.answer);
    INSERT INTO conversation_history_fts(rowid,question,answer) VALUES(new.id,new.question,new.answer); END";

/// Explicit additive migration only. Reinstall checks an existing index; it never
/// silently repairs unknown versions/triggers or changes the source Q/A table.
/// https://www.sqlite.org/fts5.html#external_content_tables
pub fn install_schema(path: impl AsRef<Path>) -> Result<(), SearchError> {
    let mut connection = open(path.as_ref(), false)?;
    let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
    validate_base(&transaction)?;
    quick_check(&transaction)?;
    if index_objects(&transaction)? == 0 {
        for sql in [
            META_SQL,
            FTS_SQL,
            INSERT_TRIGGER,
            DELETE_TRIGGER,
            UPDATE_TRIGGER,
        ] {
            transaction.execute_batch(sql)?;
        }
        transaction.execute(
            "INSERT INTO conversation_history_search_meta VALUES(1,1)",
            [],
        )?;
        // External-content tables do not index pre-existing rows automatically.
        transaction.execute(
            "INSERT INTO conversation_history_fts(conversation_history_fts) VALUES('rebuild')",
            [],
        )?;
    }
    validate_index(&transaction)?;
    // rank=1 also checks index contents against the authoritative original rows.
    // This is only permitted in the explicitly requested write transaction.
    transaction.execute("INSERT INTO conversation_history_fts(conversation_history_fts,rank) VALUES('integrity-check',1)", [])
        .map_err(|_| SearchError::InvalidIndexSchema)?;
    transaction.commit()?;
    Ok(())
}

pub struct HistorySearch {
    connection: Connection,
}
impl HistorySearch {
    /// Read-only; NO_CREATE/NOFOLLOW. Missing migration is an error, not an
    /// implicit install. Logical FTS-content integrity is checked by install_schema;
    /// readonly opens/searches validate the exact schema and synchronization triggers.
    pub fn open_existing(path: impl AsRef<Path>) -> Result<Self, SearchError> {
        let connection = open(path.as_ref(), true)?;
        let transaction = connection.unchecked_transaction()?;
        validate_base(&transaction)?;
        quick_check(&transaction)?;
        validate_index(&transaction)?;
        transaction.commit()?;
        Ok(Self { connection })
    }

    /// At least three characters use a quoted FTS trigram phrase (SQLite's default Unicode
    /// case-insensitive matching). Shorter text uses case-sensitive exact instr
    /// over the ENTIRE scope only if it has <=MAX_SHORT_CANDIDATES rows. An
    /// oversized scope fails explicitly instead of silently searching recent N.
    pub fn search(
        &self,
        scope: &MemoryScope,
        query: &str,
        limit: usize,
    ) -> Result<SearchResult, SearchError> {
        if !(1..=50).contains(&limit) {
            return Err(SearchError::InvalidLimit);
        }
        let length = query.chars().take(257).count();
        if length == 0
            || length > 256
            || query.trim().is_empty()
            || query.chars().any(char::is_control)
        {
            return Err(SearchError::InvalidQuery);
        }
        let transaction = self.connection.unchecked_transaction()?;
        // Hold one read snapshot through validation, scope counting, and results.
        // A dropped/changed trigger after open must not silently degrade retrieval.
        validate_base(&transaction)?;
        validate_index(&transaction)?;
        let visible = visible_clause(&transaction, "t.id")?;
        let strategy = if length < 3 {
            SearchStrategy::ExactSubstring
        } else {
            SearchStrategy::TrigramLiteral
        };
        let sql = match strategy {
            SearchStrategy::ExactSubstring => {
                let count_sql = format!("SELECT count(*) FROM (SELECT 1 FROM conversation_turns t
                     WHERE t.character_id COLLATE BINARY=?1 AND t.channel COLLATE BINARY=?2
                     AND t.session_id COLLATE BINARY=?3 AND ({visible}) LIMIT ?4)");
                let candidates: i64 = transaction.query_row(&count_sql,
                    params![scope.character_id(),scope.channel(),scope.session_id(),(MAX_SHORT_CANDIDATES+1) as i64], |row| row.get(0))?;
                if candidates > MAX_SHORT_CANDIDATES as i64 { return Err(SearchError::ShortQueryTooBroad); }
                format!("SELECT t.id,t.question,t.answer,t.created_at,1.0 FROM conversation_turns t
                 WHERE t.character_id COLLATE BINARY=?1 AND t.channel COLLATE BINARY=?2 AND t.session_id COLLATE BINARY=?3
                 AND ({visible}) AND (instr(t.question,?4)>0 OR instr(t.answer,?4)>0) ORDER BY t.id DESC LIMIT ?5")
            }
            SearchStrategy::TrigramLiteral =>
                format!("SELECT t.id,t.question,t.answer,t.created_at,1.0
                 FROM conversation_history_fts JOIN conversation_turns t ON t.id=conversation_history_fts.rowid
                 WHERE t.character_id COLLATE BINARY=?1 AND t.channel COLLATE BINARY=?2 AND t.session_id COLLATE BINARY=?3
                 AND ({visible}) AND conversation_history_fts MATCH ?4 ORDER BY t.id DESC LIMIT ?5"),
        };
        // SQL parameters alone do not make MATCH syntax literal: escape quotes and
        // surround the ENTIRE query, so OR/NOT/column filters/* are text, not syntax.
        let literal = match strategy {
            SearchStrategy::ExactSubstring => query.to_owned(),
            SearchStrategy::TrigramLiteral => format!("\"{}\"", query.replace('"', "\"\"")),
        };
        let hits = {
            let mut statement = transaction.prepare(&sql)?;
            statement
                .query_map(
                    params![
                        scope.character_id(),
                        scope.channel(),
                        scope.session_id(),
                        literal,
                        limit as i64
                    ],
                    |row| {
                        Ok(HistoryHit {
                            turn: ConversationTurn {
                                id: row.get(0)?,
                                scope: scope.clone(),
                                question: row.get(1)?,
                                answer: row.get(2)?,
                                created_at: row.get(3)?,
                            },
                            rank: row.get(4)?,
                        })
                    },
                )?
                .collect::<Result<Vec<_>, _>>()?
        };
        if hits.iter().any(|hit| !hit.rank.is_finite()) {
            return Err(SearchError::InvalidIndexSchema);
        }
        transaction.commit()?;
        Ok(SearchResult { strategy, hits })
    }
}

fn open(path: &Path, readonly: bool) -> Result<Connection, SearchError> {
    let path = std::path::absolute(path).map_err(|_| SearchError::InvalidPath)?;
    if !fs::symlink_metadata(&path)
        .map_err(|_| SearchError::InvalidPath)?
        .file_type()
        .is_file()
    {
        return Err(SearchError::InvalidPath);
    }
    let flags = if readonly {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    } else {
        OpenFlags::SQLITE_OPEN_READ_WRITE
    };
    let connection = Connection::open_with_flags(
        path,
        flags | OpenFlags::SQLITE_OPEN_NO_MUTEX | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    connection.busy_timeout(Duration::from_millis(500))?;
    let fts: i64 = connection.query_row(
        "SELECT count(*) FROM pragma_module_list WHERE name='fts5'",
        [],
        |row| row.get(0),
    )?;
    if fts != 1 {
        return Err(SearchError::FtsUnavailable);
    }
    Ok(connection)
}

fn quick_check(connection: &Connection) -> Result<(), SearchError> {
    let result: String = connection.query_row("PRAGMA quick_check(1)", [], |row| row.get(0))?;
    if result != "ok" {
        return Err(SearchError::CorruptDatabase);
    }
    Ok(())
}

fn validate_base(connection: &Connection) -> Result<(), SearchError> {
    let mut statement = connection.prepare("PRAGMA table_info(conversation_turns)")?;
    let columns = statement
        .query_map([], |row| {
            Ok((
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?,
                row.get::<_, bool>(3)?,
                row.get::<_, i64>(5)?,
            ))
        })?
        .collect::<Result<Vec<_>, _>>()?;
    for (name, kind, key) in [
        ("id", "INTEGER", 1),
        ("character_id", "TEXT", 0),
        ("channel", "TEXT", 0),
        ("session_id", "TEXT", 0),
        ("question", "TEXT", 0),
        ("answer", "TEXT", 0),
        ("created_at", "REAL", 0),
    ] {
        if !columns.iter().any(|(n, t, not_null, k)| {
            n == name && t.eq_ignore_ascii_case(kind) && *k == key && (key == 1 || *not_null)
        }) {
            return Err(SearchError::InvalidBaseSchema);
        }
    }
    Ok(())
}

fn index_objects(connection: &Connection) -> Result<i64, SearchError> {
    Ok(connection.query_row("SELECT count(*) FROM sqlite_master WHERE name IN (
        'conversation_history_search_meta','conversation_history_fts','conversation_history_fts_data',
        'conversation_history_fts_idx','conversation_history_fts_docsize','conversation_history_fts_config',
        'conversation_history_fts_ai','conversation_history_fts_ad','conversation_history_fts_au')", [], |row| row.get(0))?)
}

fn canonical_sql(sql: &str) -> String {
    sql.trim()
        .trim_end_matches(';')
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn validate_index(connection: &Connection) -> Result<(), SearchError> {
    match index_objects(connection)? {
        0 => return Err(SearchError::MissingIndex),
        9 => {}
        _ => return Err(SearchError::InvalidIndexSchema),
    }
    for (name, kind, sql) in [
        ("conversation_history_search_meta", "table", META_SQL),
        ("conversation_history_fts", "table", FTS_SQL),
        ("conversation_history_fts_ai", "trigger", INSERT_TRIGGER),
        ("conversation_history_fts_ad", "trigger", DELETE_TRIGGER),
        ("conversation_history_fts_au", "trigger", UPDATE_TRIGGER),
    ] {
        let actual: Option<(String, String)> = connection
            .query_row(
                "SELECT type,sql FROM sqlite_master WHERE name=?1",
                [name],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?;
        if !actual.is_some_and(|(object_type, actual)| {
            object_type == kind && canonical_sql(&actual) == canonical_sql(sql)
        }) {
            return Err(SearchError::InvalidIndexSchema);
        }
    }
    let versions: Vec<(i64, i64)> = connection
        .prepare("SELECT singleton,schema_version FROM conversation_history_search_meta")?
        .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))?
        .collect::<Result<Vec<_>, _>>()?;
    if versions != [(1, 1)] {
        return Err(SearchError::InvalidIndexSchema);
    }
    connection.prepare("SELECT rowid FROM conversation_history_fts WHERE conversation_history_fts MATCH ?1 LIMIT 0")?
        .query([r#""index-probe""#])?.next()?;
    Ok(())
}
