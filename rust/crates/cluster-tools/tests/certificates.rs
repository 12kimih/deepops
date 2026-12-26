//! Which server certificates our programs take, of those a host trusts.
//!
//! OpenSSL takes all four of these. rustls refuses two, so a site looks at its own https
//! addresses before a program that asks one of them is switched to this binary.

#[cfg(test)]
mod certificates {
    use std::fs;
    use std::io::{BufRead as _, BufReader, Read as _};
    use std::path::{Path, PathBuf};
    use std::process::{Child, Command, Stdio};

    #[expect(
        clippy::disallowed_methods,
        reason = "a test's helpers end with it and are waited for"
    )]
    fn command(program: &str) -> Command {
        Command::new(program)
    }

    /// A directory of the test's own, gone with it.
    struct Place(PathBuf);

    impl Drop for Place {
        fn drop(&mut self) {
            drop(fs::remove_dir_all(&self.0));
        }
    }

    /// Makes NAME.pem and NAME.key in a directory.
    fn certificate(place: &Path, name: &str, more: &[&str]) {
        let made = command("openssl")
            .args([
                "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            ])
            .args([
                "-keyout",
                &format!("{name}.key"),
                "-out",
                &format!("{name}.pem"),
            ])
            .args(more)
            .current_dir(place)
            .output()
            .unwrap();
        assert!(
            made.status.success(),
            "{}",
            String::from_utf8_lossy(&made.stderr)
        );
    }

    /// A server that shows a certificate, and its port.
    fn server(place: &Path, name: &str) -> (Child, String) {
        let mut server = command("openssl")
            .args(["s_server", "-www", "-accept", "127.0.0.1:0"])
            .args([
                "-cert",
                &format!("{name}.pem"),
                "-key",
                &format!("{name}.key"),
            ])
            .current_dir(place)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let mut said = BufReader::new(server.stdout.take().unwrap());
        let mut line = String::new();
        while !line.starts_with("ACCEPT") {
            line.clear();
            assert_ne!(said.read_line(&mut line).unwrap(), 0, "the server ended");
        }
        // Its output stays open: it says a word for each connection.
        std::thread::spawn(move || drop(said.read_to_string(&mut String::new())));
        (server, line.trim().rsplit(':').next().unwrap().to_owned())
    }

    /// What `pin_watch` says of a server with this certificate where the host trusts that one.
    fn asked(place: &Path, name: &str, trusted: &str) -> String {
        let (mut server, port) = server(place, name);
        let declared = place.join(format!("declared-{name}"));
        fs::create_dir(&declared).unwrap();
        let pin = format!(
            r#"{{"url": "https://localhost:{port}/", "sha256": "{}"}}"#,
            "0".repeat(64)
        );
        #[expect(clippy::disallowed_methods, reason = "a file only this test reads")]
        fs::write(declared.join("rules.json"), pin).unwrap();
        let done = command(env!("CARGO_BIN_EXE_cluster-tools"))
            .arg("pin_watch")
            .args([&declared, &place.join("pins.prom")])
            .env("SSL_CERT_FILE", place.join(trusted))
            .env("no_proxy", "localhost")
            .output()
            .unwrap();
        server.kill().unwrap();
        server.wait().unwrap();
        assert!(done.status.success());
        String::from_utf8_lossy(&done.stderr).into_owned()
    }

    #[test]
    fn a_site_looks_for_two_kinds_of_certificate_before_the_switch() {
        let place =
            Place(std::env::temp_dir().join(format!("certificates-{}", std::process::id())));
        fs::create_dir(&place.0).unwrap();
        let make = |name: &str, more: &[&str]| certificate(&place.0, name, more);
        let host = ["-subj", "/CN=localhost"];
        let named = ["-addext", "subjectAltName=DNS:localhost"];
        let leaf = ["-addext", "basicConstraints=critical,CA:FALSE"];
        let issued = ["-CA", "issuer.pem", "-CAkey", "issuer.key"];
        make("issuer", &["-subj", "/CN=issuer"]);
        make("signed", &[&host[..], &named, &leaf, &issued].concat());
        make("own", &[&host[..], &named, &leaf].concat());
        // What openssl makes by default: a certificate that may sign others.
        make("own-issuer", &[&host[..], &named].concat());
        make("name-alone", &[&host[..], &leaf, &issued].concat());

        assert_eq!(asked(&place.0, "signed", "issuer.pem"), "");
        assert_eq!(asked(&place.0, "own", "own.pem"), "");
        let refused = asked(&place.0, "own-issuer", "own-issuer.pem");
        assert!(refused.contains("CaUsedAsEndEntity"), "{refused}");
        let refused = asked(&place.0, "name-alone", "issuer.pem");
        assert!(refused.contains("subjectAltName"), "{refused}");
    }
}
