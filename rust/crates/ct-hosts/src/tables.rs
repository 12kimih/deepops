//! Written by `tools/shared_tables.py` from the Python package's editors. Never edited by hand.

/// The folder below a home an editor installs its server in, and the path of the server's program there, a pattern.
pub const SERVERS: &[(&str, &str)] = &[
    (".vscode-server", "(.*/)?node"),
    (".vscode-server-insiders", "(.*/)?node"),
    (".vscodium-server", "(.*/)?node"),
    (".vscodium-server-insiders", "(.*/)?node"),
    (".cursor-server", "(.*/)?node"),
    (".windsurf-server", "(.*/)?node"),
    (".devin-server", "(.*/)?node"),
    (".cache/JetBrains/RemoteDev", "dist/[^/]+/(bin/[^/]+|jbr/bin/java)"),
    (".zed_server", "zed-remote-server-[^/]+"),
];
