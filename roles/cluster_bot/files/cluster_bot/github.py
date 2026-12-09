"""GitHub, as the cluster bot's GitHub App: pull requests on one repository through the
REST API, standard library only.

    app = App(app_id, installation_id, key_file)        # the App's private key (PEM)
    repo = Repo(app, "org/example-cluster-config")
    text, sha = repo.read("people.yml", "main")
    url = repo.propose("main", "join/alice-3f9a1c", {"people.yml": (new_text, sha)}, title, body)

The App's JWT (RS256) is signed with the system's openssl, so no crypto library is
installed; installation tokens last an hour and are renewed before they end. Every
change is a branch and a pull request: the bot never writes the base branch.
"""

import base64
import calendar
import http.client
import json
import subprocess
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
TIMEOUT = 30


class Error(RuntimeError):
    """GitHub refused or could not be reached; str() says which call and why."""


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class App:
    def __init__(self, app_id, installation_id, key_file):
        self.app_id, self.installation_id, self.key_file = str(app_id), str(installation_id), key_file
        self._token, self._expires = "", 0

    def jwt(self, now=None):
        now = int(time.time() if now is None else now)
        head = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        body = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": self.app_id}).encode())
        signing = f"{head}.{body}".encode()
        done = subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key_file], input=signing,
                              capture_output=True, timeout=TIMEOUT, check=False)  # fmt: skip
        if done.returncode != 0:
            raise Error(f"signing the App token failed: {done.stderr.decode(errors='replace').strip()}")
        return f"{head}.{body}.{_b64url(done.stdout)}"

    def token(self):
        if time.time() < self._expires - 300:
            return self._token
        got = call("POST", f"/app/installations/{self.installation_id}/access_tokens", bearer=self.jwt())
        self._token = got["token"]
        self._expires = calendar.timegm(time.strptime(got["expires_at"], "%Y-%m-%dT%H:%M:%SZ"))
        return self._token


def call(method, path, bearer, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {bearer}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cluster-bot"})  # fmt: skip
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        with e:  # the error is the response: closed once read
            why = e.read().decode(errors="replace")[:300]
        raise Error(f"GitHub {method} {path}: {e.code} {why}") from None
    except (OSError, http.client.HTTPException) as e:  # an answer cut short too
        raise Error(f"GitHub {method} {path}: {e or type(e).__name__}") from None
    try:
        return json.loads(body) if body else {}
    except ValueError:
        raise Error(f"GitHub {method} {path}: an answer that is not JSON: {body[:120]!r}") from None


# The reads whose commit a proposal may still branch from: a bot that reads a file every
# round keeps no more than these.
READS_KEPT = 64


class Repo:
    def __init__(self, app, name):
        self.app, self.name = app, name
        self._read_at = {}  # (path, blob sha) -> the commit it was read at, oldest first

    def _call(self, method, path, payload=None):
        return call(method, f"/repos/{self.name}{path}", self.app.token(), payload)

    def read(self, path, ref):
        """(text, blob sha) of PATH at the commit the branch REF is at now. The commit is
        kept: a change proposed from this read branches from it (propose)."""
        commit = self._call("GET", f"/git/ref/heads/{ref}")["object"]["sha"]
        got = self._call("GET", f"/contents/{path}?ref={commit}")
        self._read_at.pop((path, got["sha"]), None)
        self._read_at[(path, got["sha"])] = commit
        while len(self._read_at) > READS_KEPT:
            self._read_at.pop(next(iter(self._read_at)))
        return base64.b64decode(got["content"]).decode(), got["sha"]

    def propose(self, base, branch, files, title, body):
        """Branch BRANCH from the commit FILES {path: (text, the sha it was read at)} were
        read at (read; the head of BASE for files read otherwise), commit them and open a
        pull request; returns its URL. The edit is then made against what it was read
        from: a base that moved since shows in the pull request, never as a refused
        commit. A failure once the branch exists deletes it, so no proposal leaves one
        behind (a branch left by a failed one refused every later one of its name, 422)."""
        wanted = {(path, sha) for path, (_text, sha) in files.items()}
        start = next((c for key, c in reversed(list(self._read_at.items())) if key in wanted), None)
        if start is None:
            start = self._call("GET", f"/git/ref/heads/{base}")["object"]["sha"]
        self._call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": start})
        try:
            for path, (text, sha) in files.items():
                self._call("PUT", f"/contents/{path}", {"message": title, "branch": branch, "sha": sha,
                                                        "content": base64.b64encode(text.encode()).decode()})  # fmt: skip
            return self._call("POST", "/pulls", {"title": title, "head": branch, "base": base, "body": body})[
                "html_url"
            ]
        except Error:
            try:
                self._call("DELETE", f"/git/refs/heads/{branch}")
            except Error:
                pass  # the proposal's own failure is the one to report
            raise
