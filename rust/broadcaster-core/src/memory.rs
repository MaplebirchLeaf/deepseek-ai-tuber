//! Scoped access to the existing conversation table, without schema creation,
//! global history queries, retention policy, or authentication. The trusted
//! adapter supplies stable IDs; display names are not credentials. The runtime
//! owns cancellation checks and must hold its commit boundary while saving.

use rusqlite::{Connection, ErrorCode, OpenFlags, params};
use std::error::Error;
use std::fmt;
use std::fs;
use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Exact IDs: no trimming, aliases, case folding, or Unicode normalization.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct MemoryScope {
    character_id: String,
    channel: String,
    session_id: String,
}

impl MemoryScope {
    pub fn new(
        character_id: impl Into<String>,
        channel: impl Into<String>,
        session_id: impl Into<String>,
    ) -> Result<Self, MemoryError> {
        let scope = Self {
            character_id: character_id.into(),
            channel: channel.into(),
            session_id: session_id.into(),
        };
        for (name, value, maximum) in [
            ("character_id", scope.character_id.as_str(), 64),
            ("channel", scope.channel.as_str(), 64),
            ("session_id", scope.session_id.as_str(), 256),
        ] {
            if value.trim().is_empty()
                || value.chars().any(char::is_control)
                || value.chars().take(maximum + 1).count() > maximum
            {
                return Err(MemoryError::InvalidScope(name));
            }
        }
        Ok(scope)
    }

    pub fn character_id(&self) -> &str {
        &self.character_id
    }

    pub fn channel(&self) -> &str {
        &self.channel
    }

    pub fn session_id(&self) -> &str {
        &self.session_id
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct ConversationTurn {
    pub id: i64,
    pub scope: MemoryScope,
    pub question: String,
    pub answer: String,
    pub created_at: f64,
}

#[derive(Debug)]
pub enum MemoryError {
    InvalidScope(&'static str),
    InvalidLimit,
    EmptyTurn,
    InvalidPath,
    InvalidSchema,
    CorruptDatabase,
    InvalidClock,
    WriteRejected,
    Storage(rusqlite::Error),
}

impl MemoryError {
    pub fn sqlite_error_code(&self) -> Option<ErrorCode> {
        match self {
            Self::Storage(error) => error.sqlite_error_code(),
            _ => None,
        }
    }
}

impl fmt::Display for MemoryError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidScope(field) => write!(formatter, "invalid memory scope field: {field}"),
            Self::InvalidLimit => formatter.write_str("memory history limit must be 1..=50"),
            Self::EmptyTurn => formatter.write_str("a complete question and answer are required"),
            Self::InvalidPath => {
                formatter.write_str("memory requires an existing regular database")
            }
            Self::InvalidSchema => formatter.write_str("conversation table schema is incompatible"),
            Self::CorruptDatabase => formatter.write_str("memory database integrity check failed"),
            Self::InvalidClock => formatter.write_str("memory timestamp is unavailable"),
            Self::WriteRejected => formatter.write_str("conversation turn was not inserted"),
            Self::Storage(_) => formatter.write_str("conversation memory operation failed"),
        }
    }
}

impl Error for MemoryError {
    fn source(&self) -> Option<&(dyn Error + 'static)> {
        match self {
            Self::Storage(error) => Some(error),
            _ => None,
        }
    }
}

impl From<rusqlite::Error> for MemoryError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Storage(error)
    }
}

pub struct MemoryStore {
    connection: Connection,
}

