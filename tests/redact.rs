//! A caller forwards a log without releasing any part of a matched span.
use regex::bytes::RegexBuilder;
use std::io::{self, Write};
use stream_dlp::Policy;

fn run(policy: &Policy, parts: &[&[u8]]) -> Vec<u8> {
    let mut out = vec![];
    let mut r = policy.redactor();
    for part in parts {
        r.push(part, &mut out).unwrap();
        assert!(r.retained_bytes() <= 1025);
    }
    r.finish(&mut out).unwrap();
    out
}

fn check(policy: &Policy, data: &[u8], expected: &[u8]) {
    for cut in 0..=data.len() {
        assert_eq!(
            run(policy, &[&data[..cut], b"", &data[cut..]]),
            expected,
            "cut={cut}"
        );
    }
    assert_eq!(run(policy, &data.chunks(1).collect::<Vec<_>>()), expected);
}

#[test]
fn forwards_before_eof_and_never_writes_a_partial_match() {
    let p = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[]).unwrap();
    let mut redactor = p.redactor();
    let mut out = vec![];
    redactor
        .push(b"the build log is ready. DEMO-", &mut out)
        .unwrap();
    assert!(!out.is_empty());
    assert!(b"the build log is ready. ".starts_with(&out));
    redactor.push(b"123456", &mut out).unwrap();
    assert!(b"the build log is ready. ".starts_with(&out));
    redactor.push(b"! done", &mut out).unwrap();
    redactor.finish(&mut out).unwrap();
    assert_eq!(out, b"the build log is ready. ! done");
    check(
        &p,
        b"DEMO-123456 demo-123456X, DEMO-123456",
        b" demo-123456X, ",
    );
    check(&p, b"xDEMO-123456", b"xDEMO-123456");
    check(&p, b"", b"");
}

#[test]
fn removes_the_union_on_the_original_field() {
    for p in [Policy::compile, Policy::compile_reference] {
        let policy = p(&["ab", "abcd", "cde", "ef", "aba", "xx"], &[]).unwrap();
        check(&policy, b"1ABCdef 2ababa 3xxxx", b"1 2 3");
        // Removing xx joins two bytes. Newly formed strings are not input matches.
        check(&policy, b"axxb", b"ab");
        let policy = p(&[r"\bzip\b", r"\Bfoo", r"X{1,7}", r"\xff\x00"], &[]).unwrap();
        check(
            &policy,
            b"zip zipx!afoo xxxxxxxx \xff\x00\x01",
            b" zip!a  \x01",
        );
    }
    check(&Policy::compile(&[], &[]).unwrap(), b"plain", b"plain");
    check(
        &Policy::compile(&["wide"], &[("buy", "sell", 3)]).unwrap(),
        b"buy / sell -> wide",
        b" -> ",
    );
    let p = Policy::compile_with_luhn(&[r"\b[0-9]{16}\b", "1234"], &[], &[0]).unwrap();
    check(
        &p,
        b"4111111111111111 / 4111111111111112 / 1234",
        b" / 4111111111111112 / ",
    );
}

#[test]
fn failed_writes_are_terminal() {
    struct Broken;
    impl Write for Broken {
        fn write(&mut self, _: &[u8]) -> io::Result<usize> {
            Err(io::ErrorKind::BrokenPipe.into())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let p = Policy::compile(&["private"], &[]).unwrap();
    let mut r = p.redactor();
    let err = r.push(b"ordinary log text", &mut Broken).unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::BrokenPipe);
    let mut out = vec![];
    assert!(r.push(b"another message", &mut out).is_err());
    assert!(r.finish(&mut out).is_err());
    assert!(out.is_empty());
}

// Independent oracle: try each original byte position with every regex.
fn oracle(patterns: &[&str], bytes: &[u8]) -> Vec<u8> {
    let mut drop = vec![false; bytes.len()];
    for pattern in patterns {
        let re = RegexBuilder::new(pattern)
            .unicode(false)
            .case_insensitive(true)
            .build()
            .unwrap();
        let mut at = 0;
        while let Some(m) = re.find_at(bytes, at) {
            drop[m.range()].fill(true);
            at = m.start() + 1;
        }
    }
    bytes
        .iter()
        .zip(drop)
        .filter_map(|(&b, d)| (!d).then_some(b))
        .collect()
}

#[test]
fn randomized_partitions_match_independent_whole_field_oracle() {
    let mut state = 17839u64;
    let mut random = || {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        state as usize
    };
    for rules in [
        &["abc", "bc", "a", "aaaa", "cab"][..],
        &[r"\bID0-[0-9]{2}\b", r"\bID1-[0-9]{2}\b"],
        &[
            r"\babc\B",
            r"a.{1,4}b",
            r"b(?:a|c){1,4}",
            "c",
            r"a[bc]{1,5}\b",
        ],
        &[r"\x00", r"\xff", r"(?-i:AA)", r"\B[a-z]{1,3}\b"],
        &[r"a.{0,1022}b"],
    ] {
        let p = Policy::compile(rules, &[]).unwrap();
        let fragments: &[&[u8]] = &[
            b"abc",
            b"bc",
            b"ID0-42",
            b" ID1-16 ",
            b"a",
            b"b",
            b"c",
            b"AA",
            b"\xff\x00",
            b" ",
            b"\n",
            b" !",
        ];
        let bytes: Vec<u8> = (0..750)
            .flat_map(|_| fragments[random() % fragments.len()].iter().copied())
            .collect();
        let expected = oracle(rules, &bytes);
        for max in [1, 2, 5, 9, 16, 128, 1025, 65536] {
            let mut r = p.redactor();
            let mut out = vec![];
            let mut left = &bytes[..];
            while !left.is_empty() {
                let n = left.len().min(1 + random() % max);
                r.push(&left[..n], &mut out).unwrap();
                assert!(expected.starts_with(&out));
                assert!(r.retained_bytes() <= 1025);
                left = &left[n..];
            }
            r.finish(&mut out).unwrap();
            assert_eq!(out, expected, "rules {rules:?} max {max}");
        }
    }
}
