use std::collections::VecDeque;
use std::hint::black_box;
use std::time::{Duration, Instant};

use streamredact::{Hit, Policy};

const CHUNK_BYTES: usize = 1024;
const MAX_LATENCY_SAMPLES: usize = 32_768;

#[derive(Clone, Copy)]
enum Fixture {
    Sparse,
    DenseNearMiss,
    DenseAllRules,
    RegexTail,
    ProximityTail,
}

impl Fixture {
    fn name(self) -> &'static str {
        match self {
            Self::Sparse => "sparse",
            Self::DenseNearMiss => "dense_near_miss",
            Self::DenseAllRules => "dense_all_rules",
            Self::RegexTail => "regex_tail",
            Self::ProximityTail => "proximity_tail",
        }
    }

    fn make(self, bytes: usize, count: usize) -> (Vec<u8>, Option<Hit>) {
        let unit = match self {
            Self::DenseNearMiss | Self::ProximityTail => {
                format!(
                    "account000 {}transfer000 {} ",
                    "x ".repeat(48),
                    "x ".repeat(48)
                )
            }
            Self::DenseAllRules => (0..count)
                .map(|i| {
                    format!(
                        "account{i:03} {}transfer{i:03} {} ",
                        "x ".repeat(48),
                        "x ".repeat(48),
                    )
                })
                .collect(),
            _ => String::from("ordinary text "),
        };
        let mut text = unit.bytes().cycle().take(bytes).collect::<Vec<_>>();
        let suffix = match self {
            Self::RegexTail => (format!(" DEMO{:03}-123456", count - 1), count - 1),
            Self::ProximityTail => (
                format!(" account{:03} transfer{:03}", count - 1, count - 1),
                2 * count - 1,
            ),
            _ => return (text, None),
        };
        let suffix_start = bytes - suffix.0.len();
        text[suffix_start..].copy_from_slice(suffix.0.as_bytes());
        (
            text,
            Some(Hit {
                rule: suffix.1,
                start: suffix_start + 1,
                end: bytes,
            }),
        )
    }
}

struct Case {
    bytes: usize,
    count: usize,
    gap: usize,
    fixture: Fixture,
}

impl Case {
    const fn new(bytes: usize, count: usize, gap: usize, fixture: Fixture) -> Self {
        Self {
            bytes,
            count,
            gap,
            fixture,
        }
    }

    fn run(&self, repeats: usize, sample_for: Duration) {
        let patterns: Vec<_> = (0..self.count)
            .map(|i| format!(r"\bDEMO{i:03}-[0-9]{{6}}\b"))
            .collect();
        let patterns: Vec<_> = patterns.iter().map(String::as_str).collect();
        let words: Vec<_> = (0..self.count)
            .map(|i| (format!("account{i:03}"), format!("transfer{i:03}")))
            .collect();
        let proximity: Vec<_> = words
            .iter()
            .map(|(first, second)| (first.as_str(), second.as_str(), self.gap))
            .collect();

        let reference = Policy::compile_reference(&patterns, &proximity).unwrap();
        let optimized = Policy::compile(&patterns, &proximity).unwrap();
        let (text, expected) = self.fixture.make(self.bytes, self.count);
        assert_eq!(
            scan(&reference, &text),
            expected,
            "reference vs expected {}",
            self.fixture.name()
        );
        assert_eq!(
            scan(&optimized, &text),
            expected,
            "optimized vs expected {}",
            self.fixture.name()
        );

        for repeat in 0..repeats {
            let order = if repeat % 2 == 0 {
                [("reference", &reference), ("optimized", &optimized)]
            } else {
                [("optimized", &optimized), ("reference", &reference)]
            };
            for (position, (label, policy)) in order.into_iter().enumerate() {
                let row = measure(policy, &text, sample_for);
                println!(
                    "{},{},{},{},{},{},{},{},{},{:.3},{},{},{},{}",
                    self.fixture.name(),
                    self.bytes,
                    self.count,
                    self.count,
                    self.gap,
                    repeat,
                    position,
                    label,
                    row.operations,
                    row.wall.as_secs_f64(),
                    row.ns_per_op(),
                    row.p50,
                    row.p95,
                    row.p99,
                );
            }
        }
    }
}

fn scan(policy: &Policy, bytes: &[u8]) -> Option<Hit> {
    let mut scan = policy.scan();
    for chunk in bytes.chunks(CHUNK_BYTES) {
        if scan.push(chunk).is_some() {
            break;
        }
    }
    scan.finish()
}

struct Sample {
    operations: u64,
    wall: Duration,
    p50: u64,
    p95: u64,
    p99: u64,
}

impl Sample {
    fn ns_per_op(&self) -> u128 {
        self.wall.as_nanos() / self.operations as u128
    }
}

fn measure(policy: &Policy, bytes: &[u8], sample_for: Duration) -> Sample {
    // Warm each implementation with the same policy and payload before timing it.
    let warm = Instant::now();
    while warm.elapsed() < Duration::from_millis(10) {
        black_box(scan(policy, black_box(bytes)));
    }

    let mut samples = VecDeque::with_capacity(MAX_LATENCY_SAMPLES);
    let mut operations = 0;
    let start = Instant::now();
    loop {
        let op_start = Instant::now();
        black_box(scan(policy, black_box(bytes)));
        let now = Instant::now();
        if samples.len() == MAX_LATENCY_SAMPLES {
            samples.pop_front();
        }
        samples.push_back(now.duration_since(op_start).as_nanos() as u64);
        operations += 1;
        if now.duration_since(start) >= sample_for {
            break;
        }
    }
    let wall = start.elapsed();
    let values = samples.make_contiguous();
    values.sort_unstable();
    let percentile = |p: usize| values[(values.len() * p).div_ceil(100) - 1];
    Sample {
        operations,
        wall,
        p50: percentile(50),
        p95: percentile(95),
        p99: percentile(99),
    }
}

fn main() {
    let mut args = std::env::args().skip(1);
    let repeats: usize = args
        .next()
        .map_or(8, |v| v.parse().expect("positive repeat count"));
    let millis: u64 = args
        .next()
        .map_or(75, |v| v.parse().expect("positive sample duration in ms"));
    assert!(
        args.next().is_none() && repeats > 0 && millis > 0,
        "usage: compare_scan [repeats] [sample-ms]"
    );

    use Fixture::{DenseAllRules, DenseNearMiss, ProximityTail, RegexTail, Sparse};
    let cases = [
        Case::new(1024, 1, 12, Sparse),
        Case::new(65_536, 1, 12, Sparse),
        Case::new(1_048_576, 1, 12, Sparse),
        Case::new(65_536, 8, 12, Sparse),
        Case::new(65_536, 32, 12, Sparse),
        Case::new(65_536, 8, 12, DenseNearMiss),
        Case::new(65_536, 8, 48, DenseNearMiss),
        Case::new(65_536, 32, 12, DenseAllRules),
        Case::new(65_536, 32, 12, RegexTail),
        Case::new(65_536, 32, 12, ProximityTail),
    ];
    println!(
        "fixture,bytes,regex_rules,proximity_rules,gap_bytes,pair,position,engine,ops,wall_s,wall_ns_op,p50_ns,p95_ns,p99_ns"
    );
    for case in cases {
        case.run(repeats, Duration::from_millis(millis));
    }
}
