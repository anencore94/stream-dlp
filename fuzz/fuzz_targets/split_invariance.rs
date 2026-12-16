//! Any input and any chunking must give the reference verdict, and an early
//! hit must survive the rest of the field.
#![no_main]

use libfuzzer_sys::fuzz_target;
use std::sync::OnceLock;
use streamredact::{Hit, Policy, presets};

struct Policies {
    fast: Policy,
    reference: Policy,
    luhn: Policy,
}

fn policies() -> &'static Policies {
    static CELL: OnceLock<Policies> = OnceLock::new();
    CELL.get_or_init(|| {
        let all = presets::expand(&["secrets", "pii-kr"], &[r"\bDEMO-[0-9]{6}\b"]).unwrap();
        let plain: Vec<&str> = all
            .sources
            .iter()
            .enumerate()
            .filter(|(i, _)| !all.luhn.contains(i))
            .map(|(_, s)| s.as_str())
            .collect();
        let pairs = [("account", "transfer", 12)];
        Policies {
            fast: Policy::compile(&plain, &pairs).unwrap(),
            reference: Policy::compile_reference(&plain, &pairs).unwrap(),
            luhn: Policy::compile_with_luhn(&all.patterns(), &pairs, &all.luhn).unwrap(),
        }
    })
}

fn run(policy: &Policy, data: &[u8], cuts: &[u8]) -> Option<Hit> {
    let mut scan = policy.scan();
    let mut from = 0;
    let mut early = None;
    for &cut in cuts {
        let to = (from + usize::from(cut)).min(data.len());
        let hit = scan.push(&data[from..to]);
        early = early.or(hit);
        from = to;
    }
    scan.push(&data[from..]);
    let done = scan.finish();
    if early.is_some() {
        assert_eq!(done, early);
    }
    done
}

fuzz_target!(|input: &[u8]| {
    // The first byte selects how many following bytes are chunk widths.
    let Some((&n, rest)) = input.split_first() else {
        return;
    };
    let (cuts, data) = rest.split_at(usize::from(n % 32).min(rest.len()));
    let p = policies();
    let expected = run(&p.reference, data, &[]);
    assert_eq!(run(&p.fast, data, &[]), expected);
    assert_eq!(run(&p.fast, data, cuts), expected);
    assert_eq!(run(&p.luhn, data, cuts), run(&p.luhn, data, &[]));
});
