"""Slurm's config files (slurm.conf, cgroup.conf, gres.conf, mpi.conf, slurmdbd.conf): rendered
from settings, read back, compared, and their timers checked. The one implementation of
their syntax in this repository.

Rendering. roles/slurm builds each file from layers of settings, each a mapping of
Slurm's own keys (slurm.conf(5)): deepops' defaults, the site's overrides, and the
values the role works out from the inventory and its other settings.

    {{ [defaults, site] | slurm_settings('slurm.conf', fixed=computed) | slurm_lines('slurm.conf') }}
    {{ [hardware, policy, host] | slurm_settings('slurm.conf', 'node') | slurm_record('slurm.conf', 'node') }}

A later layer wins; a key set to null (or "") is left out. Every key must be one Slurm
reads in that file and part (plugins/filter/slurm_parameters.json, pinned from the
slurm_version source by scripts/deepops/slurm_parameters.py), in any case: a misspelt,
misplaced or retired (defunct) key fails here, not in slurmctld. FIXED keys are the
role's to set: a layer that sets one is refused. The lines come in a fixed order,
alphabetical as slurm.conf(5) lists them; a list is joined with commas, except for a key
Slurm takes more than once (SlurmctldHost, Prolog), which gets a line per item; true and
false are YES and NO; a value with blanks is quoted.

Release. The tables are of one release, slurm_version's; "later" says what an older one a
cluster may still run does not know. One unknown key stops every command and daemon that
reads the file ("Parsing error at unrecognized key", fatal: seen on 26.05.6), so a file is
rendered for the oldest RELEASE that reads it (_slurm_conf_release): a key of deepops' own
layer, the first, that it does not know is left out, and one of a site's layer is refused
with the release it needs. slurm_conf_release gives that release. slurm_conf_predates(version)
says VERSION is of an older major release, which an upgrade crosses only to convert Slurm's
state (roles/slurm/tasks/convert.yml).

Reading. slurm_conf_parse(text, conf) -> {"global": {key: [values]}, "records": {(kind,
name): {key: value}}}, keys lower-case, quotes stripped, comments and Jinja-free text
only. slurm_conf_diff(old, new, conf) lists every setting that differs: for the
equivalence check of a site's own file against the role's rendering
(roles/slurm/tasks/conf-compare.yml), and as what a deploy is about to change, the file
on the controller against this run's rendering (roles/slurm/tasks/conf-change.yml). A
secret's value (SECRETS) is never in it.

Risk. slurm_conf_risky(differences, accepted, detected): the differences Slurm's manual
says cost running jobs or the controller's state (RISKY, each with the manual's reason),
as lines "where: Key=new"; a line listed in ACCEPTED (slurm_conf_accepted_changes) is the
operator's decision and is left out. DETECTED is what a key left at autodetect resolves
to on the cluster's hosts ({file: {key: value}}), so naming that value is no change.

Cluster. The nodes (name, CPUs, memory, GPUs) and partitions (nodes, time limit), for
the admin and user docs (scripts/docs/site_facts.py cluster), so none types the cluster. slurm_cluster reads
the settings the role renders (each node's layers, slurm_partitions); slurm_conf_cluster
reads the literal NodeName and PartitionName lines of a site's own slurm.conf template,
templates left out.

    {{ hostvars | slurm_cluster(groups | machines('slurm-node'), slurm_partitions,
                       slurm_partition_conf_defaults | combine(slurm_partition_conf)) }}
    {{ lookup('file', slurm_conf_template) | slurm_conf_cluster }}       -> {nodes, partitions}

Agreement. slurm_conf_problems: Slurm's settings that must agree, on a rendered slurm.conf.

    {{ lookup('template', slurm_conf_template) | slurm_conf_problems }}   -> [] when fine

Each is set on its own line, but several only work in relation to another, and nothing in
Slurm refuses a pair that disagrees: it drains nodes, aborts jobs or answers nobody at run
time instead. The relations here are the ones slurm.conf(5) states; an unset key takes
Slurm's documented default.

    UnkillableStepTimeout >= 5 x MessageTimeout   (else nodes drain unexpectedly)
    HealthCheckTimeout    <  HealthCheckInterval  (when the health check runs)
    CompleteWait          == 0 or >= KillWait + 2 (the two values the manual recommends)
    BatchStartTimeout     >= PrologTimeout         (a prolog inside its own limit must not
                                                    abort a batch launch or an srun)
    PriorityDecayHalfLife >  0 or a PriorityUsageResetPeriod (else usage only grows)
    MetricsType           without PrivateData or MetricsAuthUsers, which open its endpoints
                          to a token alone; Prometheus asks without one

slurm_dbd_conf_problems(slurmdbd.conf, slurm.conf): what the two files must say alike
(AuthType, HashPlugin, EnableIPv6 and DisableIPv4: slurmdbd.conf(5), the network guide).

The time a job gets to stop cleanly (KillWait) also bounds a preempted job's grace:
roles/slurm passes it to the slurm_accounting module (preempted_grace_time).
"""

import importlib.util
import json
import math
import re
import shlex
import sys
from fractions import Fraction
from pathlib import Path


# Loaded from its file: plugins/module_utils on sys.path would shadow other modules of
# the same name for the whole process (tests/python-rules).
def _module_util(name):
    spec = importlib.util.spec_from_file_location(
        f"deepops_{name}", Path(__file__).resolve().parents[1] / "module_utils" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sizes = _module_util("sizes")
SHARE = _module_util("host_reserve").SHARE
_accounting_spec = _module_util("slurm_accounting_spec")
machines = _module_util("deepops_machines").machines

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))
from cluster_tools import pools, vocab  # noqa: E402
from cluster_tools.slurm import TWIN, expand_ranges, hostlist, hostnames, node_gpus, twin_name, twin_of  # noqa: E402

try:
    from ansible.errors import AnsibleFilterError as Error
except ImportError:  # loaded without Ansible: scripts/docs/site_facts.py, the tests
    Error = ValueError

PARAMETERS = json.loads(Path(__file__).with_name("slurm_parameters.json").read_text())
# The key that names a record, per file and part; a record line starts with it.
RECORDS = {
    "slurm.conf": {"node": "NodeName", "partition": "PartitionName"},
    "gres.conf": {"line": "Name"},
}
# Fields whose value is a host list: compared as the set of names it expands to.
HOSTLISTS = {"nodes", "nodename"}
# The partition of the jobs without GPUs, where each GPU type has its own (slurm_partitions_by_gpu_type).
CPU_PARTITION = "cpu"
_TRUE, _FALSE = {"yes", "true", "1", "on"}, {"no", "false", "0", "off"}


def _table(conf, part):
    try:
        table = PARAMETERS["files"][conf][part]
        return {
            **table,
            **{k: v for keys in PARAMETERS["patches"].values() for k, v in _of(keys, conf, part).items()},
        }
    except KeyError:
        raise Error(f"slurm_conf: no {part} parameters for {conf}") from None


def _of(tables, conf, part):
    """The keys of CONF's PART in TABLES, {file: {part: keys}}, {} without any."""
    return tables.get(conf, {}).get(part, {})


def _key(conf, part, key):
    """KEY as Slurm spells it, after checking Slurm reads it there."""
    table = _table(conf, part)
    found = {k.lower(): k for k in table}.get(str(key).lower())
    if found is None:
        raise Error(f"{conf}: {key} is not a {part} parameter of Slurm {PARAMETERS['version']} ({conf}(5))")
    if table[found]["defunct"]:
        raise Error(f"{conf}: {found} is defunct in Slurm {PARAMETERS['version']}: Slurm ignores it")
    return found


def _order(key):
    return key.lower()


def _release(version):
    """The major release (YY, MM) of a Slurm version, such as 26.05.6, with patches or without
    (slurm_patched)."""
    try:
        year, month = str(version).split("+")[0].split(".")[:2]
        return int(year), int(month)
    except ValueError:
        raise Error(f"slurm_conf: {version!r} is no Slurm version (YY.MM.P)") from None


def slurm_conf_predates(version):
    """Whether VERSION is of a major release older than the one the parameter tables,
    and so every file roles/slurm renders, are written for: an upgrade through it only
    converts what Slurm keeps (roles/slurm/tasks/convert.yml)."""
    return _release(version) < _release(PARAMETERS["version"])


def _patches(release):
    """The patches (slurm_patches) of the Slurm RELEASE names, "26.11.1+one+other"."""
    return set(str(release or "").split("+")[1:])


def slurm_patched(version, patches):
    """The Slurm VERSION built with PATCHES as one word, "26.11.1+one": how every filter here
    takes a release. Refused for a patch the role does not have."""
    if unknown := sorted(set(patches or []) - set(PARAMETERS["patches"])):
        raise Error(
            f"slurm_patches: {', '.join(unknown)}: no such patch in roles/slurm/files/patches"
            f" ({', '.join(sorted(PARAMETERS['patches']))})"
        )
    return "+".join([str(version), *sorted(set(patches or []))])


def slurm_patch_tags(patches, revisions):
    """What names each of PATCHES in a package's version, its name and its number of REVISIONS
    (slurm_patch_revisions): ["one2"]."""
    slurm_patched("", patches)  # known
    return [f"{name}{int(revisions[name])}" for name in patches]


def slurm_built_patches(packages):
    """The patches in the versions of PACKAGES, "name version" lines: slurm_deb_version and
    slurm_rpm_release name each with its number after the mark of the role's packaging."""
    found = [set(re.findall(r"[+.]([a-z]+)\d+", line)) & set(PARAMETERS["patches"]) for line in packages]
    return sorted(set.intersection(*found)) if found else []


def _unread(conf, part, release):
    """The keys of CONF's PART that the Slurm RELEASE (slurm_patched) does not know, of those
    this one reads: an older one's, and those of a patch it was built without."""
    if not release:
        return set()
    lacks = [
        _of(keys, conf, part) for name, keys in PARAMETERS["patches"].items() if name not in _patches(release)
    ]
    return _later(conf, part, release).union(*lacks)


def _later(conf, part, release):
    """The keys of CONF's PART that came after Slurm RELEASE."""
    if _release(release) >= _release(PARAMETERS["version"]):
        return set()
    major = "{:02d}.{:02d}".format(*_release(release))
    if major not in PARAMETERS["later"]:
        raise Error(
            f"slurm_conf: what Slurm {major} reads is not known (scripts/deepops/slurm_parameters.py --older)"
        )
    return set(_of(PARAMETERS["later"][major], conf, part).get("unread", []))


def slurm_settings_unread(settings, release):
    """What of a site's own SETTINGS, {file: {part: [mappings]}}, Slurm RELEASE does not
    know, ["file: Key"]: every key that slurm_settings would refuse one at a time, to say
    before an upgrade stops anything."""
    return sorted(
        {
            f"{conf}: {name}"
            for conf, parts in settings.items()
            for part, layers in parts.items()
            for layer in layers
            for name in (_key(conf, part, k) for k, v in (layer or {}).items() if v not in (None, ""))
            if name in _unread(conf, part, release)
        }
    )


def slurm_conf_known_to(texts):
    """The oldest Slurm that knows every key of TEXTS, {file: its text}, the files that run:
    who reads them today knows that much, a patch's keys too. "" without a file."""
    if not any(texts.values()):
        return ""
    held = set()
    for conf, text in texts.items():
        parsed = slurm_conf_parse(text or "", conf)
        held |= {(conf, "global", k) for k in parsed["global"]}
        held |= {(conf, part, k) for (part, _), fields in parsed["records"].items() for k in fields}
    patches = [name for name, keys in PARAMETERS["patches"].items()
               if any(k in {u.lower() for u in _of(keys, conf, part)} for conf, part, k in held)]  # fmt: skip
    for release in sorted(PARAMETERS["later"], key=_release):
        if not any(k in {u.lower() for u in _later(conf, part, release)} for conf, part, k in held):
            return slurm_patched(release, patches)
    return slurm_patched(".".join(PARAMETERS["version"].split(".")[:2]), patches)


def slurm_conf_release(pinned, hosts, installed, told, now, running):
    """The oldest Slurm that reads the files a run writes for HOSTS, PINNED being the one the
    role installs. Of each host: NOW, {host: what slurmctld says its slurmd is}, and INSTALLED,
    {host: its packages', "" without any}, else TOLD, what slurmctld said of it before in this
    run: it forgets every node's version as it restarts, until the node registers again. A
    host nobody tells of (a login host left out by -l, a node that is off) is no newer than
    RUNNING, slurm_conf_known_to of the files that run: a key it may not know waits. So does
    one of a patch: only a host's packages say it has it, slurmctld never does, and of a host
    whose packages the run did not read the files that run do."""

    def version(said):
        return str(said) if re.fullmatch(r"\d+\.\d+(\.\d+)?\S*", str(said or "")) else ""

    found, untold, patches = [str(pinned)], False, _patches(pinned)
    for host in hosts:
        said = [v for v in (version(now.get(host)), version(installed.get(host))) if v]
        if not said and installed.get(host) == "":
            continue  # no Slurm there yet: it gets PINNED
        patches &= _patches(installed.get(host) or running)
        said = said or [v for v in [version(told.get(host))] if v]
        found += said
        untold = untold or not said
    if untold and running and _release(running) < _release(pinned):
        found.append(running)
    oldest = min(found, key=lambda r: [int(n) for n in re.findall(r"\d+", r)[:3]])
    return slurm_patched(oldest.split("+")[0], patches)


def slurm_settings(layers, conf, part="global", fixed=None, release=None):
    """LAYERS merged in order (null or "" leaves a key out), then FIXED, which no layer
    may set; keys checked and spelt as Slurm spells them, in slurm.conf(5) order. For a file
    Slurm RELEASE reads too (none: this one alone), a key it does not know is left out of
    the first layer, deepops', and of FIXED, and refused in any other."""
    merged, unread = {}, _unread(conf, part, release)
    fixed = {_key(conf, part, k): v for k, v in (fixed or {}).items()}
    fixed = {k: v for k, v in fixed.items() if k not in unread}
    for n, layer in enumerate(layers):
        if not layer:
            continue
        if not isinstance(layer, dict):
            raise Error(f"{conf}: settings must be a mapping of Slurm keys, not {layer!r}")
        for key, value in layer.items():
            name = _key(conf, part, key)
            if name in unread:
                if n and value is not None and value != "":
                    of = next(
                        (p for p, keys in PARAMETERS["patches"].items() if name in _of(keys, conf, part)),
                        None,
                    )
                    if of:
                        raise Error(
                            f"{conf}: {name} is a key of the Slurm patch {of} (slurm_patches), and a host of this"
                            f" cluster may run Slurm {release}, built without it, whose every command and daemon"
                            " would stop at the key. Leave it out until every host has the patched packages: one"
                            " deploy with the patch alone brings them"
                        )
                    raise Error(
                        f"{conf}: {name} needs Slurm {'.'.join(PARAMETERS['version'].split('.')[:2])}, and a host of this"
                        f" cluster may run Slurm {release}, whose every command and daemon would stop at the key."
                        " Leave it out until the whole cluster runs the newer release"
                    )
                continue
            if name in fixed:
                raise Error(
                    f"{conf}: {name} is set by roles/slurm from its own settings; it cannot be overridden"
                )
            merged[name] = value
    merged.update(fixed)
    return {k: merged[k] for k in sorted(merged, key=_order) if merged[k] is not None and merged[k] != ""}


