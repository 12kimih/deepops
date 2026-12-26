//! What a signal ends. A process of its own: a caught signal is a fact of the whole process.

#[cfg(test)]
mod signals_end {
    use std::fs::File;
    use std::path::PathBuf;
    use std::time::{Duration, Instant};

    use ct_sys::exits::Failure;
    use ct_sys::proc::{Call, Error};
    use ct_sys::{files, signals};
    use nix::sys::signal::{Signal, raise};

    /// Runs the work in a thread of its own and raises SIGINT here meanwhile, so that it is this
    /// thread's, not that of the one that waits; what the work gave, and how long it took.
    fn interrupted<T: Send>(work: impl FnOnce() -> T + Send) -> (T, Duration) {
        signals::catch_interrupt().unwrap();
        let began = Instant::now();
        let done = std::thread::scope(|scope| {
            let working = scope.spawn(work);
            std::thread::sleep(Duration::from_millis(100));
            raise(Signal::SIGINT).unwrap();
            working.join().unwrap()
        });
        signals::take();
        (done, began.elapsed())
    }

    #[test]
    fn a_signal_given_to_another_thread_ends_every_wait() {
        let slow = || Call::new(["sleep", "30"], Duration::from_secs(20)).run();
        let (ended, took) = interrupted(slow);
        assert!(matches!(ended, Err(Error::Stopped)), "{ended:?}");
        assert!(took < Duration::from_secs(5), "{took:?}");

        let place: PathBuf =
            std::env::temp_dir().join(format!("ct-sys-lock-{}", std::process::id()));
        let (held, asked) = (File::create(&place).unwrap(), File::open(&place).unwrap());
        held.lock().unwrap();
        let (ended, took) = interrupted(|| files::lock(&asked, &place, Duration::from_secs(20)));
        std::fs::remove_file(&place).unwrap();
        assert!(
            matches!(ended, Err(Failure::Stopped { signal: 2 })),
            "{ended:?}"
        );
        assert!(took < Duration::from_secs(5), "{took:?}");
    }
}
