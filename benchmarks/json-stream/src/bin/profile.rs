//! Count the calls made by the JSON reader. No instrumentation in timed runs.
use std::io::{self, BufRead, BufReader, Read};
use streamredact::Policy;
struct Profile<R> {
    reader: R,
    calls: usize,
}
impl<R: BufRead> Read for Profile<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.reader.read(buf)
    }
}
impl<R: BufRead> BufRead for Profile<R> {
    fn fill_buf(&mut self) -> io::Result<&[u8]> {
        self.calls += 1;
        self.reader.fill_buf()
    }
    fn consume(&mut self, n: usize) {
        self.reader.consume(n)
    }
}
fn main() {
    let p = Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[]).unwrap();
    let plan = p.json_path("$.messages[*].content", "[ID]").unwrap();
    for unit in ["Logs OK.", "Logs OK\n"] {
        let mut text = unit.repeat(131072);
        text.replace_range(text.len() - 11.., "DEMO-123456");
        let data = serde_json::to_vec(
            &serde_json::json!({"messages":[{"content":text,"role":"tool"}],"model":"local"}),
        )
        .unwrap();
        for cap in [256, 8192] {
            let mut input = Profile {
                reader: BufReader::with_capacity(cap, data.as_slice()),
                calls: 0,
            };
            assert_eq!(
                plan.redact_json_stream(&mut input, &mut io::sink())
                    .unwrap()
                    .replacements,
                1
            );
            println!("{unit:?} {cap} {}", input.calls);
        }
    }
}
