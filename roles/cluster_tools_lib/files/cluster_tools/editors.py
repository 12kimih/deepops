"""editors: the servers an editor on somebody's own machine starts on this host, by the folder
it installs them in below the home.

    is_server(exe, home)   whether the program at EXE is an editor's server
    installed(exe, home)   whether it is the server or anything installed with it

The one table for every rule that spares them or judges them apart: the I/O rule
(cluster_tools.login_procs) ends what a person runs that holds a disk, never the server their
windows stand on; the leftovers' rule (cluster_tools.login_leftovers) gives a server and what
came with it a time of their own. Until 2026-12-26 each had a list, and the I/O rule's knew VS
Code's two alone: it ended the server of a Cursor, a Windsurf or a JetBrains IDE.

A program is known by the path its exe link gives, which it cannot change, and never by its
name. What the server starts (a terminal's shell, a search, a compiler) is its own program:
is_server() says no. Python 3.9 or newer, standard library only.
"""

import os
import re

# The one program of VS Code's server and of every editor built on it: bin/<commit>/node or
# cli/servers/<version>/server/node (microsoft/vscode, resources/server/bin/code-server-linux.sh
# starts "$ROOT/node").
_NODE = r"(.*/)?node"
# {the folder in the home: the path below it of the server's program (a pattern, whole)}, each
# with where it says so.
SERVERS = {
    # code.visualstudio.com/docs/remote/troubleshooting: "rm -rf $HOME/.vscode-server # Or
    # ~/.vscode-server-insiders".
    ".vscode-server": _NODE,
    ".vscode-server-insiders": _NODE,
    # VSCodium/vscodium, prepare_vscode.sh: serverDataFolderName.
    ".vscodium-server": _NODE,
    ".vscodium-server-insiders": _NODE,
    # forum.cursor.com/t/153480, Cursor's staff: "~/.cursor-server/bin/*/cursor-server"; closed
    # source, VS Code's layout.
    ".cursor-server": _NODE,
    # docs.windsurf.com/troubleshooting/windsurf-wsl-performance: "~/.devin-server", and
    # "~/.windsurf-server", its name before the editor's was changed.
    ".windsurf-server": _NODE,
    ".devin-server": _NODE,
    # jetbrains.com/help/idea, remote development: "~/.cache/JetBrains/RemoteDev/dist"; an IDE
    # is unpacked there whole and runs by its own launcher (JetBrains/intellij-community,
    # native/XPlatLauncher) or its own Java.
    ".cache/JetBrains/RemoteDev": r"dist/[^/]+/(bin/[^/]+|jbr/bin/java)",
    # zed.dev/docs/remote-development: "~/.zed_server/zed-remote-server-{CHANNEL}-{VERSION}".
    ".zed_server": r"zed-remote-server-[^/]+",
}


def _below(exe, home):
    """[(folder, EXE's path below it)] of the folders of SERVERS EXE is in: of HOME, by the
    text alone and the name its path ends in, as a home that a link leads to is under it too;
    of any home where HOME is None, one the host cannot tell. Nothing is read at HOME."""
    name = "" if home is None else os.path.basename(home.rstrip("/"))
    if not name and home is not None:
        return []
    found = []
    for folder in SERVERS:
        _, there, below = exe.partition(f"/{name}/{folder}/" if name else f"/{folder}/")
        if there:
            found.append((folder, below))
    return found


def installed(exe, home):
    return bool(_below(exe, home))


def is_server(exe, home):
    return any(re.fullmatch(SERVERS[folder], below) for folder, below in _below(exe, home))
