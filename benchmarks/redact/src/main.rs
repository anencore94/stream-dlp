//! Single-threaded end-to-end byte deletion, including chunk handoff and
//! output copies. Baselines get a bounded-width adapter for these fixtures.
use aho_corasick::AhoCorasick;
use regex::bytes::{Regex, RegexBuilder};
use regex_automata::{Input, meta, util::syntax};
use std::{hint::black_box, time::Instant};
use streamredact::Policy;

mod allocations;

const BYTES: usize = 256 * 1024;
struct Fixture {
    family: &'static str,
    rules: Vec<String>,
    data: Vec<u8>,
    expected: Vec<u8>,
    width: usize,
    hits: usize,
}

impl Fixture {
    fn make(family: &'static str, count: usize, load: &str) -> Self {
        let literal = family == "literal";
        let layouts = [("IT", '-'), ("OR", '#'), ("TK", ':'), ("CX", '/')];
        let rules = (0..count)
            .map(|i| {
                if literal {
                    format!("@TAG{i:03}!")
                } else if family == "variable" {
                    format!(r"\bID{i:03}-[0-9]{{2,8}}\b")
                } else if family == "general" {
                    // Alternation and a separator class force the regular matcher.
                    format!(r"\b(?:RQ|JB){i:03}[-_][0-9a-f]{{5}}\b")
                } else if family == "mixed" {
                    let (head, sep) = layouts[i % layouts.len()];
                    format!(r"\b{head}{i:03}{sep}[0-9]{{5}}[a-z]\b")
                } else {
                    format!(r"\bID{i:03}-[0-9]{{6}}\b")
                }
            })
            .collect::<Vec<_>>();
        let width = match family {
            "literal" => 8,
            "variable" => 14,
            "general" => 11,
            _ => 12,
        };
        let line: &[u8] = if load == "log" {
            b"2026-01-02T04:15:21Z node-07 api-worker: job=ab-491f team@example.test GET /reports/731 status=200 time=12ms\n"
        } else {
            b"unit tests passed in 24 ms. job 731 completed. 72 files available for review.\n"
        };
        let mut data: Vec<u8> = line.iter().copied().cycle().take(BYTES).collect();
        let step = match load {
            "clean" => BYTES + 1,
            "sparse" => 4096,
            "dense" => 128,
            "log" => 1024,
            "near" => 64,
            _ => unreachable!(),
        };
        let mut expected = Vec::with_capacity(BYTES);
        let (mut cursor, mut hits) = (0, 0);
        // Shift markers across chunk edges, alternate case and rule index.
        if load != "clean" {
            for (i, offset) in (step - 5..BYTES - width).step_by(step).enumerate() {
                let offset = if load == "log" {
                    offset - (i * 137) % 768
                } else {
                    offset
                };
                let idx = (i * 17 + count - 1) % count;
                let mut token = if literal {
                    rules[idx].clone()
                } else if family == "variable" {
                    format!("ID{idx:03}-{}", &"12345678"[..2 + (i % 7)])
                } else if family == "general" {
                    if i % 2 == 0 {
                        format!("RQ{idx:03}-d31af")
                    } else {
                        format!("JB{idx:03}_1a2b3")
                    }
                } else if family == "mixed" {
                    let (head, sep) = layouts[idx % layouts.len()];
                    format!("{head}{idx:03}{sep}12345Z")
                } else {
                    format!("ID{idx:03}-123456")
                };
                if i % 2 == 0 {
                    token.make_ascii_lowercase();
                }
                if load == "near" {
                    token.pop();
                    token.push(if family == "mixed" { '7' } else { 'X' });
                }
                let width = token.len();
                data[offset - 1] = b' ';
                data[offset..offset + width].copy_from_slice(token.as_bytes());
                data[offset + width] = b' ';
                if load != "near" {
                    expected.extend_from_slice(&data[cursor..offset]);
                    cursor = offset + width;
                    hits += 1;
                }
            }
        }
        expected.extend_from_slice(&data[cursor..]);
        Self {
            family,
            rules,
            data,
            expected,
            width,
            hits,
        }
    }
}

enum Engine {
    Core(Policy),
    Ac(AhoCorasick),
    Meta(meta::Regex),
    Regex(Regex),
    #[cfg(feature = "pcre2")]
    Pcre(pcre2::bytes::Regex),
    Copy,
}

