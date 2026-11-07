use deepseek_broadcaster_core::runtime::{
    Character, CommitError, ControlAction, Event, EventKind, Mode, Runtime, RuntimeConfig,
    RuntimeError,
};
use std::time::Duration;

fn config() -> RuntimeConfig {
    RuntimeConfig {
        min_input_interval: Duration::ZERO,
        ..Default::default()
    }
}

fn event(text: &str, priority: i32, character: Character) -> Event<String> {
    Event {
        character,
        kind: EventKind::Comment,
        priority,
        payload: text.to_owned(),
    }
}

fn queued(runtime: &mut Runtime<String>, text: &str) {
    runtime
        .admit(event(text, 0, Character::Main), Duration::ZERO)
        .unwrap();
}

#[test]
fn rejects_invalid_capacity_and_intervals() {
    for capacity in [0, 101] {
        let config = RuntimeConfig {
            max_pending: capacity,
            ..Default::default()
        };
        assert!(matches!(
            Runtime::<()>::new(config),
            Err(RuntimeError::InvalidConfig)
        ));
    }
    for speech in [false, true] {
        let mut config = RuntimeConfig::default();
        if speech {
            config.min_speech_interval = Duration::from_secs(61);
        } else {
            config.min_input_interval = Duration::from_secs(61);
        }
        assert!(matches!(
            Runtime::<()>::new(config),
            Err(RuntimeError::InvalidConfig)
        ));
    }
}

#[test]
fn high_priority_first_equal_priority_fifo_without_payload_ordering() {
    let mut runtime = Runtime::new(config()).unwrap();
    for (text, priority) in [("low", -1), ("first", 10), ("second", 10)] {
        runtime
            .admit(event(text, priority, Character::Main), Duration::ZERO)
            .unwrap();
    }
    for expected in ["first", "second", "low"] {
        let lease = runtime.start_next(Duration::ZERO).unwrap();
        assert_eq!(runtime.event(&lease).unwrap().payload, expected);
        runtime.finish(&lease).unwrap();
    }
    assert_eq!(
        runtime.start_next(Duration::ZERO),
        Err(RuntimeError::NoPending)
    );
}

#[test]
fn typed_social_readiness_cannot_release_a_higher_priority_cooled_comment() {
    let prepare = || {
        let mut runtime = Runtime::new(config()).unwrap();
        let mut leases = Vec::new();
        for (kind, priority, text) in [
            (EventKind::Comment, 60, "comment"),
            (EventKind::Entrance, 40, "entry"),
            (EventKind::Gift, 80, "gift"),
        ] {
            leases.push(
                runtime
                    .admit(
                        Event {
                            character: Character::Pet,
                            kind,
                            priority,
                            payload: text.to_string(),
                        },
                        Duration::ZERO,
                    )
                    .unwrap(),
            );
        }
        (runtime, leases)
    };
    // Control: the old actor-only exception releases the waiting comment as
    // soon as the gift is finished, although only the entrance was eligible.
    let (mut actor_only, _) = prepare();
    let gift = actor_only
        .start_next_ready(Duration::ZERO, [false, true])
        .unwrap();
    actor_only.finish(&gift).unwrap();
    let wrongly_released = actor_only
        .start_next_ready(Duration::ZERO, [false, true])
        .unwrap();
    assert_eq!(
        actor_only.event(&wrongly_released).unwrap().kind,
        EventKind::Comment
    );
    let (mut runtime, leases) = prepare();
    for expected in [leases[2], leases[1]] {
        assert_eq!(
            runtime.start_next_social_ready(Duration::ZERO, [false; 2], [false, true]),
            Ok(expected)
        );
        runtime.finish(&expected).unwrap();
    }
    assert_eq!(runtime.status().pending, 1);
    assert_eq!(
        runtime.start_next_social_ready(Duration::ZERO, [false; 2], [false, true]),
        Err(RuntimeError::NoPending)
    );
    assert_eq!(
        runtime.start_next_ready(Duration::ZERO, [false, true]),
        Ok(leases[0])
    );
    assert_eq!(runtime.event(&leases[0]).unwrap().payload, "comment");
    assert_eq!(runtime.status().model_requests, 0);
}

