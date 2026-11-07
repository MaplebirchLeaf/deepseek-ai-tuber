//! Bounded, versioned observations from a trusted before/action/after game loop.
//! State changes are evidence of correlation, never proof of a successful click,
//! transaction or causality. No model text, process metadata or save data is stored.
use crate::memory::{MemoryScope, MemoryStore};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde_json::{Value, json};
use std::{path::Path, time::Duration};

pub const GAME_VERSION: &str = "probably-stolen-100-rev12:d9abc029";
pub const MAX_EXPERIENCES: usize = 1000;
const ERROR: &str = "game_experience_storage_failed";
const RECORDS: &str = "CREATE TABLE game_experiences_v1(
 id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, channel TEXT NOT NULL,
 namespace TEXT NOT NULL, version TEXT NOT NULL, game_session TEXT NOT NULL,
 event_id TEXT NOT NULL, scene TEXT NOT NULL, before_at_ms INTEGER NOT NULL, observed_at_ms INTEGER NOT NULL,
 action TEXT NOT NULL, before_state TEXT NOT NULL, changes TEXT NOT NULL,
 outcome TEXT NOT NULL CHECK(outcome IN ('state_changed','no_observed_change')),
 forgotten INTEGER NOT NULL DEFAULT 0 CHECK(forgotten IN (0,1)),
 UNIQUE(character_id,channel,namespace,version,event_id))";
const CUTOFFS: &str = "CREATE TABLE game_experience_cutoffs_v1(
 character_id TEXT NOT NULL, channel TEXT NOT NULL, namespace TEXT NOT NULL,
 version TEXT NOT NULL, observed_at_ms INTEGER NOT NULL,
 PRIMARY KEY(character_id,channel,namespace,version))";
const INDEX: &str = "CREATE INDEX game_experience_scene_v1 ON game_experiences_v1
 (character_id,channel,namespace,version,scene,observed_at_ms DESC,id DESC)";

fn open(path: &Path) -> Result<Connection, &'static str> {
    MemoryStore::open(path).map_err(|_| ERROR)?;
    let connection = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| ERROR)?;
    connection
        .busy_timeout(Duration::from_millis(100))
        .map_err(|_| ERROR)?;
    Ok(connection)
}
fn canonical(sql: &str) -> String {
    sql.split_whitespace().collect::<Vec<_>>().join(" ")
}
fn validate(connection: &Connection) -> Result<(), &'static str> {
    for (name, sql) in [
        ("game_experiences_v1", RECORDS),
        ("game_experience_cutoffs_v1", CUTOFFS),
        ("game_experience_scene_v1", INDEX),
    ] {
        let actual: String = connection
            .query_row("SELECT sql FROM sqlite_master WHERE name=?1", [name], |r| {
                r.get(0)
            })
            .map_err(|_| ERROR)?;
        if canonical(&actual) != canonical(sql) {
            return Err("game_experience_schema_rejected");
        }
    }
    Ok(())
}

/// Explicit additive migration, also used by the existing memory migration path.
pub fn install_schema(path: impl AsRef<Path>) -> Result<(), &'static str> {
    let mut connection = open(path.as_ref())?;
    let tx = connection.transaction().map_err(|_| ERROR)?;
    let objects: i64 = tx.query_row("SELECT count(*) FROM sqlite_master WHERE name IN ('game_experiences_v1','game_experience_cutoffs_v1','game_experience_scene_v1')", [], |r| r.get(0)).map_err(|_| ERROR)?;
    if objects == 0 {
        for sql in [RECORDS, CUTOFFS, INDEX] {
            tx.execute_batch(sql).map_err(|_| ERROR)?;
        }
    }
    validate(&tx)?;
    tx.commit().map_err(|_| ERROR)
}

