"""A role's variables are put together once, not for every host of every task: apply() for this
process.

ansible-core works out a host's variables anew for each task (VariableManager.get_vars). Of 138 s
of a playbook that changed nothing on 32 hosts, half of the controller's own work was that
(2026-12-28), and most of it three things that never differ:

- a role's defaults and vars with those of every role it stands on (Role.get_default_vars,
  Role.get_vars), collected through its dependencies at each call, some 2,300,000 times. They
  are fixed once a role is loaded: kept, by the chain of roles it was reached through. What a
  role is made of is looked at each time, so nothing is kept of one that is still being loaded;
- `vars`, a second copy of all of a host's variables with a mark of deprecation on each, 620 of them
  for each host and task. Nothing of ours reads it (config_lint.reads_vars, asked of the repository by
  tests/kept-variables and of a site's config by config_lint.py) and ansible-core 2.24 drops it: it is empty;
- the host's facts, copied through and through each time so that nobody changes the cache's own. The copy
  is made once for what the cache holds (Facts, which plugins/cache/inventory_facts.py makes anew
  whenever a host's facts are set), and whoever asks gets a mapping of its own over it.

It holds for one text of ansible-core's functions alone: READ gives each function it stands on by
the digest of its source, as it was read. Any other version, or a patched one, works out its variables by
itself, and says so in one line. Whoever moves the pin reads these functions again, then the
digests here (tests/kept-variables names what moved).

DEEPOPS_KEPT_VARIABLES, for one run:
    off       ansible-core's own way
    compare   both ways for every host of every task; the run stops at the first variable that
              differs, naming it and the task, never its value, and says at its end how many
              answers it compared. Twice the work, for a preview.

plugins/cache/inventory_facts.py applies it, as uncopied_constants.py.
"""

import atexit
import functools
import hashlib
import inspect
import operator
import os
import sys

SWITCH = "DEEPOPS_KEPT_VARIABLES"
VERSION = "2.22.1"
# {function of ansible-core: the first 16 characters of its source's SHA-256}, as read for this.
READ = {
    "Role.get_default_vars": "f210b8ff32c391ce",
    "Role.get_vars": "f927b76f674b99e8",
    "Role.get_inherited_vars": "c652f5a0df119380",
    "Role.get_role_params": "0f4ee0cc1ce8fdda",
    "Role.get_all_dependencies": "b4e5549a00258ba5",
    "Role.get_direct_dependencies": "c668b4b590989407",
    "Role.add_parent": "267533b54a54c802",
    "Role._load_role_data": "5af3ab291f9372a9",
    "Role._load_dependencies": "6a776b0a3d59d7eb",
    "Role.__eq__": "b2d9e3e4b7020f24",
    "VariableManager.get_vars": "1ec644c7f547f64c",
    "VariableManager.set_host_facts": "55cff7a2aa87024f",
    "combine_vars": "e678e2e52e082ee3",
    "namespace_facts": "772254d79b15f292",
    "module_response_deepcopy": "5ab25ec942c7bd3c",
}


class Facts(dict):
    """A host's facts as the cache holds them: another object once they are set again."""

    copied = None  # what namespace_facts made of them


class _Empty(dict):
    """`vars`, which nobody reads: takes what it is given and keeps none of it."""

    def __setitem__(self, key, value):
        pass


class _Unmarked:
    """In place of the mark that is put on `vars` and on each entry of it."""

    @staticmethod
    def tag(value):
        return _Empty() if isinstance(value, dict) and not value else value


def functions():
    """{name: function} of all that this stands on."""
    from ansible.playbook.role import Role
    from ansible.utils import vars as merging
    from ansible.vars import clean
    from ansible.vars.manager import VariableManager

    of_a_role = ("get_default_vars", "get_vars", "get_inherited_vars", "get_role_params",
                 "get_all_dependencies", "get_direct_dependencies", "add_parent", "_load_role_data",
                 "_load_dependencies", "__eq__")  # fmt: skip
    return {
        **{f"Role.{name}": getattr(Role, name, None) for name in of_a_role},
        "VariableManager.get_vars": getattr(VariableManager, "get_vars", None),
        "VariableManager.set_host_facts": getattr(VariableManager, "set_host_facts", None),
        "combine_vars": getattr(merging, "combine_vars", None),
        "namespace_facts": getattr(clean, "namespace_facts", None),
        "module_response_deepcopy": getattr(clean, "module_response_deepcopy", None),
    }


def read_now():
    """READ, of the ansible-core that is here."""
    out = {}
    for name, function in functions().items():
        try:
            text = inspect.getsource(inspect.unwrap(function))
        except (TypeError, OSError):
            text = ""
        out[name] = hashlib.sha256(text.encode()).hexdigest()[:16]
    return out