#[test]
fn actor_ready_mask_keeps_original_main_leases_and_eligible_priority_fifo() {
    let mut runtime = Runtime::new(config()).unwrap();
    let main_first = runtime
        .admit(event("main-first", 100, Character::Main), Duration::ZERO)
        .unwrap();
    let main_second = runtime
        .admit(event("main-second", 100, Character::Main), Duration::ZERO)
        .unwrap();
    let pet_first = runtime
        .admit(event("pet-first", 10, Character::Pet), Duration::ZERO)
        .unwrap();
    let pet_second = runtime
        .admit(event("pet-second", 10, Character::Pet), Duration::ZERO)
        .unwrap();
    for expected in [pet_first, pet_second] {
        assert_eq!(
            runtime.start_next_ready(Duration::ZERO, [false, true]),
            Ok(expected)
        );
        assert_eq!(
            runtime.reserve_model_request(&main_first),
            Err(RuntimeError::StaleLease)
        );
        assert_eq!(runtime.status().model_requests, 0);
        runtime.finish(&expected).unwrap();
    }
    assert_eq!(runtime.status().pending, 2);
    for expected in [main_first, main_second] {
        assert_eq!(
            runtime.start_next_ready(Duration::ZERO, [true, true]),
            Ok(expected)
        );
        runtime.finish(&expected).unwrap();
    }
}

#[test]
fn all_false_actor_mask_returns_no_pending_without_consuming_a_lease_or_budget() {
    let mut runtime = Runtime::new(config()).unwrap();
    let main = runtime
        .admit(event("main", 100, Character::Main), Duration::ZERO)
        .unwrap();
    let pet = runtime
        .admit(event("pet", 10, Character::Pet), Duration::ZERO)
        .unwrap();
    for now in [
        Duration::ZERO,
        Duration::from_secs(1),
        Duration::from_secs(60),
    ] {
        assert_eq!(
            runtime.start_next_ready(now, [false, false]),
            Err(RuntimeError::NoPending)
        );
        assert_eq!(runtime.status().pending, 2);
        assert!(!runtime.status().inflight);
        assert_eq!(runtime.status().model_requests, 0);
    }
    assert_eq!(
        runtime.start_next_ready(Duration::from_secs(60), [true, false]),
        Ok(main)
    );
    runtime.finish(&main).unwrap();
    assert_eq!(runtime.start_next(Duration::from_secs(60)), Ok(pet));
}

#[test]
fn masked_entries_are_revoked_by_existing_control_epochs_instead_of_returning_later() {
    for action in [
        ControlAction::ClearChat,
        ControlAction::Pause,
        ControlAction::Estop,
    ] {
        let mut runtime = Runtime::new(config()).unwrap();
        let old = runtime
            .admit(
                event("cancelled-main", 100, Character::Main),
                Duration::ZERO,
            )
            .unwrap();
        assert_eq!(
            runtime.start_next_ready(Duration::ZERO, [false, true]),
            Err(RuntimeError::NoPending)
        );
        runtime.control(action).unwrap();
        if action == ControlAction::Estop {
            runtime.control(ControlAction::Reset).unwrap();
        }
        if action != ControlAction::ClearChat {
            runtime.control(ControlAction::Resume).unwrap();
        }
        assert_eq!(
            runtime.start_next_ready(Duration::ZERO, [true, true]),
            Err(RuntimeError::NoPending)
        );
        let fresh = runtime
            .admit(event("fresh-main", 100, Character::Main), Duration::ZERO)
            .unwrap();
        assert_eq!(
            runtime.start_next_ready(Duration::ZERO, [true, true]),
            Ok(fresh)
        );
        assert_ne!(fresh, old);
        assert_eq!(
            runtime.reserve_model_request(&old),
            Err(RuntimeError::StaleLease)
        );
    }
}

