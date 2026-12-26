//! A connection to a server that speaks something else than HTTP (mail), made private by TLS.

use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream, ToSocketAddrs as _};
use std::sync::Arc;
use std::time::Duration;

use rustls::pki_types::pem::PemObject as _;
use rustls::pki_types::{CertificateDer, ServerName};
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};

use crate::{Error, bundle, words};

/// Connects to a host, by each of its addresses in turn; the connection, each read and each write
/// wait so long.
pub fn connect(host: &str, port: u16, timeout: Duration) -> Result<TcpStream, Error> {
    let failed = |error: io::Error| Error {
        why: words(&ureq::Error::from(error), false),
        asked: false,
    };
    let mut last = io::Error::from(io::ErrorKind::NotFound);
    for address in (host, port).to_socket_addrs().map_err(failed)? {
        match TcpStream::connect_timeout(&address, timeout) {
            Ok(stream) => {
                let set = stream
                    .set_read_timeout(Some(timeout))
                    .and_then(|()| stream.set_write_timeout(Some(timeout)));
                return set.map(|()| stream).map_err(failed);
            }
            Err(error) => last = error,
        }
    }
    Err(failed(last))
}

/// A connection under TLS, its server known by a certificate the host trusts.
#[derive(Debug)]
pub struct Secure(StreamOwned<ClientConnection, TcpStream>);

impl Secure {
    /// Makes a connection private; the host is whom the certificate must name.
    pub fn over(stream: TcpStream, host: &str) -> io::Result<Self> {
        let mut roots = RootCertStore::empty();
        // A certificate of the bundle that cannot be read is one the host does not trust.
        roots.add_parsable_certificates(CertificateDer::pem_slice_iter(&bundle()).flatten());
        let provider = Arc::new(rustls::crypto::aws_lc_rs::default_provider());
        let config = ClientConfig::builder_with_provider(provider)
            .with_safe_default_protocol_versions()
            .map_err(io::Error::other)?
            .with_root_certificates(roots)
            .with_no_client_auth();
        let name = ServerName::try_from(host.to_owned()).map_err(io::Error::other)?;
        let client = ClientConnection::new(Arc::new(config), name).map_err(io::Error::other)?;
        let mut stream = StreamOwned::new(client, stream);
        while stream.conn.is_handshaking() {
            stream.conn.complete_io(&mut stream.sock)?;
        }
        Ok(Secure(stream))
    }

    /// This end's address.
    pub fn local_address(&self) -> Option<SocketAddr> {
        self.0.sock.local_addr().ok()
    }
}

impl Read for Secure {
    fn read(&mut self, into: &mut [u8]) -> io::Result<usize> {
        self.0.read(into)
    }
}

impl Write for Secure {
    fn write(&mut self, from: &[u8]) -> io::Result<usize> {
        self.0.write(from)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.0.flush()
    }
}
