//! Durable interaction facts in the existing database, separate from disposable logs.
//! Real ingress is accepted only from the owned worker; attachment is not live proof.
mod ingress;
use crate::guard::Policy;
use crate::memory::MemoryStore;
pub use ingress::{AcceptedInteraction, FeedBatch, FeedConnection};
use rusqlite::{Connection, OpenFlags, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use std::{
    error::Error,
    fmt, fs,
    path::Path,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

const TABLE: &str = "CREATE TABLE broadcast_events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL COLLATE BINARY,
    event_id TEXT NOT NULL COLLATE BINARY,
    kind TEXT NOT NULL CHECK(kind IN ('gift','entrance','comment')),
    occurred_at INTEGER NOT NULL CHECK(occurred_at>=0),
    day_key TEXT NOT NULL,
    username TEXT NOT NULL,
    text TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 10000),
    points INTEGER NOT NULL CHECK(points BETWEEN 0 AND 10000),
    simulated INTEGER NOT NULL CHECK(simulated IN (0,1)),
    UNIQUE(source,event_id),
    CHECK(source<>'manual' OR simulated=1))";
const INDEX: &str =
    "CREATE INDEX broadcast_events_day ON broadcast_events(day_key,simulated,id DESC)";
const SEEN: &str = "CREATE TABLE broadcast_ingress_seen (
    source TEXT NOT NULL COLLATE BINARY,
    event_id TEXT NOT NULL COLLATE BINARY,
    received_at INTEGER NOT NULL,
    PRIMARY KEY(source,event_id))";
const COMBOS: &str = "CREATE TABLE broadcast_combo_totals (
    source TEXT NOT NULL COLLATE BINARY,
    combo_key TEXT NOT NULL COLLATE BINARY,
    quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 10000),
    PRIMARY KEY(source,combo_key))";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BroadcastError(&'static str);
impl fmt::Display for BroadcastError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.0)
    }
}
impl Error for BroadcastError {}
impl From<rusqlite::Error> for BroadcastError {
    fn from(_: rusqlite::Error) -> Self {
        Self("broadcast_storage_unavailable")
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum InteractionKind {
    Gift,
    Entrance,
    Comment,
}
impl InteractionKind {
    fn label(self) -> &'static str {
        match self {
            Self::Gift => "gift",
            Self::Entrance => "entrance",
            Self::Comment => "comment",
        }
    }
}
pub struct ManualEvent<'a> {
    pub event_id: &'a str,
    pub kind: InteractionKind,
    pub username: &'a str,
    pub text: &'a str,
    pub quantity: u32,
}

fn existing(path: &Path) -> Result<Connection, BroadcastError> {
    let path =
        std::path::absolute(path).map_err(|_| BroadcastError("invalid_broadcast_database"))?;
    if !fs::symlink_metadata(&path)
        .map_err(|_| BroadcastError("invalid_broadcast_database"))?
        .file_type()
        .is_file()
    {
        return Err(BroadcastError("invalid_broadcast_database"));
    }
    // Validate the existing seven-column source table, never create a replacement DB.
    MemoryStore::open(&path).map_err(|_| BroadcastError("invalid_broadcast_database"))?;
    let connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_NO_MUTEX
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    connection.busy_timeout(Duration::from_millis(500))?;
    Ok(connection)
}
fn validate_base(connection: &Connection) -> Result<(), BroadcastError> {
    for (kind, name, sql) in [
        ("table", "broadcast_events", TABLE),
        ("index", "broadcast_events_day", INDEX),
    ] {
        let actual: String = connection.query_row(
            "SELECT sql FROM sqlite_schema WHERE type=?1 AND name=?2",
            params![kind, name],
            |row| row.get(0),
        )?;
        if actual.trim().trim_end_matches(';') != sql {
            return Err(BroadcastError("broadcast_schema_incompatible"));
        }
    }
    let triggers: u32 = connection.query_row(
        "SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger' AND tbl_name IN ('broadcast_events','broadcast_ingress_seen','broadcast_combo_totals')",
        [],
        |row| row.get(0),
    )?;
    if triggers != 0 {
        return Err(BroadcastError("broadcast_schema_incompatible"));
    }
    Ok(())
}
fn validate(connection: &Connection) -> Result<(), BroadcastError> {
    validate_base(connection)?;
    for (name, sql) in [
        ("broadcast_ingress_seen", SEEN),
        ("broadcast_combo_totals", COMBOS),
    ] {
        let actual: String = connection.query_row(
            "SELECT sql FROM sqlite_schema WHERE type='table' AND name=?1",
            [name],
            |row| row.get(0),
        )?;
        if actual.trim().trim_end_matches(';') != sql {
            return Err(BroadcastError("broadcast_schema_incompatible"));
        }
    }
    Ok(())
}