#[test]
fn actor_masks_keep_physical_inflight_and_speech_interval_guards() {
    let mut runtime = Runtime::new(RuntimeConfig {
        min_speech_interval: Duration::from_secs(10),
        ..config()
    })
    .unwrap();
    let pet = runtime
        .admit(event("pet", 0, Character::Pet), Duration::ZERO)
        .unwrap();
    assert_eq!(
        runtime.start_next_ready(Duration::ZERO, [false, true]),
        Ok(pet)
    );
    let main = runtime
        .admit(event("main", 100, Character::Main), Duration::ZERO)
        .unwrap();
    assert_eq!(
        runtime.start_next_ready(Duration::ZERO, [true, true]),
        Err(RuntimeError::InflightBusy)
    );
    runtime.finish(&pet).unwrap();
    assert_eq!(
        runtime.start_next_ready(Duration::from_secs(9), [false, false]),
        Err(RuntimeError::NoPending)
    );
    assert_eq!(
        runtime.start_next_ready(Duration::from_secs(9), [true, false]),
        Err(RuntimeError::SpeechRateLimited)
    );
    assert_eq!(
        runtime.start_next_ready(Duration::from_secs(10), [true, false]),
        Ok(main)
    );
}

#[test]
fn capacity_counts_current_inflight_and_does_not_replace_old_events() {
    let mut runtime = Runtime::new(RuntimeConfig {
        max_pending: 2,
        ..config()
    })
    .unwrap();
    queued(&mut runtime, "first");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    queued(&mut runtime, "second");
    assert_eq!(
        runtime.admit(event("drop", 100, Character::Pet), Duration::ZERO),
        Err(RuntimeError::QueueFull)
    );
    assert_eq!(runtime.status().pending, 2);
    runtime.finish(&lease).unwrap();
    let second = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(runtime.event(&second).unwrap().payload, "second");
    assert_eq!(runtime.status().rejected_count, 1);
}

#[test]
fn global_input_throttle_is_separate_from_speech_throttle() {
    let mut runtime = Runtime::new(RuntimeConfig {
        min_input_interval: Duration::from_secs(1),
        min_speech_interval: Duration::from_secs(3),
        ..config()
    })
    .unwrap();
    queued(&mut runtime, "main");
    assert_eq!(
        runtime.admit(event("pet", 0, Character::Pet), Duration::from_millis(999)),
        Err(RuntimeError::InputRateLimited)
    );
    let first = runtime.start_next(Duration::ZERO).unwrap_err();
    assert_eq!(first, RuntimeError::ClockRegressed);
    let first = runtime.start_next(Duration::from_secs(1)).unwrap();
    runtime.finish(&first).unwrap();
    runtime
        .admit(event("pet", 0, Character::Pet), Duration::from_secs(1))
        .unwrap();
    assert_eq!(
        runtime.start_next(Duration::from_secs(2)),
        Err(RuntimeError::SpeechRateLimited)
    );
    assert_eq!(runtime.status().pending, 1);
    assert!(runtime.start_next(Duration::from_secs(4)).is_ok());
}