impl MemoryStore {
    /// Opens an existing ordinary SQLite file without creating a DB or tables.
    pub fn open(path: impl AsRef<Path>) -> Result<Self, MemoryError> {
        // A filesystem absolute path prevents :memory: and URI-like names from
        // being interpreted as SQLite connection instructions.
        let path = std::path::absolute(path).map_err(|_| MemoryError::InvalidPath)?;
        let metadata = fs::symlink_metadata(&path).map_err(|_| MemoryError::InvalidPath)?;
        if !metadata.file_type().is_file() {
            return Err(MemoryError::InvalidPath);
        }
        let connection = Connection::open_with_flags(
            path,
            OpenFlags::SQLITE_OPEN_READ_WRITE
                | OpenFlags::SQLITE_OPEN_NO_MUTEX
                | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        connection.busy_timeout(Duration::from_millis(500))?;
        let integrity: String =
            connection.query_row("PRAGMA quick_check(1)", [], |row| row.get(0))?;
        if integrity != "ok" {
            return Err(MemoryError::CorruptDatabase);
        }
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
        for (name, kind, primary_key) in [
            ("id", "INTEGER", 1),
            ("character_id", "TEXT", 0),
            ("channel", "TEXT", 0),
            ("session_id", "TEXT", 0),
            ("question", "TEXT", 0),
            ("answer", "TEXT", 0),
            ("created_at", "REAL", 0),
        ] {
            if !columns.iter().any(|(column, declared, not_null, key)| {
                column == name
                    && declared.eq_ignore_ascii_case(kind)
                    && *key == primary_key
                    && (primary_key == 1 || *not_null)
            }) {
                return Err(MemoryError::InvalidSchema);
            }
        }
        drop(statement);
        Ok(Self { connection })
    }

    /// Latest N pairs, in insertion order like Python conversation_history.
    /// Older rows are retained regardless of this context window.
    pub fn history(
        &self,
        scope: &MemoryScope,
        limit: usize,
    ) -> Result<Vec<ConversationTurn>, MemoryError> {
        if !(1..=50).contains(&limit) {
            return Err(MemoryError::InvalidLimit);
        }
        let visible =
            crate::recall_visibility::visible_clause(&self.connection, "conversation_turns.id")?;
        let mut statement = self.connection.prepare(&format!(
            "SELECT id,question,answer,created_at FROM conversation_turns
            WHERE character_id COLLATE BINARY=?1 AND channel COLLATE BINARY=?2 AND session_id COLLATE BINARY=?3
            AND {visible} ORDER BY id DESC LIMIT ?4"
        ))?;
        let mut turns = statement
            .query_map(
                params![
                    scope.character_id,
                    scope.channel,
                    scope.session_id,
                    limit as i64
                ],
                |row| {
                    Ok(ConversationTurn {
                        id: row.get(0)?,
                        scope: scope.clone(),
                        question: row.get(1)?,
                        answer: row.get(2)?,
                        created_at: row.get(3)?,
                    })
                },
            )?
            .collect::<Result<Vec<_>, _>>()?;
        turns.reverse();
        Ok(turns)
    }

    /// Saves a final pair transactionally, rolling back rejected writes and
    /// trigger side effects. Nonempty text alone cannot prove completion:
    /// the caller must hold the generation/cancellation commit boundary.
    pub fn save_turn(
        &mut self,
        scope: &MemoryScope,
        question: &str,
        answer: &str,
    ) -> Result<ConversationTurn, MemoryError> {
        if question.trim().is_empty() || answer.trim().is_empty() {
            return Err(MemoryError::EmptyTurn);
        }
        let created_at = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| MemoryError::InvalidClock)?
            .as_secs_f64();
        let transaction = self.connection.transaction()?;
        let inserted = transaction.execute(
            "INSERT INTO conversation_turns
            (character_id,channel,session_id,question,answer,created_at)
            VALUES (?1,?2,?3,?4,?5,?6)",
            params![
                scope.character_id,
                scope.channel,
                scope.session_id,
                question,
                answer,
                created_at
            ],
        )?;
        if inserted != 1 {
            return Err(MemoryError::WriteRejected);
        }
        let id = transaction.last_insert_rowid();
        transaction.commit()?;
        Ok(ConversationTurn {
            id,
            scope: scope.clone(),
            question: question.to_owned(),
            answer: answer.to_owned(),
            created_at,
        })
    }

    pub fn count(&self, scope: &MemoryScope) -> Result<u64, MemoryError> {
        let count: i64 = self.connection.query_row(
            "SELECT COUNT(*) FROM conversation_turns
            WHERE character_id COLLATE BINARY=?1 AND channel COLLATE BINARY=?2 AND session_id COLLATE BINARY=?3",
            params![scope.character_id, scope.channel, scope.session_id],
            |row| row.get(0),
        )?;
        u64::try_from(count).map_err(|_| MemoryError::InvalidSchema)
    }
}
