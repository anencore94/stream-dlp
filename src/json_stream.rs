//! Single-pass projection of JSON paths. Only string contents enter the matcher.
use crate::{Policy, PolicyError};
use std::io::{self, BufRead, Write};

const DEPTH: usize = 64;
const BLOCK: usize = 8192;

#[derive(Debug)]
enum Step<'a> {
    Key(&'a str),
    Each,
}

// A shared prefix is inspected once. A node can require exactly one JSON type.
enum Node<'a> {
    Field,
    Object(Vec<(&'a str, Node<'a>)>),
    Array(Box<Node<'a>>),
}

impl<'a> Node<'a> {
    fn merge(&mut self, other: Self) -> Result<(), PolicyError> {
        match (self, other) {
            (Self::Array(a), Self::Array(b)) => a.merge(*b),
            (Self::Object(keys), Self::Object(branch)) => {
                for (name, child) in branch {
                    if let Some((_, existing)) = keys.iter_mut().find(|(key, _)| *key == name) {
                        existing.merge(child)?;
                    } else {
                        keys.push((name, child));
                    }
                }
                Ok(())
            }
            _ => Err(PolicyError("duplicate or incompatible JSON paths")),
        }
    }
}

struct Condition {
    key: String,
    expected: String,
    limit: usize,
}

impl Node<'_> {
    fn field_parent(&self) -> bool {
        matches!(self,Self::Object(keys) if keys.iter().all(|(_,n)|matches!(n,Self::Field)))
    }

    fn supports_condition(&self, key: &str) -> bool {
        match self {
            Self::Field => false,
            Self::Array(child) => child.supports_condition(key),
            Self::Object(keys) if self.field_parent() => keys.iter().all(|(name, _)| *name != key),
            Self::Object(keys) => keys.iter().all(|(_, n)| n.supports_condition(key)),
        }
    }
}

struct Capture {
    bytes: Vec<u8>,
    limit: usize,
}

impl Write for Capture {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        if data.len() > self.limit - self.bytes.len() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "conditional JSON object exceeds byte limit",
            ));
        }
        self.bytes.extend_from_slice(data);
        Ok(data.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

struct Predicate<'a> {
    condition: &'a Condition,
    matched: Option<bool>,
}

/// A compiled selector and JSON-escaped replacement. Reuse across documents.
pub struct JsonPlan<'a> {
    policy: &'a Policy,
    root: Node<'a>,
    marker: Vec<u8>,
    batch: usize,
    condition: Option<Condition>,
}

/// Counts from one successfully validated JSON document.
#[derive(Debug, Default, Eq, PartialEq)]
pub struct JsonReport {
    /// Number of selected string values, including duplicates and clean fields.
    pub fields: u64,
    /// Number of disjoint replacement groups.
    pub replacements: u64,
}

impl Policy {
    /// Select one string path: `$`, dot keys (ASCII identifiers) and array `[*]`.
    /// Pass an empty marker to delete. Predicates and other selectors are rejected.
    pub fn json_path<'a>(
        &'a self,
        path: &'a str,
        marker: &str,
    ) -> Result<JsonPlan<'a>, PolicyError> {
        self.json_paths(&[path], marker)
    }

    /// Apply the same rules and replacement to 1–128 distinct, compatible paths
    /// in a single traversal. Conflicting string, array and object types fail.
    pub fn json_paths<'a>(
        &'a self,
        paths: &[&'a str],
        marker: &str,
    ) -> Result<JsonPlan<'a>, PolicyError> {
        if paths.is_empty() || paths.len() > 128 {
            return Err(PolicyError("expected 1 to 128 JSON paths"));
        }
        let mut root = parse_path(paths[0])?;
        for path in &paths[1..] {
            root.merge(parse_path(path)?)?;
        }
        let mut encoded = Vec::new();
        for b in marker.bytes() {
            match b {
                b'"' | b'\\' => encoded.extend([b'\\', b]),
                0..=31 => write!(encoded, "\\u{b:04x}").unwrap(),
                _ => encoded.push(b),
            }
        }
        Ok(JsonPlan {
            policy: self,
            root,
            marker: encoded,
            batch: BLOCK,
            condition: None,
        })
    }
}

