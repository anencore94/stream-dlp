use std::io::{self, BufReader, Read, Write};
use streamredact::{JsonReport, Policy};

const PATH: &str = "$.messages[*].content";

fn policy() -> Policy {
    Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[]).unwrap()
}

#[test]
fn every_wire_split_and_bytewise() {
    let policy = policy();
    let plan = policy.json_path(PATH, "\"\n\\🔒").unwrap();
    assert_eq!(plan.max_match_bytes(), 11);
    let input = r#" { "messages" : [{"role":"DEMO-123456","cont\u0065nt":"\u0031🙂 DEMO\u002D123456\/\uD83d\uDE00"},
{"content":"DEMO-1234567","content":"DEMO-123456"},{"content":"DEMO-12"},{"content":"3456"}],
"n":-2.300E+04,"x":[true,false,null,{},[]],"other":{"content":"DEMO-123456"}} "#;
    let want = input
        .replace(r"DEMO\u002D123456", r#"\"\u000a\\🔒"#)
        .replace(
            r#""content":"DEMO-123456"},{"content""#,
            r#""content":"\"\u000a\\🔒"},{"content""#,
        );
    let check = |mut reader: Box<dyn io::BufRead + '_>| {
        let mut output = Vec::new();
        let stats = plan.redact_json_stream(&mut reader, &mut output).unwrap();
        assert_eq!(
            stats,
            JsonReport {
                fields: 5,
                replacements: 2
            }
        );
        assert_eq!(String::from_utf8(output).unwrap(), want);
    };
    for i in 0..=input.len() {
        let (a, b) = input.as_bytes().split_at(i);
        check(Box::new(a.chain(b)));
    }
    check(Box::new(BufReader::with_capacity(1, input.as_bytes())));
}

#[test]
fn overlap_escapes_and_unicode_across_windows() {
    let p = Policy::compile(&["aba", "bab", r"\bcat\b", "🔒"], &[]).unwrap();
    let plan = p.json_path("$", "!").unwrap();
    for n in [1, 3, 127, 8192, 16384] {
        let raw = r#"\u0061baba cats \tcat \uD83D\uDD12 한글 xcat \u002f "#.repeat(1050);
        let source = format!("\"{raw}\"");
        let mut out = Vec::new();
        let stats = plan
            .redact_json_stream(
                &mut BufReader::with_capacity(n, source.as_bytes()),
                &mut out,
            )
            .unwrap();
        assert_eq!(stats.replacements, 3150);
        assert_eq!(
            String::from_utf8(out).unwrap(),
            format!("\"{}\"", r"! cats \t! ! 한글 xcat \u002f ".repeat(1050))
        );
    }
}

#[test]
fn invalid_paths_documents_and_types_fail() {
    let p = policy();
    for path in [
        "",
        "$..a",
        "$.*",
        "$[0]",
        "$.messages[?(@.role)]",
        "$.",
        "$[**]",
    ] {
        assert!(p.json_path(path, "").is_err());
    }
    let plan = p.json_path("$.a", "").unwrap();
    for bad in [
        "",
        "{}{}",
        r#"{"a":1}"#,
        r#"{"a":null}"#,
        r#"{"a":"\q"}"#,
        r#"{"a":"\udfff"}"#,
        r#"{"a":"\ud800\u1234"}"#,
        r#"{"a":"\u1"}"#,
        r#"{"a":"x",}"#,
        r#"{"b":[true,]}"#,
        r#"{"b":00}"#,
        r#"{"b":1e-}"#,
        r#"{"b":2.}"#,
        r#"{"b":falsee}"#,
        r#"{"b":"bad"#,
        "{\"a\":\"\n\"}",
    ] {
        assert!(
            plan.redact_json_stream(&mut bad.as_bytes(), &mut io::sink())
                .is_err(),
            "{bad}"
        );
    }
    for bad in [b"{\"a\":\"\xff\"}".as_slice(), b"{\"b\":\"\xf0\x80\"}"] {
        assert!(
            plan.redact_json_stream(&mut BufReader::with_capacity(1, bad), &mut io::sink())
                .is_err()
        );
    }
    let deep = format!("{{\"b\":{}0{}}}", "[".repeat(64), "]".repeat(64));
    assert!(
        plan.redact_json_stream(&mut deep.as_bytes(), &mut io::sink())
            .is_err()
    );
    let mut out = Vec::new();
    assert_eq!(
        plan.redact_json_stream(&mut b"{ }".as_slice(), &mut out)
            .unwrap()
            .fields,
        0
    );
    assert_eq!(out, b"{ }");
    let p = Policy::compile(&[r"\xA9"], &[]).unwrap();
    assert!(
        p.json_path("$", "")
            .unwrap()
            .redact_json_stream(&mut "\"é\"".as_bytes(), &mut io::sink())
            .is_err()
    );
}

