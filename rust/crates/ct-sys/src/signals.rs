//! A stop as a fact the program looks at, never a death in the middle of a write.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

use nix::poll::{PollTimeout, poll};
use signal_hook::consts::{SIGHUP, SIGINT, SIGTERM, SIGTSTP};

use crate::exits::Failure;
use crate::time::deadline;

/// The last signal that asked this process to end, 0 for none.
static STOP: LazyLock<Arc<AtomicUsize>> = LazyLock::new(Arc::default);
/// Ctrl-Z was pressed.
static PAUSE: LazyLock<Arc<AtomicBool>> = LazyLock::new(Arc::default);

fn catch(signal: i32) -> std::io::Result<()> {
    let number = usize::try_from(signal).unwrap_or(0);
    signal_hook::flag::register_usize(signal, Arc::clone(&STOP), number).map(|_| ())
}

/// From here on Ctrl-C is a fact [`check`] tells, and what waits for a child ends with it.
pub fn catch_interrupt() -> std::io::Result<()> {
    catch(SIGINT)
}

/// The same for SIGTERM, SIGHUP and Ctrl-Z: a view gives the terminal back before it goes.
pub fn catch_all() -> std::io::Result<()> {
    catch(SIGTERM)?;
    catch(SIGHUP)?;
    signal_hook::flag::register(SIGTSTP, Arc::clone(&PAUSE)).map(|_| ())
}

/// SIGTERM alone as such a fact: a daemon that a service manager stops leaves nothing half done.
pub fn catch_terminate() -> std::io::Result<()> {
    catch(SIGTERM)
}

/// Ends the work where a caught signal asked for it.
pub fn check() -> Result<(), Failure> {
    match u8::try_from(STOP.load(Ordering::Relaxed)) {
        Ok(0) | Err(_) => Ok(()),
        Ok(signal) => Err(Failure::Stopped { signal }),
    }
}

/// The signal that asked this process to end, and from here on none: what must still be undone
/// (a reservation, a scratch database) is done by programs that would else not even start.
pub fn take() -> Option<Failure> {
    let stopped = check().err();
    STOP.store(0, Ordering::Relaxed);
    stopped
}

/// Whether Ctrl-Z was pressed since the last call.
pub fn paused() -> bool {
    PAUSE.swap(false, Ordering::Relaxed)
}

/// Stops the process as Ctrl-Z does by default; returns once it is continued.
pub fn stop_here() -> std::io::Result<()> {
    signal_hook::low_level::emulate_default_handler(SIGTSTP)
}

/// Waits so long, or until a caught signal.
pub fn sleep(time: Duration) -> Result<(), Failure> {
    let until = deadline(time);
    loop {
        check()?;
        let left = until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Ok(());
        }
        // Nothing to watch: only the time and a signal end it, and either is looked at above.
        _ = poll(&mut [], milliseconds(left));
    }
}

/// A time as `poll` takes one: whole milliseconds, never cut to none.
pub fn milliseconds(time: Duration) -> PollTimeout {
    PollTimeout::from(u16::try_from(time.as_millis().saturating_add(1)).unwrap_or(u16::MAX))
}
