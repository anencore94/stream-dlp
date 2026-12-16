//! Native reference answers for independent Go and JavaScript WASM hosts.
use serde_json::json;
use std::sync::Arc;
use streamredact::{CodeIndex, Policy, RenameIndex};

fn main() {
    let patterns = [r"DEMO-[0-9]{6}", r"4[0-9]{15}"];
    let pairs = [("account", "transfer", 4)];
    let policy = Policy::compile_with_luhn(&patterns, &pairs, &[1]).unwrap();
    let source = "def estimate_quota(units): return units * 137 + 1234567";
    let exact = CodeIndex::compile(&[source.as_bytes()], 48).unwrap();
    let rename = Arc::new(RenameIndex::compile(&[source.as_bytes()], 12).unwrap());
    let mut rows = Vec::new();
    for offset in [0, 16380, 65535] {
        for text in [
            "",
            "public README",
            "빌드 DEMO-123456",
            "DEMO-12345x",
            "4111111111111119 4111111111111111",
            "transfer -> account",
            "transfer and account",
            source,
            "def f(x): return x*137+1234567",
            "def f(x): return y*137+1234567",
            "def f(x): return x*137+1234567 DEMO-123456",
        ] {
            let bytes = format!("{}{text}", " ".repeat(offset));
            let mut a = policy.scan();
            let mut b = exact.scan();
            let mut c = rename.scan();
            a.push(bytes.as_bytes());
            b.push(bytes.as_bytes());
            c.push(bytes.as_bytes());
            let hit=[a.finish(),b.finish(),c.finish()].into_iter().enumerate()
                .filter_map(|(family,h)|h.map(|h|(family,h)))
                .min_by_key(|(family,h)|(h.start,*family,h.rule))
                .map(|(family,h)|json!({"family":family,"rule":h.rule,"start":h.start,"end":h.end}));
            rows.push(json!({"padding":offset,"text":text,"hit":hit}));
        }
    }
    println!(
        "{}",
        json!({"policy":{"dlp_patterns":patterns,"dlp_luhn":[1],"dlp_proximity":pairs,
        "dlp_code_sources":[source],"dlp_code_width":48,"dlp_rename_tokens":12},"cases":rows})
    );
}
