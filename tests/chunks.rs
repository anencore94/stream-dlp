use streamredact::{Hit, Policy};

fn check(policy: &Policy, text: &[u8], expected: Option<Hit>, widths: &[usize]) {
    let mut scan = policy.scan();
    let mut from = 0;
    for &width in widths {
        scan.push(&text[from..from + width]);
        from += width;
    }
    scan.push(&text[from..]);
    assert_eq!(scan.finish(), expected);
}

#[test]
fn every_single_split_and_bytewise_agree() {
    let policy = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[("account", "transfer", 3)]).unwrap();
    for (text, expected) in [
        (
            &b"\xffDEMO-123456!"[..],
            Some(Hit {
                rule: 0,
                start: 1,
                end: 12,
            }),
        ),
        (
            &b"transfer / account"[..],
            Some(Hit {
                rule: 1,
                start: 0,
                end: 18,
            }),
        ),
        (&b"account    transfer"[..], None),
        (&b"DEMO-123456x"[..], None),
        (&b"accounting transfer"[..], None),
    ] {
        for cut in 0..=text.len() {
            check(&policy, text, expected, &[cut]);
        }
        check(&policy, text, expected, &vec![1; text.len()]);
    }
}

#[test]
fn overlap_preserves_boundaries_and_greedy_priority() {
    let p = Policy::compile(&[r"\bA[0-9]{1,4}\b", r"A[0-9]"], &[]).unwrap();
    for offset in 16375..16390 {
        let mut data = vec![b' '; offset];
        data.extend_from_slice(b"A1234! A9");
        let expected = Some(Hit {
            rule: 0,
            start: offset,
            end: offset + 5,
        });
        for width in [1, 127, 1024, 16380, data.len()] {
            check(&p, &data, expected, &vec![width; data.len() / width]);
        }
    }
}

#[test]
fn invalid_streaming_rules_are_rejected() {
    for pattern in ["a*", "a+", "a{1025}", "^a", "a$", "(?=a)b", "(?u:\\ba)"] {
        assert!(Policy::compile(&[pattern], &[]).is_err(), "{pattern}");
    }
}

#[test]
fn fixed_windows_agree_with_whole_input_oracle() {
    use regex::bytes::RegexBuilder;
    let patterns = [r"\bABC[0-9]{1,4}\b", r"X(?:12|1)\B", r"(?s:Z.{0,16}END)"];
    let policy = Policy::compile(&patterns, &[]).unwrap();
    let oracle: Vec<_> = patterns
        .iter()
        .map(|pattern| {
            RegexBuilder::new(pattern)
                .unicode(false)
                .case_insensitive(true)
                .build()
                .unwrap()
        })
        .collect();
    let mut random = 41u64;
    for offset in [16380, 16384, 32750, 48000] {
        for fragment in [b" ABC123!".as_slice(), b" x12z ", b" Z\xff\nEND ", b" Q "] {
            let mut data = vec![b' '; offset];
            data.extend_from_slice(fragment);
            data.resize(50000, b'.');
            let expected = oracle
                .iter()
                .enumerate()
                .filter_map(|(rule, regex)| {
                    regex.find(&data).map(|m| Hit {
                        rule,
                        start: m.start(),
                        end: m.end(),
                    })
                })
                .min_by_key(|hit| (hit.start, hit.rule));
            let mut widths = Vec::new();
            let mut total = 0;
            while total < data.len() {
                random = random.wrapping_mul(6364136223846793005).wrapping_add(1);
                let width = (1 + (random >> 32) as usize % 2000).min(data.len() - total);
                widths.push(width);
                total += width;
            }
            check(&policy, &data, expected, &widths);
        }
    }
}

#[test]
fn combined_matcher_preserves_reference_rule_order_and_offsets() {
    let patterns = [
        r"\bDEMO[0-9]{2}\b",
        r"\bDEMO[0-9]",
        r"DEMO(?:34|3)",
        r"\xFF(?:\x00|[a-c]){1,3}",
        r"\Bxy",
        r"(?-i:CASE)",
        r"(?s:Z.{0,8}END)",
    ];
    let proximity = [("account", "transfer", 12), ("account", "account", 3)];
    let optimized = Policy::compile(&patterns, &proximity).unwrap();
    let reference = Policy::compile_reference(&patterns, &proximity).unwrap();
    for piece in [
        b" DEMO34 ".as_slice(),
        b" DEMO3x ",
        b" \xff\x00A ",
        b" zxy ",
        b" case CASE ",
        b" Z\xff\nEND ",
        b" TRANSFER / account ",
        b" account account ",
        b" account ............ transfer ",
        b" authentication TRANSFER ",
    ] {
        for offset in [0, 16368, 16381, 16382, 16383, 16384, 33000] {
            let mut text = vec![b' '; offset];
            text.extend_from_slice(piece);
            text.resize(text.len() + 24, b'!');
            let mut scan = reference.scan();
            scan.push(&text);
            let expected = scan.finish();
            for width in [1, 31, 1024, text.len()] {
                check(
                    &optimized,
                    &text,
                    expected,
                    &vec![width; text.len() / width],
                );
            }
        }
    }
}

#[test]
fn max_width_match_waits_for_its_trailing_boundary() {
    let patterns = [r"\bA[0-9]{1023}\b", r"\bA[0-9]"];
    let start = 16 * 1024 - 1024;
    let mut text = vec![b' '; start];
    text.push(b'A');
    text.extend_from_slice(&[b'1'; 1023]);
    let long = Hit {
        rule: 0,
        start,
        end: text.len(),
    };
    let short = Hit {
        rule: 1,
        start,
        end: start + 2,
    };

    for p in [Policy::compile, Policy::compile_reference] {
        let policy = p(&patterns, &[]).unwrap();
        let mut scan = policy.scan();
        assert_eq!(scan.push(&text), None);
        assert_eq!(scan.finish(), Some(long));

        let mut scan = policy.scan();
        assert_eq!(scan.push(&text), None);
        assert_eq!(scan.push(b" "), None);
        assert_eq!(scan.finish(), Some(long));

        let mut scan = policy.scan();
        assert_eq!(scan.push(&text), None);
        assert_eq!(scan.push(b"x"), None);
        assert_eq!(scan.finish(), Some(short));
    }
}

#[test]
fn reported_hit_stays_final_after_more_chunks() {
    let policy = Policy::compile(&["a", "b"], &[]).unwrap();
    let mut text = vec![b' '; 16 * 1024];
    text[3] = b'b';
    let expected = Some(Hit {
        rule: 1,
        start: 3,
        end: 4,
    });
    let mut scan = policy.scan();
    assert_eq!(scan.push(&text), expected);
    assert_eq!(scan.push(&[]), expected);
    assert_eq!(scan.push(b"a"), expected);
    assert_eq!(scan.finish(), expected);
}
