//! A forwarder has a buffered byte source and one sink per field.
use std::io::{self, BufReader, ErrorKind, Read, Write};
use std::sync::Arc;
use streamredact::Policy;

#[test]
fn one_field_per_reader_preserves_binary_data_and_final_boundaries() {
    let policy = Arc::new(Policy::compile(&[r"DEMO-[0-9]{6}\b"], &[]).unwrap());
    let data = b"\xffDEMO-1234567\0DEMO-123456 DEMO-123456";
    for size in 1..=data.len() {
        let source = || BufReader::with_capacity(size, &data[..]);
        let mut out = Vec::new();
        policy
            .redactor()
            .copy_from(&mut source(), &mut out)
            .unwrap();
        assert_eq!(out, b"\xffDEMO-1234567\0 ");
        out.clear();
        let mut marked = policy.replacer_shared(b"[ID]");
        marked.push(b"DEMO-000000 ", &mut out).unwrap();
        let count = marked.copy_from(&mut source(), &mut out).unwrap();
        assert_eq!(count, 3);
        assert_eq!(out, b"[ID] \xffDEMO-1234567\0[ID] [ID]");
    }
}

struct Fault(ErrorKind);

impl Read for Fault {
    fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
        let error = self.0;
        self.0 = ErrorKind::UnexpectedEof;
        Err(error.into())
    }
}

#[test]
fn interrupted_reads_retry_but_an_error_never_releases_an_unfinished_suffix() {
    let policy = Arc::new(Policy::compile(&["DEMO-123456"], &[]).unwrap());
    let source = || BufReader::new(b"DEMO-12".as_slice().chain(Fault(ErrorKind::Interrupted)));
    let mut out = Vec::new();
    let error = policy
        .redactor()
        .copy_from(&mut source(), &mut out)
        .unwrap_err();
    assert_eq!(error.kind(), ErrorKind::UnexpectedEof);
    let error = policy
        .replacer_shared(b"X")
        .copy_from(&mut source(), &mut out)
        .unwrap_err();
    assert_eq!(error.kind(), ErrorKind::UnexpectedEof);
    assert!(out.is_empty());
    policy
        .redactor()
        .copy_from(&mut b"DEMO-12".as_slice(), &mut out)
        .unwrap();
    assert_eq!(out, b"DEMO-12");
}

struct Closed;

impl Write for Closed {
    fn write(&mut self, _: &[u8]) -> io::Result<usize> {
        Err(ErrorKind::BrokenPipe.into())
    }
    fn flush(&mut self) -> io::Result<()> {
        panic!("the caller owns flushing")
    }
}

#[test]
fn failed_stream_does_not_read_another_field() {
    let policy = Arc::new(Policy::compile(&["abc"], &[]).unwrap());
    let mut input = b"untouched".as_slice();
    let mut stream = policy.redactor();
    assert!(stream.push(&[b'x'; 256], &mut Closed).is_err());
    assert!(stream.copy_from(&mut input, &mut Closed).is_err());
    let mut stream = policy.replacer_shared(b"!");
    assert!(stream.push(&[b'x'; 256], &mut Closed).is_err());
    assert!(stream.copy_from(&mut input, &mut Closed).is_err());
    assert_eq!(input, b"untouched");
    let error = policy
        .redactor()
        .copy_from(&mut input, &mut Closed)
        .unwrap_err();
    assert_eq!(error.kind(), ErrorKind::BrokenPipe);
    policy
        .redactor()
        .copy_from(&mut io::empty(), &mut Closed)
        .unwrap();
}