/// Explicit additive migration. The host makes a consistent owner-only backup first.
pub fn install_schema(path: &Path) -> Result<(), BroadcastError> {
    let mut connection = existing(path)?;
    let transaction = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let present: u32 = transaction.query_row("SELECT COUNT(*) FROM sqlite_schema WHERE name IN ('broadcast_events','broadcast_events_day')", [], |row| row.get(0))?;
    if present == 0 {
        transaction.execute_batch(TABLE)?;
        transaction.execute_batch(INDEX)?;
    }
    validate_base(&transaction)?;
    for (name, sql) in [
        ("broadcast_ingress_seen", SEEN),
        ("broadcast_combo_totals", COMBOS),
    ] {
        let present: u32 = transaction.query_row(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name=?1",
            [name],
            |row| row.get(0),
        )?;
        if present == 0 {
            transaction.execute_batch(sql)?;
        }
    }
    validate(&transaction)?;
    transaction.commit()?;
    Ok(())
}

pub fn clock_seconds() -> Result<u64, BroadcastError> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs())
        .map_err(|_| BroadcastError("broadcast_clock_unavailable"))
}
fn date(connection: &Connection, seconds: u64) -> Result<String, BroadcastError> {
    let seconds =
        i64::try_from(seconds).map_err(|_| BroadcastError("broadcast_clock_unavailable"))?;
    // Only present-day received events are ingested. Shanghai has used UTC+08 since 1991.
    connection
        .query_row(
            "SELECT strftime('%Y-%m-%d',?1,'unixepoch','+8 hours')",
            [seconds],
            |row| row.get(0),
        )
        .map_err(|_| BroadcastError("broadcast_clock_unavailable"))
}
fn bounded(value: &str, maximum: usize, empty: bool, multiline: bool) -> bool {
    (empty || !value.trim().is_empty())
        && value.chars().count() <= maximum
        && !value
            .chars()
            .any(|ch| ch.is_control() && !(multiline && matches!(ch, '\n' | '\t')))
}

pub struct BroadcastStore {
    connection: Connection,
}
impl BroadcastStore {
    pub fn open_existing(path: &Path) -> Result<Self, BroadcastError> {
        let connection = existing(path)?;
        validate(&connection)?;
        Ok(Self { connection })
    }

    /// `seconds` comes from the trusted host clock, never an incoming JSON timestamp.
    /// Returns false for an existing source/event ID without changing its original facts.
    pub fn record_manual(
        &mut self,
        event: ManualEvent<'_>,
        seconds: u64,
    ) -> Result<bool, BroadcastError> {
        if !bounded(event.event_id, 128, false, false)
            || !bounded(event.username, 24, false, false)
            || !bounded(event.text, 160, true, true)
            || !(1..=10000).contains(&event.quantity)
            || (!matches!(event.kind, InteractionKind::Gift) && event.quantity != 1)
        {
            return Err(BroadcastError("invalid_broadcast_event"));
        }
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        validate(&transaction)?;
        let day = date(&transaction, seconds)?;
        let points = if matches!(event.kind, InteractionKind::Gift) {
            event.quantity
        } else {
            0
        };
        let written = transaction.execute("INSERT INTO broadcast_events(source,event_id,kind,occurred_at,day_key,username,text,quantity,points,simulated)
            VALUES('manual',?1,?2,?3,?4,?5,?6,?7,?8,1) ON CONFLICT(source,event_id) DO NOTHING",
            params![event.event_id,event.kind.label(),seconds as i64,day,event.username,event.text,event.quantity,points])?;
        transaction.commit()?;
        Ok(written == 1)
    }

