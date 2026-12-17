"""ara_default: ARA's recorder (the ara package's own callback, its options and
behaviour unchanged), with every name and path it sends kept within the server's limit
and without the results that say a task was skipped.

ARA's server stores a playbook's path, a file's path and a play's or task's name in
255 characters and refuses a longer one (400). For an ad-hoc command the path is
"Ad-Hoc: <module>: <arguments>", so any command of more than about 240 characters went
unrecorded, with a warning for every callback after it (a disk inventory, 2026-11-22:
"Failed to post on /api/v1/playbooks", then 'id', 'labels' and 'unhashable list'). ARA
1.8.0 shortens host names and labels itself, not these. The whole command stays in the
record's arguments (module_args), so a shortened path loses nothing.

A skipped result says nothing was done, and nearly half of all results said so (57,000 of
121,000 of one day's deploys, 2026-12-17), each sent while the run waited for the answer.
They are not sent, and a task's own record is made with its first result that is not one:
a task every host skipped leaves none. How many tasks a host skipped stays in the
playbook's summary of it.

ansible.cfg loads this file (callback_plugins = ./plugins/callback) in place of the
package's directory; ARA must be installed where Ansible runs (.venv, .venv-kubespray).
"""

from __future__ import annotations

from ara.plugins.callback.ara_default import DOCUMENTATION  # noqa: F401  # the loader reads it here
from ara.plugins.callback.ara_default import CallbackModule as AraCallbackModule

import contextlib
import datetime
import functools
import os
import socket
import sys

import requests
import urllib3
from ansible.utils.display import Display
from ara.clients import utils as client_utils
from ara.clients.http import AraHttpClient

# The probe and the note, shared with the doctor (scripts/deepops/ara_server.py); realpath:
# the file may be linked into another callback directory (tests do that).
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "scripts", "deepops")
)
from ara_server import RECORDER_TIMEOUT, offline_note, serves_this_run, socket_path, unusable  # noqa: E402

# ara.api.models: CharField(max_length=255) for Playbook.path, File.path, Play.name, Task.name
LIMIT = 255
BOUNDED = ("path", "name")


def bounded(value):
    """A name or path as the server stores it: the server (a REST framework CharField)
    strips surrounding blanks before it checks the length, so a cut that ends on a
    blank is stripped too. A file is found again by this value: one that differed by a
    trailing blank was created twice (500) and the run's tasks went unrecorded."""
    return value.strip()[:LIMIT].rstrip() if isinstance(value, str) else value


class BoundedClient:
    """ARA's API client, with each name and path it posts or patches bounded, and each task
    posted as started when it was (STARTED, {task uuid: time}): its record is made later."""

    def __init__(self, client, started):
        self._client = client
        self._started = started

    def _send(self, method, endpoint, **payload):
        if payload.get("uuid") in self._started:
            payload["started"] = self._started[payload["uuid"]]
        return getattr(self._client, method)(
            endpoint, **{k: bounded(v) if k in BOUNDED else v for k, v in payload.items()}
        )

    def post(self, endpoint, **payload):
        return self._send("post", endpoint, **payload)

    def patch(self, endpoint, **payload):
        return self._send("patch", endpoint, **payload)

    def put(self, endpoint, **payload):
        return self._send("put", endpoint, **payload)

    def __getattr__(self, name):
        return getattr(self._client, name)


