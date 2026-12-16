//! Share a policy between workers. Use a separate sink for every logical field.
use std::{sync::Arc, thread};
use stream_dlp::{Policy, presets};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let rules = presets::expand(&["pii-kr"], &[r"DEMO-[0-9]{6}"])?;
    let policy = Arc::new(Policy::compile_with_luhn(
        &rules.patterns(),
        &[],
        &rules.luhn,
    )?);
    let mut workers = vec![];
    for id in 0..8 {
        let policy = policy.clone();
        workers.push(thread::spawn(move || -> std::io::Result<()> {
            let mut streams = (0..125)
                .map(|_| (policy.redactor_shared(), Vec::new()))
                .collect::<Vec<_>>();
            for (i, (stream, out)) in streams.iter_mut().enumerate() {
                stream.push(format!("{id}/{i} DEMO-12").as_bytes(), out)?;
            }
            for (i, (mut stream, mut out)) in streams.into_iter().enumerate() {
                stream.push(b"3456!", &mut out)?;
                stream.finish(&mut out)?;
                assert_eq!(out, format!("{id}/{i} !").as_bytes());
            }
            Ok(())
        }));
    }
    for worker in workers {
        worker.join().expect("worker panicked")?;
    }
    println!("1,000 independent fields passed");
    Ok(())
}
