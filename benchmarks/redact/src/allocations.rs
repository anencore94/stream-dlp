//! Single-thread benchmark only. Count requested bytes including reallocations.
use std::alloc::{GlobalAlloc, Layout, System};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
static CALLS: AtomicUsize = AtomicUsize::new(0);
static BYTES: AtomicUsize = AtomicUsize::new(0);
struct Count;
#[global_allocator]
static ALLOCATOR: Count = Count;

// SAFETY: Every pointer and layout is forwarded unchanged to System. The
// counters neither allocate nor panic, including during allocator calls.
unsafe impl GlobalAlloc for Count {
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        CALLS.fetch_add(1, Relaxed);
        BYTES.fetch_add(l.size(), Relaxed);
        unsafe { System.alloc(l) }
    }
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        unsafe { System.dealloc(p, l) }
    }
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        CALLS.fetch_add(1, Relaxed);
        BYTES.fetch_add(n, Relaxed);
        unsafe { System.realloc(p, l, n) }
    }
}
pub fn measure<T>(f: impl FnOnce() -> T) -> (T, usize, usize) {
    let start = (CALLS.load(Relaxed), BYTES.load(Relaxed));
    let value = f();
    (
        value,
        CALLS.load(Relaxed) - start.0,
        BYTES.load(Relaxed) - start.1,
    )
}