fn parse_path(path: &str) -> Result<Node<'_>, PolicyError> {
    let bad = || PolicyError("expected $ followed by .key or [*], up to 64 steps");
    let mut rest = path.strip_prefix('$').ok_or_else(bad)?;
    let mut steps = Vec::new();
    while !rest.is_empty() {
        if steps.len() == DEPTH {
            return Err(bad());
        }
        if let Some(tail) = rest.strip_prefix("[*]") {
            steps.push(Step::Each);
            rest = tail;
        } else {
            let tail = rest.strip_prefix('.').ok_or_else(bad)?;
            let n = tail
                .bytes()
                .take_while(|b| b.is_ascii_alphanumeric() || *b == b'_')
                .count();
            if n == 0 || tail.as_bytes()[0].is_ascii_digit() {
                return Err(bad());
            }
            steps.push(Step::Key(&tail[..n]));
            rest = &tail[n..];
        }
    }
    Ok(steps
        .into_iter()
        .rev()
        .fold(Node::Field, |child, step| match step {
            Step::Each => Node::Array(Box::new(child)),
            Step::Key(name) => Node::Object(vec![(name, child)]),
        }))
}

impl JsonPlan<'_> {
    /// Only mask fields whose enclosing object has exactly one string sibling
    /// with the given key and decoded value. Missing, duplicate or non-string
    /// predicates fail. Buffer at most `limit` input bytes per such object.
    /// Sibling targets must all be direct strings, with no nested targets.
    pub fn when_sibling_eq(
        mut self,
        key: &str,
        expected: &str,
        limit: usize,
    ) -> Result<Self, PolicyError> {
        if self.condition.is_some()
            || key.is_empty()
            || limit == 0
            || !self.root.supports_condition(key)
        {
            return Err(PolicyError(
                "expected a single sibling condition on object fields and a positive limit",
            ));
        }
        self.condition = Some(Condition {
            key: key.into(),
            expected: expected.into(),
            limit,
        });
        Ok(self)
    }

    /// Raw object byte limit, or None for a plan that only stages string windows.
    pub fn object_limit(&self) -> Option<usize> {
        self.condition.as_ref().map(|c| c.limit)
    }

    /// Maximum decoded match width in bytes. Word boundaries can need one more byte.
    pub fn max_match_bytes(&self) -> usize {
        self.policy.overlap
    }

    /// Set the decoded staging threshold. Smaller batches release settled text
    /// sooner on slow inputs. Reserve room for left context and a UTF-8 scalar.
    pub fn with_batch_bytes(mut self, bytes: usize) -> Result<Self, PolicyError> {
        if !(self.max_match_bytes() + 5..=BLOCK).contains(&bytes) {
            return Err(PolicyError(
                "batch must be between max match width + 5 and 8192",
            ));
        }
        self.batch = bytes;
        Ok(self)
    }

    /// Emit settled bytes once this threshold is reached or a string ends.
    /// A single read can cross the threshold by up to 8191 decoded bytes.
    pub fn batch_bytes(&self) -> usize {
        self.batch
    }

    /// Transform one UTF-8 JSON document through EOF. No whole-value or document buffer.
    /// Missing keys select nothing. Wrong types along a selected path are errors.
    /// Every matching duplicate key is visited. Discard all output after any error:
    /// previously written bytes cannot be recalled. This is not a block gate.
    pub fn redact_json_stream(
        &self,
        input: &mut impl BufRead,
        output: &mut impl Write,
    ) -> io::Result<JsonReport> {
        let mut parser = Parser {
            input,
            output,
            plan: self,
            field: Field::default(),
            report: JsonReport::default(),
        };
        parser.value(Some(&self.root), 0)?;
        parser.space()?;
        if parser.peek()?.is_some() {
            return Err(invalid());
        }
        Ok(parser.report)
    }
}

fn invalid() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "invalid JSON or unexpected selected type",
    )
}

// Only keep a second spelling when escapes actually occur. Each entry records
// the decoded end and cumulative extra wire bytes, relative to this window.
#[derive(Default)]
struct Field {
    text: Vec<u8>,
    wire: Vec<u8>,
    offsets: Vec<(usize, usize)>,
    context: usize,
    covered: usize,
}

