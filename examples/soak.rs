//! Linux mixed chunk endurance check. Arguments: duration in seconds (default 3600).
use std::{
    env, fs,
    io::{self, Write},
    sync::Arc,
    thread,
    time::{Duration, Instant},
};
use streamredact::{PendingOutput, Policy};

struct Sink(Vec<u8>, usize);
impl Write for Sink {
    fn write(&mut self, b: &[u8]) -> io::Result<usize> {
        self.1 += 1;
        if self.1 % 11 == 0 {
            return Err(io::ErrorKind::WouldBlock.into());
        }
        let n = b.len().min(113);
        self.0.extend_from_slice(&b[..n]);
        Ok(n)
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}
fn drain(out: &mut PendingOutput, sink: &mut Sink) {
    while let Err(e) = out.drain_to(sink) {
        assert_eq!(e.kind(), io::ErrorKind::WouldBlock);
    }
    assert_eq!(out.remaining(), 0);
    assert!(out.capacity() <= PendingOutput::REUSE_LIMIT);
}
fn main() {
    let duration = env::args()
        .nth(1)
        .map(|s| s.parse::<u64>().unwrap())
        .unwrap_or(3600);
    assert!(duration > 0);
    let p = Arc::new(Policy::compile(&["DEMO-[0-9]{6}", "abcd", "bcde"], &[]).unwrap());
    let raw = b"\xffx DEMO-123456 abcde DEMO-12345!\n".repeat(512);
    let expected = b"\xffx   DEMO-12345!\n".repeat(512);
    let marked = b"\xffx * * DEMO-12345!\n".repeat(512);
    let mut sink = Sink(Vec::new(), 0);
    let mut out = PendingOutput::default();
    let start = Instant::now();
    let mut next = 0;
    let mut fields = 0u64;
    println!("seconds,fields,bytes,rss_kib");
    loop {
        for size in [1, 7, 32, 256, 4096, 16384] {
            sink.0.clear();
            let mut r = p.redactor_shared();
            for part in raw.chunks(size) {
                out.stage(|b| r.push(part, b)).unwrap();
                drain(&mut out, &mut sink);
                assert!(r.retained_bytes() <= 12);
            }
            out.stage(|b| r.finish(b)).unwrap();
            drain(&mut out, &mut sink);
            assert!(sink.0 == expected);
            sink.0.clear();
            let mut m = p.replacer_shared(b"*");
            for part in raw.chunks(size) {
                out.stage(|b| m.push(part, b)).unwrap();
                drain(&mut out, &mut sink);
                assert!(m.retained_bytes() <= 12);
            }
            assert_eq!(out.stage(|b| m.finish(b)).unwrap(), 1024);
            drain(&mut out, &mut sink);
            assert!(sink.0 == marked);
            fields += 2;
        }
        let elapsed = start.elapsed().as_secs();
        if elapsed >= next || elapsed >= duration {
            let status = fs::read_to_string("/proc/self/status").unwrap();
            let rss = status
                .lines()
                .find(|s| s.starts_with("VmRSS:"))
                .unwrap()
                .split_whitespace()
                .nth(1)
                .unwrap();
            println!("{elapsed},{fields},{},{rss}", fields * raw.len() as u64);
            io::stdout().flush().unwrap();
            next = elapsed + 60;
        }
        if elapsed >= duration {
            break;
        }
        thread::sleep(Duration::from_millis(5));
    }
}
