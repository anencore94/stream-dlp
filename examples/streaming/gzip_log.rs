//! Filter one plain-text log from stdin, including concatenated gzip members.
//! Build in a separate Cargo project with flate2 and streamredact.
use flate2::{Compression, read::MultiGzDecoder, write::GzEncoder};
use std::io::{self, BufReader, Write};
use std::sync::Arc;
use streamredact::Policy;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Arc::new(Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[])?);
    let mut input = BufReader::new(MultiGzDecoder::new(io::stdin().lock()));
    let mut output = GzEncoder::new(io::stdout().lock(), Compression::fast());
    let count = policy
        .replacer_shared(b"[ID]")
        .copy_from(&mut input, &mut output)?;
    output.finish()?.flush()?;
    eprintln!("groups={count}");
    Ok(())
}
