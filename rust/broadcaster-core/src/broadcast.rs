//! Durable interaction facts in the existing database, separate from disposable logs.
//! Real ingress is accepted only from the owned worker; attachment is not live proof.
mod gift;
mod ingress;
use crate::guard::Policy;
use crate::memory::MemoryStore;
pub use gift::GiftTiers;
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

const GIFT_VALUES: &str = "CREATE TABLE broadcast_gift_values (
    event_row INTEGER PRIMARY KEY REFERENCES broadcast_events(id),
    unit_price INTEGER NOT NULL CHECK(unit_price BETWEEN 1 AND 1000000000))";

// Only the owned ingress writes this exact source identity. Filter before LIMIT
// so console/QQ/history rows cannot occupy the public audience feed's slots.
const PUBLIC_SOURCE: &str = "e.simulated=0 AND length(e.source)=83 AND substr(e.source,1,19)='official_companion:' AND substr(e.source,20) NOT GLOB '*[^0-9a-f]*'";

fn provenance(source: &str, simulated: bool) -> (&'static str, &'static str) {
    if !simulated
        && source
            .strip_prefix("official_companion:")
            .is_some_and(|room| {
                room.len() == 64
                    && room
                        .bytes()
                        .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            })
    {
        ("official_companion", "public_live")
    } else if simulated && source == "manual" {
        ("manual", "local_simulation")
    } else {
        ("unknown", "unverified")
    }
}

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
        "SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger' AND tbl_name IN ('broadcast_events','broadcast_ingress_seen','broadcast_combo_totals','broadcast_gift_values')",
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
        ("broadcast_gift_values", GIFT_VALUES),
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
        ("broadcast_gift_values", GIFT_VALUES),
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

    /// Received public comments remain context even when their model reply failed.
    /// Read a bounded tail of the existing ledger, never private/manual conversations.
    pub fn recent_comments(
        &self,
        room: &str,
        now: u64,
        policy: &Policy,
    ) -> Result<Vec<(String, String)>, BroadcastError> {
        self.recent_comments_within(room, now, policy, 600)
    }

    /// Idle/game background expires with the 45s reaction window. Facts stay
    /// in the ledger, and direct audience replies retain their longer context.
    pub fn recent_autonomous_comments(
        &self,
        room: &str,
        now: u64,
        policy: &Policy,
    ) -> Result<Vec<(String, String)>, BroadcastError> {
        self.recent_comments_within(room, now, policy, 45)
    }

    fn recent_comments_within(
        &self,
        room: &str,
        now: u64,
        policy: &Policy,
        window_seconds: i64,
    ) -> Result<Vec<(String, String)>, BroadcastError> {
        if room.len() != 64
            || !room
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            || !policy.ready()
        {
            return Err(BroadcastError("invalid_public_room"));
        }
        let now = i64::try_from(now).map_err(|_| BroadcastError("invalid_broadcast_clock"))?;
        let mut query = self.connection.prepare("SELECT username,text FROM broadcast_events WHERE id>(SELECT COALESCE(MAX(id),0)-256 FROM broadcast_events) AND source COLLATE BINARY=?1 AND simulated=0 AND kind='comment' AND occurred_at>?2 AND occurred_at<=?3 ORDER BY id DESC LIMIT 32")?;
        let rows = query.query_map(
            params![
                format!("official_companion:{room}"),
                now.saturating_sub(window_seconds),
                now
            ],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
        )?;
        let mut selected = Vec::new();
        for row in rows {
            let (name, text) = row?;
            if bounded(&name, 24, false, false)
                && bounded(&text, 160, false, true)
                && policy.check(&name).allowed
                && policy.check(&text).allowed
            {
                selected.push((name, text));
                if selected.len() == 4 {
                    break;
                }
            }
        }
        selected.reverse();
        Ok(selected)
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
            if written == 1
                && let Some(price) = event.gift_unit_price
            {
                transaction.execute(
                    "INSERT INTO broadcast_gift_values(event_row,unit_price) VALUES(?1,?2)",
                    params![transaction.last_insert_rowid(), price as i64],
                )?;
            }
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
        self.status_with_tiers(seconds, GiftTiers::default(), false)
    }
    fn status_with_tiers(
        &self,
        seconds: u64,
        tiers: GiftTiers,
        public_only: bool,
    ) -> Result<Value, BroadcastError> {
        let transaction = self.connection.unchecked_transaction()?;
        validate(&transaction)?;
        let day = date(&transaction, seconds)?;
        let visibility = if public_only { PUBLIC_SOURCE } else { "1" };
        let totals = |simulated: bool| -> Result<Value, BroadcastError> {
            // Legacy points are quantity facts, not verified diamond value. Never rewrite them.
            let (value, entries, unpriced): (i64,i64,i64) = transaction.query_row(&format!("SELECT
                COALESCE(SUM(CASE WHEN e.kind='gift' AND v.unit_price IS NOT NULL THEN v.unit_price*e.quantity ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN e.kind='entrance' THEN 1 ELSE 0 END),0),
                COALESCE(SUM(CASE WHEN e.kind='gift' AND v.unit_price IS NULL THEN e.quantity ELSE 0 END),0)
                FROM broadcast_events e LEFT JOIN broadcast_gift_values v ON v.event_row=e.id
                WHERE e.day_key=?1 AND e.simulated=?2 AND ({visibility})"),params![day,simulated],|row|Ok((row.get(0)?,row.get(1)?,row.get(2)?)))?;
            Ok(json!({"fish_food":value,"entries":entries,"unpriced_gifts":unpriced}))
        };
        let mut query = transaction.prepare(&format!("SELECT e.kind,substr(e.username,1,24),substr(e.text,1,160),e.simulated,e.quantity,v.unit_price,e.source,e.id,e.occurred_at FROM broadcast_events e LEFT JOIN broadcast_gift_values v ON v.event_row=e.id WHERE e.day_key=?1 AND ({visibility}) ORDER BY e.id DESC LIMIT 5"))?;
        let recent = query.query_map([&day], |row| {
            let kind:String=row.get(0)?;
            let simulated:bool=row.get(3)?;
            let raw_source:String=row.get(6)?;
            let (source,channel)=provenance(&raw_source,simulated);
            // Local numeric receipt identity; never a platform viewer/event ID.
            let mut item=json!({"id":row.get::<_,i64>(7)?,"at":row.get::<_,i64>(8)?,"kind":kind,"username":row.get::<_,String>(1)?,"text":row.get::<_,String>(2)?,"simulated":simulated,"status":"received","source":source,"channel":channel});
            if kind=="gift" { item["gift"]=tiers.receipt(row.get::<_,Option<u32>>(5)?.map(u64::from),row.get(4)?); }
            Ok(item)
        })?.collect::<Result<Vec<_>,_>>()?;
        let result = json!({"date":day,"timezone":"Asia/Shanghai","connection":"disconnected","fish_food_basis":"platform_diamond",
            "today":totals(false)?,"simulation":totals(true)?,"recent":recent,"gift_tiers":tiers.definitions(),
            "rules":[{"kind":"gift","label":"礼物互动","description":"按平台实际价值计鱼干：1钻=1鱼干；未标价礼物待确认。","enabled":true},
                {"kind":"entrance","label":"进场欢迎","description":"按去重后的进场事件统计人次，不代表在线人数。","enabled":true},
                {"kind":"comment","label":"聊天互动","description":"收到留言后按运行状态安排回复；已收到不代表动作已完成。","enabled":true}]});
        drop(query);
        transaction.commit()?;
        Ok(result)
    }

    /// Re-check historical receipts against the current policy as well as guarding writes.
    pub fn public_status(&self, seconds: u64, policy: &Policy) -> Result<Value, BroadcastError> {
        self.public_status_with_tiers(seconds, policy, GiftTiers::default())
    }
    pub fn public_status_with_tiers(
        &self,
        seconds: u64,
        policy: &Policy,
        tiers: GiftTiers,
    ) -> Result<Value, BroadcastError> {
        if !policy.ready() {
            return Err(BroadcastError("broadcast_policy_unavailable"));
        }
        let mut status = self.status_with_tiers(seconds, tiers, true)?;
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
