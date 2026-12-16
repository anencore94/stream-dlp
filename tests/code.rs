use std::sync::Arc;
use streamredact::{CodeIndex, Hit};

fn check_splits(index: &CodeIndex, input: &[u8], expected: Option<Hit>) {
    for cut in 0..=input.len() {
        let mut scan = index.scan();
        scan.push(&input[..cut]);
        scan.push(&[]);
        scan.push(&input[cut..]);
        assert_eq!(scan.finish(), expected, "cut {cut}");
    }
    let mut scan = index.scan();
    for chunk in input.chunks(1) {
        scan.push(chunk);
    }
    assert_eq!(scan.finish(), expected);
}

#[test]
fn read_file_excerpt_survives_reformatting_and_every_split() {
    let file = b"fn charge() { let amount = balance.checked_sub(rebate)?; emit(amount); }";
    let excerpt = b"let amount =\r\n\t balance.checked_sub( rebate )?;";
    let width = b"letamount=balance.checked_sub(rebate)?;".len();
    let index = CodeIndex::compile(&[file], width).unwrap();
    let prefix = "Tool output 📁\n\x0b  ".as_bytes();
    let input = [prefix, excerpt, b"\x0c\nEnd of file"].concat();
    let hit = Hit {
        rule: 0,
        start: prefix.len(),
        end: prefix.len() + excerpt.len(),
    };
    check_splits(&index, &input, Some(hit));
    check_splits(&index, b"let amount = balance.checked_add(rebate)?;", None);
    check_splits(&index, b"let amount = Balance.checked_sub(rebate)?;", None);
    check_splits(&index, b"let amount = balance.checked_sub(rebate)?", None);
}

#[test]
fn earliest_window_wins_then_source_order_and_hits_are_final() {
    let shared = b"0123456789abcdef0123456789abcdef";
    let earlier = b"fedcba9876543210fedcba9876543210";
    let file = [earlier.as_slice(), shared].concat();
    let index = CodeIndex::compile(&[shared, &file, shared], 32).unwrap();
    check_splits(
        &index,
        shared,
        Some(Hit {
            rule: 0,
            start: 0,
            end: 32,
        }),
    );
    let mut scan = index.scan();
    assert_eq!(scan.push(b"!!!"), None);
    let first = Some(Hit {
        rule: 1,
        start: 3,
        end: 35,
    });
    assert_eq!(scan.push(earlier), first);
    assert_eq!(scan.push(shared), first);
    assert_eq!(scan.push(&[]), first);
    assert_eq!(scan.finish(), first);
}

#[test]
fn separate_files_and_field_scans_do_not_join() {
    let a = [b'a'; 32];
    let b = [b'b'; 32];
    let index = Arc::new(CodeIndex::compile(&[&a, &b], 32).unwrap());
    let mut one = index.scan_shared();
    let mut two = index.scan_shared();
    drop(index);
    one.push(&a[16..]);
    two.push(&a[..16]);
    one.push(&b[..16]);
    assert_eq!(one.finish(), None);
    two.push(&a[16..]);
    assert_eq!(
        two.finish(),
        Some(Hit {
            rule: 0,
            start: 0,
            end: 32
        })
    );
}

#[test]
fn maximum_width_survives_long_whitespace_and_raw_binary() {
    let index = CodeIndex::compile(&[&[0xff; 1024]], 1024).unwrap();
    let mut scan = index.scan();
    scan.push(&[0; 2048]);
    scan.push(&[0xff; 1023]);
    for _ in 0..128 {
        scan.push(&[b' '; 8192]);
    }
    scan.push(&[0xff]);
    assert_eq!(
        scan.finish(),
        Some(Hit {
            rule: 0,
            start: 2048,
            end: 2048 + 1024 + 1024 * 1024
        })
    );
}

#[test]
fn reject_invalid_width_or_corpus() {
    for width in [0, 31, 1025, usize::MAX] {
        assert!(CodeIndex::compile(&[&[b'x'; 2048]], width).is_err());
    }
    assert!(CodeIndex::compile(&[], 32).is_err());
    assert!(CodeIndex::compile(&[&[b'x'; 32], b""], 32).is_err());
    assert!(CodeIndex::compile(&[&[b' '; 65]], 32).is_err());
    assert!(CodeIndex::compile(&[&[b'x'; 31]], 32).is_err());
    let repeated = vec![b'x'; 512 * 1024];
    assert!(CodeIndex::compile(&[&repeated, &repeated, &[b'y'; 32]], 32).is_err());
    let index = CodeIndex::compile(&[&repeated, &repeated], 32).unwrap();
    assert_eq!(index.scan().push(&[b'x'; 32]).unwrap().rule, 0);
    assert_eq!(
        index.index_bytes(),
        17 * 1024 * 1024 + 2 * size_of::<Box<[u8]>>()
    );
}

// Independent exhaustive search on whole normalized fields. The production
// scanner only holds one circular window and can see arbitrary chunk cuts.
fn whole_field(sources: &[&[u8]], input: &[u8], width: usize) -> Option<Hit> {
    let keep = |b: &u8| !b" \t\r\n\x0b\x0c".contains(b);
    let files: Vec<Vec<u8>> = sources
        .iter()
        .map(|s| s.iter().copied().filter(keep).collect())
        .collect();
    let (offsets, normalized): (Vec<_>, Vec<_>) = input
        .iter()
        .copied()
        .enumerate()
        .filter(|(_, b)| keep(b))
        .unzip();
    for (start, window) in normalized.windows(width).enumerate() {
        for (rule, file) in files.iter().enumerate() {
            if file.windows(width).any(|slice| slice == window) {
                return Some(Hit {
                    rule,
                    start: offsets[start],
                    end: offsets[start + width - 1] + 1,
                });
            }
        }
    }
    None
}

#[test]
fn rolling_windows_agree_with_whole_field_search() {
    let files = [
        b"fn sample(input: &[i32]) -> Vec<i32> { input.iter().map(|v| v.wrapping_mul(37)).collect() }".as_slice(),
        b"def compute_value(items, key):\n    return sum(item[key] * item['quantity'] for item in items)",
    ];
    for width in [32, 47, 64] {
        let index = CodeIndex::compile(&files, width).unwrap();
        for source in files {
            for offset in [0, 5, 11, 16, 31] {
                let mut text = vec![b'#'; 73 + offset];
                for pair in source[offset..].chunks(2) {
                    text.extend_from_slice(pair);
                    text.extend_from_slice(b" \t\x0b\x0c");
                }
                let expected = whole_field(&files, &text, width);
                for chunk in [1, 7, 55, 127, text.len()] {
                    let mut scan = index.scan();
                    for bytes in text.chunks(chunk) {
                        scan.push(bytes);
                    }
                    assert_eq!(scan.finish(), expected);
                }
            }
        }
    }
}
