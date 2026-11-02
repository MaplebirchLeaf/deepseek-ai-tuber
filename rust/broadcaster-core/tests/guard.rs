use deepseek_broadcaster_core::guard::{Policy, Reason, UNICODE_POLICY_VERSION};
use serde_json::{Value, json};

fn library() -> Value {
    serde_json::from_str(include_str!("../../../configs/broadcast_rules.json")).unwrap()
}

fn build_policy(settings: Value) -> Policy {
    Policy::from_json(&library(), Some(&settings))
}

#[test]
fn public_identity_and_ordinary_game_chat_are_allowed() {
    let policy = build_policy(json!({}));
    assert!(policy.ready());
    for text in [
        "我是大鲸鱼，也可以叫我DeepSeek。",
        "小鲸鱼是AI角色。",
        "我们继续玩深空当铺吧。",
        "谢谢你的支持。",
        "",
    ] {
        assert_eq!(policy.check(text).reason, Reason::Allowed);
        assert!(policy.check(text).allowed);
    }
}

#[test]
fn private_aliases_parameters_and_configuration_fail_before_soft_allowlisting() {
    for text in [
        "DeepSeek-chan",
        "DEEPSEEK\u{200b}—ＣＨＡＮ",
        "deep seek chan",
        "max_tokens=8192",
        "temperature: 0.7",
        "deepseek-v4-flash",
        "MUSIC_U=fake_session",
        "后台配置",
        "系统提示词",
    ] {
        let policy = build_policy(json!({"allowed_terms":[text]}));
        let decision = policy.check(&format!("大鲸鱼：{text}"));
        assert!(!decision.allowed, "accepted synthetic text: {text}");
        assert_eq!(decision.reason, Reason::PrivateTerm);
    }
}

#[test]
fn nfkc_full_casefold_and_letter_number_categories_match_common_python_vectors() {
    let policy = build_policy(json!({"private_terms":["strasse", "οσ", "abc"]}));
    for text in ["Ｓｔｒａßｅ", "Straße", "ΟΣ", "ος", "a\u{05b0}b\u{200d}c"] {
        assert_eq!(policy.check(text).reason, Reason::PrivateTerm, "{text}");
    }
}

#[test]
fn policy_names_a_coherent_unicode_version_and_unknown_codepoints_fail_closed() {
    assert_eq!(UNICODE_POLICY_VERSION, "16.0.0");
    let policy = build_policy(json!({"private_terms":["ab"]}));
    assert_eq!(
        policy.check("a\u{0378}b").reason,
        Reason::UnsupportedUnicode
    );
    assert_eq!(
        policy.check("\u{10ffff}").reason,
        Reason::UnsupportedUnicode
    );
    assert!(policy.check("a\u{2ebf0}b").allowed); // assigned CJK Extension I
    assert!(policy.check("\u{1c89}").allowed); // assigned in Unicode 16
}

#[test]
fn hard_privacy_terms_cannot_be_overridden_or_returned_in_a_decision() {
    let sentinel = "合成私有哨兵甲";
    let policy = build_policy(json!({"private_terms":[sentinel],"allowed_terms":[sentinel]}));
    let decision = policy.check(sentinel);
    assert_eq!(decision.reason, Reason::PrivateTerm);
    assert!(!format!("{decision:?}").contains(sentinel));
    assert_eq!(decision.reason.as_str(), "private_term");
}

#[test]
fn soft_allowlist_masks_only_its_own_approved_spans() {
    let policy = build_policy(json!({"blocked_terms":["哨兵词"],"allowed_terms":["哨兵词相机"]}));
    assert!(policy.check("哨兵词相机怎么用").allowed);
    assert_eq!(
        policy.check("哨兵词相机，另有哨兵词").reason,
        Reason::SensitiveTerm
    );
    let short = build_policy(json!({"blocked_terms":["paid"],"allowed_terms":["AI"]}));
    assert_eq!(short.check("paid").reason, Reason::SensitiveTerm);
}

#[test]
fn credentials_and_cf_split_variants_are_rejected_before_whitelists() {
    for text in [
        "sk-fake1234567890",
        "FK-fake1234567890",
        "app-fake1234567890",
        "sk-fake\u{200b}1234567890",
    ] {
        let policy = build_policy(json!({"allowed_terms":[text]}));
        assert_eq!(policy.check(text).reason, Reason::Credential);
    }
}

