// Injection discovery and parsing are synchronous but the walk's helper
// signatures don't carry its cancel token. Share this call's token.
use std::time::Instant;
#[path = "../upstream/src/cancel.rs"]
mod upstream;

thread_local! {
    static DOCUMENT: std::cell::RefCell<CancelToken> = std::cell::RefCell::new(CancelToken::default());
}

#[derive(Debug, Clone)]
pub(crate) struct CancelToken {
    inner: upstream::CancelToken,
    pub deadline: Instant,
}

impl Default for CancelToken {
    fn default() -> Self {
        Self {
            inner: upstream::CancelToken::default(),
            deadline: Instant::now() + crate::BUDGET,
        }
    }
}
impl CancelToken {
    pub fn with_document<T>(work: impl FnOnce(&Self) -> T) -> T {
        DOCUMENT.with_borrow(work)
    }
    pub fn begin() -> Self {
        DOCUMENT.with_borrow_mut(|token| {
            if token.inner.is_cancelled() {
                token.inner = upstream::CancelToken::default();
            }
            token.deadline = Instant::now() + crate::BUDGET;
            token.clone()
        })
    }
    pub fn already_cancelled() -> Self {
        Self {
            inner: upstream::CancelToken::already_cancelled(),
            ..Self::default()
        }
    }
    pub fn cancel(&self) {
        self.inner.cancel()
    }
    pub fn is_cancelled(&self) -> bool {
        crate::preferences::failed() || Instant::now() >= self.deadline || self.inner.is_cancelled()
    }
}

pub(crate) fn is_cancelled(token: Option<&CancelToken>) -> bool {
    token.is_some_and(CancelToken::is_cancelled)
}
pub(crate) fn is_cancelled_periodically(token: Option<&CancelToken>, count: &mut usize) -> bool {
    *count = count.wrapping_add(1);
    count.is_multiple_of(64) && is_cancelled(token)
}
