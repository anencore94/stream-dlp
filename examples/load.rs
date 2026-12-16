use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Barrier};
use std::time::{Duration, Instant};
use streamredact::{CodeIndex, Policy, RenameIndex};

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let count: usize = args[0].parse().unwrap();
    let gap: usize = args[1].parse().unwrap();
    let concurrency: usize = args[2].parse().unwrap();
    let duration = Duration::from_secs_f64(args[3].parse().unwrap());
    let mut text = Vec::new();
    io::stdin().read_to_end(&mut text).unwrap();
    let patterns: Vec<_> = (0..count)
        .map(|i| format!(r"\bDEMO{i:03}-[0-9]{{6}}\b"))
        .collect();
    let words: Vec<_> = (0..count)
        .map(|i| (format!("account{i:03}"), format!("transfer{i:03}")))
        .collect();
    let proximity: Vec<_> = words
        .iter()
        .map(|(a, b)| (a.as_str(), b.as_str(), gap))
        .collect();
    let compile = if args.get(4).is_some_and(|mode| mode == "reference") {
        Policy::compile_reference
    } else {
        Policy::compile
    };
    let mixed = args.get(4).is_some_and(|mode| mode == "mixed");
    let policy = if mixed {
        Policy::compile_with_luhn(
            &["DEMO-[0-9]{6}", "4[0-9]{15}"],
            &[("account", "transfer", 4)],
            &[1],
        )
    } else {
        compile(
            &patterns.iter().map(String::as_str).collect::<Vec<_>>(),
            &proximity,
        )
    }
    .unwrap();
    let indices = mixed.then(|| {
        let src: &[&[u8]] = &[b"def estimate_quota(units): return units * 137 + 1234567"];
        (
            CodeIndex::compile(src, 48).unwrap(),
            Arc::new(RenameIndex::compile(src, 12).unwrap()),
        )
    });
    let scan = || {
        let mut scanner = policy.scan();
        if let Some((code, renamed)) = &indices {
            let mut a = code.scan();
            let mut b = renamed.scan();
            for chunk in text.chunks(4096) {
                scanner.push(std::hint::black_box(chunk));
                a.push(chunk);
                b.push(chunk);
            }
            assert_eq!((a.finish(), b.finish()), (None, None));
        } else {
            for chunk in text.chunks(1024) {
                scanner.push(std::hint::black_box(chunk));
            }
        }
        assert_eq!(scanner.finish(), None, "unexpected match on allow fixture");
    };
    scan();
    let stop = AtomicBool::new(false);
    let gate = Barrier::new(concurrency + 1);
    let (mut values, count, wall) = std::thread::scope(|scope| {
        let jobs: Vec<_> = (0..concurrency)
            .map(|_| {
                scope.spawn(|| {
                    let mut values = VecDeque::with_capacity(16384);
                    let mut count = 0;
                    gate.wait();
                    while !stop.load(Ordering::Relaxed) {
                        let start = Instant::now();
                        scan();
                        let elapsed = start.elapsed().as_nanos() as u64;
                        if values.len() == 16384 {
                            values.pop_front();
                        }
                        values.push_back(elapsed);
                        count += 1;
                    }
                    (values, count)
                })
            })
            .collect();
        println!("ready");
        io::stdout().flush().unwrap();
        std::thread::sleep(Duration::from_millis(100));
        let start = Instant::now();
        gate.wait();
        std::thread::sleep(duration);
        stop.store(true, Ordering::Relaxed);
        let batches: Vec<_> = jobs.into_iter().map(|job| job.join().unwrap()).collect();
        let wall = start.elapsed().as_secs_f64();
        let count = batches.iter().map(|(_, count)| count).sum::<u64>();
        let values: Vec<_> = batches.into_iter().flat_map(|(values, _)| values).collect();
        (values, count, wall)
    });
    values.sort_unstable();
    let percentile = |p: usize| values[(values.len() * p).div_ceil(100) - 1];
    println!(
        "{count},{wall},{},{},{},{}",
        values.len(),
        percentile(50),
        percentile(95),
        percentile(99)
    );
    io::stdout().flush().unwrap();
    // Give the sampler time to read final process counters.
    std::thread::sleep(Duration::from_millis(100));
}
