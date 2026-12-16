//! Labeled synthetic samples for the built-in presets. All values are fake and
//! assembled at runtime so that repository secret scanners do not flag them.

use streamredact::{Policy, presets};

fn policy(names: &[&str]) -> (Policy, presets::Expanded) {
    let rules = presets::expand(names, &[]).unwrap();
    let policy = Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    (policy, rules)
}

fn first(policy: &Policy, rules: &presets::Expanded, text: &[u8]) -> Option<String> {
    let mut scan = policy.scan();
    scan.push(text);
    scan.finish().map(|hit| rules.names[hit.rule].clone())
}

fn rep(c: char, n: usize) -> String {
    std::iter::repeat_n(c, n).collect()
}

fn secret_samples() -> Vec<(&'static str, String)> {
    vec![
        ("aws-access-key-id", format!("AKIA{}", "Q7ZK3M2PLX4WN8RT")),
        (
            "github-token",
            format!("ghp_{}", rep('a', 18) + &rep('7', 18)),
        ),
        (
            "github-fine-grained-token",
            format!("github_pat_{}", rep('B', 82)),
        ),
        ("gitlab-token", format!("glpat-{}", rep('x', 20))),
        (
            "slack-token",
            format!("xoxb-{}-{}", "123456789012", rep('k', 24)),
        ),
        (
            "slack-webhook",
            format!(
                "https://hooks.slack.com/services/T{}/B{}/{}",
                "ABCDEF123",
                "ZYXWVU987",
                rep('q', 24)
            ),
        ),
        ("openai-api-key", format!("sk-proj-{}", rep('A', 48))),
        (
            "anthropic-api-key",
            format!("sk-ant-api03-{}", rep('z', 93)),
        ),
        ("google-api-key", format!("AIza{}", rep('S', 35))),
        ("stripe-secret-key", format!("sk_live_{}", rep('4', 24))),
        ("huggingface-token", format!("hf_{}", rep('h', 34))),
        ("npm-token", format!("npm_{}", rep('n', 36))),
        (
            "private-key",
            format!("-----BEGIN {}PRIVATE KEY-----", "OPENSSH "),
        ),
        (
            "jwt",
            format!("eyJ{}.eyJ{}.{}", rep('a', 20), rep('b', 30), rep('c', 43)),
        ),
    ]
}

#[test]
fn every_secret_rule_matches_its_sample_in_context_and_at_every_split() {
    let (policy, rules) = policy(&["secrets"]);
    let samples = secret_samples();
    assert_eq!(samples.len(), presets::SECRETS.len(), "one sample per rule");
    for (name, value) in samples {
        let text = format!("config:\n  token = \"{value}\"\n");
        let expected = format!("secrets/{name}");
        assert_eq!(
            first(&policy, &rules, text.as_bytes()),
            Some(expected.clone()),
            "{name}"
        );
        for split in 0..=text.len() {
            let mut scan = policy.scan();
            scan.push(&text.as_bytes()[..split]);
            scan.push(&text.as_bytes()[split..]);
            let hit = scan.finish().unwrap();
            assert_eq!(rules.names[hit.rule], expected, "{name} split at {split}");
        }
    }
}

#[test]
fn secret_rules_ignore_near_misses_and_ordinary_code() {
    let (policy, rules) = policy(&["secrets"]);
    let clean = [
        // Lower-case vendor prefixes and wrong lengths.
        format!("akia{}", rep('q', 16)),
        format!("AKIA{}", rep('Q', 15)),
        format!("ghp_{}", rep('a', 20)),
        format!("sk-{}", rep('a', 30)),
        "sk_test_4eC39HqLyjWDarjtT1zdp7dc".to_owned(),
        "-----BEGIN PUBLIC KEY-----".to_owned(),
        "eyJhbGciOi.not-a-token".to_owned(),
        "let api_key = std::env::var(\"OPENAI_API_KEY\")?;".to_owned(),
        "hf_hub_download(repo_id, filename)".to_owned(),
        "https://hooks.slack.com/services/".to_owned(),
    ];
    for text in clean {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
}

#[test]
fn korean_personal_data_rules_match_formats_and_checksums() {
    let (policy, rules) = policy(&["pii-kr"]);
    let positive = [
        ("resident-registration-number", "주민번호: 900101-1234567"),
        ("resident-registration-number", "id=9001011234567"),
        ("mobile-phone", "연락처 010-1234-5678"),
        ("mobile-phone", "tel:01012345678"),
        ("driver-licence", "면허 11-23-456789-01"),
        // Synthetic Luhn-valid test numbers.
        ("payment-card", "카드 4111 1111 1111 1111"),
        ("payment-card", "5555-5555-5555-4444"),
    ];
    for (name, text) in positive {
        assert_eq!(
            first(&policy, &rules, text.as_bytes()),
            Some(format!("pii-kr/{name}")),
            "{text}"
        );
    }
    let negative = [
        "order 4111 1111 1111 1112", // Luhn failure
        "991399-1234567",            // month 13
        "900132-1234567",            // day 32
        "900101-9234567",            // invalid gender digit
        "02-1234-5678",              // landline
        "version 2026.12.11",
        "build 20261211123456",
    ];
    for text in negative {
        assert_eq!(first(&policy, &rules, text.as_bytes()), None, "{text}");
    }
}

#[test]
fn operator_patterns_come_first_and_presets_reject_bad_names() {
    let rules = presets::expand(&["secrets", "pii-kr"], &[r"\bDEMO-[0-9]{6}\b"]).unwrap();
    assert_eq!(rules.names[0], "pattern/0");
    assert_eq!(rules.names[1], "secrets/aws-access-key-id");
    assert_eq!(
        rules.sources.len(),
        1 + presets::SECRETS.len() + presets::PII_KR.len()
    );
    assert_eq!(rules.luhn, vec![rules.sources.len() - 1]);
    let policy = Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    let mut scan = policy.scan();
    scan.push(concat!("DEMO-123456 AKIA", "Q7ZK3M2PLX4WN8RT").as_bytes());
    assert_eq!(scan.finish().unwrap().rule, 0);

    assert!(presets::expand(&["nope"], &[]).is_err());
    assert!(presets::expand(&["secrets", "secrets"], &[]).is_err());
    for name in presets::NAMES {
        assert!(presets::rules(name).is_some());
    }
}

#[test]
fn every_preset_compiles_alone_with_the_combined_and_reference_matchers() {
    for name in presets::NAMES {
        let pack = presets::rules(name).unwrap();
        for rule in pack {
            Policy::compile_reference(&[rule.pattern], &[])
                .unwrap_or_else(|e| panic!("{name}/{}: {e}", rule.name));
        }
        let rules = presets::expand(&[name], &[]).unwrap();
        Policy::compile_with_luhn(&rules.patterns(), &[], &rules.luhn).unwrap();
    }
}