impl Field {
    #[inline]
    fn push(&mut self, decoded: &str, raw: &[u8]) {
        let escaped = raw.len() != decoded.len();
        if escaped && self.offsets.is_empty() {
            self.wire.extend_from_slice(&self.text);
        }
        self.text.extend_from_slice(decoded.as_bytes());
        if escaped || !self.offsets.is_empty() {
            self.wire.extend_from_slice(raw);
            if escaped {
                self.offsets
                    .push((self.text.len(), self.wire.len() - self.text.len()));
            }
        }
    }

    // Enter only at a complete simple escape. Copy its whole wire run once,
    // validate UTF-8 in bulk and leave split encodings to the scalar reader.
    fn push_run(&mut self, bytes: &[u8]) -> io::Result<usize> {
        let bytes = &bytes[..bytes.len().min(BLOCK)];
        let mut at = 0;
        let start = self.text.len();
        let base = if self.offsets.is_empty() {
            start
        } else {
            self.wire.len()
        };
        self.text.reserve(bytes.len());
        while at + 1 < bytes.len() && bytes[at] == b'\\' && bytes[at + 1] != b'u' {
            self.text.push(simple_escape(bytes[at + 1])?.as_bytes()[0]);
            at += 2;
            self.offsets
                .push((self.text.len(), base + at - self.text.len()));
            let n = plain_prefix(&bytes[at..]);
            self.text.extend_from_slice(&bytes[at..at + n]);
            at += n;
        }
        if let Err(err) = std::str::from_utf8(&self.text[start..]) {
            if err.error_len().is_some() {
                return Err(invalid());
            }
            let valid = start + err.valid_up_to();
            at -= self.text.len() - valid;
            self.text.truncate(valid);
        }
        if self.wire.is_empty() {
            self.wire.extend_from_slice(&self.text[..start]);
        }
        self.wire.extend_from_slice(&bytes[..at]);
        Ok(at)
    }

    fn extra(&self, at: usize) -> usize {
        let i = self.offsets.partition_point(|&(end, _)| end <= at);
        if i == 0 { 0 } else { self.offsets[i - 1].1 }
    }

    fn copy(&self, from: usize, to: usize, out: &mut impl Write) -> io::Result<()> {
        if from >= to {
            return Ok(());
        }
        if self.offsets.is_empty() {
            out.write_all(&self.text[from..to])
        } else {
            out.write_all(&self.wire[from + self.extra(from)..to + self.extra(to)])
        }
    }

    fn emit(&mut self, plan: &JsonPlan<'_>, out: &mut impl Write, end: bool) -> io::Result<u64> {
        let boundary = |pos: usize| self.text.get(pos).is_none_or(|b| b & 0xc0 != 0x80);
        let mut stop = self.text.len();
        if !end {
            stop = stop.saturating_sub(plan.max_match_bytes());
            while !boundary(stop) {
                stop -= 1;
            }
        }
        let mut cursor = self.context;
        let mut keep = cursor + self.covered;
        let mut groups = 0;

        while cursor < stop {
            let Some(hit) = plan.policy.deletion_range(&self.text, cursor) else {
                break;
            };
            if hit.start >= stop {
                break;
            }
            if !boundary(hit.start) || !boundary(hit.end) {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "match splits a UTF-8 scalar",
                ));
            }
            if hit.start >= keep {
                self.copy(keep, hit.start, out)?;
                out.write_all(&plan.marker)?;
                groups += 1;
            }
            keep = keep.max(hit.end);
            cursor = hit.start + 1;
        }
        self.copy(keep, stop, out)?;
        if end {
            self.text.clear();
            self.offsets.clear();
            self.wire.clear();
            self.context = 0;
            self.covered = 0;
        } else {
            // One original byte of left context for ASCII word boundaries.
            let drop = stop - 1;
            self.text.drain(..drop);
            if !self.offsets.is_empty() {
                let extra = self.extra(stop);
                let count = self.offsets.partition_point(|&(end, _)| end <= stop);
                self.offsets.drain(..count);
                if self.offsets.is_empty() {
                    self.wire.clear();
                } else {
                    // The context byte is never written. Reserve one byte for it
                    // even if the preceding scalar was a multi-byte escape.
                    self.wire.drain(..drop + extra);
                    for (end, n) in &mut self.offsets {
                        *end -= drop;
                        *n -= extra;
                    }
                }
            }
            self.context = 1;
            self.covered = keep.saturating_sub(stop);
        }
        Ok(groups)
    }
}