fn exact(value: &Value, keys: &[&str]) -> bool {
    value
        .as_object()
        .is_some_and(|o| o.len() == keys.len() && keys.iter().all(|k| o.contains_key(*k)))
}
/// Measured counters are all-or-none; old nine-field observations retain unknowns.
pub(crate) fn valid_store(store: &Value) -> bool {
    let fields = [
        "cash",
        "store_state",
        "shutter_button_locked",
        "day",
        "days_until_rent",
        "days_until_loan",
        "client_present",
        "tutorial_enabled",
        "tutorial_stage",
    ];
    let counters = ["stock_spent", "total_sales", "items_sold"];
    let mut measured = fields.to_vec();
    measured.extend(counters);
    let mut with_client = measured.clone();
    with_client.extend(["client_intent", "client_dismissable"]);
    if !exact(store, &fields) && !exact(store, &measured) && !exact(store, &with_client) {
        return false;
    }
    if store.get("client_intent").is_some() {
        let valid = if store["client_present"] == false {
            store["client_intent"].is_null() && store["client_dismissable"].is_null()
        } else {
            store["client_intent"]
                .as_i64()
                .is_some_and(|n| (0..=16).contains(&n))
                && store["client_dismissable"].is_boolean()
        };
        if !valid {
            return false;
        }
    }
    fields.iter().all(|field| {
        if matches!(
            *field,
            "shutter_button_locked" | "client_present" | "tutorial_enabled"
        ) {
            store[*field].is_boolean()
        } else {
            store[*field]
                .as_i64()
                .is_some_and(|n| i32::try_from(n).is_ok())
        }
    }) && counters.iter().all(|field| {
        store.get(*field).is_none_or(|v| {
            v.as_i64()
                .is_some_and(|n| (0..=i32::MAX as i64).contains(&n))
        })
    })
}

fn snapshot(value: &Value) -> Result<(&Value, i64), &'static str> {
    let store = &value["store"];
    let at = value["observed_at_ms"]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or("game_experience_invalid_state")?;
    if !exact(value, &["source", "observed_at_ms", "store"])
        || value["source"] != "live_process"
        || !valid_store(store)
    {
        return Err("game_experience_invalid_state");
    }
    Ok((store, at))
}
fn scene(store: &Value) -> String {
    let mut fields = json!([
        store["store_state"],
        store["tutorial_enabled"],
        store["tutorial_stage"],
        store["client_present"],
        store["shutter_button_locked"]
    ]);
    if let Some(intent) = store.get("client_intent") {
        fields.as_array_mut().unwrap().push(intent.clone());
    }
    fields.to_string()
}
fn action_valid(action: &Value) -> bool {
    if !exact(action, &["operation", "parameters", "width", "height"]) {
        return false;
    }
    let (Some(width), Some(height)) = (action["width"].as_u64(), action["height"].as_u64()) else {
        return false;
    };
    if !(1..=4096).contains(&width) || !(1..=4096).contains(&height) {
        return false;
    }
    let fields: &[&str] = match action["operation"].as_str() {
        Some("move" | "click" | "right_click") => &["x", "y"],
        Some("drag") => &["fromX", "fromY", "toX", "toY"],
        _ => return false,
    };
    exact(&action["parameters"], fields)
        && fields.iter().all(|key| {
            action["parameters"][*key].as_u64().is_some_and(|v| {
                v < if matches!(*key, "x" | "fromX" | "toX") {
                    width
                } else {
                    height
                }
            })
        })
}

fn changes_valid(before: &Value, changes: &Value, outcome: &str) -> bool {
    let Some(changes) = changes.as_array().filter(|v| v.len() <= 14) else {
        return false;
    };
    if outcome
        != if changes.is_empty() {
            "no_observed_change"
        } else {
            "state_changed"
        }
    {
        return false;
    }
    let mut after = before.clone();
    let mut fields = Vec::new();
    for change in changes {
        if !exact(change, &["field", "before", "after"]) {
            return false;
        }
        let Some(field) = change["field"].as_str() else {
            return false;
        };
        if before.get(field).is_none()
            || fields.contains(&field)
            || change["before"] != before[field]
            || change["after"] == before[field]
        {
            return false;
        }
        fields.push(field);
        after[field] = change["after"].clone();
    }
    snapshot(&json!({"source":"live_process","observed_at_ms":1,"store":after})).is_ok()
}