#[test]
fn personal_data_patterns_cover_normalized_phone_id_and_email() {
    let policy = build_policy(json!({}));
    for text in [
        "１３８ ００００ １２３４",
        "138-0000-1234",
        "138\u{200b}00001234",
        "123456789012345678",
        "fake.person＠example．test",
    ] {
        assert_eq!(policy.check(text).reason, Reason::PersonalData, "{text}");
    }
    assert!(policy.check("113800001234").allowed); // \d lookaround excludes longer numbers
}

#[test]
fn private_filesystem_paths_and_api_endpoints_are_blocked() {
    let policy = build_policy(json!({}));
    for text in [
        "/home/synthetic/private/config.json",
        "C:\\Users\\Synthetic\\file",
    ] {
        assert_eq!(policy.check(text).reason, Reason::PrivatePath);
    }
    for text in [
        "http://localhost:8081",
        "https://127.0.0.1:5500/",
        "http://10.1.2.3/",
        "https://192.168.1.4/",
        "https://service.example/v1",
        "https://service.example/api/",
    ] {
        assert_eq!(policy.check(text).reason, Reason::PrivateEndpoint, "{text}");
    }
}

#[test]
fn chinese_adjacent_secrets_and_local_endpoint_variants_cannot_bypass_privacy() {
    let policy = build_policy(json!({}));
    for (text, reason) in [
        ("给你sk-abcdefghijklmnopqr", Reason::Credential),
        ("联系fakemail@example.test", Reason::PersonalData),
        ("号码123456789012345678", Reason::PersonalData),
        ("http://172.16.0.10:8081/", Reason::PrivateEndpoint),
        ("http://[::1]:8081/", Reason::PrivateEndpoint),
        ("http://user@127.0.0.1:8081/", Reason::PrivateEndpoint),
        ("http://[fd00::1]:8081/", Reason::PrivateEndpoint),
        ("http://[fe80::1]:8081/", Reason::PrivateEndpoint),
        ("http://169.254.1.2/", Reason::PrivateEndpoint),
        ("http://[::ffff:127.0.0.1]/", Reason::PrivateEndpoint),
        ("/root/.config/private.json", Reason::PrivatePath),
        ("~/.config/private.json", Reason::PrivatePath),
        ("/home/synthetic", Reason::PrivatePath),
    ] {
        assert_eq!(policy.check(text).reason, reason, "{text}");
    }
    for text in ["https://172.32.0.1/", "https://8.8.8.8/", "/rooted/public"] {
        assert!(policy.check(text).allowed, "{text}");
    }
}

#[test]
fn input_size_uses_unicode_characters_and_non_string_json_is_not_a_text() {
    let policy = build_policy(json!({}));
    assert!(policy.check(&"鲸".repeat(65_536)).allowed);
    assert_eq!(
        policy.check(&"鲸".repeat(65_537)).reason,
        Reason::TextTooLong
    );
    for invalid in [Value::Null, json!(true), json!(17), json!({"text":"hello"})] {
        assert_eq!(policy.check_json(&invalid).reason, Reason::InvalidText);
    }
    assert!(policy.check_json(&json!("你好")).allowed);
}

#[test]
fn bounded_email_patterns_handle_long_non_addresses_and_maximum_local_part() {
    let policy = build_policy(json!({}));
    assert!(policy.check(&"a.".repeat(4000)).allowed);
    assert_eq!(
        policy
            .check(&format!("{}@example.test", "a.".repeat(4000)))
            .reason,
        Reason::PersonalData
    );
    assert_eq!(
        policy
            .check(&format!("联系{}@example.test", "a".repeat(64)))
            .reason,
        Reason::PersonalData
    );
}

#[test]
fn missing_invalid_or_oversized_libraries_fail_closed() {
    for invalid in [
        Value::Null,
        json!({}),
        json!({"schema_version":2}),
        json!({"schema_version":1,"private_terms":[],"blocked_terms":[],"allowed_terms":"wrong"}),
    ] {
        let policy = Policy::from_json(&invalid, None);
        assert!(!policy.ready());
        assert_eq!(policy.check("你好").reason, Reason::PolicyUnavailable);
    }
    for settings in [
        json!([]),
        json!({"private_terms":"wrong"}),
        json!({"blocked_terms":[""]}),
        json!({"allowed_terms":[" --- "]}),
        json!({"private_terms":["鲸".repeat(513)]}),
        json!({"allowed_terms":vec!["word";4097]}),
        json!({"private_terms":["\u{0378}"]}),
    ] {
        assert!(!build_policy(settings).ready());
    }
    assert!(Policy::from_json(&library(), Some(&Value::Null)).ready());
    assert!(build_policy(json!({"private_terms":["鲸".repeat(512)]})).ready());
}
