//! Typed, single-owner scheduling. No provider, audio, or process side effects.

use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::sync::atomic::{AtomicU64, Ordering as AtomicOrdering};
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Character {
    Main,
    Pet,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EventKind {
    Comment,
    Talk,
    Gift,
    Entrance,
    Follow,
    Schedule,
    Autonomous,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Event<T> {
    pub character: Character,
    pub kind: EventKind,
    pub priority: i32,
    pub payload: T,
}

#[derive(Debug, Clone)]
pub struct RuntimeConfig {
    pub max_pending: usize,
    pub min_input_interval: Duration,
    pub min_speech_interval: Duration,
    pub request_limit: u64,
    pub start_paused: bool,
    pub supported_player: bool,
}

impl Default for RuntimeConfig {
    fn default() -> Self {
        Self {
            max_pending: 8,
            min_input_interval: Duration::from_secs(1),
            min_speech_interval: Duration::ZERO,
            request_limit: 0,
            start_paused: false,
            supported_player: true,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RuntimeError {
    InvalidConfig,
    NotRunning,
    QueueFull,
    InputRateLimited,
    SpeechRateLimited,
    InflightBusy,
    NoPending,
    ClockRegressed,
    StaleLease,
    BudgetExhausted,
    EmergencyLatched,
    NotEstopped,
    UnsupportedPlayer,
    CounterExhausted,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    Running,
    Paused,
    Estopped,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ControlAction {
    Pause,
    Resume,
    ClearChat,
    Estop,
    Reset,
}

/// Created only by its owning Runtime; event payloads cannot supply these fields.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Lease {
    runtime: u64,
    ticket: u64,
    epoch: u64,
}

impl Lease {
    pub fn ticket(self) -> u64 {
        self.ticket
    }
    pub fn epoch(self) -> u64 {
        self.epoch
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RuntimeStatus {
    pub mode: Mode,
    pub epoch: u64,
    pub playback_epoch: u64,
    pub sound_epoch: u64,
    pub pending: usize,
    pub inflight: bool,
    pub cancelling: bool,
    pub audio_muted: bool,
    pub model_requests: u64,
    pub request_limit: u64,
    pub rejected_count: u64,
    pub last_rejection: Option<RuntimeError>,
}

#[derive(Debug, PartialEq, Eq)]
pub enum CommitError<E> {
    Rejected(RuntimeError),
    Callback(E),
}

struct Pending<T> {
    lease: Lease,
    event: Event<T>,
}

impl<T> PartialEq for Pending<T> {
    fn eq(&self, other: &Self) -> bool {
        self.lease == other.lease
    }
}
impl<T> Eq for Pending<T> {}
impl<T> PartialOrd for Pending<T> {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl<T> Ord for Pending<T> {
    fn cmp(&self, other: &Self) -> Ordering {
        self.event
            .priority
            .cmp(&other.event.priority)
            .then_with(|| other.lease.ticket.cmp(&self.lease.ticket))
    }
}

/// Higher numeric priority first; equal priorities retain admission order.
/// Only Runtime admits work so queue entries always carry trusted leases.
pub struct Scheduler<T> {
    queue: BinaryHeap<Pending<T>>,
}

impl<T> Default for Scheduler<T> {
    fn default() -> Self {
        Self {
            queue: BinaryHeap::new(),
        }
    }
}

impl<T> Scheduler<T> {
    pub fn len(&self) -> usize {
        self.queue.len()
    }
    pub fn is_empty(&self) -> bool {
        self.queue.is_empty()
    }
}

static NEXT_RUNTIME: AtomicU64 = AtomicU64::new(1);

/// Single-owner state machine: adapters may serialize access using a Mutex or event loop.
/// Do not hold a mutable borrow while waiting for providers; keep only their Lease.
pub struct Runtime<T> {
    config: RuntimeConfig,
    id: u64,
    mode: Mode,
    epoch: u64,
    playback_epoch: u64,
    sound_epoch: u64,
    audio_muted: bool,
    scheduler: Scheduler<T>,
    inflight: Option<Pending<T>>,
    next_ticket: u64,
    last_input: Option<Duration>,
    last_speech: Option<Duration>,
    observed_time: Option<Duration>,
    model_requests: u64,
    rejected_count: u64,
    last_rejection: Option<RuntimeError>,
}

impl<T> Runtime<T> {
    pub fn new(config: RuntimeConfig) -> Result<Self, RuntimeError> {
        if !(1..=100).contains(&config.max_pending)
            || config.min_input_interval > Duration::from_secs(60)
            || config.min_speech_interval > Duration::from_secs(60)
        {
            return Err(RuntimeError::InvalidConfig);
        }
        let id = NEXT_RUNTIME
            .fetch_update(AtomicOrdering::Relaxed, AtomicOrdering::Relaxed, |id| {
                id.checked_add(1)
            })
            .map_err(|_| RuntimeError::CounterExhausted)?;
        let mode = if config.start_paused || !config.supported_player {
            Mode::Paused
        } else {
            Mode::Running
        };
        let audio_muted = !config.supported_player;
        Ok(Self {
            config,
            id,
            mode,
            epoch: 0,
            playback_epoch: 0,
            sound_epoch: 0,
            audio_muted,
            scheduler: Scheduler::default(),
            inflight: None,
            next_ticket: 0,
            last_input: None,
            last_speech: None,
            observed_time: None,
            model_requests: 0,
            rejected_count: 0,
            last_rejection: None,
        })
    }

    pub fn status(&self) -> RuntimeStatus {
        let current = self
            .inflight
            .as_ref()
            .is_some_and(|entry| self.accepts(&entry.lease));
        RuntimeStatus {
            mode: self.mode,
            epoch: self.epoch,
            playback_epoch: self.playback_epoch,
            sound_epoch: self.sound_epoch,
            pending: self.scheduler.len() + usize::from(current),
            inflight: self.inflight.is_some(),
            cancelling: self.inflight.is_some() && !current,
            audio_muted: self.audio_muted,
            model_requests: self.model_requests,
            request_limit: self.config.request_limit,
            rejected_count: self.rejected_count,
            last_rejection: self.last_rejection,
        }
    }

    pub fn admit(&mut self, event: Event<T>, now: Duration) -> Result<Lease, RuntimeError> {
        let result = self.admit_inner(event, now);
        if let Err(reason) = result {
            self.rejected_count = self.rejected_count.saturating_add(1);
            self.last_rejection = Some(reason);
        }
        result
    }

    fn admit_inner(&mut self, event: Event<T>, now: Duration) -> Result<Lease, RuntimeError> {
        self.require_running()?;
        if self.status().pending >= self.config.max_pending {
            return Err(RuntimeError::QueueFull);
        }
        self.observe_time(now)?;
        if self
            .last_input
            .is_some_and(|previous| now - previous < self.config.min_input_interval)
        {
            return Err(RuntimeError::InputRateLimited);
        }
        self.next_ticket = self
            .next_ticket
            .checked_add(1)
            .ok_or(RuntimeError::CounterExhausted)?;
        let lease = Lease {
            runtime: self.id,
            ticket: self.next_ticket,
            epoch: self.epoch,
        };
        // Autonomous work has its own due clock. Scheduling it must not
        // postpone a viewer/operator input that arrives just afterwards.
        if event.kind != EventKind::Autonomous {
            self.last_input = Some(now);
        }
        self.scheduler.queue.push(Pending { lease, event });
        Ok(lease)
    }

    pub fn start_next(&mut self, now: Duration) -> Result<Lease, RuntimeError> {
        self.start_next_ready(now, [true, true])
    }

    /// `[main, pet]` readiness only filters dispatch; waiting entries keep their leases.
    pub fn start_next_ready(
        &mut self,
        now: Duration,
        ready: [bool; 2],
    ) -> Result<Lease, RuntimeError> {
        self.start_next_social_ready(now, ready, [false; 2])
    }

    /// A social outage exception filters by the trusted event kind as well as
    /// actor. It cannot make a queued comment eligible through an entrance.
    pub fn start_next_social_ready(
        &mut self,
        now: Duration,
        ready: [bool; 2],
        social_ready: [bool; 2],
    ) -> Result<Lease, RuntimeError> {
        self.require_running()?;
        if self.inflight.is_some() {
            return Err(RuntimeError::InflightBusy);
        }
        let available = |entry: &Pending<T>| {
            let actor = usize::from(entry.event.character == Character::Pet);
            ready[actor]
                || social_ready[actor]
                    && matches!(entry.event.kind, EventKind::Gift | EventKind::Entrance)
        };
        if !self.scheduler.queue.iter().any(available) {
            return Err(RuntimeError::NoPending);
        }
        self.observe_time(now)?;
        if self
            .last_speech
            .is_some_and(|previous| now - previous < self.config.min_speech_interval)
        {
            return Err(RuntimeError::SpeechRateLimited);
        }
        let mut waiting = Vec::new();
        let selected = loop {
            let Some(pending) = self.scheduler.queue.pop() else {
                break None;
            };
            if available(&pending) {
                break Some(pending);
            }
            waiting.push(pending);
        };
        self.scheduler.queue.extend(waiting);
        let pending = selected.ok_or(RuntimeError::NoPending)?;
        let lease = pending.lease;
        self.inflight = Some(pending);
        self.last_speech = Some(now);
        Ok(lease)
    }

    pub fn event(&self, lease: &Lease) -> Result<&Event<T>, RuntimeError> {
        if !self.accepts(lease) {
            return Err(RuntimeError::StaleLease);
        }
        self.inflight
            .as_ref()
            .map(|entry| &entry.event)
            .ok_or(RuntimeError::StaleLease)
    }

    /// Reserve once immediately before every real provider attempt, including failed attempts.
    pub fn reserve_model_request(&mut self, lease: &Lease) -> Result<u64, RuntimeError> {
        if !self.accepts(lease) {
            return Err(RuntimeError::StaleLease);
        }
        if self.config.request_limit != 0 && self.model_requests >= self.config.request_limit {
            return Err(RuntimeError::BudgetExhausted);
        }
        self.model_requests = self
            .model_requests
            .checked_add(1)
            .ok_or(RuntimeError::CounterExhausted)?;
        Ok(self.model_requests)
    }

    pub fn accepts(&self, lease: &Lease) -> bool {
        self.mode == Mode::Running && lease.epoch == self.epoch && self.owns_inflight(lease)
    }

    pub fn playback_valid(&self, epoch: u64) -> bool {
        !self.audio_muted && epoch == self.playback_epoch
    }

    pub fn sound_valid(&self, epoch: u64) -> bool {
        !self.audio_muted && epoch == self.sound_epoch
    }

    pub fn control(&mut self, action: ControlAction) -> Result<RuntimeStatus, RuntimeError> {
        if self.mode == Mode::Estopped
            && matches!(action, ControlAction::Pause | ControlAction::Resume)
        {
            return Err(RuntimeError::EmergencyLatched);
        }
        if action == ControlAction::Reset && self.mode != Mode::Estopped {
            return Err(RuntimeError::NotEstopped);
        }
        if action == ControlAction::Resume && !self.config.supported_player {
            return Err(RuntimeError::UnsupportedPlayer);
        }
        if (action == ControlAction::Resume && self.mode == Mode::Running)
            || (action == ControlAction::Pause && self.mode == Mode::Paused)
        {
            return Ok(self.status());
        }
        let epoch = self
            .epoch
            .checked_add(1)
            .ok_or(RuntimeError::CounterExhausted)?;
        let playback_epoch = if matches!(action, ControlAction::ClearChat | ControlAction::Estop) {
            self.playback_epoch
                .checked_add(1)
                .ok_or(RuntimeError::CounterExhausted)?
        } else {
            self.playback_epoch
        };
        let sound_epoch = if action == ControlAction::Estop {
            self.sound_epoch
                .checked_add(1)
                .ok_or(RuntimeError::CounterExhausted)?
        } else {
            self.sound_epoch
        };
        self.epoch = epoch;
        self.playback_epoch = playback_epoch;
        self.sound_epoch = sound_epoch;
        self.scheduler.queue.clear();
        // Keep cancelled physical work until it acknowledges completion. Old providers
        // cannot overlap a new one merely because the operator resumed generation.
        match action {
            ControlAction::Estop => {
                self.mode = Mode::Estopped;
                self.audio_muted = true;
            }
            ControlAction::Reset | ControlAction::Pause => self.mode = Mode::Paused,
            ControlAction::Resume => {
                self.mode = Mode::Running;
                self.audio_muted = false;
                self.last_input = None;
            }
            ControlAction::ClearChat => {}
        }
        Ok(self.status())
    }

    /// Acknowledge provider failure/cancellation without committing any answer or memory.
    /// A stale generation may release only its own physical slot, never newer work.
    pub fn finish(&mut self, lease: &Lease) -> Result<(), RuntimeError> {
        if !self.owns_inflight(lease) {
            return Err(RuntimeError::StaleLease);
        }
        self.inflight = None;
        Ok(())
    }

    /// Validate and atomically admit a synchronous completion/transaction callback.
    /// The exclusive borrow prevents control changes between validation and callback.
    /// Callback errors (and unwinding panics) cannot leave a committed active ticket.
    pub fn commit_with<R, E>(
        &mut self,
        lease: &Lease,
        commit: impl FnOnce(&Event<T>) -> Result<R, E>,
    ) -> Result<R, CommitError<E>> {
        if !self.owns_inflight(lease) {
            return Err(CommitError::Rejected(RuntimeError::StaleLease));
        }
        let current = self.accepts(lease);
        let pending = self
            .inflight
            .take()
            .ok_or(CommitError::Rejected(RuntimeError::StaleLease))?;
        if !current {
            return Err(CommitError::Rejected(RuntimeError::StaleLease));
        }
        commit(&pending.event).map_err(CommitError::Callback)
    }

    fn owns_inflight(&self, lease: &Lease) -> bool {
        lease.runtime == self.id
            && self
                .inflight
                .as_ref()
                .is_some_and(|pending| pending.lease == *lease)
    }

    fn require_running(&self) -> Result<(), RuntimeError> {
        if self.mode == Mode::Running {
            Ok(())
        } else {
            Err(RuntimeError::NotRunning)
        }
    }

    fn observe_time(&mut self, now: Duration) -> Result<(), RuntimeError> {
        if self.observed_time.is_some_and(|previous| now < previous) {
            return Err(RuntimeError::ClockRegressed);
        }
        self.observed_time = Some(now);
        Ok(())
    }
}
