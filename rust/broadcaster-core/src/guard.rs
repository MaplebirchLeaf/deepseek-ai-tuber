//! Local public-content policy. Rules stay outside prompts and decisions contain
//! only fixed reason codes. This is a text gate, not semantic moderation or an
//! identity/permission system. Unicode policy is pinned independently of Python.

use caseless::Caseless;
use regex::Regex;
use serde_json::Value;
use std::collections::HashSet;
use std::net::IpAddr;
use std::sync::OnceLock;
use unicode_general_category::{GeneralCategory, get_general_category};
use unicode_normalization::UnicodeNormalization;

pub const UNICODE_POLICY_VERSION: &str = "16.0.0";
const MAX_CHARS: usize = 65_536;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Reason {
    Allowed,
    PolicyUnavailable,
    InvalidText,
    TextTooLong,
    UnsupportedUnicode,
    PrivateTerm,
    Credential,
    PersonalData,
    PrivatePath,
    PrivateEndpoint,
    SensitiveTerm,
}

impl Reason {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Allowed => "allowed",
            Self::PolicyUnavailable => "policy_unavailable",
            Self::InvalidText => "invalid_text",
            Self::TextTooLong => "text_too_long",
            Self::UnsupportedUnicode => "unsupported_unicode",
            Self::PrivateTerm => "private_term",
            Self::Credential => "credential",
            Self::PersonalData => "personal_data",
            Self::PrivatePath => "private_path",
            Self::PrivateEndpoint => "private_endpoint",
            Self::SensitiveTerm => "sensitive_term",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Decision {
    pub allowed: bool,
    pub reason: Reason,
}

impl Decision {
    fn new(reason: Reason) -> Self {
        Self {
            allowed: reason == Reason::Allowed,
            reason,
        }
    }
}

// Deliberately no Debug/serialization: policy terms are not diagnostic output.
pub struct Policy {
    ready: bool,
    private: Vec<String>,
    blocked: Vec<String>,
    allowed: Vec<String>,
}

fn supported(text: &str) -> bool {
    text.chars()
        .all(|character| get_general_category(character) != GeneralCategory::Unassigned)
}

fn alphanumeric(character: char) -> bool {
    matches!(
        get_general_category(character),
        GeneralCategory::UppercaseLetter
            | GeneralCategory::LowercaseLetter
            | GeneralCategory::TitlecaseLetter
            | GeneralCategory::ModifierLetter
            | GeneralCategory::OtherLetter
            | GeneralCategory::DecimalNumber
            | GeneralCategory::LetterNumber
            | GeneralCategory::OtherNumber
    )
}

fn normalize(text: &str) -> String {
    text.nfkc()
        .default_case_fold()
        .filter(|character| alphanumeric(*character))
        .collect()
}

fn terms(value: &Value) -> Option<Vec<String>> {
    let words = value.as_array()?;
    if words.len() > 4096 {
        return None;
    }
    let mut result = Vec::with_capacity(words.len());
    let mut seen = HashSet::new();
    for word in words {
        let word = word.as_str()?;
        if word.chars().take(513).count() > 512 || !supported(word) {
            return None;
        }
        let word = normalize(word);
        if word.is_empty() {
            return None;
        }
        if seen.insert(word.clone()) {
            result.push(word);
        }
    }
    Some(result)
}

fn patterns() -> Option<&'static Vec<(Reason, Regex)>> {
    static PATTERNS: OnceLock<Option<Vec<(Reason, Regex)>>> = OnceLock::new();
    PATTERNS.get_or_init(|| {
        // Python's Unicode word class is L/N/underscore, not Rust regex's
        // broader \w (which includes combining marks). Consume the adjacent
        // character instead of using unsupported lookaround/backtracking.
        // NFKC maps long-s/Kelvin; explicit dotted/dotless I preserves Python
        // re.I's extra ASCII-range matches. U+001C..001F are Python whitespace.
        let expressions = [
            (Reason::Credential, r"(?:^|[^A-Za-zİı0-9_])(?i-u:sk|fk|app)-[A-Za-zİı0-9_-]{12,}"),
            (Reason::PersonalData, r"(?:^|[^\p{Nd}])1[3-9](?:[\s\x{1c}-\x{1f}-]*\d){9}(?:[^\p{Nd}]|$)"),
            (Reason::PersonalData, r"(?:^|[^\p{Nd}])[1-9]\d{16}[\dXx](?:[^\p{Nd}]|$)"),
            (Reason::PersonalData, r"(?:^|[^A-Za-zİı0-9_])[A-Za-zİı0-9._%+-]{1,64}@[A-Za-zİı0-9.-]{1,253}\.[A-Za-zİı]{2,63}(?:[^A-Za-zİı0-9_]|$)"),
            (Reason::PrivatePath, r"(?:(?:(?i-u:/home/)[^\s/\x{1c}-\x{1f}]+|(?i-u:/root))(?:/|[\s\x{1c}-\x{1f}]|$)|~[\\/]|[A-Za-zİı]:[\\/](?i-u:users)[\\/])"),
            (Reason::PrivateEndpoint, r"(?i-u:https?)://(?:(?i-u:localhost)|127(?:\.\d+){3}|10(?:\.\d+){3}|192\.168\.\d+\.\d+)"),
            (Reason::PrivateEndpoint, r"(?i-u:https?)://[^\s/\x{1c}-\x{1f}]+/(?:[vV]\d+|[aA][pP][iIİı])(?:[/\s\x{1c}-\x{1f}]|$)"),
        ];
        expressions.into_iter().map(|(reason, expression)| {
            Regex::new(expression).ok().map(|pattern| (reason, pattern))
        }).collect()
    }).as_ref()
}

