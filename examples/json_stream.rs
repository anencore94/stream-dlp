//! Run with a single JSON document on stdin. Publish output only after success.
use std::io::{self, BufWriter, Write};
use streamredact::Policy;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let policy = Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[])?;
    let plan = policy.json_path("$.messages[*].content", "[ID]")?;
    if std::env::args().nth(1).as_deref() == Some("--explain") {
        println!("mode=streaming-json path=$.messages[*].content");
        println!(
            "max_match_bytes={} batch_bytes={}",
            plan.max_match_bytes(),
            plan.batch_bytes()
        );
        println!("early_output=true full_document_buffer=false zero_bytes_on_error=false");
        return Ok(());
    }
    let mut out = BufWriter::new(io::stdout().lock());
    let report = plan.redact_json_stream(&mut io::stdin().lock(), &mut out)?;
    out.flush()?;
    eprintln!(
        "fields={} replacements={}",
        report.fields, report.replacements
    );
    Ok(())
}
