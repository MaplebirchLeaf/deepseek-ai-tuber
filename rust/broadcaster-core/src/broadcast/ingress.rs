//! Data from the owned capability pipe only; never accepts browser or LLM authority.
use super::{BroadcastError, InteractionKind, bounded};
use serde_json::Value;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FeedConnection {
    Disconnected,
    Attached,
    WaitingLive,
    Live,
}
impl FeedConnection {
    pub fn source_label(self) -> &'static str {
        match self {
            Self::Disconnected => "disconnected",
            Self::Attached => "attached",
            Self::WaitingLive => "waiting_live",
            Self::Live => "live",
        }
    }
    pub fn connection_label(self) -> &'static str {
        if self == Self::Live {
            "connected"
        } else {
            "disconnected"
        }
    }
    pub fn with_freshness(self, heartbeat: u64, now: u64) -> Self {
        if heartbeat > 0 && now.saturating_sub(heartbeat) > 5 {
            Self::Disconnected
        } else if matches!(self, Self::WaitingLive | Self::Live) && heartbeat == 0 {
            Self::Attached
        } else {
            self
        }
    }
}
pub struct FeedEvent {
    pub(super) id: String,
    pub(super) kind: InteractionKind,
    pub(super) username: String,
    pub(super) text: String,
    pub(super) quantity: u32,
    pub(super) gift_unit_price: Option<u64>,
    pub(super) received_at: u64,
    pub(super) viewer: Option<String>,
    pub(super) combo: Option<String>,
}
pub struct FeedBatch {
    pub(super) connection: FeedConnection,
    pub(super) room: Option<String>,
    pub(super) heartbeat: u64,
    pub(super) batch_id: String,
    pub(super) events: Vec<FeedEvent>,
}
fn invalid() -> BroadcastError {
    BroadcastError("invalid_broadcast_feed")
}
fn hash(value: Option<&Value>) -> Result<Option<String>, BroadcastError> {
    match value {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s))
            if s.len() == 64
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) =>
        {
            Ok(Some(s.clone()))
        }
        _ => Err(invalid()),
    }
}
fn field(
    value: &Value,
    key: &str,
    max: usize,
    empty: bool,
    multiline: bool,
) -> Result<String, BroadcastError> {
    value
        .get(key)
        .and_then(Value::as_str)
        .filter(|s| bounded(s, max, empty, multiline))
        .map(str::to_owned)
        .ok_or_else(invalid)
}
impl FeedBatch {
    pub fn from_worker(value: &Value, now: u64) -> Result<Self, BroadcastError> {
        let object = value.as_object().ok_or_else(invalid)?;
        let keys = [
            "connection",
            "source_instance",
            "room_key",
            "heartbeat_at",
            "degraded",
            "batch_id",
            "events",
        ];
        if object.len() != keys.len() || keys.iter().any(|key| !object.contains_key(*key)) {
            return Err(invalid());
        }
        let mut connection = match value["connection"].as_str() {
            Some("disconnected") => FeedConnection::Disconnected,
            Some("attached") => FeedConnection::Attached,
            Some("waiting_live") => FeedConnection::WaitingLive,
            Some("live") => FeedConnection::Live,
            _ => return Err(invalid()),
        };
        let instance = field(value, "source_instance", 96, true, false)?;
        let room = hash(value.get("room_key"))?;
        let heartbeat = value["heartbeat_at"].as_u64().ok_or_else(invalid)?;
        let degraded = value["degraded"].as_bool().ok_or_else(invalid)?;
        let batch_id = field(value, "batch_id", 96, true, false)?;
        let events = value["events"]
            .as_array()
            .filter(|v| v.len() <= 32)
            .ok_or_else(invalid)?;
        if batch_id.is_empty() != events.is_empty() || heartbeat > now.saturating_add(2) {
            return Err(invalid());
        }
        if connection != FeedConnection::Disconnected && instance.is_empty() {
            return Err(invalid());
        }
        if connection != FeedConnection::Live && !events.is_empty() {
            return Err(invalid());
        }
        if connection == FeedConnection::Live {
            if room.is_none() || heartbeat == 0 {
                return Err(invalid());
            }
            if degraded {
                connection = FeedConnection::WaitingLive;
            }
        }
        connection = connection.with_freshness(heartbeat, now);
        let mut parsed = Vec::with_capacity(events.len());
        for value in events {
            let object = value.as_object().ok_or_else(invalid)?;
            let required = [
                "event_id",
                "kind",
                "username",
                "text",
                "quantity",
                "received_at",
            ];
            if required.iter().any(|key| !object.contains_key(*key))
                || object.keys().any(|key| {
                    !required.contains(&key.as_str())
                        && !["viewer_key", "combo_key", "gift_unit_price"].contains(&key.as_str())
                })
            {
                return Err(invalid());
            }
            let kind = match value["kind"].as_str() {
                Some("gift") => InteractionKind::Gift,
                Some("entrance") => InteractionKind::Entrance,
                Some("comment") => InteractionKind::Comment,
                _ => return Err(invalid()),
            };
            let quantity = value["quantity"]
                .as_u64()
                .filter(|n| (1..=10000).contains(n))
                .ok_or_else(invalid)? as u32;
            let received_at = value["received_at"]
                .as_u64()
                .filter(|n| {
                    *n > 0 && *n <= now.saturating_add(2) && now.saturating_sub(*n) <= 86400
                })
                .ok_or_else(invalid)?;
            let gift_unit_price = match value.get("gift_unit_price") {
                None => None,
                Some(price) => Some(
                    price
                        .as_u64()
                        .filter(|n| (1..=1_000_000_000).contains(n))
                        .ok_or_else(invalid)?,
                ),
            };
            if kind != InteractionKind::Gift && gift_unit_price.is_some() {
                return Err(invalid());
            }
            let combo = hash(value.get("combo_key"))?;
            if !matches!(kind, InteractionKind::Gift) && (quantity != 1 || combo.is_some()) {
                return Err(invalid());
            }
            parsed.push(FeedEvent {
                id: field(value, "event_id", 128, false, false)?,
                kind,
                username: field(value, "username", 80, false, false)?,
                text: field(value, "text", 4000, true, true)?,
                quantity,
                gift_unit_price,
                received_at,
                viewer: hash(value.get("viewer_key"))?,
                combo,
            });
        }
        Ok(Self {
            connection,
            room,
            heartbeat,
            batch_id,
            events: parsed,
        })
    }
    pub fn connection(&self) -> FeedConnection {
        self.connection
    }
    pub fn heartbeat(&self) -> u64 {
        self.heartbeat
    }
    pub fn room_key(&self) -> Option<&str> {
        self.room.as_deref()
    }
    pub fn batch_id(&self) -> &str {
        &self.batch_id
    }
}

#[derive(Clone)]
pub struct AcceptedInteraction {
    pub kind: InteractionKind,
    pub username: String,
    pub text: String,
    pub quantity: u32,
    pub session: String,
}
