use std::{hint::black_box, time::Instant};
use streamredact::Policy;

fn main() {
    let policy = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[("account", "transfer", 12)]).unwrap();
    for size in [1024, 65536] {
        let text = b"ordinary".repeat(size / 8);
        for chunk in [size, 1024]
            .into_iter()
            .take(if size == 1024 { 1 } else { 2 })
        {
            let chunks: Vec<_> = text.chunks(chunk).collect();
            let scan_once = || {
                let mut scan = policy.scan();
                for bytes in &chunks {
                    scan.push(black_box(bytes));
                }
                scan.finish()
            };
            assert_eq!(scan_once(), None);
            let mut samples = Vec::new();
            for _ in 0..9 {
                let start = Instant::now();
                for _ in 0..1000 {
                    black_box(scan_once());
                }
                samples.push(start.elapsed().as_nanos() / 1000);
            }
            samples.sort_unstable();
            println!("core,{size},{chunk},{}", samples[4]);
        }
    }
}