def slurm_partition_settings(layers, nodes=None, cluster=None, release=None):
    """A partition line's settings: LAYERS as slurm_settings merges them, the shared ones
    (slurm_partition_conf_defaults, slurm_partition_conf) under the partition's own, the
    last. A shared DefaultTime longer than the partition's MaxTime is left out, so a job
    there without --time gets the MaxTime, the default slurm.conf(5) gives a partition
    without one; slurmctld would only log "DefaultTime exceeds MaxTime" and drop it. A
    partition that sets such a DefaultTime itself is refused.

    Of a job's default memory (DEFAULT_MEMORY, which slurm.conf(5) makes mutually
    exclusive) the line keeps the one the last layer that sets any gives; one the first
    layer (the defaults) gives yields also to one CLUSTER (slurm.conf's own settings) sets
    for every partition. A layer setting two is refused. DefMemPerCPU: auto is worked out
    from NODES (slurm_node_records), as slurm_memory_per_cpu does; without NODES (a caller
    that reads other keys) it stays auto. A DefCpuPerGPU: auto is slurm_sized_partitions' to
    work out, before this."""
    settings = slurm_settings(layers, "slurm.conf", "partition", release=release)
    _one_default_memory(settings, layers, cluster or {})
    if nodes is not None and str(settings.get("DefMemPerCPU", "")).lower() == AUTO:
        settings["DefMemPerCPU"] = slurm_memory_per_cpu(settings, nodes)
    default, most = (slurm_time_seconds(settings.get(k)) for k in ("DefaultTime", "MaxTime"))
    if default is not None and most is not None and default > most:
        own = layers[-1] or {}
        if any(_key("slurm.conf", "partition", k) == "DefaultTime" for k in own):
            raise Error(
                f"slurm.conf: partition {own.get('PartitionName')}: DefaultTime"
                f" {settings['DefaultTime']} is longer than its MaxTime {settings['MaxTime']}"
            )
        del settings["DefaultTime"]
    return settings


# The value of a size that deepops works out from what the nodes have: a node's
# CoreSpecCount and RestrictedCoresPerGPU, a partition's DefCpuPerGPU and DefMemPerCPU, and
# a node's own two where Slurm has them (the patch nodedefaults).
AUTO = "auto"
# The MiB it is a multiple of, rounded down: a figure people read and multiply (a GPU's
# CPUs times it), as a site would set it by hand; a node loses under this many MiB a CPU.
MEMORY_STEP = 32
# A job's default memory, per CPU, GPU or node: "mutually exclusive" (slurm.conf(5)).
DEFAULT_MEMORY = ("DefMemPerCPU", "DefMemPerGPU", "DefMemPerNode")


def _one_default_memory(settings, layers, cluster):
    """Leave in SETTINGS only the default memory the last layer of LAYERS setting any
    gives, or none of the first layer's where CLUSTER sets one (slurm_partition_settings)."""

    def sets(layer, part):
        return [k for k in DEFAULT_MEMORY if any(
            _key("slurm.conf", part, key) == k and value not in (None, "") for key, value in (layer or {}).items()
        )]  # fmt: skip

    given = [(i, sets(layer, "partition")) for i, layer in enumerate(layers) if sets(layer, "partition")]
    for i, keys in given:
        if len(keys) > 1:
            raise Error(
                f"slurm.conf: partition {settings.get('PartitionName')}: {' and '.join(keys)} in one layer;"
                " slurm.conf(5) makes them mutually exclusive"
            )
    keep = given[-1][1] if given and not (given[-1][0] == 0 and sets(cluster, "global")) else []
    for key in DEFAULT_MEMORY:
        if key not in keep:
            settings.pop(key, None)


def _job_memory(record):
    """The MiB a node RECORD (keys in lower case) gives jobs: RealMemory less MemSpecLimit."""
    return int(record["realmemory"]) - int(record.get("memspeclimit") or 0)