fn private_endpoint(text: &str) -> bool {
    static AUTHORITIES: OnceLock<Option<Regex>> = OnceLock::new();
    let Some(pattern) =
        AUTHORITIES.get_or_init(|| Regex::new(r"(?i-u:https?)://([^\s/?#\x{1c}-\x{1f}]+)").ok())
    else {
        return true;
    };
    for capture in pattern.captures_iter(text) {
        let authority = capture[1].rsplit('@').next().unwrap_or("");
        let host = if let Some(bracketed) = authority.strip_prefix('[') {
            let Some((host, _)) = bracketed.split_once(']') else {
                continue;
            };
            host.split('%').next().unwrap_or("")
        } else {
            authority.split(':').next().unwrap_or("").trim_end_matches([
                '.', ',', ';', '!', ')', ']', '}', '。', '，', '；', '！', '）', '》', '」', '』',
                '、',
            ])
        };
        if host.eq_ignore_ascii_case("localhost") {
            return true;
        }
        let Ok(address) = host.parse::<IpAddr>() else {
            continue;
        };
        let address = match address {
            IpAddr::V6(ip) => ip.to_ipv4_mapped().map(IpAddr::V4).unwrap_or(address),
            _ => address,
        };
        let private = match address {
            IpAddr::V4(ip) => {
                ip.is_private() || ip.is_loopback() || ip.is_link_local() || ip.is_unspecified()
            }
            IpAddr::V6(ip) => {
                ip.is_unique_local()
                    || ip.is_unicast_link_local()
                    || ip.is_loopback()
                    || ip.is_unspecified()
            }
        };
        if private {
            return true;
        }
    }
    false
}

impl Policy {
    /// Invalid/missing policy data disables publication; it never silently falls
    /// back to an empty rule set. Overrides add to the base rather than replace.
    pub fn from_json(library: &Value, settings: Option<&Value>) -> Self {
        Self::build(library, settings).unwrap_or(Self {
            ready: false,
            private: Vec::new(),
            blocked: Vec::new(),
            allowed: Vec::new(),
        })
    }

    fn build(library: &Value, settings: Option<&Value>) -> Option<Self> {
        let library = library.as_object()?;
        if library.get("schema_version")?.as_u64()? != 1 {
            return None;
        }
        let empty = serde_json::Map::new();
        let settings = match settings {
            None | Some(Value::Null) => &empty,
            Some(value) => value.as_object()?,
        };
        let no_words = Value::Array(Vec::new());
        let mut combined = Vec::new();
        for field in ["private_terms", "blocked_terms", "allowed_terms"] {
            let mut base = terms(library.get(field)?)?;
            let overrides = terms(settings.get(field).unwrap_or(&no_words))?;
            let mut seen: HashSet<String> = base.iter().cloned().collect();
            base.extend(
                overrides
                    .into_iter()
                    .filter(|term| seen.insert(term.clone())),
            );
            combined.push(base);
        }
        let mut allowed = combined.pop()?;
        allowed.sort_by_key(|term| std::cmp::Reverse(term.chars().count()));
        let blocked = combined.pop()?;
        let private = combined.pop()?;
        patterns()?;
        Some(Self {
            ready: true,
            private,
            blocked,
            allowed,
        })
    }

    pub fn ready(&self) -> bool {
        self.ready
    }

    pub fn check_json(&self, value: &Value) -> Decision {
        if !self.ready {
            return Decision::new(Reason::PolicyUnavailable);
        }
        value
            .as_str()
            .map(|text| self.check(text))
            .unwrap_or(Decision::new(Reason::InvalidText))
    }

    pub fn check(&self, text: &str) -> Decision {
        if !self.ready {
            return Decision::new(Reason::PolicyUnavailable);
        }
        if text.chars().take(MAX_CHARS + 1).count() > MAX_CHARS {
            return Decision::new(Reason::TextTooLong);
        }
        if !supported(text) {
            return Decision::new(Reason::UnsupportedUnicode);
        }
        let mut normal = normalize(text);
        if self.private.iter().any(|term| normal.contains(term)) {
            return Decision::new(Reason::PrivateTerm);
        }
        let raw: String = text
            .nfkc()
            .filter(|character| get_general_category(*character) != GeneralCategory::Format)
            .collect();
        let Some(patterns) = patterns() else {
            return Decision::new(Reason::PolicyUnavailable);
        };
        for (reason, pattern) in patterns {
            if pattern.is_match(&raw) {
                return Decision::new(*reason);
            }
        }
        if private_endpoint(&raw) {
            return Decision::new(Reason::PrivateEndpoint);
        }
        for term in &self.allowed {
            if self.blocked.iter().any(|blocked| term.contains(blocked)) {
                normal = normal.replace(term, "");
            }
        }
        if self.blocked.iter().any(|term| normal.contains(term)) {
            return Decision::new(Reason::SensitiveTerm);
        }
        Decision::new(Reason::Allowed)
    }
}