#[test]
fn streams_before_eof_and_propagates_errors() {
    struct Fail;
    impl Read for Fail {
        fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
            Err(io::Error::other("read failed"))
        }
    }
    impl Write for Fail {
        fn write(&mut self, _: &[u8]) -> io::Result<usize> {
            Err(io::Error::other("write failed"))
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let p = policy();
    let plan = p.json_path("$", "").unwrap();
    let src = format!("\"{}DEMO-123456", "x".repeat(65536));
    let mut out = Vec::new();
    let err = plan
        .redact_json_stream(&mut src.as_bytes().chain(BufReader::new(Fail)), &mut out)
        .unwrap_err();
    assert_eq!(err.to_string(), "read failed");
    assert!(out.len() > 60000);
    assert!(out[1..].iter().all(|&b| b == b'x'));
    assert_eq!(
        plan.redact_json_stream(&mut b"\"abc\"".as_slice(), &mut Fail)
            .unwrap_err()
            .to_string(),
        "write failed"
    );
}

#[test]
fn smaller_batch_releases_a_prefix_without_the_closing_quote() {
    let p = policy();
    assert!(p.json_path("$", "").unwrap().with_batch_bytes(15).is_err());
    assert!(
        p.json_path("$", "")
            .unwrap()
            .with_batch_bytes(8193)
            .is_err()
    );
    let plan = p.json_path("$", "!").unwrap().with_batch_bytes(16).unwrap();
    let mut out = Vec::new();
    let mut reader = BufReader::with_capacity(1, b"\"hello DEMO-123456".as_slice());
    assert!(plan.redact_json_stream(&mut reader, &mut out).is_err());
    assert_eq!(out, b"\"hello");
}

#[test]
fn matches_at_staging_boundaries_match_the_whole_field() {
    let p = policy();
    for batch in [16, 17, 63, 256, 8192] {
        let plan = p
            .json_path("$", "!")
            .unwrap()
            .with_batch_bytes(batch)
            .unwrap();
        for pad in 0..20 {
            let prefix = "x".repeat(batch - 16 + pad);
            let input =
                format!(r#""{prefix}\uD83D\uDE00DEMO-123456\nDEMO-1234567\tDEMO-\u003123456""#);
            let expected = format!(r#""{prefix}\uD83D\uDE00!\nDEMO-1234567\t!""#);
            let mut out = Vec::new();
            let result = plan
                .redact_json_stream(&mut BufReader::with_capacity(1, input.as_bytes()), &mut out)
                .unwrap();
            assert_eq!(result.replacements, 2);
            assert_eq!(out, expected.as_bytes());
        }
    }
}

#[test]
fn escape_batches_preserve_spelling_and_reject_invalid_runs() {
    let p = policy();
    let plan = p.json_path("$", "!").unwrap().with_batch_bytes(24).unwrap();
    let raw = r#"\nabc\t🙂\r한\b\f\/\"\\\nDEMO-123456\u0020"#.repeat(600);
    let input = format!("\"{raw}\"");
    let expected = input.replace("DEMO-123456", "!");
    for cap in (1..64).chain([256, 8192, 65536]) {
        let mut out = Vec::new();
        let stats = plan
            .redact_json_stream(
                &mut BufReader::with_capacity(cap, input.as_bytes()),
                &mut out,
            )
            .unwrap();
        assert_eq!(stats.replacements, 600);
        assert_eq!(out, expected.as_bytes());
    }
    for mut bad in [br#""\nabc\q12345""#.as_slice(), b"\"\\t\\n\xffmore\""] {
        assert!(plan.redact_json_stream(&mut bad, &mut io::sink()).is_err());
    }
}

#[test]
fn multiple_paths_share_prefixes_and_preserve_siblings() {
    let p = policy();
    let plan = p
        .json_paths(
            &[
                PATH,
                "$.messages[*].content_id",
                "$.log[*][*]",
                "$.audit.tag",
            ],
            "X",
        )
        .unwrap();
    let src = r#"{"messages":[{"content_id":"DEMO-000001","cont\u0065nt":"DEMO-000002","content_more":"DEMO-000003"}],"log":[["DEMO-000004"]],"audit":{"tag":"DEMO-000005"},"content":"DEMO-000006"}"#;
    let expected = r#"{"messages":[{"content_id":"X","cont\u0065nt":"X","content_more":"DEMO-000003"}],"log":[["X"]],"audit":{"tag":"X"},"content":"DEMO-000006"}"#;
    for size in 1..=src.len() {
        let mut out = Vec::new();
        let stats = plan
            .redact_json_stream(
                &mut BufReader::with_capacity(size, src.as_bytes()),
                &mut out,
            )
            .unwrap();
        assert_eq!(
            stats,
            JsonReport {
                fields: 4,
                replacements: 4
            }
        );
        assert_eq!(out, expected.as_bytes());
    }
}

#[test]
fn incompatible_paths_fail_and_full_selector_set_works() {
    let p = policy();
    for paths in [
        &["$.a", "$.a"][..],
        &["$.a", "$.a.b"],
        &["$.a[*]", "$.a.b"],
        &["$", "$.a"],
        &[],
    ] {
        assert!(p.json_paths(paths, "!").is_err());
    }
    let keys: Vec<_> = (0..129).map(|n| format!("$.key{n}")).collect();
    let paths: Vec<_> = keys.iter().map(String::as_str).collect();
    assert!(p.json_paths(&paths, "!").is_err());
    let plan = p.json_paths(&paths[..128], "!").unwrap();
    let mut out = Vec::new();
    plan.redact_json_stream(
        &mut br#"{"key127":"DEMO-123456","key12":"DEMO-123456"}"#.as_slice(),
        &mut out,
    )
    .unwrap();
    assert_eq!(out, br#"{"key127":"!","key12":"!"}"#);
}

#[test]
fn conditional_sibling_order_escapes_and_exact_limit() {
    let p = policy();
    let user = r#"{"content":"DEMO-123456","name":"DEMO-234567","ro\u006ce":"us\u0065r"}"#;
    let assistant = r#"{"role":"assistant","content":"DEMO-123456","nested":{"role":"user"}}"#;
    let src =
        format!(r#"{{"messages":[{user},{assistant},{{"role":"user","content":"DEMO-123456"}}]}}"#);
    let plan = p
        .json_paths(&[PATH, "$.messages[*].name"], "x")
        .unwrap()
        .when_sibling_eq("role", "user", user.len().max(assistant.len()))
        .unwrap();
    let want = format!(
        r#"{{"messages":[{{"content":"x","name":"x","ro\u006ce":"us\u0065r"}},{assistant},{{"role":"user","content":"x"}}]}}"#
    );
    for size in 1..=src.len() {
        let mut out = Vec::new();
        let stats = plan
            .redact_json_stream(
                &mut BufReader::with_capacity(size, src.as_bytes()),
                &mut out,
            )
            .unwrap();
        assert_eq!(
            stats,
            JsonReport {
                fields: 3,
                replacements: 3
            }
        );
        assert_eq!(out, want.as_bytes());
    }
    let plan = p
        .json_path("$.content", "!")
        .unwrap()
        .when_sibling_eq("role", "user", user.len() - 1)
        .unwrap();
    assert_eq!(plan.object_limit(), Some(user.len() - 1));
    let mut out = Vec::new();
    assert!(
        plan.redact_json_stream(&mut user.as_bytes(), &mut out)
            .is_err()
    );
    assert!(out.is_empty());
}

#[test]
fn ambiguous_or_missing_condition_never_releases_the_object() {
    let p = policy();
    for path in ["$", "$[*]", "$.role"] {
        assert!(
            p.json_path(path, "")
                .unwrap()
                .when_sibling_eq("role", "user", 128)
                .is_err()
        );
    }
    assert!(
        p.json_paths(&["$.content", "$.nested.key"], "")
            .unwrap()
            .when_sibling_eq("role", "user", 128)
            .is_err()
    );
    let plan = p
        .json_path("$.content", "")
        .unwrap()
        .when_sibling_eq("role", "user", 256)
        .unwrap();
    for bad in [
        r#"{"content":"DEMO-123456"}"#,
        r#"{"role":"user","content":"DEMO-123456","rol\u0065":"admin"}"#,
        r#"{"role":null}"#,
        r#"{"role":"user""#,
        r#"{"role":[]}"#,
    ] {
        let mut out = Vec::new();
        assert!(
            plan.redact_json_stream(&mut bad.as_bytes(), &mut out)
                .is_err()
        );
        assert!(out.is_empty());
    }
}