def why_not():
    """Why this ansible-core works out its variables by itself, or ""."""
    from ansible.release import __version__

    if __version__ != VERSION:
        return f"it was read for ansible-core {VERSION}, this is {__version__}"
    now = read_now()
    if moved := sorted(name for name in now if now[name] != READ.get(name)):
        return f"ansible-core's {', '.join(moved)} is not the one it was read for"
    return ""


def _made_of(role):
    """The objects ROLE's variables come from. Upstream replaces its defaults, vars and params, and
    adds to `vars` of the role's invocation in place: of those, each entry."""
    given = role.vars
    return [role._default_vars, role._role_vars, role._role_params, *given.keys(), *given.values()]


def kept(method):
    """METHOD of a Role, whose answer depends on the role, its chain and its arguments alone."""

    @functools.wraps(method)
    def answer(self, dep_chain=None, **how):
        chain = dep_chain or ()
        roles = [self, *chain, *self.get_all_dependencies()]
        made_of = [part for role in roles for part in (role, *_made_of(role))]
        held = self.__dict__.setdefault("_deepops_kept", {})
        key = (method.__name__, tuple(map(id, chain)), tuple(sorted(how.items())))
        was = held.get(key)
        # The same objects, and held here: an id alone is given again once its object is gone.
        if was is None or len(was[0]) != len(made_of) or not all(map(operator.is_, was[0], made_of)):
            was = held[key] = (made_of, method(self, dep_chain, **how))
        # The caller's own: none upstream changes it, and none may change what is kept.
        return dict(was[1])

    return answer


def once(namespace_facts):
    """NAMESPACE_FACTS, which copies a host's facts, once for each Facts."""

    @functools.wraps(namespace_facts)
    def answer(facts):
        if type(facts) is not Facts:
            return namespace_facts(facts)
        if facts.copied is None:
            facts.copied = namespace_facts(facts)["ansible_facts"]
        return {"ansible_facts": dict(facts.copied)}

    return answer


class Ways:
    """The two ways to work out variables, and which is in use."""

    def __init__(self):
        from ansible.playbook.role import Role
        from ansible.vars import manager

        self.role, self.manager = Role, manager
        methods = {n: getattr(Role, n) for n in ("get_default_vars", "get_vars")}
        self.upstream = methods, manager._DEPRECATE_VARS, manager.namespace_facts
        self.ours = {n: kept(m) for n, m in methods.items()}, _Unmarked(), once(manager.namespace_facts)

    def use(self, way):
        methods, self.manager._DEPRECATE_VARS, self.manager.namespace_facts = way
        for name, method in methods.items():
            setattr(self.role, name, method)

    def compared(self, get_vars):
        """GET_VARS of the variable manager, worked out both ways."""

        @functools.wraps(get_vars)
        def answer(manager, *args, **kwargs):
            self.use(self.upstream)
            try:
                theirs = get_vars(manager, *args, **kwargs)
            finally:
                self.use(self.ours)
            found = get_vars(manager, *args, **kwargs)
            if moved := differing(theirs, found):
                task, host = kwargs.get("task"), kwargs.get("host")
                # Past every handler that would call it the task's failure.
                raise SystemExit(
                    f"kept_variables: {', '.join(moved[:9])} of {host} differ at {task and (task.get_path() or task.get_name())}: "
                    f"run again with {SWITCH}=off, and say it to who keeps scripts/deepops/kept_variables.py"
                )
            answer.compared += 1
            return theirs

        answer.compared = 0
        return answer


def differing(theirs, ours):
    """The names whose values differ between two answers of get_vars; `vars` aside."""
    names = [name for name in theirs.keys() | ours.keys() if name != "vars"]
    return sorted(n for n in names if n not in theirs or n not in ours or not alike(theirs[n], ours[n]))


def alike(a, b):
    return a is b or type(a) is type(b) and a == b


def apply(environ=os.environ, say=None):
    """The way DEEPOPS_KEPT_VARIABLES asks for, in this process and what it forks; what it is."""
    asked = environ.get(SWITCH, "on")
    if asked == "off":
        return "off"
    if why := why_not():
        if say is None:
            from ansible.utils.display import Display

            say = Display().warning
        say(f"variables are worked out by ansible-core's own way, for every host of every task: {why}")
        return "off"
    ways = Ways()
    ways.use(ways.ours)
    if asked == "compare":
        manager = ways.manager.VariableManager
        manager.get_vars = ways.compared(manager.get_vars)
        # A task's worker leaves without this: what it compared itself is not in the number.
        atexit.register(
            lambda: print(f"kept_variables: {manager.get_vars.compared} answers compared", file=sys.stderr)
        )
    return asked