def slurm_memory_per_cpu(partition, records, held=None):
    """The DefMemPerCPU of PARTITION (its settings) that gives a full node's usable CPUs
    no more than the memory Slurm gives jobs there, on every node it lists (RECORDS,
    slurm_node_records): the least over them of its jobs' memory (_job_memory) per CPU, down
    to a multiple of MEMORY_STEP MiB, the node's CPUs less the threads of the cores it keeps
    for the system (_system_cores; "usable allocated CPU", slurm.conf(5)), or its own
    DefMemPerCPU where it has one (slurm_node_defaults). So the reserve is set once
    (MemSpecLimit) and the memory a job gets by default follows it. HELD {node: CPUs}: the
    CPUs jobs can hold there where that is less (slurm_cpu_partitions). Refused for a node no
    record is of, or one that leaves jobs nothing."""
    name = partition.get("PartitionName")
    by_name = {str(r["NodeName"]): {k.lower(): v for k, v in r.items()} for r in records}
    shares = []
    for node in _partition_members(partition, list(by_name)):
        record = by_name.get(node)
        if record is None:
            raise Error(
                f"slurm.conf: partition {name}: DefMemPerCPU {AUTO}, but {node} is no node of slurm.conf"
            )
        threads = int(record.get("threadspercore") or 1)
        if str(record.get("defmempercpu") or "").isdigit():  # its jobs get this, here too
            shares.append(int(record["defmempercpu"]))
            continue
        cpus = (held or {}).get(node) or int(record["cpus"]) - _system_cores(record) * threads
        memory = _job_memory(record)
        if cpus <= 0 or memory < cpus * MEMORY_STEP:
            raise Error(f"slurm.conf: partition {name}: {node} leaves jobs {cpus} CPUs and {memory} MiB")
        shares.append(memory // cpus // MEMORY_STEP * MEMORY_STEP)
    if not shares:
        raise Error(f"slurm.conf: partition {name}: DefMemPerCPU {AUTO}, but it lists no node")
    return min(shares)


def _partition_members(partition, nodes):
    """The node names PARTITION (its settings) lists; NODES, every node in order, for ALL."""
    listed = str(_value(partition.get("Nodes", "")))
    return list(nodes) if listed.upper() == "ALL" else hostnames(listed)


def _partition_listed(partition, nodes):
    """PARTITION's Nodes as a hostlist for people: ALL is the NODES by name."""
    listed = str(_value(partition.get("Nodes", "")))
    return hostlist(nodes, nodes.index) if nodes and listed.upper() == "ALL" else listed


def _system_cores(record):
    """The cores a node RECORD (its settings, keys in lower case) keeps for the system:
    CoreSpecCount, or CPUSpecList in whole cores (Slurm keeps every CPU of a core it names
    one of, slurm.conf(5))."""
    if record.get("corespeccount") not in (None, ""):
        return int(record["corespeccount"])
    if record.get("cpuspeclist") not in (None, ""):
        threads = int(record.get("threadspercore") or 1)
        return math.ceil(len(expand_ranges(str(_value(record["cpuspeclist"])))) / threads)
    return 0


def _value(value):
    if isinstance(value, bool):  # Slurm reads YES and NO in any case, for flags and modes alike
        return "YES" if value else "NO"
    if isinstance(value, (list, tuple)):
        return ",".join(_value(v) for v in value)
    text = str(value)
    # Slurm's parser (src/common/parse_config.c) cuts a line at a '#' not escaped by a
    # backslash, quotes or not, and drops every unescaped backslash; a newline starts
    # another line. Written as given, such a value is read as something shorter with no
    # error, and slurm_conf_parse (shlex) would read it as given: refused instead.
    inner = text[1:-1] if len(text) > 1 and text.startswith('"') and text.endswith('"') else text
    bad = sorted({c for c in inner if c in '#\\"\n\r'})
    if bad:
        raise Error(f"a Slurm value cannot hold {' '.join(repr(c) for c in bad)}")
    if any(c.isspace() for c in text) and inner == text:
        return f'"{text}"'
    return text


def _pair(key, value):
    """KEY=VALUE as Slurm reads it. A value refused is not shown: it may be a password
    (StoragePass, whose '#' slurmdbd.conf(5) forbids by name)."""
    try:
        return f"{key}={_value(value)}"
    except Error as e:
        raise Error(f"{key}: {e}") from None


def slurm_lines(settings, conf, part="global"):
    """Key=value lines of SETTINGS (slurm_settings), a line per item for a key Slurm
    takes more than once."""
    table = _table(conf, part)
    lines = []
    for key, value in settings.items():
        if table[key]["type"] == "array" and isinstance(value, (list, tuple)):
            lines += [_pair(key, v) for v in value]
        else:
            lines.append(_pair(key, value))
    return lines


def slurm_record(settings, conf, part, release=None):
    """One record line (NodeName=..., PartitionName=..., gres.conf's Name=...), its
    naming key first. A key Slurm RELEASE does not know is refused: a node's line is a
    site's own, but for what the role measures."""
    first = RECORDS[conf][part]
    if unknown := sorted(_unread(conf, part, release) & set(settings)):
        slurm_settings([{}, {k: settings[k] for k in unknown}], conf, part, release=release)
    if first not in settings:
        raise Error(f"{conf}: a {part} record needs {first}")
    rest = [_pair(k, v) for k, v in settings.items() if k != first]
    return " ".join([_pair(first, settings[first]), *rest])


def _gres_counts(host):
    """Gres of a node's own gres.conf lines (slurm_gres), counted by name and type."""
    counts = {}
    for line in host.get("slurm_gres") or []:
        n = int(line["Count"]) if "Count" in line else len(hostnames(str(line.get("File", ""))))
        kind = ":".join(str(x) for x in (line["Name"], line.get("Type")) if x)
        counts[kind] = counts.get(kind, 0) + n
    return [f"{kind}:{n}" for kind, n in sorted(counts.items())]


def slurm_node_hardware(host, manage_gpus=True, tmp_disk=None, local=None):
    """A node's measured slurm.conf fields, as `slurmd -C` prints them, from HOST (its
    hostvars): the role's local facts (topology, memory, gpus), its gres.conf lines
    (slurm_gres) and TMP_DISK (its job filesystem in MiB, slurm_tmp_disk). RealMemory is
    the measured total in whole GiB, rounded down: the total moves by a few MB with a
    kernel or firmware update, and every change rewrites slurm.conf and restarts every
    daemon (a site fixes it with slurm_node_policy or slurm_node_conf). Without gres.conf
    lines of its own, a node's Gres is the NVIDIA GPUs on its PCI buses (the gpus fact),
    which slurmd then finds itself (AutoDetect). LOCAL, the node's local facts as the run
    read them (slurm_nodes_local, roles/slurm tmp-disk.yml), stands for its hostvars'."""
    local = _local(host, local)
    memory = local["memory"]
    if isinstance(memory, str):  # a fact that failed to parse as JSON: fail on it here
        memory = json.loads(memory)
    cpu = local["topology"]["cpu_topology"]
    out = {
        "CPUs": int(cpu["logical_cpus"]),
        "Boards": 1,
        "SocketsPerBoard": int(cpu["sockets"]),
        "CoresPerSocket": int(cpu["cores_per_socket"]),
        "ThreadsPerCore": int(cpu["threads_per_core"]),
        "RealMemory": int(memory["total_mb"]) // 1024 * 1024,
    }
    if manage_gpus:
        counted = _gres_counts(host)
        found = int((local.get("gpus") or {}).get("count") or 0)
        if counted:
            out["Gres"] = counted
        elif found:
            out["Gres"] = f"gpu:{found}"
    if tmp_disk:
        out["TmpDisk"] = int(tmp_disk)
    return out


def _local(host, local=None):
    """The node's local facts: LOCAL where the caller read them, else its hostvars'."""
    if isinstance(local, dict):
        return local
    return (host.get("ansible_facts") or {}).get("ansible_local") or {}


def _measured(host, local=None):
    local = _local(host, local)
    return bool((local.get("topology") or {}).get("cpu_topology")) and bool(local.get("memory"))


def slurm_whole_cores(parameters):
    """Whether jobs are given whole cores by slurm.conf's SelectTypeParameters (a list or
    text): CR_Core, CR_Socket and their _Memory forms."""
    flags = _value(parameters or "").upper().split(",")
    return any(f.strip() in {"CR_CORE", "CR_CORE_MEMORY", "CR_SOCKET", "CR_SOCKET_MEMORY"} for f in flags)


def slurm_threads_per_core(hostvars, nodes, local=None):
    """The most threads per core any of NODES has (their records as slurm_node_settings
    gives them: measured, under slurm_node_policy and slurm_node_conf), 1 where none says.
    LOCAL, {node: its local facts} as the run read them (slurm_nodes_local), stands for
    their hostvars'."""
    most = 1
    for name in nodes:
        host = hostvars[name]
        record = slurm_node_settings(host, name, complete=False, local=(local or {}).get(name))
        most = max(most, int(record.get("ThreadsPerCore", 1)))
    return most


def system_cores(cores, one_in, least):
    """The cores a host of CORES keeps for its system: one in ONE_IN, rounded down, and at
    least LEAST; none where that would leave less than half (module_utils/host_reserve.py
    SHARE). The one place of the rule (cluster_tools_system_cores), for the jobs of every
    Slurm node (CoreSpecCount: auto) and the logins of a standalone server
    (cluster_tools_system_reserve cpus: auto)."""
    kept = max(int(cores) // int(one_in), int(least))
    return kept if SHARE * kept <= int(cores) else 0


def _auto(value):
    return str(value).lower() == AUTO


def _node_cores(record):
    """The cores of a node RECORD (keys in lower case): its boards, sockets and cores, else
    its CPUs over its threads per core; None where it gives neither."""
    shape = _node_shape(record)
    if shape is not None:
        return shape["boards"] * shape["sockets"] * shape["cores"]
    cpus = str(record.get("cpus") or "")
    return int(cpus) // int(record.get("threadspercore") or 1) if cpus.isdigit() else None


def _system_reserve(hardware, layers, reserve):
    """The cores and memory a node of HARDWARE (its measured fields) keeps from jobs where
    people also log in: RESERVE ({cpus, memory}, cluster_tools_system_reserve), what the
    host keeps from its logins (cluster_tools.login_reserve), in Slurm's fields, under the
    LAYERS over them. As there, whole cores, and nothing on a node it would take over half
    of; cpus: auto is CoreSpecCount: auto, the same rule. Without it a host's logins and its jobs were each held to their share, and the
    jobs' share was all of it."""
    if not reserve or "CPUs" not in hardware or "RealMemory" not in hardware:
        return {}
    threads = int(hardware.get("ThreadsPerCore") or 1)
    auto = _auto(reserve.get("cpus"))
    cores = 0 if auto else math.ceil(int(reserve.get("cpus") or 0) / threads)
    memory = sizes.parse(reserve.get("memory") or 0, "systemd") // 1024**2
    if 2 * cores * threads > int(hardware["CPUs"]) or 2 * memory > int(hardware["RealMemory"]):
        return {"CoreSpecCount": None}
    return {"CoreSpecCount": AUTO if auto else cores or None, **({"MemSpecLimit": memory} if memory else {})}


def slurm_node_settings(
    host,
    name,
    manage_gpus=True,
    tmp_disk=None,
    local=None,
    complete=True,
    reserve=None,
    defaults=None,
    system=None,
):
    """NAME's slurm.conf record as settings, the one place its layers meet: what the
    role measures on it (slurm_node_hardware; where the role's facts were not read, only
    its Gres from its own gres.conf lines and TMP_DISK), under DEFAULTS, deepops' for
    every node (slurm_node_policy_defaults), under RESERVE, what a host people
    log in to keeps for its system (_system_reserve), under slurm_node_policy, under
    the host's slurm_node_conf.

    CoreSpecCount: auto is worked out from the node's cores by SYSTEM {one_in, least}
    (cluster_tools_system_cores, system_cores); without SYSTEM (a
    caller that reads other keys) it stays auto, and where nothing says the cores, or the
    site names the CPUs themselves (CpuSpecList), there is none. RestrictedCoresPerGPU: auto
    is slurm_restricted_cores' to work out, from the partitions. Weight: auto is the node's
    GPUs (slurm.conf(5)'s own 1 without any), so the nodes that can never hold the largest jobs
    fill first and those alike in size stand alike. COMPLETE (a record slurmctld is to read) refuses one
    with neither measured nor declared CPUs and RealMemory: Slurm would take the node
    for one CPU and one MiB."""
    if _measured(host, local):
        hardware = slurm_node_hardware(host, manage_gpus, tmp_disk, local)
    else:
        counted = _gres_counts(host) if manage_gpus else []
        hardware = {
            **({"Gres": counted} if counted else {}),
            **({"TmpDisk": int(tmp_disk)} if tmp_disk else {}),
        }
    site = [host.get("slurm_node_policy") or {}, host.get("slurm_node_conf") or {}]
    kept = [defaults or {}, _system_reserve(hardware, site, reserve)]
    # slurm.conf(5): CpuSpecList and CoreSpecCount "are both designated ... an error".
    if any(
        str(k).lower() == "cpuspeclist" and v not in (None, "") for layer in site for k, v in layer.items()
    ):
        kept = [{k: v for k, v in layer.items() if str(k).lower() != "corespeccount"} for layer in kept]
    out = slurm_settings([{"NodeName": name}, hardware, *kept, *site], "slurm.conf", "node")
    if system and _auto(out.get("CoreSpecCount")):
        cores = _node_cores({k.lower(): v for k, v in out.items()})
        out["CoreSpecCount"] = system_cores(cores, **system) if cores else 0
        if not out["CoreSpecCount"]:
            del out["CoreSpecCount"]
    if _auto(out.get("Weight")):
        out["Weight"] = _gpu_count(out.get("Gres"))
        if out["Weight"] <= 1:
            del out["Weight"]
    return slurm_nodes_complete([out])[0] if complete else out


def slurm_nodes_complete(records):
    """RECORDS as they are, refused where one has neither measured nor declared CPUs and
    RealMemory (slurm_node_settings COMPLETE): those slurm.conf is written of."""
    for record in records:
        missing = [k for k in ("CPUs", "RealMemory") if k not in record]
        if missing:
            raise Error(
                f"slurm.conf: node {record['NodeName']} has no {' or '.join(missing)}: its facts (roles/facts:"
                " topology, memory) were not read and its slurm_node_conf declares none"
            )
    return records


def _gpu_count(gres):
    """The GPUs a node's Gres value (a list or a comma-separated string) holds."""
    tokens = gres if isinstance(gres, list) else str(gres or "").split(",")
    total = 0
    for token in tokens:
        parts = str(token).split("(")[0].split(":")
        if parts[0] == "gpu" and len(parts) > 1 and parts[-1].isdigit():
            total += int(parts[-1])
    return total


def _partition_core_cpus(partition, records, core_cpus):
    """The CPUs of a core of PARTITION's nodes (its settings), and
    whether they differ in it: the threads per core of its own nodes (RECORDS), where CORE_CPUS
    (_slurm_core_cpus, the most of any node of the cluster) says jobs take whole cores at
    all, else 1. One thread a core is one CPU a core whatever another partition's nodes
    have. A record that gives CPUs and no threads has one a core (slurm.conf(5)); a node
    nothing is known of is taken for CORE_CPUS."""
    if int(core_cpus) <= 1:
        return 1, False
    said = {}
    for settings in records:
        record = {k.lower(): v for k, v in settings.items()}
        said[str(settings["NodeName"])] = int(
            record.get("threadspercore") or (1 if record.get("cpus") else core_cpus)
        )
    found = {said.get(n, int(core_cpus)) for n in _partition_members(partition, list(said))}
    return max(found, default=int(core_cpus)), len(found) > 1


def _partition_memory(partition, layers, cluster, records):
    """(DefMemPerCPU, DefMemPerGPU) of PARTITION over the shared LAYERS, else CLUSTER's
    (slurm.conf's own settings), in MiB, each None where Slurm goes by the other or none can
    be known: auto worked out from RECORDS as slurm_partition_settings does, a node without
    a record, a DefMemPerNode."""
    own = slurm_partition_settings([*layers, partition], cluster=cluster)
    per_cpu, per_gpu = own.get("DefMemPerCPU"), own.get("DefMemPerGPU")
    if per_gpu is None and per_cpu is None and own.get("DefMemPerNode") is None:
        per_cpu, per_gpu = cluster.get("DefMemPerCPU"), cluster.get("DefMemPerGPU")
    if str(per_cpu).lower() == AUTO:
        names = [str(r["NodeName"]) for r in records]
        members = _partition_members(own, names)
        per_cpu = slurm_memory_per_cpu(own, records) if members and set(members) <= set(names) else None
    return tuple(int(x) if x not in (None, "") else None for x in (per_cpu, per_gpu))


def _task_per_core(cluster):
    """Whether every task takes a core of its own (CR_ONE_TASK_PER_CORE) by CLUSTER,
    slurm.conf's own settings."""
    return "CR_ONE_TASK_PER_CORE" in _value((cluster or {}).get("SelectTypeParameters") or "").upper()


def _core_counted(record, cluster):
    """The CPUs Slurm counts a core of the node RECORD (keys in lower case) as in a
    DefCpuPerGPU: the core's threads, but one where every task takes a core of its own
    (_task_per_core of CLUSTER)."""
    return 1 if _task_per_core(cluster) else int(record.get("threadspercore") or 1)


def _cores_left(record, per_gpu, counted=1):
    """The cores a node RECORD (keys in lower case) of GPUs leaves once each of them is held
    with its PER_GPU, the node's own DefCpuPerGPU before it, COUNTED to a core (_core_counted),
    and the system has its own; None without GPUs or a known shape."""
    per_gpu = int(record.get("defcpupergpu") or per_gpu)
    shape, gpus = _node_shape(record), _gpu_count(record.get("gres"))
    if shape is None or not gpus:
        return None
    return _node_cores(record) - _system_cores(record) - math.ceil(per_gpu / counted) * gpus


def _rule_cores(record, cpu_jobs_percent):
    """The cores the rule gives each GPU of a node RECORD (keys in lower case): its cores less
    the system's, less CPU_JOBS_PERCENT of those, shared evenly and rounded down, so what is
    left over is the CPU jobs' too. None without GPUs, or where nothing says the cores."""
    cores, gpus = _node_cores(record), _gpu_count(record.get("gres"))
    if cores is None or not gpus:
        return None
    jobs = 1 - Fraction(str(cpu_jobs_percent)) / 100
    if not 0 < jobs <= 1:
        raise Error(f"slurm_cpu_jobs_cores_percent: {cpu_jobs_percent} is no share from 0 to under 100")
    return math.floor((cores - _system_cores(record)) * jobs / gpus)


def slurm_node_defaults(records, partitions, layers=(), cluster=None, *, cpu_jobs_percent, release=None):
    """RECORDS (slurm_node_records) with each node's own DefCpuPerGPU and DefMemPerCPU as
    slurm.conf is to say them, where every Slurm that reads it knows such (RELEASE,
    slurm_patched: the patch nodedefaults; none asks for no release). Unlike nodes of one GPU
    type then stand in one partition, each with the sizes of a partition of its own.

    A site's number counts cores for DefCpuPerGPU, as a partition's does, and MiB for
    DefMemPerCPU. auto is the number the site gives the node's partitions, or the whole
    cluster (CLUSTER, slurm.conf's own settings), over the first of the LAYERS, deepops'; the
    most of several. Without one it is the rule's: _rule_cores by CPU_JOBS_PERCENT, and the
    memory the node gives jobs over their CPUs, down to a multiple of MEMORY_STEP. A
    default memory of the site's of another kind (per GPU or node) leaves the node without one.
    Left out where nothing says the node's shape, or it has no GPUs for DefCpuPerGPU."""
    known = not {"DefCPUPerGPU", "DefMemPerCPU"} & _unread("slurm.conf", "node", release)
    names, site = [str(r["NodeName"]) for r in records], {}
    for partition in partitions or []:
        own = slurm_settings([*list(layers)[1:], partition], "slurm.conf", "partition")
        for node in _partition_members(own, names):
            site.setdefault(node, []).append(own)
    out = []
    for settings in records:
        if not known:  # what the site gives itself stays, for slurm_record to refuse
            out.append(
                {
                    k: v
                    for k, v in settings.items()
                    if k not in ("DefCPUPerGPU", "DefMemPerCPU") or not _auto(v)
                }
            )
            continue
        record = {k.lower(): v for k, v in settings.items()}
        given = [{**(cluster or {}), **own} for own in site.get(str(settings["NodeName"]), [{}])]
        counted, sizes_ = _core_counted(record, cluster), {}
        if _gpu_count(record.get("gres")) and _task_per_core(cluster) and record.get("threadspercore") != 1:
            raise Error(
                "slurm.conf: the patch nodedefaults (slurm_patches) counts CPUs, and SelectTypeParameters"
                " CR_ONE_TASK_PER_CORE has Slurm count a GPU's in cores: leave one of the two out"
            )
        cores = settings.get("DefCPUPerGPU")
        if _auto(cores):
            said = [int(g["DefCPUPerGPU"]) for g in given if str(g.get("DefCPUPerGPU") or "").isdigit()]
            cores = max(said) if said else _rule_cores(record, cpu_jobs_percent)
        if cores and _gpu_count(record.get("gres")):
            sizes_["DefCPUPerGPU"] = int(cores) * counted
        memory = settings.get("DefMemPerCPU")
        if _auto(memory):
            said = [
                g
                for g in given
                if any(g.get(k) not in (None, "") and not _auto(g[k]) for k in DEFAULT_MEMORY)
            ]
            if said:
                own = [int(g["DefMemPerCPU"]) for g in said if str(g.get("DefMemPerCPU") or "").isdigit()]
                memory = min(own, default=None)
            elif "cpus" in record and "realmemory" in record:
                bare = {k: v for k, v in settings.items() if k != "DefMemPerCPU"}
                of = ", ".join(str(g["PartitionName"]) for g in given if g.get("PartitionName"))
                memory = slurm_memory_per_cpu({"PartitionName": of, "Nodes": settings["NodeName"]}, [bare])
            else:
                memory = None
        if memory:
            sizes_["DefMemPerCPU"] = int(memory)
        out.append(
            {**{k: v for k, v in settings.items() if k not in ("DefCPUPerGPU", "DefMemPerCPU")}, **sizes_}
        )
    return out


def _node_rule(record, cpu_jobs_percent, counted):
    """The cores a GPU of the node RECORD (keys in lower case) brings: its own DefCpuPerGPU,
    COUNTED to a core, else the rule's (_rule_cores)."""
    own = record.get("defcpupergpu")
    return int(own) // counted if own else _rule_cores(record, cpu_jobs_percent)


def slurm_sized_partitions(partitions, records, layers=(), cluster=None, *, cpu_jobs_percent):
    """PARTITIONS (slurm_partitions) with each one's DefCpuPerGPU as slurm.conf is to say it:
    the cores a GPU brings, as Slurm counts them on the partition's nodes that have GPUs
    (_core_counted), the least over them. The settings count cores, so they stay as they are
    whatever a core's threads: a number, the partition's own, of the shared LAYERS or for the
    whole cluster (CLUSTER, slurm.conf's own settings; over the auto of the first layer, the
    defaults), or auto, the cores the rule gives (_rule_cores by CPU_JOBS_PERCENT,
    slurm_cpu_jobs_cores_percent), or a node's own DefCpuPerGPU (slurm_node_defaults). A
    partition none of whose nodes has GPUs gets none, nor does one with a node RECORDS
    (slurm_node_records) do not say the cores of: slurm.conf is refused without them. Refused
    where a GPU would get no core."""
    nodes = {str(r["NodeName"]): {k.lower(): v for k, v in r.items()} for r in records}
    out = []
    for partition in partitions or []:
        own = slurm_settings([*layers, partition], "slurm.conf", "partition")
        members = {n: nodes.get(n) for n in _partition_members(own, list(nodes))}
        said = slurm_settings([*list(layers)[1:], partition], "slurm.conf", "partition").get("DefCPUPerGPU")
        number = own.get("DefCPUPerGPU")
        if (_auto(number) and said is None) or number in (None, ""):
            number = (cluster or {}).get("DefCPUPerGPU") or number
        if not _auto(number):
            counted = [_core_counted(r, cluster) for r in members.values() if r and _gpu_count(r.get("gres"))]
            if not counted:  # no GPU known of: a number of its own is left as it is
                out.append(
                    {**partition, "DefCpuPerGPU": None} if _auto(own.get("DefCPUPerGPU")) else partition
                )
                continue
            if number in (None, ""):
                out.append(partition)
                continue
            least = int(number) * min(counted)
        else:
            sizes_ = {
                n: _node_rule(r, cpu_jobs_percent, _core_counted(r, cluster)) for n, r in members.items() if r
            }
            for node, cores in sizes_.items():
                if cores is not None and cores < 1:
                    record = nodes[node]
                    raise Error(
                        f"slurm.conf: partition {own['PartitionName']}: DefCpuPerGPU {AUTO} gives {node}'s"
                        f" {_gpu_count(record.get('gres'))} GPUs no core each: {_node_cores(record)} cores,"
                        f" {_system_cores(record)} of them the system's and {cpu_jobs_percent} % of the others"
                        " for CPU jobs. Give the partition a DefCpuPerGPU of its own (null for none), or lower"
                        " the node's CoreSpecCount or slurm_cpu_jobs_cores_percent"
                    )
            given = [
                cores * _core_counted(nodes[n], cluster) for n, cores in sizes_.items() if cores is not None
            ]
            blind = [n for n, r in members.items() if r is None or _node_cores(r) is None]
            least = min(given) if given and not blind else None
        out.append(
            {
                **{k: v for k, v in partition.items() if str(k).lower() != "defcpupergpu"},
                "DefCpuPerGPU": least,
            }
        )
    return out


def slurm_restricted_cores(records, partitions, layers=(), cluster=None, *, cpu_jobs_percent):
    """RECORDS (slurm_node_records) with each node's RestrictedCoresPerGPU: auto worked out:
    the cores a GPU job gets there for each GPU, the most over PARTITIONS (as
    slurm_sized_partitions gives them, in CPUs) that hold it, so a site writes the number once,
    or not at all. A node in no partition with a DefCpuPerGPU gets the rule's own (_rule_cores), one
    without GPUs none."""
    names = [str(r["NodeName"]) for r in records]
    given = {}
    for partition in partitions or []:
        own = slurm_settings([*layers, partition], "slurm.conf", "partition")
        per_gpu = own.get("DefCPUPerGPU", (cluster or {}).get("DefCPUPerGPU"))
        if str(per_gpu or "").isdigit():
            for node in _partition_members(own, names):
                given.setdefault(node, []).append(int(per_gpu))
    out = []
    for settings in records:
        if _auto(settings.get("RestrictedCoresPerGPU")):
            record = {k.lower(): v for k, v in settings.items()}
            counted = _core_counted(record, cluster)
            cores = _node_rule(record, cpu_jobs_percent, counted)
            if cores is not None and not record.get("defcpupergpu") and str(settings["NodeName"]) in given:
                cores = max(math.ceil(n / counted) for n in given[str(settings["NodeName"])])
            settings = {k: v for k, v in settings.items() if k != "RestrictedCoresPerGPU"}
            if cores:
                settings["RestrictedCoresPerGPU"] = cores
        out.append(settings)
    return out


def slurm_cpu_partitions(records, partitions, layers=(), cluster=None, *, policy, gpu_first=False):
    """{partition: its twins' settings}: for each GPU partition CPU-only jobs may use too (of
    gpu_partitions of POLICY, slurm_submit_policy, where it has gpu_nodes_shared: sent there
    by cpu_partitions or naming it), others over the same nodes for those jobs alone, whose
    MaxCPUsPerNode is what a node's GPUs leave once every one of them is held: its cores less
    the system's and DefCpuPerGPU for each GPU. Slurm has that limit for a partition, not for a
    node, so the nodes that leave the same share a twin and each other kind has its own: a CPU
    job never holds a core a GPU's job needs, and gets every other, on every node. The other
    settings are the partition's own (its billing weights, times, QoS), but what is a GPU's or
    the default's.

    Unlike nodes may so stand in one partition, and those of one GPU type should: a job that
    may preempt does so in the first partition of its list that lets it, before it looks for a
    free GPU in the next (Slurm tries one after another; inside one it takes a free GPU first).
    DefMemPerCPU: auto is then no share of a node's every CPU, or the node with the most cores
    would lower every job's memory: it is the most with which each node holds its GPUs' jobs
    and as many CPUs beside them as the node that leaves the fewest. A node with more leaves
    its CPU jobs those whose memory the GPUs' jobs do not need. Both the partition and its
    twins get that number (slurm_partitions_joined), so memory is shared by one rule.

    The names (cluster_tools.slurm twin_name, the twin that leaves the least
    first) are for Slurm alone: every tool reads them as the partition's. GPU_FIRST
    (slurm_gpu_jobs_first): they stand one PriorityTier below, so no CPU job that waits holds
    back a GPU job.

    RestrictedCoresPerGPU names the cores instead of counting them, and lost some: a GPU job
    whose GPUs hang on two sockets fills the first with the cores of no GPU, and its own
    restricted ones stay idle, as no CPU job may have them; and a node whose GPUs hang on one
    socket of fewer cores than they bring is set INVAL (measured, 26.11.1). A
    partition whose nodes set it, or that sets a MaxCPUsPerNode itself, keeps its way and
    has no twin; so does one that also holds nodes without GPUs, where the limit would be
    theirs too, or a node whose shape no record gives.

    A partition whose every node has its own DefCpuPerGPU (slurm_node_defaults) needs none: that
    Slurm keeps the CPUs of a node's free GPUs from CPU jobs itself, by the node.

    A partition the site closes (State: DRAIN) keeps its twins, closed with it, though the
    policy names it no more: Slurm ends every job of a partition that goes, so one is replaced
    by closing it, and taken out once its jobs have ended.

    Refused, where gpu_jobs_use_defaults gives a GPU job those cores: GPUs that bring more
    cores than a node has, and ones that leave none where CPU jobs may run."""

    def names(value):
        return (
            [n.strip() for n in value.split(",") if n.strip()]
            if isinstance(value, str)
            else list(value or [])
        )

    if not policy.get("gpu_jobs_use_defaults"):
        return {}
    gpu = {p for parts in (policy.get("gpu_partitions") or {}).values() for p in names(parts)}
    shared = bool(policy.get("gpu_nodes_shared")) and not policy.get("gpu_nodes_gpu_only")
    nodes = {str(r["NodeName"]): {k.lower(): v for k, v in r.items()} for r in records}
    out = {}
    for partition in partitions or []:
        own = slurm_settings([*layers, partition], "slurm.conf", "partition")
        name = str(own["PartitionName"])
        if twin_of(name) is not None:
            raise Error(
                f"slurm.conf: partition {name}: names ending in {TWIN}, or it and a number, are the CPU jobs' twins'; rename it"
            )
        per_gpu = own.get("DefCPUPerGPU", (cluster or {}).get("DefCPUPerGPU"))
        if (name not in gpu and not _closed(own)) or per_gpu in (None, ""):
            continue
        members = {n: nodes.get(n) for n in _partition_members(own, list(nodes))}
        left = {
            n: _cores_left(r, int(per_gpu), _core_counted(r, cluster)) if r else None
            for n, r in members.items()
        }
        for node, cores in left.items():
            if cores is not None and (cores < 0 or (cores == 0 and shared)):
                raise Error(
                    f"slurm.conf: partition {name}: DefCpuPerGPU {members[node].get('defcpupergpu') or per_gpu} for each of {node}'s"
                    f" {_gpu_count(members[node].get('gres'))} GPUs "
                    + (f"asks for {-cores} more cores than it has beside the system's" if cores < 0 else
                       "leaves no core for the CPU jobs gpu_nodes_shared lets in: lower it, or set"
                       " gpu_nodes_gpu_only")
                )  # fmt: skip
        kept = any((r or {}).get("restrictedcorespergpu") not in (None, "", 0, "0") for r in members.values())
        kept = kept or (not _closed(own) and all((r or {}).get("defcpupergpu") for r in members.values()))
        if not shared or kept or "MaxCPUsPerNode" in own or not left or None in left.values():
            continue
        tier = int(own.get("PriorityTier", 1))  # slurm.conf(5): 1 where unset, 0 the lowest
        if gpu_first and tier < 1:
            raise Error(
                f"slurm.conf: partition {name}: PriorityTier 0 leaves none below it (slurm_gpu_jobs_first)"
            )
        gone = {"partitionname", "nodes", "default", "defcpupergpu", "defmempergpu"}
        room, memory = _cpu_room(partition, layers, cluster, records, members, left, int(per_gpu))
        alike = {}
        for node, cpus in room.items():
            alike.setdefault(cpus, []).append(node)
        out[name] = [
            {
                **{k: v for k, v in partition.items() if str(k).lower() not in gone},
                "PartitionName": twin_name(name, place),
                "Nodes": own["Nodes"] if len(alike) == 1 else ",".join(on),
                "DefCpuPerGPU": None,  # a shared layer's too
                "DefMemPerGPU": None,
                **({"DefMemPerCPU": memory} if memory else {}),
                **({"PriorityTier": tier - 1} if gpu_first else {}),
                "MaxCPUsPerNode": cpus,
            }
            for place, (cpus, on) in enumerate(sorted(alike.items()), 1)
        ]
    return out


def _closed(partition):
    """Whether PARTITION (its settings) takes no new job (slurm.conf(5) State)."""
    return str(partition.get("State") or "UP").upper() in ("DRAIN", "DOWN", "INACTIVE")


def _cpu_room(partition, layers, cluster, records, members, left, per_gpu):
    """({node: the CPUs its CPU jobs may hold}, the DefMemPerCPU in MiB, None where the site's
    settings or no memory of a node decide it) of a GPU PARTITION over LAYERS and CLUSTER
    whose GPUs bring PER_GPU CPUs each: the threads of the cores LEFT, whole cores, no more
    than the memory left beside the GPUs' jobs is enough for (slurm_cpu_partitions), by a
    DefMemPerCPU of the site's own too: CPU jobs that start first would else hold the memory
    of GPUs then left idle. MEMBERS: {node: its record, keys in lower case}, RECORDS
    slurm_node_records."""
    threads = {n: int(r.get("threadspercore") or 1) for n, r in members.items()}
    room = {n: cores * threads[n] for n, cores in left.items()}
    own = slurm_partition_settings([*layers, partition], cluster=cluster or {})
    given = own.get("DefMemPerCPU")
    if given is None and own.get("DefMemPerGPU") is None and own.get("DefMemPerNode") is None:
        given = (cluster or {}).get("DefMemPerCPU")
    if not _auto(given) and not str(given or "").isdigit():
        return room, None
    if str(given) == "0" or any("realmemory" not in r for r in members.values()):
        return room, None
    # What the GPUs' jobs hold, in CPUs: the cores LEFT leaves, whole.
    gpus = {
        n: (_node_cores(r) - _system_cores(r) - left[n]) * threads[n]
        for n, r in members.items()
    }  # fmt: skip
    if _auto(given):
        memory = slurm_memory_per_cpu(own, records, {n: gpus[n] + min(room.values()) for n in members})
    else:
        memory = int(given)
    for node, record in members.items():
        beside = _job_memory(record) // memory - gpus[node]
        room[node] = min(room[node], beside // threads[node] * threads[node])
        if room[node] <= 0:
            raise Error(
                f"slurm.conf: partition {partition.get('PartitionName')}: DefMemPerCPU {memory} gives the jobs of"
                f" {node}'s GPUs {gpus[node] * memory} MiB of its {_job_memory(record)} and leaves none for the CPU"
                " jobs gpu_nodes_shared lets in: lower it or DefCpuPerGPU, or set gpu_nodes_gpu_only"
            )
    return room, memory if _auto(given) else None


def slurm_partitions_joined(partitions, twins):
    """PARTITIONS and, after them, their TWINS ({partition: the twins' settings},
    slurm_cpu_partitions), each partition with the DefMemPerCPU its twins were given."""
    memory = {name: own[0].get("DefMemPerCPU") for name, own in twins.items() if own}
    out = []
    for partition in partitions or []:
        given = memory.get(str(partition.get("PartitionName")))
        own = {k: v for k, v in partition.items() if not given or str(k).lower() != "defmempercpu"}
        out.append({**own, **({"DefMemPerCPU": given} if given else {})})
    return [*out, *(twin for own in twins.values() for twin in own)]


def slurm_partitions_renamed(renamed, partitions):
    """RENAMED (slurm_partitions_renamed), {old name: new}, each new one of PARTITIONS
    (slurm_partitions) and none itself an old one: the readers look a name up once."""
    names = set(slurm_partition_names(partitions))
    for old, new in (renamed or {}).items():
        if new in renamed or new not in names:
            raise Error(
                f"slurm_partitions_renamed: {old} is to read as {new}, which is no partition of today's"
            )
    return dict(renamed or {})


def slurm_partition_weights(records, partitions, layers=()):
    """{partition: the least Weight of its nodes} (slurm.conf(5): 1 where unset): the order in
    which a job offered to several of PARTITIONS tries them, so that one number a node says
    which fills first, inside a partition, where Slurm goes by it, and among them, where it
    goes by the job's list. RECORDS: slurm_node_records."""
    weights = {
        str(r["NodeName"]): int({k.lower(): v for k, v in r.items()}.get("weight") or 1) for r in records
    }
    out = {}
    for partition in partitions or []:
        own = slurm_settings([*layers, partition], "slurm.conf", "partition")
        members = [weights[n] for n in _partition_members(own, list(weights)) if n in weights]
        out[str(own["PartitionName"])] = min(members, default=1)
    return out


def _cpu_jobs_cpus(record, shape, cluster):
    """The most CPUs jobs without GPUs hold on the node RECORD (keys in lower case) of SHAPE
    (_node_shape) by its own settings: those of its cores but the system's and the ones kept
    for its GPUs, RestrictedCoresPerGPU each, else its own DefCpuPerGPU."""
    cores = shape["boards"] * shape["sockets"] * shape["cores"] - _system_cores(record)
    each = int(record.get("restrictedcorespergpu") or 0)
    each = each or int(record.get("defcpupergpu") or 0) // _core_counted(record, cluster)
    return max(cores - each * _gpu_count(record.get("gres")), 0) * shape["threads"]


def slurm_node_cpu_jobs(records, cluster=None):
    """{node: _cpu_jobs_cpus} of RECORDS (slurm_node_records) that keep CPUs for their GPUs."""
    lower = {str(r["NodeName"]): {k.lower(): v for k, v in r.items()} for r in records}
    return {
        name: _cpu_jobs_cpus(r, shape, cluster)
        for name, r in lower.items()
        if (r.get("restrictedcorespergpu") or r.get("defcpupergpu")) and (shape := _node_shape(r)) is not None
    }


def slurm_partition_cores(records, partitions, layers=(), cluster=None, *, core_cpus):
    """{partition: {cpu_job_cpus, cpu_jobs_cpus, restricted, core_cpus, cpu_memory}} of each partition whose
    nodes' shape is known: cpu_job_cpus, the most CPUs a job without GPUs may hold on one of
    its nodes, its largest node's: its cores but those kept for the system (_system_cores)
    and those kept for its GPUs (_cpu_jobs_cpus), times its threads per core, at most the partition's MaxCPUsPerNode; slurmctld refuses a larger
    request ("Requested node configuration is not available"); cpu_jobs_cpus, those of all its
    nodes, past which a job waits for ever (PartitionCpuLimit). restricted: whether any of
    its nodes keeps cores for its GPUs. core_cpus: the CPUs of a core
    there (_partition_core_cpus of CORE_CPUS). cpu_memory: its DefMemPerCPU in MiB, 0
    unknown (_partition_memory), the least of its nodes' own. RECORDS the nodes' (slurm_node_records), PARTITIONS
    (slurm_partitions) over LAYERS and CLUSTER, slurm.conf's own settings."""
    usable, restricted = {}, {}
    for settings in records:
        record = {k.lower(): v for k, v in settings.items()}
        shape = _node_shape(record)
        if shape is None:
            continue
        name = str(settings["NodeName"])
        restricted[name] = bool(
            int(record.get("restrictedcorespergpu") or 0) * _gpu_count(record.get("gres"))
        )
        usable[name] = _cpu_jobs_cpus(record, shape, cluster)
    out = {}
    for partition in partitions or []:
        record = slurm_settings([*layers, partition], "slurm.conf", "partition")
        members = _partition_members(record, [str(r["NodeName"]) for r in records])
        known = [n for n in members if n in usable]
        if known and len(known) == len(members):
            most = record.get("MaxCPUsPerNode")
            limit = int(most) if str(most or "").isdigit() else None
            cpus = [usable[n] if limit is None else min(usable[n], limit) for n in known]
            out[str(record["PartitionName"])] = {
                "cpu_job_cpus": max(cpus),
                "cpu_jobs_cpus": sum(cpus),
                "restricted": any(restricted[n] for n in known),
                "core_cpus": _partition_core_cpus(record, records, core_cpus)[0],
                "cpu_memory": _partition_memory(partition, layers, cluster or {}, records)[0] or 0,
            }
    return out


def slurm_partition_gpu_defaults(records, partitions, layers=(), cluster=None, *, core_cpus):
    """{partition: {cpus, memory, core_cpus, mixed}} of each partition with a default count of
    CPUs per GPU: cpus, its DefCpuPerGPU (its own over the shared LAYERS, else CLUSTER's,
    slurm.conf's own settings); memory, what Slurm gives each of a job's GPUs there by
    default, in MiB: its DefMemPerGPU, else its DefMemPerCPU for each CPU the GPU brings
    (_partition_memory), 0 where it cannot be known: DefCpuPerGPU counts CPUs, but cores
    where every task takes one of its own (_task_per_core of CLUSTER), while DefMemPerCPU is
    per CPU; core_cpus, the CPUs of a core there; mixed, whether that differs among its
    nodes, so that no one number is right there. CORE_CPUS (_slurm_core_cpus): the most of
    any node of the cluster."""
    cluster = cluster or {}
    out = {}
    for partition in partitions or []:
        own = slurm_partition_settings([*layers, partition], cluster=cluster)
        cpus = own.get("DefCPUPerGPU", cluster.get("DefCPUPerGPU"))
        if cpus in (None, ""):
            continue
        core, mixed = _partition_core_cpus(own, records, core_cpus)
        per_cpu, per_gpu = _partition_memory(partition, layers, cluster, records)
        out[str(own["PartitionName"])] = {
            "cpus": int(cpus),
            "memory": per_gpu
            if per_gpu is not None
            else int(cpus) * (core if _task_per_core(cluster) else 1) * (per_cpu or 0),
            "core_cpus": core,
            "mixed": mixed,
        }
    return out


def slurm_node_reserve(hostvars, nodes, people_hosts, defaults):
    """{node: {cpus, memory, ...}}: what each of NODES that people also log in to (one of
    PEOPLE_HOSTS) keeps for its system, its cluster_tools_system_reserve over DEFAULTS."""
    return {
        node: {**defaults, **(hostvars[node].get("cluster_tools_system_reserve") or {})}
        for node in nodes
        if node in people_hosts
    }


def slurm_node_records(
    hostvars,
    nodes,
    manage_gpus=True,
    tmp_disk=None,
    local=None,
    complete=True,
    reserve=None,
    defaults=None,
    system=None,
):
    """Each of NODES' slurm.conf record (slurm_node_settings), in order, the one reading
    of them: the node lines, a partition's DefMemPerCPU: auto, and its cores
    (slurm_partition_cores). TMP_DISK {node: its TmpDisk} (slurm_tmp_disk), LOCAL {node:
    its local facts as the run read them} (slurm_nodes_local), RESERVE {node: what it keeps
    for its system} (slurm_node_reserve), COMPLETE, DEFAULTS and SYSTEM as there."""
    tmp_disk, local, reserve = tmp_disk or {}, local or {}, reserve or {}
    return [
        slurm_node_settings(
            hostvars[node],
            node,
            manage_gpus,
            tmp_disk.get(node),
            local.get(node),
            complete,
            reserve.get(node),
            defaults,
            system,
        )
        for node in nodes
    ]


def slurm_clusters(hosts, hostvars):
    """[[host, ...], ...]: HOSTS by each one's slurm_cluster_name in HOSTVARS (its inventory
    vars: a role's default is no host's), in the order of HOSTS, the clusters in the order
    their first host comes; hosts without a name of their own are one cluster. Several Slurm
    clusters in one inventory (Slurm's multi-cluster operation: one slurmdbd, one munge
    key) are each its hosts; a site with one name has one."""
    out = {}
    for host in hosts:
        out.setdefault(str((hostvars.get(host) or {}).get("slurm_cluster_name") or ""), []).append(host)
    return list(out.values())


def slurm_cluster(hosts, nodes, partitions, partition_defaults=None, manage_gpus=True):
    """{nodes: [{name, cpus, memory_mb, gres}], partitions: [{name, nodes, max_time}]}
    of the settings roles/slurm renders: HOSTS {name: its variables} (hostvars, or a
    site's host_vars over its group_vars), NODES the node names in order, PARTITIONS
    (slurm_partitions) over PARTITION_DEFAULTS. A node nothing was measured on shows
    what its settings declare; a partition on ALL names them."""
    out = {"nodes": [], "partitions": []}
    for name in nodes:
        record = slurm_node_settings(hosts[name], name, manage_gpus, complete=False)
        out["nodes"].append({
            "name": name, "cpus": int(record.get("CPUs", 0) or 0),
            "memory_mb": int(record.get("RealMemory", 0) or 0), "gres": _value(record.get("Gres", "")),
        })  # fmt: skip
    for partition in partitions or []:
        record = slurm_settings([partition_defaults or {}, partition], "slurm.conf", "partition")
        out["partitions"].append({
            "name": str(record["PartitionName"]), "nodes": _partition_listed(record, list(nodes)),
            "max_time": _value(record.get("MaxTime", "")),
        })  # fmt: skip
    return out


def slurm_gpu_types(hostvars, nodes, order):
    """The GPU types of NODES (names, in the order every list has the hosts), as HOSTVARS'
    settings name them, in ORDER (slurm_pool_order, cluster_tools.pools)."""
    if order not in pools.ORDERS:
        raise Error(f"slurm_pool_order must be {' or '.join(pools.ORDERS)}, not {order!r}")
    types = {n["name"]: pools.typed(n["gres"]) for n in slurm_cluster(hostvars, nodes, [])["nodes"]}
    return pools.gpu_types(types, order, list(nodes).index)


def slurm_partitions_by_gpu_type(hostvars, groups, wanted=True, host=""):
    """The partitions of HOST's Slurm cluster (without one, of every cluster of the site) by what
    its nodes in GROUPS have, as HOSTVARS' settings name it; [] unless WANTED
    (slurm_partition_per_gpu_type): CPU_PARTITION of every node, for the jobs
    without GPUs, whose PriorityTier 0 has Slurm look at them after the GPU jobs, then one for
    each GPU type, named as the type, of the nodes that have it: a node of two types stands in
    both. The oldest generation is first: partitions of the same nodes are alike to every list,
    which has them as they stand here (cluster_tools.pools). GPUs without a type name no
    partition and are refused."""
    if not wanted:
        return []
    clusters = slurm_clusters(machines(groups, "slurm-cluster", "slurm-master", "slurm-node"), hostvars)
    here = next((c for c in clusters if host in c), [h for c in clusters for h in c])
    nodes = [n for n in machines(groups, "slurm-node") if n in here]
    of = {}
    for node in slurm_cluster(hostvars, nodes, [])["nodes"]:
        for gpu in node_gpus(node["gres"]):
            if gpu in ("", CPU_PARTITION):
                raise Error(
                    f"slurm_partitions_by_gpu_type: {node['name']} has GPUs "
                    + ("without a Type" if not gpu else f"of the type {gpu}, the CPU jobs' partition")
                    + " (slurm_gres), so no partition can be named after them"
                )
            of.setdefault(gpu, []).append(node["name"])
    return [
        {"PartitionName": CPU_PARTITION, "Nodes": "ALL", "PriorityTier": 0},
        *(
            {"PartitionName": gpu, "Nodes": hostlist(names, names.index)}
            for gpu, names in sorted(of.items(), key=lambda g: vocab.gpu_rank(g[0]))
        ),
    ]


def slurm_policy_by_gpu_type(partitions):
    """The submit policy (slurm_job_submit_policy) of PARTITIONS, slurm_partitions_by_gpu_type's, {}
    where there are none:
    each job goes by what it asks for, whatever partition it names, and where all GPUs are of
    one type a job need not name it."""
    if not partitions:
        return {}
    types = [p["PartitionName"] for p in partitions if p["PartitionName"] != CPU_PARTITION]
    return {
        "cpu_partitions": CPU_PARTITION, "force_cpu_partition": True,
        "gpu_partitions": {gpu: gpu for gpu in types}, "force_gpu_partition": True,
        "default_gpu_type": types[0] if len(types) == 1 else "",
    }  # fmt: skip


def slurm_partitions_shown(hostvars, nodes, partitions, order, policy):
    """PARTITIONS (slurm_partitions) in ORDER (slurm_pool_order, cluster_tools.pools), NODES
    (names, in the order every list has the hosts) and HOSTVARS giving each one's GPUs, and
    POLICY (slurm_submit_policy) those whose jobs get none."""
    if order not in pools.ORDERS:
        raise Error(f"slurm_pool_order must be {' or '.join(pools.ORDERS)}, not {order!r}")
    nodes = list(nodes)
    types = {n["name"]: pools.typed(n["gres"]) for n in slurm_cluster(hostvars, nodes, [])["nodes"]}
    on, named = {}, pools.without_gpus(policy)
    for i, partition in enumerate(partitions or []):
        listed = next((v for k, v in partition.items() if str(k).lower() == "nodes"), None)
        on[i] = [n for n in _partition_members({"Nodes": listed}, nodes) if n in types]
    without = {i for i, name in enumerate(slurm_partition_names(partitions or [])) if name in named}
    return [partitions[i] for i in pools.ordered(on, types, order, nodes.index, without)]


def slurm_partition_names(partitions):
    """The names of PARTITIONS (slurm_partitions), in their order."""
    return [str(next(v for k, v in p.items() if str(k).lower() == "partitionname")) for p in partitions]


def slurm_hosts_shown(hosts, hostvars, clusters, order):
    """HOSTS (names, the site's own list of its machines) in the order every list has them.
    Where the site is several Slurm clusters (CLUSTERS, slurm_clusters), a server is a pool of
    its own, so they stand as pools do in ORDER (slurm_pool_order, cluster_tools.pools): by
    their GPUs' generation, or as listed. A host of no cluster comes first, as pools without
    GPUs do."""
    hosts = list(hosts)
    if order not in pools.ORDERS:
        raise Error(f"slurm_pool_order must be {' or '.join(pools.ORDERS)}, not {order!r}")
    if len(clusters) < 2:
        return hosts
    of = {
        h: i for i, cluster in enumerate(sorted(clusters, key=lambda c: hosts.index(c[0]))) for h in cluster
    }
    on = {i: [h for h in hosts if of.get(h) == i] for i in sorted(set(of.values()))}
    types = {n["name"]: pools.typed(n["gres"]) for n in slurm_cluster(hostvars, list(of), [])["nodes"]}
    place = {i: at for at, i in enumerate(pools.ordered(on, types, order, hosts.index))}
    return sorted(hosts, key=lambda h: place.get(of.get(h), -1))


def _logical_lines(text):
    """TEXT's lines as Slurm reads them (parse_config.c _get_next_line): each line's
    comment dropped (a # after an even number of backslashes), then a line ending in an
    odd number of backslashes, blanks after them aside, joined to the next one without
    its last backslash."""
    out, held = [], ""
    for raw in str(text).splitlines():
        line = re.sub(r"(?<!\\)((?:\\\\)*)#.*", r"\1", raw)
        ends = re.search(r"(\\+)\s*$", line)
        if ends and len(ends.group(1)) % 2 == 1:
            held += line[: ends.end(1) - 1]
            continue
        out.append(held + line)
        held = ""
    if held:
        out.append(held)
    return out


def _tokens(line):
    """The key=value words of LINE, quotes removed, a comment dropped; blanks around "="
    are allowed, as Slurm allows them."""
    line = re.sub(r"\s*=\s*", "=", line)
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        return list(lexer)
    except ValueError:  # an unbalanced quote: Slurm splits on blanks then, as here
        return line.split("#", 1)[0].split()


def _canonical_value(conf, part, key, value):
    """VALUE as the file says it, a host list and a boolean in one form. Another spelling
    Slurm reads alike stays as written: slurmctld shows it so (scontrol show config), and
    the restart's guard holds a changed setting to a difference the files name; _normal
    reads the spellings alike."""
    if key in HOSTLISTS:
        return ",".join(sorted(hostnames(value)))
    kind = {k.lower(): v["type"] for k, v in _table(conf, part).items()}.get(key)
    if kind == "boolean" and value.lower() in _TRUE | _FALSE:
        return "yes" if value.lower() in _TRUE else "no"
    return value


def slurm_conf_parse(text, conf):
    """The settings of a rendered file: {"global": {key: [values]}, "records": {(part,
    name): {key: value}}}, keys lower-case."""
    out = {"global": {}, "records": {}}
    firsts = {v.lower(): k for k, v in RECORDS.get(conf, {}).items()}
    for raw in _logical_lines(text):
        tokens = _tokens(raw)
        if not tokens:
            continue
        # slurm.conf(5): "Include <file>" reads that file there; the parse keeps the name.
        if len(tokens) == 2 and tokens[0].lower() == "include" and "=" not in tokens[0]:
            out["global"].setdefault("include", []).append(tokens[1])
            continue
        pairs = [t.partition("=") for t in tokens]
        lead = pairs[0][0].lower()
        part = firsts.get(lead)
        if conf == "gres.conf" and lead == "nodename" and len(pairs) > 1:
            part = "line"
        if part is None:
            key, _, value = pairs[0]
            out["global"].setdefault(key.lower(), []).append(
                _canonical_value(conf, "global", key.lower(), value)
            )
            continue
        fields = {k.lower(): _canonical_value(conf, part, k.lower(), v) for k, _, v in pairs}
        # A line naming several nodes (NodeName=n[01-20]) says the same of each: one
        # record per node, so a file that lists them together and one that lists them
        # apart compare node by node. NodeName=DEFAULT is the defaults, kept whole.
        nodes = fields.get("nodename", "")
        each = (
            nodes.split(",")
            if (part == "node" or conf == "gres.conf") and "," in nodes and nodes.lower() != "default"
            else [nodes]
        )
        for node in each:
            one = {**fields, "nodename": node} if "nodename" in fields else fields
            if conf == "gres.conf":
                name = tuple(one.get(k, "") for k in ("nodename", "name", "type", "file"))
            else:
                name = one[RECORDS[conf][part].lower()]
            # Each DEFAULT line holds for the lines after it, until the next: one record each.
            again = sum(1 for of, was in out["records"] if of == part and _of_default(was))
            if again and _of_default(name):
                name = f"{name} ({again + 1})"
            out["records"][(part, name)] = one
    return out


def _of_default(name):
    """Whether a record's NAME (slurm_conf_parse) is a DEFAULT line's, the first or a later one."""
    return isinstance(name, str) and name.upper().split(" ")[0] == "DEFAULT"


def slurm_conf_diff(old, new, conf):
    """Each setting OLD and NEW (rendered texts) disagree on, as {"conf", "where", "key",
    "old", "new"} (None where a side lacks it; "added" or "removed" true on the fields
    of a node, partition or gres.conf line only one side has), sorted; [] when they say
    the same. A secret's two values (SECRETS) are shown as that, never themselves."""
    a, b = slurm_conf_parse(old, conf), slurm_conf_parse(new, conf)
    out = []
    for key in sorted(set(a["global"]) | set(b["global"])):
        x, y = a["global"].get(key), b["global"].get(key)
        if x != y:
            hidden = key in SECRETS
            same = _normal(conf, key, _show(x), values=a["global"]) == _normal(
                conf, key, _show(y), values=b["global"]
            )
            out.append({
                "conf": conf, "where": conf, "key": _spelt(conf, "global", key),
                "old": "(secret)" if hidden and x is not None else _show(x),
                "new": ("(the same)" if same else "(another secret)") if hidden and y is not None else _show(y),
                **({"same": True} if same else {}),
            })  # fmt: skip
    for name in sorted(set(a["records"]) | set(b["records"]), key=str):
        x, y = a["records"].get(name, {}), b["records"].get(name, {})
        where = f"{name[0]} {' '.join(n for n in name[1] if n) if isinstance(name[1], tuple) else name[1]}"
        whole = (
            {"added": True}
            if name not in a["records"]
            else {"removed": True}
            if name not in b["records"]
            else {}
        )
        for key in sorted(set(x) | set(y)):
            if x.get(key) != y.get(key):
                same = not whole and (
                    _normal(conf, key, x.get(key), name[0]) == _normal(conf, key, y.get(key), name[0])
                    or (name[0] == "node" and _same_shape(x, y, key))
                )
                out.append({
                    "conf": conf, "where": where, "key": _spelt(conf, name[0], key),
                    "old": x.get(key), "new": y.get(key), **whole, **({"same": True} if same else {}),
                })  # fmt: skip
    return out


def _show(values):
    return None if values is None else " | ".join(values)


def _spelt(conf, part, key):
    """KEY (lower-case) as Slurm spells it, or as given when Slurm has no such key."""
    for name in PARAMETERS["files"].get(conf, {}).get(part, {}):
        if name.lower() == key:
            return name
    return key


def slurm_conf_difference_line(d):
    """One slurm_conf_diff entry as a line: where, key, then each side or (unset), and
    whether Slurm reads both sides the same (a default written out or left out)."""
    unset = "(unset)"
    line = f"{d['where']}: {d['key']}: {d['old'] if d['old'] is not None else unset} -> {d['new'] if d['new'] is not None else unset}"
    return line + ", the same to Slurm" if d.get("same") else line


# Values never shown: slurmdbd.conf's database password, the job completion
# database's, and slurm.conf's password (or socket) for the accounting storage.
SECRETS = {"storagepass", "jobcomppass", "accountingstoragepass"}

# Changes Slurm's manual says cost running jobs or the controller's state, each with the
# manual's words (slurm.conf(5), cgroup.conf(5), gres.conf(5), slurmdbd.conf(5)) or, where
# it is silent, what the key holds. {file: {key (lower-case): why}}.
RISKY = {
    "slurm.conf": {
        "clustername": "slurmctld refuses the state saved under another name, and accounting starts a new history",
        "statesavelocation": "all running and pending job information is stored here; a new place is a start without it",
        "selecttype": "when changed, all job information (running and pending) will be lost",
        "selecttypeparameters": "how the running jobs' cores and memory are counted against each node",
        "switchtype": "records of all jobs in any state may be lost",
        "authtype": "interrupts outstanding job steps: no jobs should be running when this is changed",
        "credtype": "signs the job credentials the running steps were launched with",
        "proctracktype": "slurmd tracks each running step's processes through it",
        "taskplugin": "fences the running tasks into their CPUs",
        "slurmuser": "owns the saved state; another user cannot read it",
        "slurmdspooldir": "holds each node's state of its running jobs",
        "slurmctldport": "every daemon and command reaches slurmctld here",
        "slurmdport": "slurmctld reaches every node here; unreached nodes go down with their jobs",
        "accountingstoragetype": "the associations and limits every job is held to come from here",
        "accountingstoragehost": "the associations and limits every job is held to come from here",
        "accountingstorageport": "the associations and limits every job is held to come from here",
        "accountingstoragebackuphost": "the associations and limits every job is held to come from here",
        "accountingstorageexternalhost": "the jobs' records are sent there",
        "accountingstorageparameters": "how slurmctld reaches the accounting storage",
        "accountingstoragepass": "how slurmctld authenticates to the accounting storage",
        "accountingstorageuser": "the associations and limits every job is held to come from here",
        "accountingstorageenforce": "the limits every running and pending job is held to",
        "accountingstoragetres": "the resources every job's usage is recorded against",
    },
    "cgroup.conf": {
        "cgroupplugin": "the running steps live in the cgroups of the plugin that started them",
        "cgroupmountpoint": "the running steps live in the cgroups under it",
        "cgroupslice": "requires to stop all the slurmstepd scopes in the node and restart slurmd",
        "ignoresystemd": "the cgroup can be modified by systemd and cause issues to jobs",
    },
    "gres.conf": {
        "autodetect": "a count that differs from what is configured sets the node invalid and drains it",
    },
    "slurmdbd.conf": {
        "storagetype": "the database holds every association and the accounting history",
        "storagehost": "the database holds every association and the accounting history",
        "storageport": "the database holds every association and the accounting history",
        "storageloc": "the database holds every association and the accounting history",
        "storageuser": "the database holds every association and the accounting history",
        "authtype": "slurmctld and every command authenticate to slurmdbd with it",
        "slurmuser": "owns the database connection and the daemon's files",
    },
}
# A node's fields slurmd must register with: one that registers with less than is
# configured is placed DOWN, and a changed GRES count aborts the jobs using it.
RISKY_NODE = {
    "cpus", "boards", "socketsperboard", "sockets", "corespersocket", "threadspercore", "realmemory", "gres",
    "corespeccount", "cpuspeclist", "memspeclimit", "nodeaddr", "nodehostname", "port",
}  # fmt: skip
NODE_WHY = (
    "a node that registers with less than is configured is placed DOWN; a changed GRES count aborts its jobs"
)
GRES_WHY = "changing a node's GRES records without draining it aborts the running jobs that use them"


def _normal(conf, key, value, part="global", values=None):
    """VALUE as Slurm reads it: a plugin of none and a key left out are Slurm's default
    (DEFAULTS, RECORD_DEFAULTS, NONE_IS_UNSET; slurmdbd's DbdAddr is its DbdHost, from
    VALUES, the rest of that side), and a key read in more than one spelling is in its own."""
    if value is not None and key in NONE_IS_UNSET.get(conf, ()) and "none" in value.lower():
        value = None
    if value is None and conf == "slurmdbd.conf" and key == "dbdaddr":
        value = _show((values or {}).get("dbdhost"))
    if value is None:
        value = (
            slurm_default(conf, key)
            if part == "global"
            else RECORD_DEFAULTS.get(conf, {}).get(part, {}).get(key)
        )
    if value is not None:
        value = _spelling(key, value)
    if value is not None and conf == "slurm.conf" and key == "taskplugin":
        # read_config.c _sort_task_plugin: the "task/" prefix is optional, the order Slurm's own
        return ",".join(sorted((x[5:] if x.startswith("task/") else x) for x in value.split(",") if x))
    return value


# A node's processors, which slurm.conf(5) lets a line give in more than one way: Sockets
# on a node with no Boards is SocketsPerBoard (one board), and CPUs left out is boards x
# sockets x cores x threads (each 1 left out). Each key is the part of the shape it gives.
NODE_SHAPE = {
    "boards": "boards", "sockets": "sockets", "socketsperboard": "sockets",
    "corespersocket": "cores", "threadspercore": "threads", "cpus": "cpus",
}  # fmt: skip


def _node_shape(record):
    """RECORD's {boards, sockets (per board), cores, threads, cpus} as Slurm reads them;
    None where it gives no sockets (Slurm then works them out from CPUs) or no number."""
    try:
        shape = {
            "boards": int(record.get("boards") or 1),
            "sockets": int(record.get("socketsperboard") or record.get("sockets") or 0),
            "cores": int(record.get("corespersocket") or 1),
            "threads": int(record.get("threadspercore") or 1),
        }
        if not shape["sockets"]:
            return None
        shape["cpus"] = int(record.get("cpus") or math.prod(shape.values()))
    except ValueError:
        return None
    return shape


def _same_shape(x, y, key):
    """Whether node records X and Y give the part of the shape KEY gives alike."""
    a, b = _node_shape(x), _node_shape(y)
    return key in NODE_SHAPE and a is not None and b is not None and a[NODE_SHAPE[key]] == b[NODE_SHAPE[key]]


def _spelling(key, value):
    """VALUE in one spelling of the several Slurm or the system reads alike."""
    if key.endswith("pidfile") and value.startswith("/var/run/"):
        return "/run/" + value[len("/var/run/") :]  # /var/run is /run (FHS 3.0)
    if key == "authinfo" and "=" not in value:
        return "socket=" + value  # the old form, a bare socket (src/interfaces/auth.c)
    if key == "jobacctgatherfrequency" and value.isdigit():
        return "task=" + value  # a bare number is the task interval (slurm.conf(5))
    if key == "clustername":
        return value.lower()  # read_config.c lowers it as it reads it, as sacctmgr does
    return value


# Keys of RISKY that are lists where one more name costs nothing: a job that runs keeps its
# record of what it had (measured, 26.11.1), and only a name that goes is a loss.
RISKY_LESS = {"accountingstoragetres"}


def _only_more(key, old, new):
    """Whether KEY of RISKY_LESS has every name in NEW that it had in OLD."""
    names = [{x.strip().lower() for x in str(v or "").split(",") if x.strip()} for v in (old, new)]
    return key in RISKY_LESS and names[0] <= names[1]


def slurm_conf_risky(differences, accepted=None, detected=None):
    """Of DIFFERENCES (slurm_conf_diff, each with its "conf"), those that cost running
    jobs or state, as {"change": "where: Key=new", "old", "why"}; a change listed in
    ACCEPTED is left out. A record's line that is new costs nothing; one that goes, or
    whose registered fields change, does. DETECTED ({file: {key (lower-case): value}})
    is what a key left out or at autodetect is on the hosts: CgroupPlugin's autodetect
    is cgroup/v2 where every node runs the unified hierarchy, and naming it so keeps
    every running step where it is."""
    accepted = {str(x).strip() for x in accepted or []}

    def resolved(conf, key, value):
        found = (detected or {}).get(conf, {}).get(key)
        return found if found and (value is None or str(value).lower() == "autodetect") else value

    new_nodes = {
        d["where"].split(" ", 1)[1] for d in differences if d.get("added") and d["where"].startswith("node ")
    }
    out = []
    for d in differences:
        conf, key = d.get("conf", ""), d["key"].lower()
        kind, _, name = d["where"].partition(" ")
        if d["where"] == conf:
            same = d.get("same") or _normal(conf, key, resolved(conf, key, d["old"])) == _normal(
                conf, key, resolved(conf, key, d["new"])
            )
            why = None if same or _only_more(key, d["old"], d["new"]) else RISKY.get(conf, {}).get(key)
        elif d.get("same"):
            why = None
        elif conf == "gres.conf":  # its first name is the node (a host list, expanded), when it has one
            of = set(name.split(" ", 1)[0].split(","))
            why = None if d.get("added") and of <= new_nodes else GRES_WHY
        elif d.get("added"):
            why = None
        elif kind == "node":
            why = NODE_WHY if key in RISKY_NODE or d.get("removed") else None
        else:
            why = "the jobs of a partition that goes lose their partition" if d.get("removed") else None
        change = f"{d['where']}: {d['key']}={d['new'] if d['new'] is not None else '(unset)'}"
        if why and change not in accepted:
            out.append({"change": change, "old": d["old"], "why": why})
    return out


# What Slurm assumes for a key a file leaves out (Slurm 26.05: each file's man page and
# src/common/read_config.h DEFAULT_*), for every key the plays reason about or deepops
# once wrote at Slurm's own value: a key written at its default and one left out read the
# same, so dropping such a line is no change. {file: {key (lower-case): value}}.
DEFAULTS = {
    "slurm.conf": {
        "accountingstoragepass": "/var/run/munge/munge.socket.2",  # MUNGE's default socket
        "accountingstorageport": "6819",
        "authtype": "auth/munge",
        "batchstarttimeout": "10",
        "healthchecktimeout": "60",
        "inactivelimit": "0",
        "killwait": "30",
        "messagetimeout": "10",
        "jobacctgatherfrequency": "task=30",
        "minjobage": "300",
        "prioritycalcperiod": "5",
        "prioritymaxage": "7-0",
        "prioritytype": "priority/multifactor",
        "proctracktype": "proctrack/cgroup",
        "schedulertype": "sched/backfill",
        "selecttype": "select/cons_tres",
        "slurmctlddebug": "info",
        "slurmctldport": "6817",
        "slurmctldtimeout": "120",
        "slurmddebug": "info",
        "slurmdport": "6818",
        "slurmdspooldir": "/var/spool/slurmd",
        "slurmdtimeout": "300",
        "waittime": "0",
    },
    "slurmdbd.conf": {
        "authinfo": "socket=/var/run/munge/munge.socket.2",  # MUNGE's default socket
        "authtype": "auth/munge",
        "dbdport": "6819",
        "debuglevel": "info",
        "storagehost": "localhost",
        "storageloc": "slurm_acct_db",
        "storageport": "3306",
    },
    "cgroup.conf": {"allowedramspace": "100", "allowedswapspace": "0"},
}
# The same for a record's keys: {file: {part: {key (lower-case): value}}}.
RECORD_DEFAULTS = {
    "slurm.conf": {"partition": {"oversubscribe": "NO", "state": "UP"}, "node": {"state": "UNKNOWN"}}
}
# Plugin keys whose "<kind>/none" is no plugin at all: read_config.c sets any value holding
# "none" to unset, the default.
NONE_IS_UNSET = {"slurm.conf": {"switchtype", "jobcomptype"}}


def slurm_default(conf, key):
    """Slurm's value for KEY of the file CONF when the file leaves it out (DEFAULTS), or
    None where DEFAULTS does not hold it."""
    return DEFAULTS.get(conf, {}).get(str(key).lower())


def slurm_unless_default(value, conf, key):
    """VALUE, or "" (the key left out) where it is Slurm's own default for KEY of CONF: a
    value the role works out is written only where it differs."""
    return "" if str(value) == slurm_default(conf, key) else value


def _default_int(key):
    return int(DEFAULTS["slurm.conf"][key.lower()])


def slurm_conf_values(conf, name="slurm.conf"):
    """{key (lower-case): its value} of the global settings of CONF, the text of the
    Slurm file NAME, the last one where a key repeats, as Slurm reads them (blanks around
    "=", any case, quotes, comments): the one reading of a setting, for the plays and the
    docs alike."""
    return {k: v[-1] for k, v in slurm_conf_parse(conf, name)["global"].items()}


def slurm_conf_qos(conf):
    """The QoS the partitions of slurm.conf text CONF name (QOS, AllowQos, DenyQos), sorted;
    ALL is every one."""
    found = set()
    for (part, _), fields in slurm_conf_parse(conf, "slurm.conf")["records"].items():
        if part == "partition":
            for key in ("qos", "allowqos", "denyqos"):
                found |= {q.strip().lower() for q in fields.get(key, "").split(",")}
    return sorted(found - {"", "all", "n/a"})


def slurm_accounting_default_qos(spec):
    """The QoS a slurm_accounting SPEC gives a job without one (its root account's
    default_qos), "" where it leaves that to Slurm's own `normal`."""
    return _accounting_spec.default_qos(spec or {}) or ""


def slurm_licenses(spec, site=""):
    """slurm.conf's Licenses, ["name:count"]: SITE's (its text, or a list) and those a
    slurm_accounting SPEC's own limits count by (slurm_accounting_spec licenses)."""
    given = site.split(",") if isinstance(site, str) else list(site or [])
    given = [one.strip() for one in given if one and one.strip()]
    names = {re.split("[:=]", one)[0] for one in given}
    own = [n for n in _accounting_spec.licenses(spec or {}) if n not in names]
    return given + [f"{n}:{_accounting_spec.LICENSES_IN_ALL}" for n in own]


def slurm_job_rules(spec):
    """{QoS: {kind of job: {max_wall, max_cpus_per_user}}} of a slurm_accounting SPEC."""
    return _accounting_spec.job_rules(spec or {})


def slurm_counted_gpus(spec):
    """{QoS: {GPU type: the license each such GPU brings a job}} of a slurm_accounting SPEC."""
    return _accounting_spec.counted_gpus(spec or {})


def slurm_gpu_quotas(spec):
    """{account: {QoS: {GPU type: [GPUs at once, the account whose limit it is]}}} of every
    account of a slurm_accounting SPEC that a limit of qos_gpus holds."""
    held = _accounting_spec.quotas_held_to(spec or {})
    return {a: {q: {t: list(v) for t, v in ts.items()} for q, ts in qs.items()} for a, qs in held.items()}


def slurm_cpu_license(spec):
    """The license a job without GPUs carries for each CPU, "" where SPEC limits none."""
    return _accounting_spec.CPU_LICENSE if _accounting_spec.counts_cpus(spec or {}) else ""


def slurm_accounting_roots_qos(spec):
    """The QoS of a slurm_accounting SPEC that its root account lists and no other does: an
    administrators' emergency tier, which each of them holds by name."""
    accounts = (spec or {}).get("accounts") or {}
    root = (accounts.get(_accounting_spec.ROOT) or {}).get("qos") or []
    others = {
        q for name, a in accounts.items() if name != _accounting_spec.ROOT for q in (a or {}).get("qos") or []
    }
    return sorted(set(root) - others)


def slurm_conf_node_values(conf, key):
    """{node: its KEY} of every NodeName line of slurm.conf text CONF that sets KEY, a
    line's host list given to each of its nodes."""
    out = {}
    for (part, name), fields in slurm_conf_parse(conf, "slurm.conf")["records"].items():
        if part == "node" and key.lower() in fields:
            out.update(dict.fromkeys(hostnames(name), fields[key.lower()]))
    return out


def slurm_time_seconds(value):
    """A Slurm time limit (slurm.conf DefaultTime, MaxTime; sbatch --time) in seconds:
    "minutes", "minutes:seconds", "hours:minutes:seconds", "days-hours",
    "days-hours:minutes", "days-hours:minutes:seconds"; None for UNLIMITED or INFINITE
    or nothing. Any other text is refused (ValueError), never guessed at."""
    text = str(value if value is not None else "").strip()
    if not text or text.upper() in ("UNLIMITED", "INFINITE"):
        return None
    days, _, rest = text.rpartition("-") if "-" in text else ("", "", text)
    parts = rest.split(":")
    if not all(p.isdigit() for p in parts) or (days and not days.isdigit()) or len(parts) > 3:
        raise ValueError(f"{value!r} is not a Slurm time")
    n = [int(p) for p in parts]
    if days:  # days-hours[:minutes[:seconds]]
        h, m, s = (n + [0, 0])[:3]
        return int(days) * 86400 + h * 3600 + m * 60 + s
    if len(n) == 1:  # minutes
        return n[0] * 60
    if len(n) == 2:  # minutes:seconds
        return n[0] * 60 + n[1]
    return n[0] * 3600 + n[1] * 60 + n[2]


# sched/backfill's window in minutes: its default, and the most it takes (slurm.conf(5)
# SchedulerParameters bf_window, bf_resolution).
BACKFILL_WINDOW_DEFAULT, BACKFILL_WINDOW_MAX = 1440, 43200
BACKFILL_RESOLUTION_DEFAULT, BACKFILL_RESOLUTION_MAX = 60, 3600


def slurm_backfill_parameters(partitions, defaults=None):
    """SchedulerParameters for the backfill window PARTITIONS need (slurm_partitions, each
    over DEFAULTS, slurm_partition_conf_defaults and slurm_partition_conf): bf_window "at least as long as the highest
    allowed time limit ... to prevent job starvation", with bf_resolution raised in step,
    as slurm.conf(5) advises when bf_window is (one window holds as many steps as
    Slurm's defaults, 1440 minutes in 60-second steps). A partition without a MaxTime,
    or with UNLIMITED, takes the longest window Slurm has. None while Slurm's own
    defaults suffice (no partition allows more than a day), so the key stays out."""
    longest = 0
    for part in partitions or []:
        settings = slurm_settings([defaults or {}, part], "slurm.conf", "partition")  # keys in any case
        seconds = slurm_time_seconds(settings.get("MaxTime"))
        longest = max(longest, BACKFILL_WINDOW_MAX * 60 if seconds is None else seconds)
    window = min(BACKFILL_WINDOW_MAX, -(-longest // 60))
    if window <= BACKFILL_WINDOW_DEFAULT:
        return None
    step = BACKFILL_RESOLUTION_DEFAULT * window // BACKFILL_WINDOW_DEFAULT
    return [f"bf_window={window}", f"bf_resolution={min(BACKFILL_RESOLUTION_MAX, step)}"]


def slurm_partition_values(conf, key):
    """{partition: its KEY} of every PartitionName line of slurm.conf text CONF that sets
    KEY (a DEFAULT line's value given to the partitions after it that do not set it)."""
    out, default = {}, None
    for (part, name), fields in slurm_conf_parse(conf, "slurm.conf")["records"].items():
        if part != "partition":
            continue
        if _of_default(name):
            default = fields.get(key.lower(), default)
            continue
        value = fields.get(key.lower(), default)
        if value is not None:
            out[name] = value
    return out


# Each kind of record the accounting database keeps, as slurmdbd.conf(5) names its purge
# and its archive.
DB_RECORDS = (
    ("PurgeEventAfter", "ArchiveEvents"),
    ("PurgeJobAfter", "ArchiveJobs"),
    ("PurgeResvAfter", "ArchiveResvs"),
    ("PurgeStepAfter", "ArchiveSteps"),
    ("PurgeSuspendAfter", "ArchiveSuspend"),
    ("PurgeTXNAfter", "ArchiveTXN"),
    ("PurgeUsageAfter", "ArchiveUsage"),
)


def slurm_dbd_retention(months, archive_dir):
    """slurmdbd.conf settings that keep every kind of record MONTHS months, each archived
    to ARCHIVE_DIR before it is purged (slurmdbd.conf(5): a purge runs at the start of
    each month, an archive file `sacctmgr archive load` reads back); {} for 0, Slurm's
    default of keeping everything."""
    months = int(months or 0)
    if months < 0:
        raise Error(f"slurm_db_keep_months: {months} is not a number of months")
    if not months:
        return {}
    if not str(archive_dir or "").startswith("/"):
        raise Error(f"slurm_db_archive_dir: {archive_dir!r} is not an absolute path")
    out = {"ArchiveDir": str(archive_dir)}
    for purge, archive in DB_RECORDS:
        out[purge] = f"{months}months"
        out[archive] = True
    return out


def slurm_kill_wait(conf):
    """KillWait of slurm.conf text CONF in seconds, Slurm's default where unset."""
    return _int(slurm_conf_values(conf), "KillWait", _default_int("KillWait"))


def _int(values, key, default):
    raw = values.get(key.lower())
    return int(raw) if raw is not None and raw.lstrip("-").isdigit() else default


def slurm_conf_problems(conf):
    v = slurm_conf_values(conf)
    problems = []
    message = _int(v, "MessageTimeout", _default_int("MessageTimeout"))
    unkillable = _int(v, "UnkillableStepTimeout", max(60, 5 * message))
    if unkillable < 5 * message:
        problems.append(
            f"UnkillableStepTimeout={unkillable} is below 5 x MessageTimeout ({5 * message}): "
            "nodes drain while a step is still being killed"
        )
    interval = _int(v, "HealthCheckInterval", 0)
    check = _int(v, "HealthCheckTimeout", _default_int("HealthCheckTimeout"))
    if interval > 0 and check >= interval:
        problems.append(f"HealthCheckTimeout={check} is not below HealthCheckInterval={interval}")
    kill_wait = _int(v, "KillWait", _default_int("KillWait"))
    complete = _int(v, "CompleteWait", 0)
    if complete and complete < kill_wait + 2:
        problems.append(f"CompleteWait={complete} is neither 0 nor at least KillWait + 2 ({kill_wait + 2})")
    prolog = _int(v, "PrologTimeout", _int(v, "PrologEpilogTimeout", 0))
    batch = _int(v, "BatchStartTimeout", _default_int("BatchStartTimeout"))
    if prolog and batch < prolog:
        problems.append(
            f"BatchStartTimeout={batch} is below the prolog's limit ({prolog}): a prolog that "
            "is slow but within its limit aborts the batch launch or the srun"
        )
    reset = v.get("priorityusageresetperiod", "none").lower()
    if v.get("prioritydecayhalflife", "7-0") in ("0", "0-0", "00:00:00") and reset == "none":
        problems.append(
            "PriorityDecayHalfLife=0 without a PriorityUsageResetPeriod: no usage is ever forgotten"
        )
    if v.get("metricstype"):
        shared = "ignore_private_data" in v.get("metricsparameters", "").lower().split(",")
        shut = "MetricsAuthUsers" if v.get("metricsauthusers") else ""
        if not shut and v.get("privatedata", "none").lower() != "none" and not shared:
            shut = "PrivateData"
        if shut:
            problems.append(
                f"{shut} shuts slurmctld's metrics endpoints to who has no token, Prometheus too: with "
                "PrivateData, MetricsParameters=ignore_private_data opens them to everybody, and "
                'MetricsType: "" serves none'
            )
    return problems


def slurm_dbd_conf_problems(dbd, conf):
    """What slurmdbd.conf text DBD and slurm.conf text CONF must say alike and do not: the
    daemons then refuse each other's messages, or look for each other on another protocol."""
    d, c = slurm_conf_values(dbd, "slurmdbd.conf"), slurm_conf_values(conf)
    problems = []
    for key, default in (("AuthType", "auth/munge"), ("HashPlugin", "hash/k12")):
        ours, theirs = d.get(key.lower(), default).lower(), c.get(key.lower(), default).lower()
        if ours != theirs:
            problems.append(f"{key} is {ours} in slurmdbd.conf and {theirs} in slurm.conf")
    for option in ("EnableIPv6", "DisableIPv4"):
        ours, theirs = (
            option.lower() in v.get("communicationparameters", "").lower().split(",") for v in (d, c)
        )
        if ours != theirs:
            problems.append(
                f"CommunicationParameters={option} is in {'slurmdbd' if ours else 'slurm'}.conf alone"
            )
    return problems


def _pairs(line):
    """KEY=VALUE words of a slurm.conf line, templates left out."""
    line = re.sub(r"\{\{.*?\}\}|\{%.*?%\}", "", line)
    return dict(w.split("=", 1) for w in line.split() if "=" in w)


def slurm_conf_cluster(conf):
    nodes, partitions = [], []
    for line in _logical_lines(conf):
        if line.startswith("NodeName=") and "{%" not in line.split()[0]:
            kv = _pairs(line)
            nodes.append({"name": kv["NodeName"], "cpus": int(kv.get("CPUs", 0) or 0),
                          "memory_mb": int(kv.get("RealMemory", 0) or 0), "gres": kv.get("Gres", "")})  # fmt: skip
        elif line.startswith("PartitionName="):
            kv = _pairs(line)
            partitions.append(kv)
    names = [name for node in nodes for name in hostnames(node["name"])]
    return {"nodes": nodes, "partitions": [
        {"name": p["PartitionName"], "nodes": _partition_listed(p, names), "max_time": p.get("MaxTime", "")}
        for p in partitions
    ]}  # fmt: skip


def _conf_sizes(conf):
    """(its settings, the sizes among them, the nodes' records, the partitions' sizes, the CPUs
    of a core jobs are given whole) of slurm.conf text CONF."""
    parsed = slurm_conf_parse(conf, "slurm.conf")
    cluster = {k: v[-1] for k, v in parsed["global"].items()}
    shared, nodes, partitions = {"node": {}, "partition": {}}, {}, []
    for (part, name), fields in parsed["records"].items():
        if _of_default(name):
            shared[part].update({k: v for k, v in fields.items() if k != f"{part}name"})
        elif part == "node":
            for host in hostnames(name):
                nodes[host] = {**shared[part], **fields, "NodeName": host}
        else:
            partitions.append({**shared[part], **fields})
    records = list(nodes.values())
    how = cluster.get("selecttypeparameters", "")
    core_cpus = (
        max([int(r.get("threadspercore") or 1) for r in records] or [1]) if slurm_whole_cores(how) else 1
    )
    defaults = ("DefCPUPerGPU", *DEFAULT_MEMORY)

    def numbers(record, keys=defaults):
        return {k: record[k.lower()] for k in keys if str(record.get(k.lower(), "")).isdigit()}

    lines = [
        {
            "PartitionName": p["partitionname"],
            "Nodes": p.get("nodes", ""),
            **numbers(p, (*defaults, "MaxCPUsPerNode")),
            **({"State": p["state"]} if p.get("state") else {}),
        }
        for p in partitions
    ]
    return cluster, {**numbers(cluster), "SelectTypeParameters": how}, records, lines, core_cpus


def slurm_sizes_shown(conf, cpu_jobs_percent):
    """Lines saying what a GPU brings a job on each kind of node of each partition of
    slurm.conf text CONF and what is left for CPU jobs, for a deploy to show: a node whose
    GPUs could have more by the rule (_rule_cores by CPU_JOBS_PERCENT) says so, where a
    smaller node of its partition, or the site's own number, decides. Where jobs preempt, a
    GPU type whose nodes stand in several partitions is named too (_split_types)."""
    cluster, numbers, records, lines, core_cpus = _conf_sizes(conf)
    nodes = {str(r["NodeName"]): {k.lower(): v for k, v in r.items()} for r in records}
    given = slurm_partition_gpu_defaults(records, lines, [{}], numbers, core_cpus=core_cpus)
    out = {}
    for line in lines:
        name = line["PartitionName"]
        for node in _partition_members(line, list(nodes)) if name in given else []:
            record = nodes.get(node) or {}
            rule = _rule_cores(record, cpu_jobs_percent)
            if rule is None:
                continue
            cpus = int(record.get("defcpupergpu") or given[name]["cpus"])
            cores = math.ceil(cpus / _core_counted(record, numbers))
            gpus, memory = _gpu_count(record.get("gres")), given[name]["memory"]
            if record.get("defmempercpu") and not line.get("DefMemPerGPU"):
                counted = int(record.get("threadspercore") or 1) if _task_per_core(numbers) else 1
                memory = cpus * counted * int(record["defmempercpu"])
            text = (
                f"{_node_cores(record)} cores, {_system_cores(record)} of them the system's; {gpus} GPUs of"
                f" {cores} cores" + (f" and {memory / 1024:.1f} GiB" if memory else "") + " each;"
                f" {_node_cores(record) - _system_cores(record) - cores * gpus} cores left"
                + (f" (by the rule a GPU could have {rule} here)" if rule > cores else "")
            )
            out.setdefault((name, text), []).append(node)
    return [
        *(f"{name}: {', '.join(on)}: {text}" for (name, text), on in out.items()),
        *_split_types(
            cluster, nodes, [line for line in lines if line["PartitionName"] in given and not _closed(line)]
        ),
    ]


def _split_types(cluster, nodes, lines):
    """What to know of each GPU type of NODES ({node: its record, keys in lower case}) whose
    nodes the GPU partitions LINES divide among them, where CLUSTER's jobs preempt
    (PreemptType): Slurm tries a job's partitions one after another and preempts in the first
    that lets it, so jobs are thrown out beside free GPUs of the next. Partitions over the
    same nodes (a debug one beside the ordinary one) divide nothing."""
    if str(cluster.get("preempttype") or "").lower() in ("", "preempt/none"):
        return []
    types = {}
    for line in lines:
        for node in _partition_members(line, list(nodes)):
            gres = nodes.get(node, {}).get("gres") or ""
            for kind in re.findall(r"gpu:([^:,()]+):\d", gres if isinstance(gres, str) else ",".join(gres)):
                types.setdefault(kind, {}).setdefault(line["PartitionName"], set()).add(node)
    return [
        f"GPU type {kind} is divided over the partitions {', '.join(parts)}: a job offered to several"
        " preempts in the first although the next has free GPUs. Give the type one partition"
        " (docs/slurm-cluster/slurm-conf.md, One partition a GPU type)"
        for kind, parts in types.items()
        if any(not a & b for a in parts.values() for b in parts.values())
    ]


def slurm_conf_policy(conf):
    """What slurm.conf text CONF, the one slurmctld runs on, gives the submit policy
    (roles/slurm job_submit.lua): {partitions: their names, licenses: the names it
    declares, task_per_core: whether every task takes a core of its own, core_cpus,
    gpu_defaults, partition_cores}, the last three as the role works
    them out of its settings for the slurm.conf it writes (_slurm_core_cpus,
    slurm_partition_gpu_defaults, slurm_partition_cores). For a policy put in place alone
    (roles/slurm/tasks/jobs.yml): slurmctld goes on with the slurm.conf it has, which may
    be older than the settings. Only the keys these read are taken, so one a later Slurm
    dropped refuses nothing."""
    cluster, numbers, records, lines, core_cpus = _conf_sizes(conf)
    return {
        "partitions": [p["PartitionName"] for p in lines],
        "licenses": [
            re.split("[:=]", one.strip())[0] for one in cluster.get("licenses", "").split(",") if one.strip()
        ],
        "task_per_core": _task_per_core(numbers),
        "core_cpus": core_cpus,
        "gpu_defaults": slurm_partition_gpu_defaults(
            records,
            lines,
            [{}],  # no shared layer: a partition's line is its own
            cluster=numbers,
            core_cpus=core_cpus,
        ),
        "partition_cores": slurm_partition_cores(records, lines, [{}], cluster=numbers, core_cpus=core_cpus),
    }


# What of Slurm's files does not go into the ones that run where a site holds Slurm back
# (slurm_conf_carry), beside RISKY: a setting that names what another part of Slurm's own
# deploy installs or listens on, each kind with its words.
HELD_KINDS = (
    (r"purge|archive", "decides which records are deleted"),
    (r"pass$|auth|cred|user", "decides who is let in"),
    (r"port|addr|host", "daemons and commands reach each other by it"),
    (r"prog|prolog|epilog|plug|type|script|include|dir$|file$|tmpfs|location|jobcomp|runtime|mpidefault",
     "names a program, plugin or file that comes with Slurm's own deploy"),
)  # fmt: skip
# Of RISKY, what is safe where it only grows (tasks/settings.yml refuses the rest).
HELD_GROWS = {"accountingstoragetres"}
# A program slurm-jobs.yml brings, and slurmstepd passes over where it is not there
# (step_terminate_monitor.c _call_external_program).
HELD_BROUGHT = {"unkillablestepprogram"}


def _held(d, release, only=()):
    """Why difference D (slurm_conf_diff) stays as it runs under Slurm RELEASE, or None
    where the running file takes it."""
    conf, key = d["conf"], d["key"].lower()
    kind, _, _name = d["where"].partition(" ")
    part = "global" if d["where"] == conf else kind
    if d.get("added") or d.get("removed") or part not in ("global", "partition"):
        return "a node, a partition or its hardware changes with Slurm's own deploy"
    if d["new"] is None:
        return "the settings no longer give it; what runs is left to Slurm's own deploy"
    major = "{:02d}.{:02d}".format(*_release(release))
    lacking = _unread(conf, part, release)
    if _release(release) < _release(PARAMETERS["version"]):
        lacking |= set(PARAMETERS["later"][major].get(conf, {}).get(part, {}).get("retyped", []))
    if key in {k.lower() for k in lacking}:
        return f"Slurm {major} does not read it, or reads it as another kind of value"
    if only and key not in {k.lower() for k in only}:
        return "not asked for (slurm_settings_only)"
    if " | " in d["new"]:
        return "given several times"
    if part == "partition":
        return "moves nodes between partitions" if key == "nodes" else None
    if key in RISKY.get(conf, {}) and key not in HELD_GROWS:
        return RISKY[conf][key]
    if key in HELD_BROUGHT:
        return None
    return next((why for word, why in HELD_KINDS if re.search(word, key)), None)


def _stay(diffs, release, only=()):
    """{number of a difference of DIFFS: why it stays} (_held), and of those that count on
    another which stays: DefCpuPerGPU counts CPUs, but whole cores for a job under
    CR_ONE_TASK_PER_CORE, so one taken without the other doubles a GPU's share or halves it."""
    out = {i: why for i, d in enumerate(diffs) if (why := _held(d, release, only))}

    def one_task(value):
        return "cr_one_task_per_core" in str(value or "").lower()

    if any(
        diffs[i]["key"].lower() == "selecttypeparameters"
        and one_task(diffs[i]["old"]) != one_task(diffs[i]["new"])
        for i in out
    ):
        for i, d in enumerate(diffs):
            if d["key"].lower() == "defcpupergpu":
                out.setdefault(i, "counted by SelectTypeParameters' CR_ONE_TASK_PER_CORE, which stays")
    return out


def slurm_conf_carry(running, wanted, conf, release, only=()):
    """The text RUNNING, the file a daemon of Slurm RELEASE runs on, with each setting that
    the rendered text WANTED has otherwise and that is safe to change there (_stay; ONLY
    names some of them), and every other byte as it was. For a site that holds Slurm back
    (roles/slurm/tasks/settings.yml), where the file the role writes is a newer release's.
    Refused where a setting is written in a way this does not edit: over several lines,
    twice, or, for a partition, on another line than its name."""
    lines = str(running).splitlines()

    def put(line, key, new):
        """LINE with KEY=NEW, in place of what it says or at its end, before a comment."""
        text = f'{key}="{new}"' if re.search(r"[\s#]", new) else f"{key}={new}"
        found = re.compile(rf"(?i)(?<!\S){re.escape(key)}\s*=\s*(\"[^\"]*\"|\S+)")
        code, mark, comment = line.partition("#")
        if len(found.findall(code)) > 1 or line.rstrip().endswith("\\"):
            raise Error(f"{conf}: {key} is on a line this does not edit: {line.strip()}")
        code = found.sub(lambda _: text, code) if found.search(code) else f"{code.rstrip()} {text}"
        return code + (f" {mark}{comment}" if mark and not code.endswith(" ") else mark + comment)

    taken = []
    diffs = slurm_conf_diff(running, wanted, conf)
    stay = _stay(diffs, release, only)
    for i, d in enumerate(diffs):
        if d.get("same") or i in stay:
            continue
        name = None if d["where"] == conf else d["where"].split(" ", 1)[1]
        lead = d["key"] if name is None else f"PartitionName\\s*=\\s*{re.escape(name)}"
        start = rf"(?i)\s*{lead}\s*=" if name is None else rf"(?i)\s*{lead}(\s|$)"
        at = [i for i, line in enumerate(lines) if re.match(start, line)]
        if len(at) > 1 or (name is not None and not at):
            raise Error(f"{conf}: {d['where']} {d['key']} is set on {len(at)} lines")
        if at:
            lines[at[0]] = put(lines[at[0]], d["key"], d["new"])
        else:
            lines.append(put("", d["key"], d["new"]).strip())
        taken.append((d["where"], d["key"]))
    out = "\n".join(lines) + "\n" if taken else str(running)
    # What was meant and nothing else, by the comparison every deploy makes.
    odd = [d for d in slurm_conf_diff(running, out, conf) if (d["where"], d["key"]) not in taken]
    if odd:
        raise Error(f"{conf}: " + "; ".join(slurm_conf_difference_line(d) for d in odd))
    return out


def slurm_conf_kept(held, wanted, conf, release, only=()):
    """What the rendered text WANTED has otherwise than HELD, the file of slurm_conf_carry,
    as lines, each with why it stays."""
    diffs = slurm_conf_diff(held, wanted, conf)
    stay = _stay(diffs, release, only)
    return [
        f"{slurm_conf_difference_line(d)} ({stay.get(i, 'not taken')})"
        for i, d in enumerate(diffs)
        if not d.get("same")
    ]


# namespace.yaml(5): the directories of a file that names none.
NAMESPACE_DIRS = "/tmp,/dev/shm"


def slurm_jobs_unmet(conf, namespace, wanted, private_dirs):
    """What the role's job scripts count on that slurm.conf text CONF, the one slurmctld
    runs on, does not have, as sentences: WANTED {Prolog, Epilog, TaskProlog, PrologFlags}
    as the role would write them (an empty one asks for nothing), and PRIVATE_DIRS, the
    directories each job has of its own (NamespaceType, and NAMESPACE, what the
    namespace.yaml beside it holds): the epilog leaves those to Slurm, and the task prolog
    points a job's caches at them."""
    values = slurm_conf_values(conf)
    out = []
    for key in ("Prolog", "Epilog", "TaskProlog"):
        want, has = wanted.get(key) or "", values.get(key.lower(), "")
        if want and has != want:
            out.append(f"{key} is {has or 'not set'}, not {want}")
    flags = wanted.get("PrologFlags") or []
    flags = flags.split(",") if isinstance(flags, str) else flags
    has = {f.strip().lower() for f in values.get("prologflags", "").split(",")}
    if missing := [f for f in flags if f.lower() not in has]:
        out.append(f"PrologFlags has no {', '.join(missing)}")
    private = set()
    if values.get("namespacetype", "").lower() == "namespace/linux":
        said = (namespace or {}).get("defaults") or {}
        private = {d["path"] for d in said.get("dir_confs") or []}
        private = private or {d.strip() for d in str(said.get("dirs") or NAMESPACE_DIRS).split(",")}
    if private != set(private_dirs or []):
        out.append(
            f"each job's own directories are {', '.join(sorted(private)) or 'none'} (NamespaceType,"
            f" namespace.yaml), not {', '.join(sorted(private_dirs or [])) or 'none'} (slurm_job_private_dirs)"
        )
    return out


class FilterModule:
    def filters(self):
        return {
            "system_cores": system_cores,
            "slurm_settings": slurm_settings,
            "slurm_partition_settings": slurm_partition_settings,
            "slurm_lines": slurm_lines,
            "slurm_record": slurm_record,
            "slurm_node_hardware": slurm_node_hardware,
            "slurm_node_settings": slurm_node_settings,
            "slurm_node_records": slurm_node_records,
            "slurm_nodes_complete": slurm_nodes_complete,
            "slurm_sized_partitions": slurm_sized_partitions,
            "slurm_restricted_cores": slurm_restricted_cores,
            "slurm_sizes_shown": slurm_sizes_shown,
            "slurm_node_reserve": slurm_node_reserve,
            "slurm_cluster": slurm_cluster,
            "slurm_clusters": slurm_clusters,
            "slurm_gpu_types": slurm_gpu_types,
            "slurm_partitions_shown": slurm_partitions_shown,
            "slurm_partitions_by_gpu_type": slurm_partitions_by_gpu_type,
            "slurm_policy_by_gpu_type": slurm_policy_by_gpu_type,
            "slurm_hosts_shown": slurm_hosts_shown,
            "slurm_partition_names": slurm_partition_names,
            "slurm_conf_diff": slurm_conf_diff,
            "slurm_conf_risky": slurm_conf_risky,
            "slurm_conf_difference_line": slurm_conf_difference_line,
            "slurm_conf_known_to": slurm_conf_known_to,
            "slurm_conf_release": slurm_conf_release,
            "slurm_settings_unread": slurm_settings_unread,
            "slurm_conf_problems": slurm_conf_problems,
            "slurm_dbd_conf_problems": slurm_dbd_conf_problems,
            "slurm_conf_cluster": slurm_conf_cluster,
            "slurm_conf_values": slurm_conf_values,
            "slurm_conf_node_values": slurm_conf_node_values,
            "slurm_conf_qos": slurm_conf_qos,
            "slurm_accounting_default_qos": slurm_accounting_default_qos,
            "slurm_accounting_roots_qos": slurm_accounting_roots_qos,
            "slurm_licenses": slurm_licenses,
            "slurm_job_rules": slurm_job_rules,
            "slurm_counted_gpus": slurm_counted_gpus,
            "slurm_cpu_license": slurm_cpu_license,
            "slurm_gpu_quotas": slurm_gpu_quotas,
            "slurm_kill_wait": slurm_kill_wait,
            "slurm_unless_default": slurm_unless_default,
            "slurm_threads_per_core": slurm_threads_per_core,
            "slurm_whole_cores": slurm_whole_cores,
            "slurm_partition_cores": slurm_partition_cores,
            "slurm_cpu_partitions": slurm_cpu_partitions,
            "slurm_partitions_renamed": slurm_partitions_renamed,
            "slurm_partition_weights": slurm_partition_weights,
            "slurm_partitions_joined": slurm_partitions_joined,
            "slurm_partition_gpu_defaults": slurm_partition_gpu_defaults,
            "slurm_node_defaults": slurm_node_defaults,
            "slurm_patched": slurm_patched,
            "slurm_patch_tags": slurm_patch_tags,
            "slurm_built_patches": slurm_built_patches,
            "slurm_dbd_retention": slurm_dbd_retention,
            "slurm_time_seconds": slurm_time_seconds,
            "slurm_backfill_parameters": slurm_backfill_parameters,
            "slurm_partition_values": slurm_partition_values,
            "slurm_conf_predates": slurm_conf_predates,
            "slurm_conf_policy": slurm_conf_policy,
            "slurm_conf_carry": slurm_conf_carry,
            "slurm_conf_kept": slurm_conf_kept,
            "slurm_jobs_unmet": slurm_jobs_unmet,
        }