#[test]
fn autonomous_game_admission_does_not_consume_the_viewer_input_throttle() {
    let mut runtime = Runtime::new(RuntimeConfig {
        max_pending: 8,
        min_input_interval: Duration::from_secs(1),
        ..config()
    })
    .unwrap();
    let mut game = event("自主游戏规划", 10, Character::Main);
    game.kind = EventKind::Autonomous;
    runtime.admit(game, Duration::ZERO).unwrap();
    let plan = runtime.start_next(Duration::ZERO).unwrap();
    assert!(
        runtime
            .admit(
                event("Pet及时接话", 60, Character::Pet),
                Duration::from_millis(100)
            )
            .is_ok()
    );
    assert_eq!(runtime.status().pending, 2);
    assert_eq!(
        runtime.admit(
            event("连续外部输入仍限流", 60, Character::Pet),
            Duration::from_millis(200)
        ),
        Err(RuntimeError::InputRateLimited)
    );
    assert_eq!(
        runtime.start_next(Duration::from_millis(200)),
        Err(RuntimeError::InflightBusy)
    );
    runtime.finish(&plan).unwrap();
    let pet = runtime.start_next(Duration::from_millis(200)).unwrap();
    assert_eq!(runtime.event(&pet).unwrap().payload, "Pet及时接话");
}

#[test]
fn autonomous_admission_does_not_clear_or_renew_an_existing_external_throttle() {
    let mut runtime = Runtime::new(RuntimeConfig {
        min_input_interval: Duration::from_secs(1),
        ..config()
    })
    .unwrap();
    queued(&mut runtime, "第一条真实输入");
    let mut game = event("自主游戏规划", 10, Character::Main);
    game.kind = EventKind::Autonomous;
    assert_eq!(
        runtime.admit(game.clone(), Duration::from_millis(500)),
        Err(RuntimeError::InputRateLimited)
    );
    runtime.admit(game, Duration::from_secs(1)).unwrap();
    runtime
        .admit(
            event("第二条真实输入", 60, Character::Pet),
            Duration::from_millis(1100),
        )
        .unwrap();
    assert_eq!(
        runtime.admit(
            event("连续外部输入仍限流", 60, Character::Pet),
            Duration::from_millis(1200)
        ),
        Err(RuntimeError::InputRateLimited)
    );
}

#[test]
fn monotonic_clock_regression_cannot_bypass_throttle_or_remove_event() {
    let mut runtime = Runtime::new(config()).unwrap();
    runtime
        .admit(event("first", 0, Character::Main), Duration::from_secs(5))
        .unwrap();
    assert_eq!(
        runtime.admit(event("old", 1, Character::Main), Duration::from_secs(4)),
        Err(RuntimeError::ClockRegressed)
    );
    assert_eq!(
        runtime.start_next(Duration::from_secs(4)),
        Err(RuntimeError::ClockRegressed)
    );
    assert_eq!(runtime.status().pending, 1);
    assert!(runtime.start_next(Duration::from_secs(5)).is_ok());
}

#[test]
fn only_one_physical_inflight_even_after_cancel_and_resume() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "old");
    let old = runtime.start_next(Duration::ZERO).unwrap();
    queued(&mut runtime, "queued");
    assert_eq!(
        runtime.start_next(Duration::ZERO),
        Err(RuntimeError::InflightBusy)
    );
    runtime.control(ControlAction::Pause).unwrap();
    assert_eq!(runtime.status().pending, 0);
    assert!(runtime.status().inflight && runtime.status().cancelling);
    runtime.control(ControlAction::Resume).unwrap();
    queued(&mut runtime, "new");
    assert_eq!(
        runtime.start_next(Duration::ZERO),
        Err(RuntimeError::InflightBusy)
    );
    runtime.finish(&old).unwrap();
    assert!(runtime.start_next(Duration::ZERO).is_ok());
}

#[test]
fn model_budget_is_shared_by_characters_rounds_and_failed_attempts() {
    let mut runtime = Runtime::new(RuntimeConfig {
        request_limit: 2,
        ..config()
    })
    .unwrap();
    queued(&mut runtime, "main");
    let main = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(runtime.reserve_model_request(&main), Ok(1));
    runtime.finish(&main).unwrap(); // A failed provider request is still charged.
    runtime
        .admit(event("pet", 0, Character::Pet), Duration::ZERO)
        .unwrap();
    let pet = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(runtime.reserve_model_request(&pet), Ok(2));
    assert_eq!(
        runtime.reserve_model_request(&pet),
        Err(RuntimeError::BudgetExhausted)
    );
    assert_eq!(runtime.status().model_requests, 2);
}