class _UnixConnection(urllib3.connection.HTTPConnection):
    """An HTTP connection over the unix socket PATH (the host name is only a header)."""

    def __init__(self, path, **kwargs):
        super().__init__("localhost", **kwargs)
        self._path = path

    def _new_conn(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else None
        sock.settimeout(timeout)
        sock.connect(self._path)
        return sock


class _UnixPool(urllib3.connectionpool.HTTPConnectionPool):
    def __init__(self, path, **kwargs):
        super().__init__("localhost", **kwargs)
        self._path = path

    def _new_conn(self):
        return _UnixConnection(self._path, timeout=self.timeout.connect_timeout)


class UnixAdapter(requests.adapters.HTTPAdapter):
    """Every request of a session to one unix socket."""

    def __init__(self, path):
        super().__init__()
        self._pool = _UnixPool(path)

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        return self._pool

    def get_connection(self, url, proxies=None):
        return self._pool

    def request_url(self, request, proxies):
        return request.path_url

    def close(self):
        self._pool.close()
        super().close()


def displayed():
    """{"warnings": [...], "deprecations": [...]}: what this process's display showed,
    each once, as the terminal showed it."""
    display = Display()
    return {"warnings": sorted(display._warns), "deprecations": sorted(display._deprecations)}


def since(before, now):
    """Of NOW ({kind: [messages]}), the messages not in BEFORE (None: all of them)."""
    before = before or {}
    return {
        kind: [m for m in messages if m not in set(before.get(kind, ()))] for kind, messages in now.items()
    }


def unix_client(path, timeout):
    """ARA's HTTP client, its every request sent over the unix socket PATH and never
    through a proxy from the environment (a site's http_proxy), waiting TIMEOUT seconds
    for an answer."""
    client = AraHttpClient(endpoint="http://localhost", timeout=timeout)
    session = client.client.http
    session.trust_env = False
    session.mount("http://localhost", UnixAdapter(path))
    return client


def client_for_this_run(made, client="offline", timeout=30, **options):
    """The client ARA's callback records with, MADE (its own get_client) deciding the rest.

    ARA's offline client starts its database layer for every request, about 4 s a task;
    its API server (roles/ara_server) does not. When nothing chose a client (offline is
    ARA's default), the run's database is the one the server serves, and the running
    person's own server answers on its socket (scripts/deepops/ara_server.py), the run
    records through it; otherwise offline. Decided before ARA makes the offline client,
    which migrates the database the server has open and prints Django's report of it to
    the standard output (2026-12-07: in the redirected output of an ad-hoc command);
    where it is used, the report goes to the standard error."""
    if client == "offline" and serves_this_run():
        why = unusable()
        if not why:
            # Never shorter than the server's worker (ara_server.RECORDER_TIMEOUT); a longer
            # api_timeout someone set is kept.
            return unix_client(socket_path(), max(timeout, RECORDER_TIMEOUT))
        Display().display(offline_note(why))
    with contextlib.redirect_stdout(sys.stderr):
        return made(client=client, timeout=timeout, **options)


class PlaybookStats:
    """Ansible's stats of a command (summed over its playbooks) as one playbook's: each
    host's counts less BEFORE ({host: counts} of the playbooks before it)."""

    def __init__(self, stats, before):
        self._stats = stats
        self._before = before
        self.processed = {h: 1 for h in stats.processed if self._own(h) or h not in before}

    def totals(self):
        return {h: self._stats.summarize(h) for h in self._stats.processed}

    def _own(self, host):
        return self.summarize(host) != dict.fromkeys(self._stats.summarize(host), 0)

    def summarize(self, host):
        before = self._before.get(host, {})
        return {
            k: v - before.get(k, 0) if isinstance(v, int) else v
            for k, v in self._stats.summarize(host).items()
        }

    def __getattr__(self, name):
        return getattr(self._stats, name)


class CallbackModule(AraCallbackModule):
    def set_options(self, task_keys=None, var_options=None, direct=None):
        made = client_utils.get_client
        client_utils.get_client = functools.partial(client_for_this_run, made)
        try:
            super().set_options(task_keys=task_keys, var_options=var_options, direct=direct)
        finally:
            client_utils.get_client = made
        if self.client is not None:
            self._started = {}
            self.client = BoundedClient(self.client, self._started)

    # Ansible's own warnings and deprecations (a reserved variable name, the inventory, an
    # interpreter, a notice no task result carries) reach the terminal only: ARA records
    # just those a result carries, on its task. The run's display keeps each it showed
    # (ansible-core 2.19 and newer, deduplicated), so they are recorded with the playbook,
    # as the records "warnings" and "deprecations", and the playbook is labelled
    # "warnings" so a list finds it (2026-11-25: a run's warning was seen on screen only).
    # Only those shown while this playbook ran: the display is the process's, and with
    # several playbooks in one command each later one took every earlier one's warnings
    # and label too (ARA 447-451, 2026-11-29).
    #
    # ARA (1.8.0) keeps the hosts and files it created for a run's first playbook in caches
    # it never empties, so with several playbooks in one command each later one's results
    # named the first one's hosts: the later playbooks listed no host, and their summary
    # (changed, failed per host) overwrote the first one's (ARA 594-597, 2026-12-03). Each
    # playbook starts with them empty; tasks are cached by their own uuid. Ansible's
    # stats are the command's, summed over its playbooks: each records its own share.
    def v2_playbook_on_start(self, playbook):
        self._shown_before = displayed()
        self.host_cache.clear()
        self.file_cache.clear()
        self._waiting = {}
        self._started.clear()
        super().v2_playbook_on_start(playbook)

    # A task is recorded with its first result worth recording. ARA's own start of one ends
    # the one before it, and what it would send of this one waits here, by the task's uuid.
    def v2_playbook_on_task_start(self, task, is_conditional, handler=False):
        self._end_task()
        uuid = str(task._uuid)[:36]
        if uuid not in self.task_cache:
            self._waiting[uuid] = handler
            self._started[uuid] = datetime.datetime.now(datetime.timezone.utc).isoformat()

    def _recorded(self, task):
        uuid = str(task._uuid)[:36]
        if uuid in self._waiting:
            path, _, line = (task.get_path() or "").rpartition(":")
            source = self._get_or_create_file(path or self.playbook["path"])
            self._get_or_create_task(task, source["id"], int(line) if path else 1, self._waiting.pop(uuid))
        return self.task_cache[uuid]

    def v2_runner_on_skipped(self, result, **kwargs):
        pass

    def v2_runner_on_ok(self, result, **kwargs):
        self._recorded(result._task)
        super().v2_runner_on_ok(result, **kwargs)

    def v2_runner_on_failed(self, result, **kwargs):
        self._recorded(result._task)
        super().v2_runner_on_failed(result, **kwargs)

    def v2_runner_on_unreachable(self, result, **kwargs):
        self._recorded(result._task)
        super().v2_runner_on_unreachable(result, **kwargs)

    def v2_playbook_on_stats(self, stats):
        stats = PlaybookStats(stats, getattr(self, "_summed", {}))
        self._summed = stats.totals()
        if self.client is not None and self.playbook is not None:
            shown = since(getattr(self, "_shown_before", None), displayed())
            for key, messages in shown.items():
                if messages:
                    self.client.post(
                        "/api/v1/records", playbook=self.playbook["id"], key=key, value=messages, type="list"
                    )
            if any(shown.values()):
                self._set_playbook_labels([label["name"] for label in self.playbook["labels"]] + ["warnings"])
        super().v2_playbook_on_stats(stats)

    # A file is found again by the path the server holds (the playbook's, for an ad-hoc
    # command's tasks): the cache is keyed the same way, or the file is read from disk.
    def _get_or_create_file(self, path, content=None):
        return super()._get_or_create_file(bounded(path), content)