struct Parser<'a, 'p, R, W> {
    input: &'a mut R,
    output: &'a mut W,
    plan: &'a JsonPlan<'p>,
    report: JsonReport,
    field: Field,
}

impl<R: BufRead, W: Write> Parser<'_, '_, R, W> {
    fn peek(&mut self) -> io::Result<Option<u8>> {
        Ok(self.input.fill_buf()?.first().copied())
    }

    fn take(&mut self) -> io::Result<u8> {
        let b = self.peek()?.ok_or_else(invalid)?;
        self.input.consume(1);
        self.output.write_all(&[b])?;
        Ok(b)
    }

    fn space(&mut self) -> io::Result<()> {
        while matches!(self.peek()?, Some(b' ' | b'\n' | b'\r' | b'\t')) {
            self.take()?;
        }
        Ok(())
    }

    fn digits(&mut self) -> io::Result<()> {
        if !matches!(self.peek()?, Some(b'0'..=b'9')) {
            return Err(invalid());
        }
        while matches!(self.peek()?, Some(b'0'..=b'9')) {
            self.take()?;
        }
        Ok(())
    }

    fn number(&mut self) -> io::Result<()> {
        if self.peek()? == Some(b'-') {
            self.take()?;
        }
        if self.peek()? == Some(b'0') {
            self.take()?;
        } else {
            self.digits()?;
        }
        if self.peek()? == Some(b'.') {
            self.take()?;
            self.digits()?;
        }
        if matches!(self.peek()?, Some(b'e' | b'E')) {
            self.take()?;
            if matches!(self.peek()?, Some(b'+' | b'-')) {
                self.take()?;
            }
            self.digits()?;
        }
        Ok(())
    }

    // First pass validates and copies exactly this object into a capped sink.
    // Only a matching object needs a second, selective pass over its wire bytes.
    fn conditional(
        &mut self,
        node: &Node<'_>,
        depth: usize,
        condition: &Condition,
    ) -> io::Result<()> {
        let mut capture = Capture {
            bytes: Vec::new(),
            limit: condition.limit,
        };
        let mut predicate = Predicate {
            condition,
            matched: None,
        };
        Parser {
            input: self.input,
            output: &mut capture,
            plan: self.plan,
            report: JsonReport::default(),
            field: Field::default(),
        }
        .container(None, depth, Some(&mut predicate))?;
        if !predicate.matched.ok_or_else(invalid)? {
            return self.output.write_all(&capture.bytes);
        }
        let mut bytes = capture.bytes.as_slice();
        let mut replay = Parser {
            input: &mut bytes,
            output: self.output,
            plan: self.plan,
            report: JsonReport::default(),
            field: std::mem::take(&mut self.field),
        };
        replay.container(Some(node), depth, None)?;
        self.field = replay.field;
        self.report.fields += replay.report.fields;
        self.report.replacements += replay.report.replacements;
        Ok(())
    }

