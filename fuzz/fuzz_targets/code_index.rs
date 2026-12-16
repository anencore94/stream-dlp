//! A protected-code scan must not panic and must be independent of chunking.
#![no_main]

use libfuzzer_sys::fuzz_target;
use streamredact::CodeIndex;

fuzz_target!(|input: &[u8]| {
    if input.len() < 4 {
        return;
    }
    let width = 32 + usize::from(input[0] % 64);
    let split = usize::from(u16::from_le_bytes([input[1], input[2]])) % input.len();
    let (reference, field) = input[3..].split_at((split.saturating_sub(3)).min(input.len() - 3));
    let Ok(index) = CodeIndex::compile(&[reference], width) else {
        return;
    };
    let mut whole = index.scan();
    whole.push(field);
    let expected = whole.finish();
    let mut bytewise = index.scan();
    for byte in field {
        bytewise.push(std::slice::from_ref(byte));
    }
    assert_eq!(bytewise.finish(), expected);
});
