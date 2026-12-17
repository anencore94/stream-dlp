//! The example pasted from the crate page runs unchanged as src/main.rs.
mod example {
    include!("../examples/quickstart.rs");

    pub fn run() {
        main().expect("split ticket ID should be replaced once");
    }
}

#[test]
fn crate_page_matches_executable_example() {
    let guide = include_str!("../CRATE.md");
    let (_, rust) = guide.split_once("```rust\n").expect("Rust quickstart");
    let (code, _) = rust.split_once("\n```").expect("closing fence");
    assert_eq!(code, include_str!("../examples/quickstart.rs").trim_end());
    example::run();
}