    fn container(
        &mut self,
        path: Option<&Node<'_>>,
        depth: usize,
        mut probe: Option<&mut Predicate<'_>>,
    ) -> io::Result<()> {
        let object = self.take()? == b'{';
        let close = if object { b'}' } else { b']' };
        self.space()?;
        if self.peek()? == Some(close) {
            self.take()?;
            return Ok(());
        }
        loop {
            let mut sibling = probe.as_ref().map(|p| p.condition.key.as_str());
            let mut child = match path {
                Some(Node::Array(items)) => Some(items.as_ref()),
                _ => None,
            };
            if object {
                if self.take()? != b'"' {
                    return Err(invalid());
                }
                let keys = match path {
                    Some(Node::Object(keys)) => keys.as_slice(),
                    _ => &[],
                };
                // Compare decoded fragments without storing arbitrary input keys.
                let mut offset = 0;
                let mut candidates = if keys.is_empty() {
                    0
                } else {
                    u128::MAX >> (128 - keys.len())
                };
                string(self.input, |text, raw| {
                    sibling = sibling.and_then(|rest| rest.strip_prefix(text));
                    let mut bits = candidates;
                    while bits != 0 {
                        let i = bits.trailing_zeros() as usize;
                        if !keys[i].0.as_bytes()[offset..].starts_with(text.as_bytes()) {
                            candidates &= !(1u128 << i);
                        }
                        bits &= bits - 1;
                    }
                    offset += text.len();
                    self.output.write_all(raw)
                })?;
                while candidates != 0 {
                    let (name, node) = &keys[candidates.trailing_zeros() as usize];
                    if name.len() == offset {
                        child = Some(node);
                        break;
                    }
                    candidates &= candidates - 1;
                }
                self.output.write_all(b"\"")?;
                self.space()?;
                if self.take()? != b':' {
                    return Err(invalid());
                }
            }
            if sibling == Some("") {
                let pred = probe.as_deref_mut().ok_or_else(invalid)?;
                self.space()?;
                if pred.matched.is_some() || self.take()? != b'"' {
                    return Err(invalid());
                }
                let mut remaining = Some(pred.condition.expected.as_str());
                string(self.input, |text, raw| {
                    remaining = remaining.and_then(|rest| rest.strip_prefix(text));
                    self.output.write_all(raw)
                })?;
                self.output.write_all(b"\"")?;
                pred.matched = Some(remaining == Some(""));
            } else {
                self.value(child, depth + 1)?;
            }
            self.space()?;
            match self.take()? {
                b if b == close => break,
                b',' => self.space()?,
                _ => return Err(invalid()),
            }
        }
        Ok(())
    }
    fn value(&mut self, path: Option<&Node<'_>>, depth: usize) -> io::Result<()> {
        self.space()?;
        let first = self.peek()?.ok_or_else(invalid)?;
        if let Some(node) = path {
            match (node, first) {
                (Node::Field, b'"') | (Node::Object(_), b'{') | (Node::Array(_), b'[') => {}
                _ => return Err(invalid()),
            }
        }
        match first {
            b'"' => {
                self.take()?;
                if path.is_some() {
                    self.report.fields += 1;
                    while !fragment(
                        self.input,
                        &mut self.field,
                        |field, raw| field.push_run(raw),
                        |field, text, raw| {
                            field.push(text, raw);
                            Ok(())
                        },
                    )? {
                        if self.field.text.len() >= self.plan.batch {
                            self.report.replacements +=
                                self.field.emit(self.plan, self.output, false)?;
                        }
                    }
                    self.report.replacements += self.field.emit(self.plan, self.output, true)?;
                } else {
                    string(self.input, |_, raw| self.output.write_all(raw))?;
                }
                self.output.write_all(b"\"")
            }
            b'{' | b'[' => {
                if depth == DEPTH {
                    return Err(invalid());
                }
                if let (Some(node), Some(condition)) = (path, self.plan.condition.as_ref()) {
                    if node.field_parent() {
                        return self.conditional(node, depth, condition);
                    }
                }
                self.container(path, depth, None)
            }
            b'-' | b'0'..=b'9' => self.number(),
            b't' | b'f' | b'n' => {
                let word: &[u8] = match first {
                    b't' => b"true",
                    b'f' => b"false",
                    _ => b"null",
                };
                for &b in word {
                    if self.take()? != b {
                        return Err(invalid());
                    }
                }
                Ok(())
            }
            _ => Err(invalid()),
        }
    }
}

fn hex(bytes: &[u8]) -> io::Result<u32> {
    bytes.iter().try_fold(0, |n, &b| {
        Ok(n * 16 + (b as char).to_digit(16).ok_or_else(invalid)?)
    })
}

