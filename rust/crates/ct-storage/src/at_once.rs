//! Looks that wait for a disk, several at a time.

use std::panic::resume_unwind;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::thread::{self, ScopedJoinHandle};

/// How many wait at once: enough that a slow disk answers many of them together, and few enough
/// that people's own work on it goes on.
const WORKERS: usize = 8;

/// What `look` gives for each of the items, in their order.
pub(crate) fn at_once<I: Sync, R: Send>(items: &[I], look: impl Fn(&I) -> R + Sync) -> Vec<R> {
    if items.len() < 2 {
        return items.iter().map(look).collect();
    }
    let next = AtomicUsize::new(0);
    let worker = || {
        let mut done = Vec::new();
        loop {
            // The number alone is shared: no other memory goes by it.
            let place = next.fetch_add(1, Ordering::Relaxed);
            match items.get(place) {
                Some(item) => done.push((place, look(item))),
                None => return done,
            }
        }
    };
    let mut done: Vec<(usize, R)> = thread::scope(|scope| {
        let count = WORKERS.min(items.len());
        let workers: Vec<_> = (0..count).map(|_| scope.spawn(worker)).collect();
        let joined = workers.into_iter().map(ScopedJoinHandle::join);
        joined
            .flat_map(|done| done.unwrap_or_else(|panic| resume_unwind(panic)))
            .collect()
    });
    done.sort_unstable_by_key(|&(place, _)| place);
    done.into_iter().map(|(_, found)| found).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_found_stands_in_the_order_asked_for() {
        // The first are the slowest: they end last.
        let slow_first = |&n: &u64| {
            thread::sleep(std::time::Duration::from_millis(20_u64.saturating_sub(n)));
            n * 2
        };
        let items: Vec<u64> = (0..40).collect();
        let doubled: Vec<u64> = (0..40).map(|n| n * 2).collect();
        assert_eq!(at_once(&items, slow_first), doubled);
        assert_eq!(at_once(&[], slow_first), [0; 0]);
    }
}
