//! Recognize the plain-text Chat Completions envelope while its bytes arrive.
//! Anything outside this small grammar goes to the existing parsed inspector.
//! In particular, a later duplicate key may replace a value we already scanned.

use memchr::memchr2;
use std::sync::Arc;
use stream_dlp::{Policy, Scan};

#[derive(Clone, Copy, PartialEq, Debug)]
enum Object {
    Request,
    Message,
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Key {
    Model,
    Messages,
    Stream,
    Role,
    Content,
    Temperature,
    TopP,
    MaxTokens,
    MaxCompletionTokens,
    Seed,
    N,
    PresencePenalty,
    FrequencyPenalty,
}

impl Key {
    fn object(self) -> Object {
        match self {
            Self::Role | Self::Content => Object::Message,
            _ => Object::Request,
        }
    }

    fn bit(self) -> u16 {
        1 << self as u16
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Text {
    Key(Object),
    Value(Key),
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum State {
    Start,
    Key(Object),
    Colon(Key),
    Value(Key),
    String(Text),
    // After '[' the array may end. After ',' it must have another message.
    MessageOrEnd,
    MessageStart,
    AfterMessage,
    AfterValue(Object),
    Boolean(&'static [u8]),
    Number,
    End,
    Defer,
}

#[derive(Clone, Copy)]
enum Escape {
    None,
    AfterSlash,
    Hex {
        digits: u8,
        unit: u16,
        high: Option<u16>,
    },
    PairSlash(u16),
    PairU(u16),
}

impl Escape {
    fn hex(high: Option<u16>) -> Self {
        Self::Hex {
            digits: 0,
            unit: 0,
            high,
        }
    }

    fn advance(&mut self, byte: u8) -> Result<Option<char>, ()> {
        let mut decoded = None;
        *self = match *self {
            Self::AfterSlash if byte == b'u' => Self::hex(None),
            Self::AfterSlash => {
                decoded = Some(match byte {
                    b'"' | b'/' | b'\\' => char::from(byte),
                    b'b' => '\x08',
                    b'f' => '\x0c',
                    b'n' => '\n',
                    b'r' => '\r',
                    b't' => '\t',
                    _ => return Err(()),
                });
                Self::None
            }
            Self::Hex { digits, unit, high } => {
                let nibble = char::from(byte).to_digit(16).ok_or(())? as u16;
                let unit = (unit << 4) | nibble;
                if digits < 3 {
                    Self::Hex {
                        digits: digits + 1,
                        unit,
                        high,
                    }
                } else if let Some(high) = high {
                    if !(0xdc00..=0xdfff).contains(&unit) {
                        return Err(());
                    }
                    let scalar =
                        0x10000 + ((u32::from(high) - 0xd800) << 10) + (u32::from(unit) - 0xdc00);
                    decoded = Some(char::from_u32(scalar).ok_or(())?);
                    Self::None
                } else if (0xd800..=0xdbff).contains(&unit) {
                    Self::PairSlash(unit)
                } else {
                    decoded = Some(char::from_u32(u32::from(unit)).ok_or(())?);
                    Self::None
                }
            }
            Self::PairSlash(high) if byte == b'\\' => Self::PairU(high),
            Self::PairU(high) if byte == b'u' => Self::hex(Some(high)),
            _ => return Err(()),
        };
        Ok(decoded)
    }
}

/// Validate raw UTF-8 with the standard library, retaining at most one
/// unfinished code point between receive calls. Escaped ASCII is validated by
/// the JSON string decoder separately.
#[derive(Default)]
struct Utf8 {
    pending: [u8; 4],
    len: usize,
}

impl Utf8 {
    fn push(&mut self, mut bytes: &[u8]) -> Result<(), ()> {
        if self.len != 0 {
            // Only a potentially valid, incomplete scalar can enter pending.
            let width = self.pending[0].leading_ones() as usize;
            let take = (width - self.len).min(bytes.len());
            self.pending[self.len..self.len + take].copy_from_slice(&bytes[..take]);
            self.len += take;
            if self.len < width {
                return Ok(());
            }
            std::str::from_utf8(&self.pending[..width]).map_err(|_| ())?;
            self.len = 0;
            bytes = &bytes[take..];
        }
        if let Err(error) = std::str::from_utf8(bytes) {
            if error.error_len().is_some() {
                return Err(());
            }
            let suffix = &bytes[error.valid_up_to()..];
            self.pending[..suffix.len()].copy_from_slice(suffix);
            self.len = suffix.len();
        }
        Ok(())
    }
}

pub(crate) struct Chat {
    policy: Arc<Policy>,
    content: Option<Scan<'static>>,
    state: State,
    escape: Escape,
    utf8: Utf8,
    token: Vec<u8>,
    request_keys: u16,
    message_keys: u16,
    matched: bool,
}

impl Chat {
    pub(crate) fn new(policy: Arc<Policy>) -> Self {
        Self {
            policy,
            content: None,
            state: State::Start,
            escape: Escape::None,
            utf8: Utf8::default(),
            token: Vec::new(),
            request_keys: 0,
            message_keys: 0,
            matched: false,
        }
    }

    pub(crate) fn push(&mut self, bytes: &[u8]) {
        if self.state != State::Defer
            && (self.utf8.push(bytes).is_err() || self.parse(bytes).is_err())
        {
            self.content = None;
            self.state = State::Defer;
        }
    }

    pub(crate) fn finish(self) -> &'static str {
        match (self.state, self.utf8.len, self.matched) {
            (State::End, 0, true) => "match",
            (State::End, 0, false) => "allow",
            _ => "defer",
        }
    }

    fn parse(&mut self, mut bytes: &[u8]) -> Result<(), ()> {
        while let Some((&byte, rest)) = bytes.split_first() {
            match self.state {
                State::String(sink) => {
                    if !matches!(self.escape, Escape::None) {
                        if let Some(decoded) = self.escape.advance(byte)? {
                            self.emit(sink, decoded.encode_utf8(&mut [0; 4]).as_bytes())?;
                        }
                        bytes = rest;
                        continue;
                    }
                    // Forward long ordinary spans directly into the field scanner.
                    let end = memchr2(b'"', b'\\', bytes).unwrap_or(bytes.len());
                    let span = &bytes[..end];
                    if span.iter().any(|&b| b < 0x20) {
                        return Err(());
                    }
                    self.emit(sink, span)?;
                    bytes = &bytes[end..];
                    if let Some((&special, rest)) = bytes.split_first() {
                        if special == b'\\' {
                            self.escape = Escape::AfterSlash;
                        } else {
                            self.close_string(sink)?;
                        }
                        bytes = rest;
                    }
                }
                State::Number => {
                    let end = bytes
                        .iter()
                        .position(|b| !matches!(b, b'0'..=b'9' | b'+' | b'-' | b'.' | b'e' | b'E'))
                        .unwrap_or(bytes.len());
                    if end > 64 - self.token.len() {
                        return Err(());
                    }
                    self.token.extend_from_slice(&bytes[..end]);
                    bytes = &bytes[end..];
                    if !bytes.is_empty() {
                        check_number(&self.token)?;
                        self.state = State::AfterValue(Object::Request);
                    }
                }
                State::Boolean(tail) => {
                    let take = tail.len().min(bytes.len());
                    if tail[..take] != bytes[..take] {
                        return Err(());
                    }
                    self.state = if take == tail.len() {
                        State::AfterValue(Object::Request)
                    } else {
                        State::Boolean(&tail[take..])
                    };
                    bytes = &bytes[take..];
                }
                _ => {
                    if !matches!(byte, b' ' | b'\n' | b'\r' | b'\t') {
                        self.punctuation(byte)?;
                    }
                    bytes = rest;
                }
            }
        }
        Ok(())
    }

    fn punctuation(&mut self, byte: u8) -> Result<(), ()> {
        use {Key::*, Object::*, State as S};
        self.state = match (self.state, byte) {
            (S::Start, b'{') => S::Key(Request),
            (S::Key(object), b'"') => {
                self.token.clear();
                S::String(Text::Key(object))
            }
            (S::Colon(key), b':') => S::Value(key),
            (S::Value(key @ (Content | Role | Model)), b'"') => {
                if key == Content && !self.matched {
                    self.content = Some(self.policy.scan_shared());
                }
                S::String(Text::Value(key))
            }
            (S::Value(Messages), b'[') => S::MessageOrEnd,
            (S::Value(Stream), b't') => S::Boolean(b"rue"),
            (S::Value(Stream), b'f') => S::Boolean(b"alse"),
            (
                S::Value(
                    Temperature | TopP | MaxTokens | MaxCompletionTokens | Seed | N
                    | PresencePenalty | FrequencyPenalty,
                ),
                b'-' | b'0'..=b'9',
            ) => {
                self.token.clear();
                self.token.push(byte);
                S::Number
            }
            (S::MessageOrEnd | S::AfterMessage, b']') => S::AfterValue(Request),
            (S::MessageOrEnd | S::MessageStart, b'{') => {
                self.message_keys = 0;
                S::Key(Message)
            }
            (S::AfterMessage, b',') => S::MessageStart,
            (S::AfterValue(object), b',') => S::Key(object),
            (S::AfterValue(Message), b'}') if self.message_keys & Content.bit() != 0 => {
                S::AfterMessage
            }
            (S::AfterValue(Request), b'}') if self.request_keys & Messages.bit() != 0 => S::End,
            _ => return Err(()),
        };
        Ok(())
    }

    fn emit(&mut self, sink: Text, span: &[u8]) -> Result<(), ()> {
        match sink {
            Text::Key(_) => {
                if span.len() > b"max_completion_tokens".len() - self.token.len() {
                    return Err(());
                }
                self.token.extend_from_slice(span);
            }
            Text::Value(Key::Content) => {
                let hit = self.content.as_mut().and_then(|scan| scan.push(span));
                if hit.is_some() {
                    self.matched = true;
                    self.content = None;
                }
            }
            _ => {}
        }
        Ok(())
    }

    fn close_string(&mut self, sink: Text) -> Result<(), ()> {
        self.state = match sink {
            Text::Key(object) => {
                let key = match (object, self.token.as_slice()) {
                    (Object::Request, b"messages") => Key::Messages,
                    (Object::Request, b"model") => Key::Model,
                    (Object::Request, b"stream") => Key::Stream,
                    (Object::Request, b"temperature") => Key::Temperature,
                    (Object::Request, b"top_p") => Key::TopP,
                    (Object::Request, b"max_tokens") => Key::MaxTokens,
                    (Object::Request, b"max_completion_tokens") => Key::MaxCompletionTokens,
                    (Object::Request, b"seed") => Key::Seed,
                    (Object::Request, b"n") => Key::N,
                    (Object::Request, b"presence_penalty") => Key::PresencePenalty,
                    (Object::Request, b"frequency_penalty") => Key::FrequencyPenalty,
                    (Object::Message, b"role") => Key::Role,
                    (Object::Message, b"content") => Key::Content,
                    _ => return Err(()),
                };
                let seen = match object {
                    Object::Request => &mut self.request_keys,
                    Object::Message => &mut self.message_keys,
                };
                if *seen & key.bit() != 0 {
                    return Err(());
                }
                *seen |= key.bit();
                State::Colon(key)
            }
            Text::Value(key) => {
                if key == Key::Content {
                    self.matched |= self
                        .content
                        .take()
                        .is_some_and(|scan| scan.finish().is_some());
                }
                State::AfterValue(key.object())
            }
        };
        Ok(())
    }
}

// Validate the JSON number grammar without converting a generation setting to
// a floating-point value. The request bytes themselves are replayed unchanged.
fn check_number(token: &[u8]) -> Result<(), ()> {
    fn after_digits(bytes: &[u8]) -> Result<&[u8], ()> {
        let count = bytes.iter().take_while(|b| b.is_ascii_digit()).count();
        if count == 0 {
            Err(())
        } else {
            Ok(&bytes[count..])
        }
    }
    let unsigned = token.strip_prefix(b"-").unwrap_or(token);
    let mut rest = match unsigned.first() {
        Some(b'0') => &unsigned[1..],
        Some(b'1'..=b'9') => after_digits(unsigned)?,
        _ => return Err(()),
    };
    if let Some(fraction) = rest.strip_prefix(b".") {
        rest = after_digits(fraction)?;
    }
    if let Some((b'e' | b'E', exponent)) = rest.split_first() {
        let digits = match exponent.split_first() {
            Some((b'+' | b'-', digits)) => digits,
            _ => exponent,
        };
        rest = after_digits(digits)?;
    }
    if rest.is_empty() { Ok(()) } else { Err(()) }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chat() -> Chat {
        Chat::new(Arc::new(
            Policy::compile(&[r"\bBLOCK\b", r"\xF0\x9F\x8C\xB1"], &[("near", "far", 3)]).unwrap(),
        ))
    }

    fn every_split(bytes: &[u8], expected: &str) {
        for split in 0..=bytes.len() {
            let mut session = chat();
            session.push(&bytes[..split]);
            session.push(b"");
            session.push(&bytes[split..]);
            assert_eq!(session.finish(), expected, "split {split}, {bytes:?}");
        }
        let mut session = chat();
        for byte in bytes {
            session.push(std::slice::from_ref(byte));
        }
        assert_eq!(session.finish(), expected);
    }

    #[test]
    fn feeds_open_string_and_keeps_verdict_provisional() {
        let mut session = chat();
        session.push(br#"{"messages":[{"content":"BLOCK "#);
        session.push(&vec![b'.'; 18 * 1024]);
        assert!(session.matched);
        assert_eq!(session.state, State::String(Text::Value(Key::Content)));
        session.push(br#"","content":"replacement"}]}"#);
        assert_eq!(session.finish(), "defer");
    }

    #[test]
    fn decoded_text_only_in_its_own_field() {
        every_split(br#"{"model":"BLOCK","messages":[{"role":"BLOCK","content":"near"},{"content":"far"}],"stream":true}"#, "allow");
        every_split(
            br#"{"messa\u0067es":[{"con\u0074ent":"near\tfar"}],"stream":false}"#,
            "match",
        );
        every_split(br#"{"messages":[{"content":"\uD83C\udf31"}]}"#, "match");
        every_split(r#"{"messages":[{"content":"a🌱b"}]}"#.as_bytes(), "match");
        every_split(
            br#"{"messages":[{"content":"\\uD83C\\uDF31 \"BLOCKED\""}]}"#,
            "allow",
        );
        every_split(br#"{"messages":[]}"#, "allow");
    }

    #[test]
    fn generation_numbers_and_all_json_escapes() {
        every_split(br#"{"temperature":0.25,"top_p":1,"frequency_penalty":-0,"presence_penalty":1.2E-3,"max_completion_tokens":20,"max_tokens":20,"seed":42,"n":1,"messages":[{"content":"BLOCK"}]}"#, "match");
        for number in [
            "+1",
            "01",
            "-.",
            "2.",
            "1e",
            "1E+ ",
            "1.00.0",
            "1--1",
            "NaN",
            "Infinity",
            &"8".repeat(65),
        ] {
            let json = format!(r#"{{"n":{number},"messages":[]}}"#);
            every_split(json.as_bytes(), "defer");
        }
        // Match the exact decoded bytes emitted by every short JSON escape.
        let policy =
            Arc::new(Policy::compile(&[r#"A\x08\x0C\x0A\x0D\x09\x22\x5C/\x00Z"#], &[]).unwrap());
        let json = br#"{"messages":[{"content":"A\b\f\n\r\t\"\\\/\u0000Z"}]}"#;
        for split in 0..=json.len() {
            let mut session = Chat::new(policy.clone());
            session.push(&json[..split]);
            session.push(&json[split..]);
            assert_eq!(session.finish(), "match");
        }
    }

    #[test]
    fn ambiguous_or_invalid_wire_requires_authoritative_parse() {
        for bytes in [
            br#"{"messages":[],"tools":[]}"#.as_slice(),
            br#"{"messages":[],"messa\u0067es":[]}"#,
            br#"{"messages":[{"content":[]}]}"#,
            br#"{"messages":[{}]}"#,
            br#"{"messages":[{"content":"\uD83C!"}]}"#,
            br#"{"messages":[{"content":"\udf31"}]}"#,
            br#"{"messages":[{"content":"\x01"}]}"#,
            br#"{"messages":[],"stream":tru e}"#,
            br#"{"messages":[{"content":"unfinished"#,
            br#"{"messages":[{"content":"text"},]}"#,
            br#"{"messages":[],}"#,
            br#"{"messages":[]}{}"#,
            b"{\"messages\":[{\"content\":\"\xff\"}]}",
            b"{\"messages\":[{\"content\":\"\xe2\x98\"}]}",
            b"{\"messages\":[{\"content\":\"a\x11b\"}]}",
        ] {
            every_split(bytes, "defer");
        }
    }
}