#[test]
fn zero_budget_is_unlimited_and_quick_reply_can_use_no_request() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "quick");
    let quick = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(
        runtime.commit_with(&quick, |_| Ok::<_, ()>("cached")),
        Ok("cached")
    );
    assert_eq!(runtime.status().model_requests, 0);
    queued(&mut runtime, "model");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    for expected in 1..=20 {
        assert_eq!(runtime.reserve_model_request(&lease), Ok(expected));
    }
}

#[test]
fn controls_never_reset_consumed_request_budget() {
    let mut runtime = Runtime::new(RuntimeConfig {
        request_limit: 1,
        ..config()
    })
    .unwrap();
    queued(&mut runtime, "old");
    let old = runtime.start_next(Duration::ZERO).unwrap();
    runtime.reserve_model_request(&old).unwrap();
    for action in [
        ControlAction::ClearChat,
        ControlAction::Pause,
        ControlAction::Resume,
        ControlAction::Estop,
        ControlAction::Reset,
        ControlAction::Resume,
    ] {
        runtime.control(action).unwrap();
        assert_eq!(runtime.status().model_requests, 1);
    }
    runtime.finish(&old).unwrap();
    queued(&mut runtime, "new");
    let new = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(
        runtime.reserve_model_request(&new),
        Err(RuntimeError::BudgetExhausted)
    );
}

#[test]
fn pause_clear_estop_reset_keep_distinct_audio_generations() {
    let mut runtime = Runtime::<()>::new(config()).unwrap();
    runtime.control(ControlAction::Pause).unwrap();
    assert!(runtime.playback_valid(0) && runtime.sound_valid(0));
    runtime.control(ControlAction::ClearChat).unwrap();
    assert!(!runtime.playback_valid(0) && runtime.sound_valid(0));
    assert_eq!(runtime.status().mode, Mode::Paused);
    runtime.control(ControlAction::Estop).unwrap();
    assert_eq!(runtime.status().mode, Mode::Estopped);
    assert!(!runtime.playback_valid(2) && !runtime.sound_valid(1));
    assert_eq!(
        runtime.control(ControlAction::Resume),
        Err(RuntimeError::EmergencyLatched)
    );
    assert_eq!(
        runtime.control(ControlAction::Pause),
        Err(RuntimeError::EmergencyLatched)
    );
    runtime.control(ControlAction::ClearChat).unwrap();
    assert_eq!(runtime.status().mode, Mode::Estopped);
    runtime.control(ControlAction::Reset).unwrap();
    assert_eq!(runtime.status().mode, Mode::Paused);
    assert!(runtime.status().audio_muted);
    runtime.control(ControlAction::Resume).unwrap();
    assert!(runtime.playback_valid(3) && runtime.sound_valid(1));
    assert_eq!(
        runtime.control(ControlAction::Reset),
        Err(RuntimeError::NotEstopped)
    );
}

#[test]
fn clear_while_running_preserves_running_but_cancels_old_work() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "old");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    runtime.control(ControlAction::ClearChat).unwrap();
    assert_eq!(runtime.status().mode, Mode::Running);
    assert!(!runtime.accepts(&lease));
}

#[test]
fn no_op_controls_preserve_epoch_and_current_work() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "still valid");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    runtime.control(ControlAction::Resume).unwrap();
    assert!(runtime.accepts(&lease));
    runtime.control(ControlAction::Pause).unwrap();
    let epoch = runtime.status().epoch;
    runtime.control(ControlAction::Pause).unwrap();
    assert_eq!(runtime.status().epoch, epoch);
}

