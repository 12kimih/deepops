"""A package repository on 127.0.0.1:8099 whose transfers fail.

breaking_repo.py build DIR     make the packages (rpm or deb, as the host's family) and
                               their index in DIR/repo, and DIR/upgraded.old, version 1
                               of the package the repository has at version 2
breaking_repo.py serve DIR     serve DIR/repo. DIR/mode says how a package goes out:
                               a number N, its first N requests end after 20 KB; "slow",
                               1 KB a second. Each request is a line of DIR/requests.
"""

import hashlib
import http.server
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

SPEC = """Name: {name}
Version: {version}
Release: 1
Summary: {name}
License: none
BuildArch: noarch
%define _binary_payload w0.gzdio
%description
{name}
%install
install -D {blob} %{{buildroot}}/opt/{name}/blob
%files
/opt/{name}/blob
"""
CONTROL = "Package: {name}\nVersion: {version}\nArchitecture: all\nMaintainer: test <test@localhost>\nDescription: {name}\n"
PACKAGES = (("installed", 1), ("upgraded", 1), ("upgraded", 2), ("crawling", 1))


def rpm(work, name, version):
    spec = work / f"{name}.spec"
    spec.write_text(SPEC.format(name=name, version=version, blob=work / "blob"))
    subprocess.run(["rpmbuild", "-bb", "--quiet", "--define", f"_rpmdir {work}/rpms", str(spec)], check=True)
    return work / "rpms" / "noarch" / f"{name}-{version}-1.noarch.rpm"


def deb(work, name, version):
    tree = work / f"{name}-{version}"
    (tree / "DEBIAN").mkdir(parents=True)
    (tree / "DEBIAN" / "control").write_text(CONTROL.format(name=name, version=version))
    (tree / "opt" / name).mkdir(parents=True)
    shutil.copy(work / "blob", tree / "opt" / name)
    subprocess.run(["dpkg-deb", "-Znone", "--build", str(tree), f"{tree}.deb"], check=True)
    return Path(f"{tree}.deb")


def build(top):
    work, repo = top / "work", top / "repo"
    work.mkdir(parents=True)
    repo.mkdir()
    (work / "blob").write_bytes(os.urandom(1 << 20))
    make = rpm if shutil.which("rpmbuild") else deb
    index = []
    for name, version in PACKAGES:
        made = make(work, name, version)
        if (name, version) == ("upgraded", 1):
            shutil.copy(made, top / "upgraded.old")
            continue
        shutil.copy(made, repo)
        data = made.read_bytes()
        index.append(
            CONTROL.format(name=name, version=version)
            + f"Filename: ./{made.name}\nSize: {len(data)}\nSHA256: {hashlib.sha256(data).hexdigest()}\n"
        )
    if make is rpm:
        subprocess.run(["createrepo_c", "-q", str(repo)], check=True)
    else:
        (repo / "Packages").write_text("\n".join(index))


def serve(top):
    asked, lock = {}, threading.Lock()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            path = top / "repo" / self.path.lstrip("/")
            if path.suffix not in (".rpm", ".deb") or not path.is_file():
                super().do_GET()
                return
            with lock:
                asked[path.name] = asked.get(path.name, 0) + 1
                nth = asked[path.name]
                with open(top / "requests", "a") as log:
                    log.write(f"{path.name}\n")
            mode, data = (top / "mode").read_text().strip(), path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.close_connection = True
            try:
                if mode == "slow":
                    for at in range(0, len(data), 1000):
                        self.wfile.write(data[at : at + 1000])
                        time.sleep(0.8)
                else:
                    self.wfile.write(data if nth > int(mode) else data[:20000])
            except OSError:  # the client gave up
                pass

        def log_message(self, *args):
            pass

    os.chdir(top / "repo")
    http.server.ThreadingHTTPServer(("127.0.0.1", 8099), Handler).serve_forever()


if __name__ == "__main__":
    {"build": build, "serve": serve}[sys.argv[1]](Path(sys.argv[2]))