pub struct GameExperienceStore {
    connection: Connection,
}
type ExistingEvidence = (i64, String, String, String, String, i64, String, i64);
impl GameExperienceStore {
    pub fn open_existing(path: impl AsRef<Path>) -> Result<Self, &'static str> {
        let connection = open(path.as_ref())?;
        validate(&connection)?;
        Ok(Self { connection })
    }

    /// Host authenticates same game session/generation and exclusive input ownership.
    /// event_id includes the boot ID, preventing restarted request counters colliding.
    pub fn record(
        &mut self,
        scope: &MemoryScope,
        game_session: &str,
        event_id: &str,
        version: &str,
        action: &Value,
        observations: [&Value; 2],
    ) -> Result<Option<i64>, &'static str> {
        let [before, after] = observations;
        let (before_state, before_at) = snapshot(before)?;
        let (after_state, after_at) = snapshot(after)?;
        if version != GAME_VERSION
            || game_session.len() != 64
            || !game_session.bytes().all(|b| b.is_ascii_hexdigit())
            || event_id.is_empty()
            || event_id.len() > 256
            || event_id.chars().any(char::is_control)
            || !action_valid(action)
            || after_at <= before_at
            || after_at - before_at > 120_000
        {
            return Err("game_experience_invalid_evidence");
        }
        if before_state.as_object().unwrap().len() != after_state.as_object().unwrap().len() {
            // A newly available/missing measurement is not an observed change.
            return Ok(None);
        }
        let changes: Vec<Value> = before_state
            .as_object()
            .unwrap()
            .iter()
            .filter(|(k, v)| after_state[*k] != **v)
            .map(|(key, value)| json!({"field":key,"before":value,"after":after_state[key]}))
            .collect();
        let outcome = if changes.is_empty() {
            "no_observed_change"
        } else {
            "state_changed"
        };
        let action_json = action.to_string();
        let before_json = before_state.to_string();
        let changes_json = json!(changes).to_string();
        let tx = self.connection.transaction().map_err(|_| ERROR)?;
        let existing: Option<ExistingEvidence> = tx.query_row(
            "SELECT id,game_session,action,before_state,changes,observed_at_ms,outcome,before_at_ms FROM game_experiences_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3 AND version=?4 AND event_id=?5",
            params![scope.character_id(),scope.channel(),scope.session_id(),version,event_id],
            |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?,r.get(5)?,r.get(6)?,r.get(7)?))).optional().map_err(|_| ERROR)?;
        if let Some((id, session, a, b, c, at, result, before_time)) = existing {
            if session != game_session
                || a != action_json
                || b != before_json
                || c != changes_json
                || at != after_at
                || result != outcome
                || before_time != before_at
            {
                return Err("game_experience_source_conflict");
            }
            return Ok(Some(id)); // Includes forgotten rows: replay cannot reactivate them.
        }
        let cutoff: Option<i64> = tx.query_row("SELECT observed_at_ms FROM game_experience_cutoffs_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3 AND version=?4",
            params![scope.character_id(),scope.channel(),scope.session_id(),version], |r| r.get(0)).optional().map_err(|_| ERROR)?;
        if cutoff.is_some_and(|at| after_at <= at) {
            return Ok(None);
        }
        tx.execute("INSERT INTO game_experiences_v1(character_id,channel,namespace,version,game_session,event_id,scene,before_at_ms,observed_at_ms,action,before_state,changes,outcome) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13)",
            params![scope.character_id(),scope.channel(),scope.session_id(),version,game_session,event_id,scene(before_state),before_at,after_at,action_json,before_json,changes_json,outcome]).map_err(|_| ERROR)?;
        let id = tx.last_insert_rowid();
        // Bounded retention with a persistent time watermark: pruned evidence cannot
        // be replayed into active memory, including previously forgotten evidence.
        let cutoff: Option<i64> = tx.query_row("SELECT max(observed_at_ms) FROM (SELECT observed_at_ms FROM game_experiences_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3 AND version=?4 ORDER BY observed_at_ms DESC,id DESC LIMIT -1 OFFSET ?5)",
            params![scope.character_id(),scope.channel(),scope.session_id(),version,MAX_EXPERIENCES as i64], |r| r.get(0)).map_err(|_| ERROR)?;
        if let Some(at) = cutoff {
            tx.execute("INSERT INTO game_experience_cutoffs_v1 VALUES (?1,?2,?3,?4,?5) ON CONFLICT(character_id,channel,namespace,version) DO UPDATE SET observed_at_ms=max(observed_at_ms,excluded.observed_at_ms)", params![scope.character_id(),scope.channel(),scope.session_id(),version,at]).map_err(|_| ERROR)?;
            tx.execute("DELETE FROM game_experiences_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3 AND version=?4 AND id NOT IN (SELECT id FROM game_experiences_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3 AND version=?4 ORDER BY observed_at_ms DESC,id DESC LIMIT ?5)",
                params![scope.character_id(),scope.channel(),scope.session_id(),version,MAX_EXPERIENCES as i64]).map_err(|_| ERROR)?;
        }
        tx.commit().map_err(|_| ERROR)?;
        Ok(Some(id))
    }

    /// Recall only the same actor/channel/game namespace, exact version and scene.
    /// Current facts always outrank old observations; no learned executable commands.
    pub fn recall(
        &self,
        scope: &MemoryScope,
        version: &str,
        current: &Value,
        limit: usize,
    ) -> Result<Vec<Value>, &'static str> {
        if version != GAME_VERSION || !(1..=3).contains(&limit) {
            return Err("game_experience_invalid_query");
        }
        let (store, _) = snapshot(current)?;
        // Reserve one observed-change example before filling with recent attempts.
        // This priority also preserves that slot under the existing byte budget;
        // state_changed is observation evidence, never transaction success.
        let mut statement = self.connection.prepare(
            "WITH candidates AS (
                SELECT id,action,before_state,changes,outcome,observed_at_ms,before_at_ms
                FROM game_experiences_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3
                    AND version=?4 AND scene=?5 AND forgotten=0
             ), changed AS (
                SELECT id FROM candidates WHERE outcome='state_changed'
                ORDER BY observed_at_ms DESC,id DESC LIMIT 1
             )
             SELECT id,action,before_state,changes,outcome,observed_at_ms,before_at_ms FROM candidates
             ORDER BY CASE WHEN ?6>=2 AND id=(SELECT id FROM changed) THEN 0 ELSE 1 END,
                observed_at_ms DESC,id DESC LIMIT ?6"
        ).map_err(|_| ERROR)?;
        let rows = statement
            .query_map(
                params![
                    scope.character_id(),
                    scope.channel(),
                    scope.session_id(),
                    version,
                    scene(store),
                    limit as i64
                ],
                |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, String>(3)?,
                        r.get::<_, String>(4)?,
                        r.get::<_, i64>(5)?,
                        r.get::<_, i64>(6)?,
                    ))
                },
            )
            .map_err(|_| ERROR)?;
        let mut result = Vec::new();
        let mut bytes = 0;
        for row in rows {
            let (id, action, before, changes, outcome, at, before_at) = row.map_err(|_| ERROR)?;
            let decode = |s: &str| {
                if s.len() > 4096 {
                    Err(ERROR)
                } else {
                    serde_json::from_str::<Value>(s).map_err(|_| ERROR)
                }
            };
            let (action, before, changes) = (decode(&action)?, decode(&before)?, decode(&changes)?);
            if !action_valid(&action)
                || id <= 0
                || before_at <= 0
                || at <= before_at
                || at - before_at > 120_000
                || snapshot(
                    &json!({"source":"live_process","observed_at_ms":before_at,"store":before}),
                )
                .is_err()
                || scene(&before) != scene(store)
                || !changes_valid(&before, &changes, &outcome)
            {
                return Err("game_experience_corrupt_evidence");
            }
            let item = json!({"id":id,"action":action,"before":before,"changes":changes,"outcome":outcome,"observed_at_ms":at,"causality":"unverified"});
            bytes += item.to_string().len();
            if bytes > 6000 {
                break;
            }
            result.push(item);
        }
        result.sort_by_key(|item| {
            std::cmp::Reverse((
                item["observed_at_ms"].as_i64().unwrap(),
                item["id"].as_i64().unwrap(),
            ))
        });
        Ok(result)
    }

    pub fn forget(&mut self, scope: &MemoryScope, id: i64) -> Result<bool, &'static str> {
        self.connection.execute("UPDATE game_experiences_v1 SET forgotten=1 WHERE id=?1 AND character_id=?2 AND channel=?3 AND namespace=?4",
            params![id,scope.character_id(),scope.channel(),scope.session_id()]).map(|n| n == 1).map_err(|_| ERROR)
    }

    pub fn count(&self, scope: &MemoryScope) -> Result<usize, &'static str> {
        let count = self.connection.query_row("SELECT count(*) FROM game_experiences_v1 WHERE character_id=?1 AND channel=?2 AND namespace=?3 AND version=?4 AND forgotten=0",
            params![scope.character_id(),scope.channel(),scope.session_id(),GAME_VERSION], |r| r.get::<_,i64>(0)).map_err(|_| ERROR)?;
        usize::try_from(count).map_err(|_| ERROR)
    }
}