    /// Save facts and cumulative gift watermarks atomically before acknowledging the source.
    /// The canonical policy sees full strings before any public truncation.
    pub fn ingest(
        &mut self,
        batch: &FeedBatch,
        policy: &Policy,
    ) -> Result<Vec<AcceptedInteraction>, BroadcastError> {
        if !policy.ready() {
            return Err(BroadcastError("broadcast_policy_unavailable"));
        }
        if batch.connection != FeedConnection::Live {
            return Ok(Vec::new());
        }
        let room = batch
            .room
            .as_deref()
            .ok_or(BroadcastError("invalid_broadcast_feed"))?;
        let source = format!("official_companion:{room}");
        let transaction = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        validate(&transaction)?;
        let mut accepted = Vec::new();
        for event in &batch.events {
            let fresh=transaction.execute("INSERT INTO broadcast_ingress_seen(source,event_id,received_at) VALUES(?1,?2,?3) ON CONFLICT(source,event_id) DO NOTHING",params![source,event.id,event.received_at as i64])?;
            if fresh == 0 {
                continue;
            }
            let mut quantity = event.quantity;
            if let Some(combo) = &event.combo {
                let before:u32=transaction.query_row("SELECT quantity FROM broadcast_combo_totals WHERE source COLLATE BINARY=?1 AND combo_key COLLATE BINARY=?2",params![source,combo],|row|row.get(0)).optional()?.unwrap_or(0);
                quantity = event.quantity.saturating_sub(before);
                if quantity > 0 {
                    transaction.execute("INSERT INTO broadcast_combo_totals(source,combo_key,quantity) VALUES(?1,?2,?3) ON CONFLICT(source,combo_key) DO UPDATE SET quantity=excluded.quantity",params![source,combo,event.quantity])?;
                }
            }
            if quantity == 0 {
                continue;
            }
            let safe_name = policy.check(&event.username).allowed;
            let safe_text = policy.check(&event.text).allowed;
            let username: String = if safe_name {
                event.username.chars().take(24).collect()
            } else {
                String::new()
            };
            let text: String = if safe_text {
                event.text.chars().take(160).collect()
            } else {
                String::new()
            };
            let day = date(&transaction, event.received_at)?;
            let points = if event.kind == InteractionKind::Gift {
                quantity
            } else {
                0
            };
            let written=transaction.execute("INSERT INTO broadcast_events(source,event_id,kind,occurred_at,day_key,username,text,quantity,points,simulated) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,0) ON CONFLICT(source,event_id) DO NOTHING",
                params![source,event.id,event.kind.label(),event.received_at as i64,day,username,text,quantity,points])?;
            if written == 1 && safe_name && safe_text {
                let session = match &event.viewer {
                    Some(viewer) => format!("companion:{room}:{viewer}"),
                    None => format!("companion_event:{room}:{}", event.id),
                };
                accepted.push(AcceptedInteraction {
                    kind: event.kind,
                    username: event.username.clone(),
                    text: event.text.clone(),
                    quantity,
                    session,
                });
            }
        }
        transaction.commit()?;
        Ok(accepted)
    }

    pub fn status(&self, seconds: u64) -> Result<Value, BroadcastError> {
        let transaction = self.connection.unchecked_transaction()?;
        validate(&transaction)?;
        let day = date(&transaction, seconds)?;
        let totals = |simulated: bool| -> Result<Value, BroadcastError> {
            let (points, entries): (i64,i64) = transaction.query_row("SELECT COALESCE(SUM(CASE WHEN kind='gift' THEN points ELSE 0 END),0),COALESCE(SUM(CASE WHEN kind='entrance' THEN 1 ELSE 0 END),0)
                FROM broadcast_events WHERE day_key=?1 AND simulated=?2",params![day,simulated],|row|Ok((row.get(0)?,row.get(1)?)))?;
            Ok(json!({"fish_food":points,"entries":entries}))
        };
        let mut query = transaction.prepare("SELECT kind,substr(username,1,24),substr(text,1,160),simulated FROM broadcast_events WHERE day_key=?1 ORDER BY id DESC LIMIT 5")?;
        let recent = query.query_map([&day], |row| Ok(json!({"kind":row.get::<_,String>(0)?,"username":row.get::<_,String>(1)?,"text":row.get::<_,String>(2)?,"simulated":row.get::<_,bool>(3)?,"status":"received"})))?.collect::<Result<Vec<_>,_>>()?;
        let result = json!({"date":day,"timezone":"Asia/Shanghai","connection":"disconnected",
            "today":totals(false)?,"simulation":totals(true)?,"recent":recent,
            "rules":[{"kind":"gift","label":"礼物互动","description":"每份礼物记1鱼干；鱼干是互动积分，非金额。","enabled":true},
                {"kind":"entrance","label":"进场欢迎","description":"按去重后的进场事件统计人次，不代表在线人数。","enabled":true},
                {"kind":"comment","label":"聊天互动","description":"收到留言后按运行状态安排回复；已收到不代表动作已完成。","enabled":true}]});
        drop(query);
        transaction.commit()?;
        Ok(result)
    }

    /// Re-check historical receipts against the current policy as well as guarding writes.
    pub fn public_status(&self, seconds: u64, policy: &Policy) -> Result<Value, BroadcastError> {
        if !policy.ready() {
            return Err(BroadcastError("broadcast_policy_unavailable"));
        }
        let mut status = self.status(seconds)?;
        if let Some(items) = status["recent"].as_array_mut() {
            for item in items {
                for field in ["username", "text"] {
                    if !item[field]
                        .as_str()
                        .is_some_and(|text| policy.check(text).allowed)
                    {
                        item[field] = json!("");
                    }
                }
            }
        }
        Ok(status)
    }
}
