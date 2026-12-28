"""Ending a wide deploy after the playbook it is in (deploy.py --stop). Standard library
only.

Ctrl-C reaches the playbook under way as well and leaves its hosts half done; and a deploy
started from another terminal, or by a program, has none to press it in.

    with Listed(config) as deploy:  one deploy.py run of that config, listed while it runs
        deploy.enters(playbook)    the playbook it starts now
        deploy.asked()             who asked it to stop, or ""
    stop(config) -> ([line], [line])  asks each deploy of that config this account runs to stop,
                               saying which; then those of its other configs, which go on

A run is one file in the account's own directory beside its deploy locks (deploy_lock.LOCKS)
with its process, and a request to stop it one beside that, so nothing is ever signalled and
a file whose process is gone reaches no other. An account may deploy several clusters at
once, each from its own config: one's --stop ends none of another's.
"""

import getpass
import json
import os
import socket
import uuid

import deploy_lock
import deploy_runs


def place():
    return os.path.join(deploy_lock.LOCKS, "deploys")


class Listed:
    def __init__(self, config, say=print):
        self.path = os.path.join(place(), f"{uuid.uuid4()}.json")
        self.request = self.path.removesuffix(".json") + ".stop"
        self.content = {
            "host": socket.gethostname(), "process": deploy_runs.process(), "since": deploy_runs._now(),
            "config": os.path.realpath(config), "playbook": "",
        }  # fmt: skip
        self.say = say

    def __enter__(self):
        try:
            os.makedirs(place(), mode=0o700, exist_ok=True)
            deploy_runs._write(self.path, self.content)
        except OSError as e:
            self.say(f"deploy.py --stop cannot reach this deploy: {e}")
        return self

    def __exit__(self, *_):
        for path in (self.path, self.request):
            try:
                os.unlink(path)
            except OSError:
                pass

    def enters(self, playbook):
        self.content["playbook"] = playbook
        if os.path.exists(self.path):
            try:
                deploy_runs._write(self.path, self.content)
            except OSError:
                pass  # it names the playbook before

    def asked(self):
        try:
            with open(self.request) as f:
                return f.read().strip() or "deploy.py --stop"
        except OSError:
            return ""


def stop(config):
    """Ask every deploy of CONFIG this account runs to end after its playbook: a line for each,
    and a line for each of another config, which is asked nothing. One whose
    process is gone is taken off the list; one on another host (a home they share) is asked
    too, and whether it still runs is that host's to say."""
    said, others, here = [], [], socket.gethostname()
    try:
        names = sorted(n for n in os.listdir(place()) if n.endswith(".json"))
    except FileNotFoundError:
        return said, others
    for name in names:
        path = os.path.join(place(), name)
        try:
            with open(path) as f:
                note = json.load(f)
            host, process, playbook = note["host"], note["process"], note["playbook"]
        except (OSError, ValueError, KeyError, TypeError):
            continue  # it ended meanwhile
        if host == here and deploy_runs.process(process[1]) != process:
            os.unlink(path)
            continue
        where = f"pid {process[1]}" + (f" on {host}, if it still runs there" if host != here else "")
        if note.get("config") != os.path.realpath(config):
            others.append(f"the deploy of {note.get('config') or 'an unnamed config'} ({where}) goes on")
            continue
        with open(path.removesuffix(".json") + ".stop", "w") as f:
            f.write(f"deploy.py --stop, {getpass.getuser()}@{here}, {deploy_runs._now()[:16]}\n")
        after = f"after {playbook}" if playbook else "before its first playbook"
        said.append(
            f"the deploy of {note['since'][:16]} ({where}) ends {after}; the rest is named as not run"
        )
    return said, others
