//! An agent appends one proposed text field at a time. Denied fields never enter history.
use std::sync::Arc;
use streamredact::Policy;

#[test]
fn any_split_and_retry_across_allowed_fields() {
    let policy = Arc::new(Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap());
    let secret = b"DEMO-123456";
    for i in 1..secret.len() {
        let mut turns = policy.turn_scan();
        assert!(!turns.inspect(&secret[..i]));
        assert!(turns.inspect(&secret[i..]));
        assert!(turns.inspect(&secret[i..]));
        assert!(!turns.inspect(b" public"));
    }
    let mut turns = policy.turn_scan();
    for part in [b"DE".as_slice(), b"MO-12", b"34", b"5"] {
        assert!(!turns.inspect(part));
    }
    assert!(turns.inspect(b"6"));
}

#[test]
fn bounded_history_respects_word_context_and_standalone_fields() {
    let policy = Arc::new(Policy::compile(&[r"\bDEMO-123456\b"], &[]).unwrap());
    let mut turns = policy.turn_scan();
    assert!(!turns.inspect(&vec![b'x'; 100_000]));
    assert!(!turns.inspect(b"DEMO-12"));
    assert!(!turns.inspect(b"3456"));
    assert!(turns.inspect(b"DEMO-123456"));
    assert!(turns.retained_bytes() <= 12);
    assert!(!turns.inspect(b" DEMO-12345"));
    assert!(turns.inspect(b"6"));
}

#[test]
fn proximity_and_maximum_width_at_boundary() {
    let p = Arc::new(Policy::compile(&["x{1024}"], &[("account", "transfer", 12)]).unwrap());
    let mut turns = p.turn_scan();
    assert!(!turns.inspect(&[b'x'; 1023]));
    assert!(turns.inspect(b"x"));
    assert!(!turns.inspect(b" account "));
    assert!(turns.inspect(b"transfer"));
    assert!(turns.retained_bytes() <= 1025);
}

#[test]
fn decisions_match_full_replay_even_after_truncation() {
    let policy = Arc::new(
        Policy::compile(
            &[r"\bcat\b", r"\Bxyz", "42[ab]{1,4}7"],
            &[("one", "two", 4)],
        )
        .unwrap(),
    );
    let mut turns = policy.turn_scan();
    let mut allowed = Vec::new();
    let samples: &[&[u8]] = &[
        b"42",
        b"a",
        b"7",
        b"one",
        b" ",
        b"two",
        b"cat",
        b"xyz",
        b"ca",
        b"t",
        b"_",
        b"",
        b"uvw_long_text",
        b".",
        b"abc",
        b"xyz_",
    ];
    let mut seed = 17_u32;
    for _ in 0..1024 {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        let field = samples[(seed >> 28) as usize];
        let mut replay = policy.scan();
        replay.push(&allowed);
        replay.push(field);
        let mut alone = policy.scan();
        alone.push(field);
        let deny = replay.finish().is_some() || alone.finish().is_some();
        assert_eq!(turns.inspect(field), deny);
        if !deny {
            allowed.extend_from_slice(field);
        }
    }
}
