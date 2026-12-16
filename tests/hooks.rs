//! An agent may release only the final field returned by its private guard.
use std::borrow::Cow;
use streamredact::hooks::{GuardError, HookError, Protocol, RequestHook, guard_field};
use streamredact::{CodeIndex, Hit, Policy};

struct Private;

impl RequestHook for Private {
    fn rewrite(&self, protocol: Protocol, body: &[u8]) -> Result<Option<Vec<u8>>, HookError> {
        assert_eq!(protocol, Protocol::Field);
        match body {
            b"DEMO-123456" => Ok(Some(b"[removed]".to_vec())),
            b"alias" => Ok(Some(b"resolved DEMO-654321".to_vec())),
            b"file" => Ok(Some(b"0123456789abcdef 0123456789abcdef".to_vec())),
            b"team" => Ok(Some(b"internal".to_vec())),
            b"broken" => Err(HookError),
            b"long" => panic!("oversized input reached rewrite"),
            _ => Ok(None),
        }
    }

    fn allow(&self, protocol: Protocol, body: &[u8]) -> Result<bool, HookError> {
        assert_eq!(protocol, Protocol::Field);
        match body {
            b"[removed]" | b"public\xff" | b"" => Ok(true),
            b"internal" => Ok(false),
            b"failed" => Err(HookError),
            _ => panic!("allow saw unvalidated bytes or the original instead of its replacement"),
        }
    }
}

#[test]
fn caller_receives_the_checked_snapshot_and_can_share_a_trait_object() {
    let policy = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap();
    let hook: &dyn RequestHook = &Private;
    let input = b"public\xff";
    let clean = guard_field(&policy, None, input.len(), hook, input).unwrap();
    assert!(matches!(clean, Cow::Borrowed(data) if std::ptr::eq(data, &input[..])));
    let edited = guard_field(&policy, None, 11, hook, b"DEMO-123456").unwrap();
    assert!(matches!(edited, Cow::Owned(data) if data == b"[removed]"));
}

#[test]
fn private_expansion_cannot_override_a_rule_or_a_protected_excerpt() {
    let policy = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap();
    let code = CodeIndex::compile(&[b"0123456789abcdef0123456789abcdef"], 32).unwrap();
    let check = |body: &[u8]| guard_field(&policy, Some(&code), 64, &Private, body).unwrap_err();
    assert_eq!(
        check(b"alias"),
        GuardError::Rule(Hit {
            rule: 0,
            start: 9,
            end: 20
        })
    );
    assert_eq!(
        check(b"file"),
        GuardError::Code(Hit {
            rule: 0,
            start: 0,
            end: 33
        })
    );
    assert_eq!(check(b"team"), GuardError::Denied);
}

#[test]
fn limits_precede_each_stage_and_hook_failures_never_return_a_body() {
    let policy = Policy::compile(&["secret"], &[]).unwrap();
    let check = |limit, body: &[u8]| guard_field(&policy, None, limit, &Private, body).unwrap_err();
    assert_eq!(check(3, b"long"), GuardError::TooLarge);
    assert_eq!(check(7, b"team"), GuardError::TooLarge);
    assert_eq!(check(8, b"team"), GuardError::Denied);
    assert_eq!(check(8, b"broken"), GuardError::HookFailed);
    assert_eq!(check(8, b"failed"), GuardError::HookFailed);
    assert!(
        guard_field(&policy, None, 0, &Private, b"")
            .unwrap()
            .is_empty()
    );
}

#[test]
fn pass_through_agrees_with_incremental_rules_at_window_boundaries() {
    struct Pass;
    impl RequestHook for Pass {}
    let patterns = [r"\bDEMO-[0-9]{6}\b", r"DEMO-123"];
    let proximity = [("account", "transfer", 3)];
    for policy in [
        Policy::compile(&patterns, &proximity).unwrap(),
        Policy::compile_reference(&patterns, &proximity).unwrap(),
    ] {
        for suffix in [
            b" DEMO-123456".as_slice(),
            b" account / transfer",
            b" clean",
        ] {
            let input = [vec![b'x'; 16380], suffix.to_vec()].concat();
            let mut scan = policy.scan();
            for chunk in input.chunks(97) {
                scan.push(chunk);
            }
            let expected = scan.finish().map(GuardError::Rule);
            assert_eq!(
                guard_field(&policy, None, input.len(), &Pass, &input).err(),
                expected
            );
        }
    }
}