impl Engine {
    fn all(f: &Fixture, core_only: bool) -> Vec<(&'static str, Self)> {
        let rules = f.rules.iter().map(String::as_str).collect::<Vec<_>>();
        let mut engines = vec![(
            "streamredact",
            Self::Core(Policy::compile(&rules, &[]).unwrap()),
        )];
        if core_only {
            return engines;
        }
        let pattern = rules.join("|");
        engines.push((
            "regex",
            Self::Regex(
                RegexBuilder::new(&pattern)
                    .unicode(false)
                    .case_insensitive(true)
                    .build()
                    .unwrap(),
            ),
        ));
        engines.push((
            "regex-automata",
            Self::Meta(
                meta::Regex::builder()
                    .syntax(
                        syntax::Config::new()
                            .unicode(false)
                            .utf8(false)
                            .case_insensitive(true),
                    )
                    .build_many(&rules)
                    .unwrap(),
            ),
        ));
        if f.family == "literal" {
            engines.push((
                "aho-corasick",
                Self::Ac(
                    AhoCorasick::builder()
                        .ascii_case_insensitive(true)
                        .build(&rules)
                        .unwrap(),
                ),
            ));
        }
        #[cfg(feature = "pcre2")]
        engines.push((
            "pcre2-jit",
            Self::Pcre(
                pcre2::bytes::RegexBuilder::new()
                    .caseless(true)
                    .jit(true)
                    .build(&pattern)
                    .unwrap(),
            ),
        ));
        if f.hits == 0 {
            engines.push(("copy-only", Self::Copy));
        }
        engines
    }

    fn next(&self, data: &[u8], at: usize) -> Option<(usize, usize)> {
        match self {
            Self::Ac(ac) => ac
                .find(aho_corasick::Input::new(data).range(at..))
                .map(|m| (m.start(), m.end())),
            Self::Regex(re) => re.find_at(data, at).map(|m| (m.start(), m.end())),
            Self::Meta(re) => re
                .find(Input::new(data).range(at..))
                .map(|m| (m.start(), m.end())),
            #[cfg(feature = "pcre2")]
            Self::Pcre(re) => re.find_at(data, at).unwrap().map(|m| (m.start(), m.end())),
            _ => unreachable!(),
        }
    }

    // No two fixture patterns overlap. Each engine may advance by a full hit.
    // Keep one previous byte so that any word boundary sees the original input.
    fn emit(&self, data: &[u8], from: usize, stop: usize, out: &mut Vec<u8>) -> usize {
        let mut at = from;
        while at < stop {
            let Some((start, end)) = self.next(data, at) else {
                break;
            };
            if start >= stop {
                break;
            }
            out.extend_from_slice(&data[at..start]);
            at = end;
        }
        if at < stop {
            out.extend_from_slice(&data[at..stop]);
        }
        at.max(stop)
    }

    fn run(&self, f: &Fixture, chunk: usize, out: &mut Vec<u8>) {
        out.clear();
        let chunks = black_box(&f.data).chunks(chunk);
        match self {
            Self::Core(p) => {
                let mut r = p.redactor();
                for part in chunks {
                    r.push(part, out).unwrap();
                }
                r.finish(out).unwrap();
            }
            Self::Copy => {
                for part in chunks {
                    out.extend_from_slice(part);
                }
            }
            _ => {
                let w = f.width;
                let mut buf = Vec::with_capacity(2 * (w + 1));
                let mut at = 0;
                for mut part in chunks {
                    if !buf.is_empty() {
                        let n = part.len().min(w + 1);
                        buf.extend_from_slice(&part[..n]);
                        let end = self.emit(&buf, at, buf.len().saturating_sub(w), out);
                        at = usize::from(end > 0);
                        buf.drain(..end - at);
                        if n == part.len() {
                            continue;
                        }
                        // The remaining suffix is contained in the current chunk.
                        part = &part[n - buf.len()..];
                        buf.clear();
                    }
                    let end = self.emit(part, at, part.len().saturating_sub(w), out);
                    at = usize::from(end > 0);
                    buf.extend_from_slice(&part[end - at..]);
                }
                self.emit(&buf, at, buf.len(), out);
            }
        }
        black_box(&out);
    }
}

fn ns(f: &Fixture, e: &Engine, chunk: usize, out: &mut Vec<u8>, reps: usize) -> f64 {
    let start = Instant::now();
    for _ in 0..reps {
        e.run(f, chunk, out);
    }
    let elapsed = start.elapsed().as_nanos() as f64;
    assert_eq!(out.as_slice(), f.expected.as_slice());
    elapsed / reps as f64
}

fn median(values: &mut [f64]) -> f64 {
    values.sort_unstable_by(f64::total_cmp);
    values[values.len() / 2]
}