// Find the first JSON delimiter or control. Check full words in parallel,
// then use the lowest set bit. Borrow propagation in the zero-byte test
// can flag additional bytes only *after* the first, hence little-endian order.
#[inline]
fn plain_prefix(bytes: &[u8]) -> usize {
    let mut at = 0;
    for word in bytes.chunks_exact(8) {
        let bits = u64::from_le_bytes(word.try_into().unwrap());
        let zero = |x: u64| x.wrapping_sub(0x0101010101010101) & !x & 0x8080808080808080;
        let mask = zero(bits & 0xe0e0e0e0e0e0e0e0)
            | zero(bits ^ 0x2222222222222222)
            | zero(bits ^ 0x5c5c5c5c5c5c5c5c);
        if mask != 0 {
            return at + mask.trailing_zeros() as usize / 8;
        }
        at += 8;
    }
    bytes[at..]
        .iter()
        .position(|&b| b < 32 || b == b'"' || b == b'\\')
        .map_or(bytes.len(), |i| at + i)
}

fn simple_escape(b: u8) -> io::Result<&'static str> {
    Ok(match b {
        b'"' => "\x22",
        b'\\' => "\x5c",
        b'/' => "/",
        b'n' => "\n",
        b'r' => "\r",
        b't' => "\t",
        b'b' => "\x08",
        b'f' => "\x0c",
        _ => return Err(invalid()),
    })
}

// Opening quote already consumed. Feed complete UTF-8 scalars and their original spellings.
fn string(
    input: &mut impl BufRead,
    mut visit: impl FnMut(&str, &[u8]) -> io::Result<()>,
) -> io::Result<()> {
    while !fragment(
        input,
        &mut (),
        |_, _| Ok(0),
        |_, text, raw| visit(text, raw),
    )? {}
    Ok(())
}
#[inline]
fn fragment<T>(
    input: &mut impl BufRead,
    state: &mut T,
    batch: impl FnOnce(&mut T, &[u8]) -> io::Result<usize>,
    visit: impl FnOnce(&mut T, &str, &[u8]) -> io::Result<()>,
) -> io::Result<bool> {
    let buf = input.fill_buf()?;
    let first = *buf.first().ok_or_else(invalid)?;
    match first {
        b'"' => {
            input.consume(1);
            return Ok(true);
        }
        0..=31 => return Err(invalid()),
        b'\\' if buf.len() >= 2 && buf[1] != b'u' => {
            if buf.len() >= 8 {
                let used = batch(state, buf)?;
                if used > 0 {
                    input.consume(used);
                    return Ok(false);
                }
            }
            visit(state, simple_escape(buf[1])?, &buf[..2])?;
            input.consume(2);
        }
        b'\\' => {
            input.consume(1);
            let mut raw = [0; 12];
            raw[0] = b'\\';
            input.read_exact(&mut raw[1..2])?;
            if raw[1] != b'u' {
                visit(state, simple_escape(raw[1])?, &raw[..2])?;
                return Ok(false);
            }
            let mut len = 6;

            input.read_exact(&mut raw[2..6])?;

            let mut code = hex(&raw[2..6])?;
            if (0xd800..=0xdbff).contains(&code) {
                input.read_exact(&mut raw[6..12])?;
                len = 12;
                let low = hex(&raw[8..])?;
                if &raw[6..8] != b"\\u" || !(0xdc00..=0xdfff).contains(&low) {
                    return Err(invalid());
                }
                code = 0x10000 + ((code - 0xd800) << 10) + low - 0xdc00;
            }
            let ch = char::from_u32(code).ok_or_else(invalid)?;
            visit(state, ch.encode_utf8(&mut [0; 4]), &raw[..len])?;
        }
        _ => {
            let chunk = &buf[..buf.len().min(BLOCK)];
            let n = plain_prefix(chunk);
            let text = match std::str::from_utf8(&chunk[..n]) {
                Ok(s) => s,
                Err(e) if e.error_len().is_some() => return Err(invalid()),
                Err(e) if e.valid_up_to() > 0 => {
                    std::str::from_utf8(&chunk[..e.valid_up_to()]).unwrap()
                }
                Err(_) => {
                    let mut bytes = [0; 4];
                    let scalar = &mut bytes[..first.leading_ones() as usize];
                    input.read_exact(scalar)?;
                    visit(
                        state,
                        std::str::from_utf8(scalar).map_err(|_| invalid())?,
                        scalar,
                    )?;
                    return Ok(false);
                }
            };
            visit(state, text, text.as_bytes())?;
            let consumed = text.len();
            input.consume(consumed);
        }
    }
    Ok(false)
}
