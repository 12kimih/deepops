//! What a view leaves of a terminal when the program panics.

#[cfg(test)]
mod a_panic {
    use std::env;
    use std::fs::File;
    use std::io::{ErrorKind, Read as _};
    use std::process::{Command, Stdio};

    use ct_term::live::Live;
    use rustix::fs::{Mode, OFlags, open};
    use rustix::pty::{OpenptFlags, grantpt, openpt, ptsname, unlockpt};
    use rustix::termios::{LocalModes, tcgetattr};

    /// Set in the program that panics: this test, run again on a terminal of its own.
    const INSIDE: &str = "CT_TERM_PANICS";

    #[test]
    fn gives_the_terminal_back_before_it_says_why() {
        if env::var_os(INSIDE).is_some() {
            let _view = Live::start().unwrap();
            panic!("the reason");
        }
        let master = openpt(OpenptFlags::RDWR | OpenptFlags::NOCTTY).unwrap();
        grantpt(&master).unwrap();
        unlockpt(&master).unwrap();
        let name = ptsname(&master, Vec::new()).unwrap();
        let flags = OFlags::RDWR | OFlags::NOCTTY;
        let terminal = File::from(open(&*name, flags, Mode::empty()).unwrap());
        let before = tcgetattr(&terminal).unwrap().local_modes;

        let end = || Stdio::from(terminal.try_clone().unwrap());
        #[expect(
            clippy::disallowed_methods,
            reason = "a test's own program, waited for"
        )]
        let mut program = Command::new(env::current_exe().unwrap());
        program.args([
            "--exact",
            "--nocapture",
            "a_panic::gives_the_terminal_back_before_it_says_why",
        ]);
        program
            .env(INSIDE, "1")
            .stdin(end())
            .stdout(end())
            .stderr(end());
        assert!(!program.status().unwrap().success());
        drop(program);

        let after = tcgetattr(&terminal).unwrap().local_modes;
        assert_eq!(after, before);
        assert!(after.contains(LocalModes::ECHO | LocalModes::ICANON));
        drop(terminal);
        let mut said = Vec::new();
        // A terminal whose other end is closed reads as an error, after all that was said.
        let read = File::from(master).read_to_end(&mut said);
        assert!(read.is_ok() || read.is_err_and(|error| error.kind() != ErrorKind::NotFound));
        let said = String::from_utf8_lossy(&said).into_owned();
        let (left, why) = (said.find("\x1b[?1049l"), said.find("the reason"));
        assert!(left.is_some() && left < why, "{said:?}");
    }
}
