use serde_json::{Value, json};
use std::{hint::black_box, io::BufReader, sync::Arc, time::Instant};
use streamredact::Policy;

fn whole(input: &[u8], policy: &Arc<Policy>, out: &mut Vec<u8>) -> u64 {
    let mut doc: Value = serde_json::from_slice(input).unwrap();
    let mut count = 0;
    for msg in doc["messages"].as_array_mut().unwrap() {
        let field = msg["content"].as_str().unwrap();
        let mut masked = Vec::with_capacity(field.len());
        let mut redactor = policy.replacer_shared(b"[ID]");
        redactor.push(field.as_bytes(), &mut masked).unwrap();
        count += redactor.finish(&mut masked).unwrap();
        msg["content"] = Value::String(String::from_utf8(masked).unwrap());
    }
    serde_json::to_writer(out, &doc).unwrap();
    count
}

fn main() {
    let policy = Arc::new(Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[]).unwrap());
    let plan = policy.json_path("$.messages[*].content", "[ID]").unwrap();
    println!("decoded_bytes,case,wire_bytes,read_bytes,round,whole_ns,stream_ns");
    for size in [1024, 65536, 1048576] {
        for (kind, unit) in [
            ("clean", "Logs OK."),
            ("late", "Logs OK."),
            ("escaped", "Logs OK\n"),
            ("dense", "DEMO-123456 ... "),
        ] {
            let mut text = unit.repeat(size / unit.len());
            if matches!(kind, "late" | "escaped") {
                text.replace_range(size - 11.., "DEMO-123456");
            }
            assert_eq!(text.len(), size);
            let input = serde_json::to_vec(
                &json!({"messages":[{"content":text,"role":"tool"}],"model":"local"}),
            )
            .unwrap();
            let mut expected = Vec::with_capacity(input.len());
            let hits = whole(&input, &policy, &mut expected);
            assert_eq!(
                hits,
                match kind {
                    "clean" => 0,
                    "dense" => (size / unit.len()) as u64,
                    _ => 1,
                }
            );
            for cap in [256, 8192] {
                let mut output = Vec::with_capacity(input.len());
                let result = plan
                    .redact_json_stream(
                        &mut BufReader::with_capacity(cap, input.as_slice()),
                        &mut output,
                    )
                    .unwrap();
                assert_eq!(result.replacements, hits);
                assert_eq!(result.fields, 1);
                assert_eq!(output, expected);
                let iterations = (1048576 / size).max(3);
                let mut time = |stream: bool| {
                    let now = Instant::now();
                    for _ in 0..iterations {
                        output.clear();
                        let bytes = black_box(input.as_slice());
                        if stream {
                            black_box(
                                plan.redact_json_stream(
                                    &mut BufReader::with_capacity(cap, bytes),
                                    &mut output,
                                )
                                .unwrap(),
                            );
                        } else {
                            black_box(whole(bytes, &policy, &mut output));
                        }
                        black_box(&output);
                    }
                    now.elapsed().as_nanos() / iterations as u128
                };
                for round in 0..7 {
                    let (a, b) = if round % 2 == 0 {
                        (time(false), time(true))
                    } else {
                        let b = time(true);
                        (time(false), b)
                    };
                    println!("{size},{kind},{},{cap},{round},{a},{b}", input.len());
                }
            }
        }
    }
}
