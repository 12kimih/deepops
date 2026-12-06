# NFS with mutual TLS: the two-node test

NFS here authenticates a client by its address (`sec=sys`): any machine that takes a
client's address can mount the exports as any user but root. RPC-with-TLS (RFC 9289)
with mutual TLS (`xprtsec=mtls`) makes a client prove a certificate instead, and encrypts
the traffic. Before any real export uses it, `playbooks/utilities/nfs-tls-test.yml`
tests it on two idle compute nodes with throwaway exports, and says pass or fail.

    ansible-playbook -K playbooks/utilities/nfs-tls-test.yml \
      -e hostlist=<server>,<client> -e nfs_tls_test_server=<server> \
      -e nfs_tls_test_client=<client>

hostlist keeps the run to the two nodes (the play's hosts are the compute nodes, every
one but the two left at once). Both nodes must be drained and empty; the server must not
be one of the cluster's NFS servers (`slurm-nfs`, `scratch-server`). Options: `-e
nfs_tls_test_mib=8192` (the size of each transfer), `-e nfs_tls_test_min_ratio=0.8` (the
throughput criterion), `-e nfs_tls_test_ca_host=<host>` (where the test CA lives; the
first `slurm-master` host by default).

## What it does

1. Installs `ktls-utils` (both) and `nfs-kernel-server` (the server) where missing.
2. Issues each node a certificate from a CA of the test's own (`roles/internal_ca`,
   `nfs-tls-test`; names: the host name and its cluster address; usages serverAuth and
   clientAuth), and publishes its expiry (`roles/tls_expiry`:
   `nfs_tls_test_tls_cert_not_after_seconds`, which `TlsCertificateExpiring` reads).
3. Configures tlshd with that certificate and lets it trust the test CA only (below).
4. Exports two directories to the client alone: one `xprtsec=mtls`, one plain.
5. Measures, then removes everything it added: mounts, exports, packages it installed,
   tlshd's configuration, the certificates, their expiry declaration and the test CA.

## The criteria (scripts/validation/nfs_tls_report.py)

| Criterion | Pass |
|---|---|
| mtls_mount | the client mounts the mtls export with its certificate; the mount holds `xprtsec=mtls` |
| plain_mount | the plain export mounts without TLS (the baseline) |
| refused_plain | the mtls export refuses a mount without TLS |
| refused_no_cert | the mtls export refuses TLS without a client certificate (`xprtsec=tls`) |
| tlshd_down | with the server's tlshd stopped, a new mount fails |
| tlshd_back | with tlshd started again, the mount works |
| expiry_published | both nodes publish the certificate's expiry and can read it |
| throughput | 8 GiB written and read with direct I/O over TLS reach at least 0.8 of the plain export's speed, both ways |

The run shows every measurement (MiB/s, the server's busy CPU share during each
transfer) and the verdict; the run history keeps them. The throughput ratio is the
site's to choose; the default is a proposal. Reads come from the server's memory, so the
figures are the network and the TLS, not the disks.

## tlshd on Ubuntu 24.04 (ktls-utils 0.9)

Facts from the 0.9 source (github.com/oracle/ktls-utils, tag ktls-utils-0.9, identical to
noble's 0.9-2build2):

- The configuration is /etc/tlshd.conf with `[authenticate.client]` and
  `[authenticate.server]`, each `x509.certificate` and `x509.private_key`
  (src/tlshd/config.c). Its man page names an `[authentication]` section the code does
  not read. Without the file tlshd exits at once ("Failed to load config file").
- The certificate and key may not be symlinks (`openat2` with `RESOLVE_NO_SYMLINKS`);
  only the first certificate of the file is sent (no chains before 0.11).
- 0.9 has no trust store setting (added in 0.10): both ends verify against the system's
  (`gnutls_certificate_set_x509_system_trust`), the file GnuTLS reads,
  /etc/ssl/certs/ca-certificates.crt. Every public CA in it would authenticate an NFS
  client. The test gives tlshd a view of that file holding the test CA alone, a systemd
  drop-in `BindReadOnlyPaths=<ca.crt>:/etc/ssl/certs/ca-certificates.crt`; the mtls
  mount passing proves the view (the test CA is in no system store).
- The client checks the server's certificate against the name in the mount (the host
  name here). Given an IP address, 0.9 checks the address's reverse lookup instead
  (netlink.c; reverted in 0.10), so the exports are mounted by name.
- The server requests a client certificate and checks its chain (server.c); the kernel
  grants an mtls export only to a session with an authenticated peer
  (fs/nfsd/export.c, XPT_PEER_AUTH).
- The kernel's NFS client never passes a key serial (fs/nfs/fs_context.c), so tlshd
  always takes the configured certificate, and sends it (client.c,
  tlshd_x509_retrieve_key_cb). A report that ktls-utils before 0.12 never sends the
  client certificate matches no upstream code or release (there is no 0.12).
- nfsd needs no switch: it offers TLS on TCP when a handshake agent listens
  (net/sunrpc/svcauth_unix.c). Without tlshd running, a new connection cannot set up
  TLS (net/handshake/netlink.c: no listener) and the mtls mount fails.
- Newer ktls-utils is in later Ubuntu releases only (1.3.0 in 26.04); noble-updates and
  noble-backports have none.

## Adopting it (after a pass)

Certificates for every host from one CA, renewed by a deploy within
`internal_ca_renew_days` of expiry (the `TlsCertificateExpiring` alert comes first);
tlshd on every host; exports `xprtsec=none:mtls` first, each node remounting with
`xprtsec=mtls` at its rolling reboot, then exports `xprtsec=mtls` only. A server tlshd
that is down stalls every reconnect, so tlshd's own state needs an alert before the
exports become mtls only.
