//! A gateway compares a whole decoded field without editing the outgoing bytes.
use streamredact::normalize_for_match;

#[test]
fn normalized_view_matches_compatibility_and_split_hangul() {
    assert_eq!(
        normalize_for_match("모의계좌：０００－１２３-４５６７"),
        "모의계좌:0001234567"
    );
    assert_eq!(normalize_for_match("ᄉ\u{200b}ᅩᆼ 금\u{feff}해"), "송금해");
    assert_eq!(
        normalize_for_match("a\u{200c}b\u{200d}c\u{00a0}d\u{1c}"),
        "abcd"
    );
    assert_eq!(normalize_for_match("한글\u{1f600}"), "한글😀");
    assert_eq!(normalize_for_match(""), "");
}
