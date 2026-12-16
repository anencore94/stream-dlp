//! Trusted extensions for an agent's private data handling rules.
//!
//! A file reader replaces an internal label before releasing its result. It
//! must also reject a private command even when no built-in rule matches.
//!
//! ```
//! use streamredact::Policy;
//! use streamredact::hooks::{guard_field, GuardError, HookError, Protocol, RequestHook};
//!
//! struct TeamHook;
//! impl RequestHook for TeamHook {
//!     fn rewrite(&self, _: Protocol, body: &[u8]) -> Result<Option<Vec<u8>>, HookError> {
//!         Ok((body == b"team-label").then(|| b"[removed]".to_vec()))
//!     }
//!     fn allow(&self, _: Protocol, body: &[u8]) -> Result<bool, HookError> {
//!         Ok(body != b"private-command")
//!     }
//! }
//!
//! let policy = Policy::compile(&[r"\bDEMO-[0-9]{6}\b"], &[])?;
//! let safe = guard_field(&policy, None, 1024, &TeamHook, b"team-label")?;
//! assert_eq!(&*safe, b"[removed]");
//! let denied = guard_field(&policy, None, 1024, &TeamHook, b"private-command");
//! assert_eq!(denied, Err(GuardError::Denied));
//! # Ok::<(), Box<dyn std::error::Error>>(())
//! ```

use crate::{CodeIndex, Hit, Policy};
use std::{borrow::Cow, error::Error, fmt};

/// Format of the complete bytes supplied by the host.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Protocol {
    /// One decoded field, which may contain arbitrary bytes.
    Field,
    /// A Chat Completions JSON request.
    Chat,
    /// A Responses JSON request.
    Responses,
    /// An Anthropic Messages JSON request.
    Anthropic,
}

/// An extension failed to compute a result. Keeps private details out of errors.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HookError;

impl fmt::Display for HookError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("private hook failed")
    }
}
impl Error for HookError {}

/// Implement in a trusted application or private crate. Calls are synchronous
/// and may run concurrently. Keep per-request state out of the shared hook.
/// Return [`HookError`] on failure. The host must withhold the input on error.
///
/// For structured requests the host owns decoding, schema validation and
/// inspection of the final serialized request. [`guard_field`] handles one
/// decoded field and never parses a request envelope.
pub trait RequestHook: Send + Sync {
    /// Return `None` to retain the input or `Some` with its complete replacement.
    /// The original bytes are untrusted and have not passed the final scan.
    fn rewrite(&self, _protocol: Protocol, _body: &[u8]) -> Result<Option<Vec<u8>>, HookError> {
        Ok(None)
    }

    /// Veto the checked bytes with `Ok(false)`. This cannot override a rule hit.
    fn allow(&self, _protocol: Protocol, _body: &[u8]) -> Result<bool, HookError> {
        Ok(true)
    }
}

/// A failed field admission. Offsets refer to the final field after rewriting.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GuardError {
    /// The input or its replacement exceeded the byte limit.
    TooLarge,
    /// A regex or proximity rule matched.
    Rule(Hit),
    /// The source index found a protected excerpt.
    Code(Hit),
    /// The private final check vetoed the field.
    Denied,
    /// The private rewrite or check failed.
    HookFailed,
}

impl fmt::Display for GuardError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::TooLarge => "field exceeds byte limit",
            Self::Rule(_) => "field matched a policy rule",
            Self::Code(_) => "field contains protected code",
            Self::Denied => "private hook denied field",
            Self::HookFailed => "private hook failed",
        })
    }
}
impl Error for GuardError {}

/// Rewrite one complete field and return only the bytes safe to release under
/// this policy. An unchanged field borrows the input. A replacement is owned.
///
/// The inclusive byte limit applies before the rewrite and again on return.
/// A hook controls its own intermediate allocations. Only the final bytes
/// are scanned, first with the policy, then the optional code index. The
/// private veto runs last. Stop on any error and never send the original
/// in place of a rejected field.
pub fn guard_field<'a>(
    policy: &Policy,
    code_index: Option<&CodeIndex>,
    max_bytes: usize,
    hook: &(impl RequestHook + ?Sized),
    input: &'a [u8],
) -> Result<Cow<'a, [u8]>, GuardError> {
    if input.len() > max_bytes {
        return Err(GuardError::TooLarge);
    }
    let field = match hook
        .rewrite(Protocol::Field, input)
        .map_err(|_| GuardError::HookFailed)?
    {
        Some(bytes) if bytes.len() > max_bytes => return Err(GuardError::TooLarge),
        Some(bytes) => Cow::Owned(bytes),
        None => Cow::Borrowed(input),
    };
    if let Some(hit) = policy.matcher.find(&field, 0) {
        return Err(GuardError::Rule(hit));
    }
    if let Some(index) = code_index {
        let mut scan = index.scan();
        scan.push(&field);
        if let Some(hit) = scan.finish() {
            return Err(GuardError::Code(hit));
        }
    }
    match hook.allow(Protocol::Field, &field) {
        Ok(true) => Ok(field),
        Ok(false) => Err(GuardError::Denied),
        Err(_) => Err(GuardError::HookFailed),
    }
}
