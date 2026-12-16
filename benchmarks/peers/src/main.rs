//! Independent comparison executable. The shipping scanner never links these dependencies.
use nix::sys::{
    resource::{UsageWho, getrusage},
    time::TimeValLike,
};
use patronus_ark_core::{Scanner, ScannerConfig, SecurityCategory};
use serde_json::{Value, json};
use siphon_core::{
    overrides::PatternOverrides,
    scanner::{ScanConfig, scan_text_with_config},
};
use std::{
    hint::black_box,
    io,
    sync::{Arc, Barrier},
    time::Instant,
};
use streamredact::Policy;

type Check = Box<dyn FnMut(&str) -> bool>;

fn build(req: &Value) -> Check {
    let rules: Vec<_> = req["patterns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p.as_str().unwrap())
        .collect();
    match req["engine"].as_str().unwrap() {
        "regex_set" => {
            assert_eq!(req["profile"], "custom");
            let set = regex::bytes::RegexSetBuilder::new(&rules)
                .unicode(false)
                .case_insensitive(true)
                .build()
                .unwrap();
            Box::new(move |text| set.is_match(text.as_bytes()))
        }
        "stream" => {
            let policy = Policy::compile(&rules, &[]).unwrap();
            Box::new(move |text| {
                let mut scan = policy.scan();
                scan.push(text.as_bytes());
                scan.finish().is_some()
            })
        }
        "siphon" => {
            let mut config = ScanConfig::default();
            if req["profile"] == "custom" {
                let patterns: Vec<_> = rules
                    .iter()
                    .enumerate()
                    .map(|(i, rule)| {
                        json!({
                            "sub_category": format!("lab{i}"), "regex":rule, "specificity":0.9,
                            "case_insensitive":true, "context_required":false,
                            "context_keywords":[],"proximity_chars":50
                        })
                    })
                    .collect();
                let def = json!({"version":0,"custom_categories":[{"name":"LAB","group":"SECRET","patterns":patterns}]});
                let runtime = PatternOverrides::from_bytes(def.to_string().as_bytes())
                    .unwrap()
                    .compile_runtime_patterns();
                assert_eq!(runtime.len(), rules.len());
                config.categories = Some(["LAB".to_owned()].into_iter().collect());
                config.runtime_patterns = Some(Arc::new(runtime));
            }
            Box::new(move |text| !scan_text_with_config(text, &config).unwrap().is_empty())
        }
        "ark" => {
            assert_eq!(req["profile"], "coverage");
            let mut scanner = Scanner::new(ScannerConfig {
                categories: vec![SecurityCategory::Pii, SecurityCategory::Dlp],
                ..Default::default()
            })
            .unwrap();
            Box::new(move |text| {
                let report = scanner.scan(text).unwrap();
                assert_eq!(report.native.len(), 2);
                report.native.iter().any(|r| r.class_name != "safe")
            })
        }
        _ => panic!("unknown engine"),
    }
}

fn cpu() -> i64 {
    let usage = getrusage(UsageWho::RUSAGE_SELF).unwrap();
    usage.user_time().num_microseconds() + usage.system_time().num_microseconds()
}

fn main() {
    // A failed warm-up must not leave the other workers parked at the barrier.
    let report = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        report(info);
        std::process::exit(1);
    }));
    let req: Value = serde_json::from_reader(io::stdin().lock()).unwrap();
    if let Some(cases) = req["cases"].as_array() {
        let mut check = build(&req);
        let verdicts: Vec<_> = cases.iter().map(|c| check(c.as_str().unwrap())).collect();
        println!("{}", json!(verdicts));
        return;
    }
    let text = req["text"].as_str().unwrap();
    let workers = req["workers"].as_u64().unwrap() as usize;
    let rounds = req["rounds"].as_u64().unwrap() as usize;
    assert!(workers > 0 && rounds > 0);
    // Warm each worker first. The process timeout in run.py bounds initialization failures.
    let ready = Barrier::new(workers + 1);
    let go = Barrier::new(workers + 1);
    let (mut times, wall, cpu_us) = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..workers)
            .map(|_| {
                scope.spawn(|| {
                    let mut check = build(&req);
                    let mut times = Vec::with_capacity(rounds);
                    for _ in 0..3 {
                        assert_eq!(check(text), req["expected"].as_bool().unwrap());
                    }
                    ready.wait();
                    go.wait();
                    for _ in 0..rounds {
                        let start = Instant::now();
                        let hit = black_box(check(black_box(text)));
                        times.push(start.elapsed().as_nanos() as u64);
                        assert_eq!(hit, req["expected"].as_bool().unwrap());
                    }
                    (times, Instant::now(), cpu())
                })
            })
            .collect();
        ready.wait();
        let begin = cpu();
        let start = Instant::now();
        go.wait();
        let mut end = start;
        let mut last = begin;
        let mut samples = Vec::new();
        for handle in handles {
            let (worker, finished, used) = handle.join().unwrap();
            samples.extend(worker);
            end = end.max(finished);
            last = last.max(used);
        }
        (samples, (end - start).as_secs_f64(), last - begin)
    });
    times.sort_unstable();
    let n = times.len();
    let pct = |p: usize| times[(n * p).div_ceil(100) - 1] as f64 / 1000.0;
    let rss = getrusage(UsageWho::RUSAGE_SELF).unwrap().max_rss() as f64;
    println!(
        "{}",
        json!({"p50_us":pct(50usize),"p95_us":pct(95),"p99_us":pct(99),"scans":n,
        "ops_s":n as f64 / wall,"cpu_us_op":cpu_us as f64/n as f64,
        "peak_rss_mib":rss / if cfg!(target_os="macos") {1048576.0} else {1024.0}})
    );
}
