use std::sync::Arc;
use streamredact::Policy;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Arc::new(Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[])?);
    let mut stream = policy.replacer_shared(b"[ID]");
    let mut out = Vec::new();
    stream.push(b"ticket DEMO-12", &mut out)?;
    stream.push(b"3456 closed", &mut out)?;
    let count = stream.finish(&mut out)?;
    assert_eq!(count, 1);
    assert_eq!(out, b"ticket [ID] closed");
    println!("{}", std::str::from_utf8(&out)?);
    Ok(())
}
