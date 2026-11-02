//! Offline process proof, not the production host: no provider, media, or private data I/O.
use deepseek_broadcaster_core::conversation::*;
use deepseek_broadcaster_core::memory::{MemoryScope, MemoryStore};
use deepseek_broadcaster_core::runtime::{
    Character, ControlAction, EventKind, RuntimeConfig, RuntimeError,
};
use rusqlite::Connection;
use std::{
    fs,
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let directory =
            std::env::temp_dir().join(format!("rust-core-mock-{}-{stamp}", std::process::id()));
        fs::create_dir(&directory).unwrap();
        let fixture = Self(directory);
        Connection::open(fixture.database())
            .unwrap()
            .execute_batch(
                "CREATE TABLE conversation_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,
             character_id TEXT NOT NULL,channel TEXT NOT NULL,session_id TEXT NOT NULL,
             question TEXT NOT NULL,answer TEXT NOT NULL,created_at REAL NOT NULL);",
            )
            .unwrap();
        fixture
    }
    fn database(&self) -> PathBuf {
        self.0.join("synthetic.db")
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

struct Policy;
impl ContentPolicy for Policy {
    fn permits(&self, text: &str) -> bool {
        !text.contains("private-sentinel")
    }
}

#[derive(Default)]
struct MockProvider {
    requests: usize,
}
impl MockProvider {
    fn complete(&mut self, request: &ModelRequest) -> ModelReply {
        self.requests += 1;
        let receipts = request
            .messages
            .iter()
            .filter(|m| matches!(m, Message::ToolResult { .. }))
            .count();
        match receipts {
            0 => ModelReply::Tool(
                ToolCall::new(
                    "play",
                    MusicAction::Play {
                        query: "synthetic-song".into(),
                    },
                )
                .unwrap(),
            ),
            1 => ModelReply::Tool(ToolCall::new("skip", MusicAction::Skip).unwrap()),
            _ => {
                let main =
                    request.messages.first() == Some(&Message::System("main-persona".into()));
                ModelReply::Final(if main { "main-answer" } else { "pet-answer" }.into())
            }
        }
    }
}

#[derive(Default)]
struct FakeCapability {
    tools: usize,
    speech: usize,
}
impl FakeCapability {
    fn execute(&mut self, request: &ToolRequest, current_epoch: u64) -> Result<ToolOutcome, ()> {
        if request.envelope.epoch != current_epoch {
            return Err(());
        }
        let receipt = match request.action {
            MusicAction::Play { .. } => ToolOutcome::Queued,
            MusicAction::Skip => ToolOutcome::Skipped,
            _ => return Err(()),
        };
        self.tools += 1;
        Ok(receipt)
    }
    fn speech(&mut self, command: &SpeechCommand, actor: Character, epoch: u64) {
        assert!(command.envelope.actor == actor && command.envelope.epoch == epoch);
        assert!(!command.text.is_empty());
        self.speech += 1;
    }
}

fn scope(actor: Character, viewer: &str) -> MemoryScope {
    MemoryScope::new(
        if actor == Character::Main {
            "main"
        } else {
            "pet"
        },
        "live",
        viewer,
    )
    .unwrap()
}
fn core(database: &Path, boot: &str, budget: u64) -> ConversationCore<Policy> {
    ConversationCore::new(
        RuntimeConfig {
            min_input_interval: Duration::ZERO,
            request_limit: budget,
            ..Default::default()
        },
        CoreConfig {
            boot_id: boot.into(),
            ..Default::default()
        },
        ["main-persona".into(), "pet-persona".into()],
        MemoryStore::open(database).unwrap(),
        Policy,
    )
    .unwrap()
}
fn start(
    core: &mut ConversationCore<Policy>,
    actor: Character,
    viewer: &str,
    pairs: usize,
) -> ModelRequest {
    core.admit(
        actor,
        EventKind::Comment,
        scope(actor, viewer),
        "synthetic question".into(),
        Duration::ZERO,
    )
    .unwrap();
    let request = core.start_next(Duration::ZERO).unwrap();
    let persona = if actor == Character::Main {
        "main-persona"
    } else {
        "pet-persona"
    };
    assert!(request.messages.first() == Some(&Message::System(persona.into())));
    assert!(request.messages.len() == 2 + pairs * 2);
    let answer = if actor == Character::Main {
        "main-answer"
    } else {
        "pet-answer"
    };
    assert!(request.messages.iter().all(|message| match message {
        Message::Assistant(text) => text == answer,
        _ => true,
    }));
    request
}
fn drive(
    core: &mut ConversationCore<Policy>,
    mut request: ModelRequest,
    provider: &mut MockProvider,
    media: &mut FakeCapability,
    actor: Character,
) {
    loop {
        let reply = provider.complete(&request);
        match core.accept_reply(request.id, reply).unwrap() {
            NextStep::Tool(tool) => {
                let outcome = media.execute(&tool, core.status().epoch).unwrap();
                request = core.accept_tool_result(tool.id, outcome).unwrap();
            }
            NextStep::Completed(turn) => {
                media.speech(&turn.speech, actor, core.status().epoch);
                break;
            }
        }
    }
}

fn main() {
    // Even a failed assertion must not dump dialogue text, SQL, or temporary paths.
    std::panic::set_hook(Box::new(|_| {
        eprintln!("mock_conversation verification failed")
    }));
    let fixture = Fixture::new();
    let database = fixture.database();
    let mut provider = MockProvider::default();
    let mut media = FakeCapability::default();
    let mut first = core(&database, "mock-first", 0);
    for actor in [Character::Main, Character::Pet] {
        let request = start(&mut first, actor, "viewer", 0);
        drive(&mut first, request, &mut provider, &mut media, actor);
    }
    drop(first);
    let mut reopened = core(&database, "mock-reopened", 0);
    for actor in [Character::Main, Character::Pet] {
        let request = start(&mut reopened, actor, "viewer", 1);
        drive(&mut reopened, request, &mut provider, &mut media, actor);
    }
    let old = start(&mut reopened, Character::Main, "viewer", 2);
    let late = provider.complete(&old);
    reopened.control(ControlAction::Pause).unwrap();
    reopened.control(ControlAction::Resume).unwrap();
    assert!(matches!(
        reopened.accept_reply(old.id, late),
        Err(CoreError::Runtime(RuntimeError::StaleLease))
    ));
    let fresh = start(&mut reopened, Character::Main, "viewer", 2);
    drive(
        &mut reopened,
        fresh,
        &mut provider,
        &mut media,
        Character::Main,
    );

    let cancelled = start(&mut reopened, Character::Pet, "viewer", 2);
    let NextStep::Tool(tool) = reopened
        .accept_reply(cancelled.id, provider.complete(&cancelled))
        .unwrap()
    else {
        panic!()
    };
    reopened.control(ControlAction::ClearChat).unwrap();
    assert!(media.execute(&tool, reopened.status().epoch).is_err());
    assert!(matches!(
        reopened.accept_tool_result(tool.id, ToolOutcome::Rejected),
        Err(CoreError::Runtime(RuntimeError::StaleLease))
    ));
    drop(reopened);

    let mut limited = core(&database, "mock-budget", 1);
    let before = provider.requests;
    let request = start(&mut limited, Character::Main, "budget", 0);
    let NextStep::Tool(tool) = limited
        .accept_reply(request.id, provider.complete(&request))
        .unwrap()
    else {
        panic!()
    };
    let outcome = media.execute(&tool, limited.status().epoch).unwrap();
    assert!(matches!(
        limited.accept_tool_result(tool.id, outcome),
        Err(CoreError::Runtime(RuntimeError::BudgetExhausted))
    ));
    assert!(
        provider.requests == before + 1
            && limited.status().model_requests == 1
            && !limited.status().inflight
    );
    drop(limited);
    let store = MemoryStore::open(&database).unwrap();
    assert!(store.count(&scope(Character::Main, "viewer")).unwrap() == 3);
    assert!(store.count(&scope(Character::Pet, "viewer")).unwrap() == 2);
    assert!(store.count(&scope(Character::Main, "budget")).unwrap() == 0);
    drop(store);
    let directory = fixture.0.clone();
    drop(fixture);
    assert!(!directory.exists());
    println!(
        "{}",
        serde_json::json!({"brain_backend":"rust","provider":"mock","media":"fake",
        "requests":provider.requests,"turns":media.speech,"tool_receipts":media.tools,
        "controls":{"pause":1,"resume":1,"clear_chat":1},"stale_results_rejected":2,
        "history_reopened":true,"personas_isolated":true,"budget_no_retry":true,
        "temporary_data_removed":true,"real_api_requests":0,"production":false})
    );
}
