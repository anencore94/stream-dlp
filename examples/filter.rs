//! Filter one binary field from stdin. Only transformed bytes go to stdout.
use std::io::{self, BufWriter, Write};
use std::sync::Arc;
use streamredact::Policy;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Arc::new(Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[])?);
    let mut output = BufWriter::new(io::stdout().lock());
    let groups = policy
        .replacer_shared(b"[ID]")
        .copy_from(&mut io::stdin().lock(), &mut output)?;
    output.flush()?;
    eprintln!("groups={groups}");
    Ok(())
}