#[test]
fn start_paused_does_not_mute_supported_player_but_rejects_input() {
    let mut runtime = Runtime::new(RuntimeConfig {
        start_paused: true,
        ..config()
    })
    .unwrap();
    assert_eq!(runtime.status().mode, Mode::Paused);
    assert!(!runtime.status().audio_muted);
    assert_eq!(
        runtime.admit(event("blocked", 0, Character::Main), Duration::ZERO),
        Err(RuntimeError::NotRunning)
    );
    runtime.control(ControlAction::Resume).unwrap();
    queued(&mut runtime, "accepted");
}

#[test]
fn unsupported_player_remains_paused_muted_and_cannot_resume() {
    let mut runtime = Runtime::<()>::new(RuntimeConfig {
        supported_player: false,
        ..config()
    })
    .unwrap();
    assert_eq!(runtime.status().mode, Mode::Paused);
    assert!(runtime.status().audio_muted);
    assert_eq!(
        runtime.control(ControlAction::Resume),
        Err(RuntimeError::UnsupportedPlayer)
    );
}

#[test]
fn resume_resets_input_throttle_but_not_speech_interval() {
    let mut runtime = Runtime::new(RuntimeConfig {
        min_input_interval: Duration::from_secs(5),
        min_speech_interval: Duration::from_secs(5),
        ..config()
    })
    .unwrap();
    queued(&mut runtime, "old");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    runtime.finish(&lease).unwrap();
    runtime.control(ControlAction::Pause).unwrap();
    runtime.control(ControlAction::Resume).unwrap();
    queued(&mut runtime, "new");
    assert_eq!(
        runtime.start_next(Duration::ZERO),
        Err(RuntimeError::SpeechRateLimited)
    );
}

#[test]
fn late_mock_response_after_every_cancelling_control_cannot_commit_memory() {
    for action in [
        ControlAction::Pause,
        ControlAction::ClearChat,
        ControlAction::Estop,
    ] {
        let mut runtime = Runtime::new(config()).unwrap();
        queued(&mut runtime, "question");
        let lease = runtime.start_next(Duration::ZERO).unwrap();
        runtime.reserve_model_request(&lease).unwrap();
        runtime.control(action).unwrap();
        if action == ControlAction::Estop {
            runtime.control(ControlAction::Reset).unwrap();
        }
        runtime.control(ControlAction::Resume).unwrap();
        let mut saved = Vec::new();
        let result = runtime.commit_with(&lease, |e| {
            saved.push(e.payload.clone());
            Ok::<_, ()>(())
        });
        assert_eq!(result, Err(CommitError::Rejected(RuntimeError::StaleLease)));
        assert!(saved.is_empty());
        assert!(!runtime.status().inflight);
        assert_eq!(
            runtime.reserve_model_request(&lease),
            Err(RuntimeError::StaleLease)
        );
    }
}

#[test]
fn valid_completion_commits_once_and_stale_finish_cannot_remove_new_inflight() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "first");
    let first = runtime.start_next(Duration::ZERO).unwrap();
    let mut saved = Vec::new();
    assert_eq!(
        runtime.commit_with(&first, |e| {
            saved.push(e.payload.clone());
            Ok::<_, ()>(42)
        }),
        Ok(42)
    );
    assert_eq!(
        runtime.commit_with(&first, |_| Ok::<_, ()>(0)),
        Err(CommitError::Rejected(RuntimeError::StaleLease))
    );
    queued(&mut runtime, "second");
    let second = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(runtime.finish(&first), Err(RuntimeError::StaleLease));
    assert!(runtime.accepts(&second));
    assert_eq!(saved, ["first"]);
}

#[test]
fn callback_failure_never_reports_completion_and_releases_slot() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "failed");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    assert_eq!(
        runtime.commit_with(&lease, |_| Err::<(), _>("synthetic db error")),
        Err(CommitError::Callback("synthetic db error"))
    );
    assert!(!runtime.status().inflight);
    assert!(!runtime.accepts(&lease));
}