fn probe(
    f: &Fixture,
    p: &Policy,
    chunk: usize,
    out: &mut Vec<u8>,
) -> (usize, usize, usize, usize, u128, u128) {
    out.clear();
    // Report individually timed pushes separately from amortized timing.
    let mut times = Vec::with_capacity(BYTES.div_ceil(chunk).max(1024));
    let mut first = BYTES;
    let mut retained = 0;
    while times.len() < 1024 {
        out.clear();
        let mut stream = p.redactor();
        let mut used = 0;
        for part in f.data.chunks(chunk) {
            let start = Instant::now();
            stream.push(black_box(part), out).unwrap();
            times.push(start.elapsed().as_nanos());
            used += part.len();
            if !out.is_empty() {
                first = first.min(used);
            }
            retained = retained.max(stream.retained_bytes());
        }
        stream.finish(out).unwrap();
        assert_eq!(out.as_slice(), f.expected.as_slice());
    }
    times.sort_unstable();
    out.clear();
    let (mut r, _, alloc_bytes) = allocations::measure(|| p.redactor());
    let state = std::mem::size_of_val(&r) + alloc_bytes;
    let (_, allocs, _) = allocations::measure(|| {
        for part in f.data.chunks(chunk) {
            r.push(part, out).unwrap();
        }
        r.finish(out).unwrap();
    });
    assert_eq!(out.as_slice(), f.expected.as_slice());
    (
        first,
        retained,
        state,
        allocs,
        times[times.len() / 2],
        times[(times.len() * 99).div_ceil(100) - 1],
    )
}

fn main() {
    let args = std::env::args().collect::<Vec<_>>();
    let full = args.iter().any(|s| s == "--full");
    let core_only = args.iter().any(|s| s == "--core-only");
    let rounds = if full { 9 } else { 3 };
    let mut out = Vec::with_capacity(BYTES);
    println!(
        "family,rules,load,chunk_bytes,engine,bytes,hits,rounds,reps,ns_per_field,gib_s,ns_per_chunk,first_output_after_bytes,retained_bytes,state_bytes,steady_allocs,push_p50_ns,push_p99_ns,round_ns"
    );
    for family in ["literal", "id", "mixed", "variable", "general"] {
        for count in [1, 16, 64, 128] {
            if !full && count != 1 && count != 64 {
                continue;
            }
            for load in ["clean", "sparse", "dense", "near", "log"] {
                let f = Fixture::make(family, count, load);
                let engines = Engine::all(&f, core_only);
                for chunk in [32, 256, 4096, 65536, 1, 8, 1024] {
                    if matches!(chunk, 1 | 8 | 1024) && (!full || count != 16 || load != "clean") {
                        continue;
                    }
                    let mut repetitions = vec![];
                    for (_, e) in &engines {
                        e.run(&f, chunk, &mut out);
                        assert!(
                            out == f.expected,
                            "wrong output for {family}/{count}/{load}/{chunk}"
                        );
                        let pilot = ns(&f, e, chunk, &mut out, 1);
                        repetitions.push(
                            ((if full { 1_000_000. } else { 100_000. }) / pilot)
                                .ceil()
                                .clamp(1., 150.) as usize,
                        );
                    }
                    let mut samples = vec![vec![]; engines.len()];
                    for round in 0..rounds {
                        for offset in 0..engines.len() {
                            let idx = (round + offset) % engines.len();
                            let ns = ns(&f, &engines[idx].1, chunk, &mut out, repetitions[idx]);
                            samples[idx].push(ns);
                        }
                    }
                    for (i, (label, e)) in engines.iter().enumerate() {
                        let raw = samples[i]
                            .iter()
                            .map(|x| format!("{x:.1}"))
                            .collect::<Vec<_>>()
                            .join("|");
                        let time = median(&mut samples[i]);
                        let counters = if let Engine::Core(p) = e {
                            let (first, held, state, allocs, p50, p99) =
                                probe(&f, p, chunk, &mut out);
                            format!("{first},{held},{state},{allocs},{p50},{p99}")
                        } else {
                            ",,,,,".to_string()
                        };
                        println!(
                            "{family},{count},{load},{chunk},{label},{BYTES},{},{rounds},{},{time:.2},{:.4},{:.2},{counters},{raw}",
                            f.hits,
                            repetitions[i],
                            BYTES as f64 * 1e9 / time / 1073741824.,
                            time / (BYTES / chunk) as f64
                        );
                    }
                }
            }
        }
    }
}