#[test]
fn lease_from_another_runtime_cannot_spend_budget_finish_or_commit() {
    let mut first = Runtime::new(config()).unwrap();
    let mut second = Runtime::new(config()).unwrap();
    queued(&mut first, "first");
    queued(&mut second, "second");
    let foreign = first.start_next(Duration::ZERO).unwrap();
    let own = second.start_next(Duration::ZERO).unwrap();
    assert_eq!(
        second.reserve_model_request(&foreign),
        Err(RuntimeError::StaleLease)
    );
    assert_eq!(second.finish(&foreign), Err(RuntimeError::StaleLease));
    assert_eq!(
        second.commit_with(&foreign, |_| Ok::<_, ()>(())),
        Err(CommitError::Rejected(RuntimeError::StaleLease))
    );
    assert!(second.accepts(&own));
}

#[test]
fn pending_admission_lease_cannot_spend_or_complete_before_dispatch() {
    let mut runtime = Runtime::new(config()).unwrap();
    let pending = runtime
        .admit(event("queued", 0, Character::Main), Duration::ZERO)
        .unwrap();
    assert_eq!(
        runtime.reserve_model_request(&pending),
        Err(RuntimeError::StaleLease)
    );
    assert_eq!(
        runtime.commit_with(&pending, |_| Ok::<_, ()>(())),
        Err(CommitError::Rejected(RuntimeError::StaleLease))
    );
    assert_eq!(runtime.status().pending, 1);
    assert_eq!(runtime.start_next(Duration::ZERO), Ok(pending));
}

#[test]
fn completion_callback_unwind_does_not_leave_busy_slot() {
    let mut runtime = Runtime::new(config()).unwrap();
    queued(&mut runtime, "synthetic panic");
    let lease = runtime.start_next(Duration::ZERO).unwrap();
    let panic = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let _: Result<(), CommitError<()>> =
            runtime.commit_with(&lease, |_| panic!("test callback"));
    }));
    assert!(panic.is_err());
    assert!(!runtime.status().inflight);
    queued(&mut runtime, "next");
    assert!(runtime.start_next(Duration::ZERO).is_ok());
}

#[test]
fn slow_mock_provider_does_not_hold_control_lock_or_commit_after_resume() {
    use std::sync::{Arc, Mutex, mpsc};
    use std::thread;
    let runtime = Arc::new(Mutex::new(Runtime::new(config()).unwrap()));
    queued(&mut runtime.lock().unwrap(), "question");
    let lease = runtime.lock().unwrap().start_next(Duration::ZERO).unwrap();
    let (entered_tx, entered_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();
    let worker_runtime = Arc::clone(&runtime);
    let worker = thread::spawn(move || {
        worker_runtime
            .lock()
            .unwrap()
            .reserve_model_request(&lease)
            .unwrap();
        entered_tx.send(()).unwrap();
        // Mock blocking provider: no network, runtime borrow, retry, or memory write.
        release_rx.recv().unwrap();
        let answer = "late synthetic answer";
        let mut remembered = Vec::new();
        let result = worker_runtime.lock().unwrap().commit_with(&lease, |_| {
            remembered.push(answer);
            Ok::<_, ()>(answer)
        });
        (result, remembered)
    });
    entered_rx.recv_timeout(Duration::from_secs(2)).unwrap();
    {
        let mut runtime = runtime.lock().unwrap();
        runtime.control(ControlAction::Pause).unwrap();
        runtime.control(ControlAction::Resume).unwrap();
        queued(&mut runtime, "new question");
        assert_eq!(
            runtime.start_next(Duration::ZERO),
            Err(RuntimeError::InflightBusy)
        );
    }
    release_tx.send(()).unwrap();
    let (result, remembered) = worker.join().unwrap();
    assert_eq!(result, Err(CommitError::Rejected(RuntimeError::StaleLease)));
    assert!(remembered.is_empty());
    assert_eq!(runtime.lock().unwrap().status().model_requests, 1);
    assert!(runtime.lock().unwrap().start_next(Duration::ZERO).is_ok());
}
