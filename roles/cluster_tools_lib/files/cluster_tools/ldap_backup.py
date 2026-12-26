"""ldap_backup: the LDAP directory's dumps, kept where the Slurm controller's are, the same way.

    ldap-backup backup CONFIG.json        daily: dump, copy, prune, report
    ldap-backup restore-test CONFIG.json  monthly: load the newest set into a scratch
                                          server directory and count what came back
    ldap-backup publish CONFIG.json       at deploy: write the metrics for the configured destinations

What is backed up: slapcat of the configuration (database 0) and of the tree (1), each
compressed as it streams (slapcat may run beside a running slapd with back-mdb, the
OpenLDAP admin guide's Maintenance chapter), and a SHA256SUMS file. The tree holds
every password hash: each set is root's, or the destination owner's, mode 0700. The
destinations, their dated daily and weekly sets, the owner a root_squash export is
written as, the step timeouts, the lock and the metrics are cluster_tools.slurm_backup's
own code (its deliver, fetch_newest and publish), with the series named ldap_backup_*
instead of slurm_backup_* and the sets under <path>/ldap (<path>/ldap/daily/<date>), so a
destination the Slurm backups use too keeps both.

The restore test fetches the newest daily set of the first destination, checks its
checksums, and loads both dumps with slapadd into a configuration and a database under
a scratch directory (the configuration's olcDbDirectory pointed there first, so the live
database is never written), then reads the restored tree back with slapcat: it passes
when every entry of the dump is there and the people branch is not empty. Runs as root
on the directory server. Python 3.9 or newer, standard library only.

On 389 Directory Server (server "389ds", the RHEL family's) the set is the instance's
dse.ldif and an online export of its tree (dsconf backend export, which the server
writes into its own LDIF directory), DIRSRV_DUMPS. 389 imports only into an instance
(dsctl ldif2db, offline, over the instance's own database), so the restore test loads
nothing: it reads the set back and passes when the tree's dump holds the top entry and
someone under ou=people, and the configuration's names the suffix.
"""

import datetime as dt
import gzip
import re
import sys
import tempfile
from pathlib import Path

from . import config, proc
from . import slurm_backup as sets
from .files import StillHeld

DUMPS = ("slapd-0.ldif.gz", "slapd-1.ldif.gz")
DIRSRV_DUMPS = ("dirsrv-config.ldif.gz", "dirsrv-data.ldif.gz")
# 389 Directory Server's paths for an instance (its defaults.inf: config_dir, ldif_dir)
# and the backend the role makes (roles/ldap_server, ldap_server_dirsrv_backend).
DIRSRV_CONFIG = "/etc/dirsrv/slapd-{instance}/dse.ldif"
DIRSRV_EXPORT = "/var/lib/dirsrv/slapd-{instance}/ldif/deepops-offhost.ldif"
DIRSRV_BACKEND = "userroot"
SERVERS = ("openldap", "389ds")
PREFIX = "ldap_backup_"
# Its folder in a destination, beside the Slurm controller's (cluster_tools.slurm_backup
# PRODUCER): one path may take both, neither replacing nor pruning the other's sets.
PRODUCER = "ldap"
CONFIG_KEYS = {"weekly_day": int, "textfile_dir": str, "textfile": str, "work_dir": str, "metrics_file": str,
               "step_timeout": int, "destinations": list, "suffix": str}  # fmt: skip
# The directory server (openldap when absent) and its 389 instance.
CONFIG_OPTIONAL = {"server": str, "instance": str}
DB_DIRECTORY = re.compile(rb"^olcDbDirectory: .*$", re.M)


def load_config(path):
    """The config roles/ldap_server writes, and one the commands can run."""
    cfg = {"server": "openldap", "instance": "", **config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)}
    problems = [f"{name} is not set" for name in ("textfile_dir", "textfile", "work_dir", "metrics_file", "suffix")
                if not cfg[name]]  # fmt: skip
    if cfg["server"] not in SERVERS:
        problems.append(f"server must be one of {', '.join(SERVERS)}")
    elif cfg["server"] == "389ds" and not re.fullmatch(r"[A-Za-z0-9_-]+", cfg["instance"]):
        problems.append("instance must name the 389 Directory Server instance")
    if cfg["weekly_day"] not in range(1, 8):
        problems.append("weekly_day must be 1 (Monday) to 7 (Sunday)")
    if cfg["step_timeout"] <= 0:
        problems.append("step_timeout must be positive")
    problems += sets.destination_problems(cfg["destinations"])
    if problems:
        raise config.ConfigError(f"{path}: {'; '.join(problems)}")
    return cfg


def series(name, /, **labels):
    return sets.series(name, PREFIX, **labels)


def dumps(cfg):
    """The file names of a set of CFG's server."""
    return DIRSRV_DUMPS if cfg.get("server") == "389ds" else DUMPS


def build_dirsrv(cfg, staging, timeout):
    """389: its dse.ldif and an online export of the tree, compressed, and their
    checksums; the file names."""
    export = Path(DIRSRV_EXPORT.format(instance=cfg["instance"]))
    conf, data = (staging / name for name in DIRSRV_DUMPS)
    conf.write_bytes(gzip.compress(Path(DIRSRV_CONFIG.format(instance=cfg["instance"])).read_bytes()))
    export.unlink(missing_ok=True)
    try:
        try:
            proc.run(["dsconf", cfg["instance"], "backend", "export", "-l", str(export), DIRSRV_BACKEND],
                     timeout=timeout, capture_output=True)  # fmt: skip
        except proc.CalledProcessError as e:
            raise RuntimeError(f"dsconf backend export failed ({e.returncode})") from None
        with open(export, "rb") as src, gzip.open(data, "wb") as out:
            while chunk := src.read(1 << 20):
                out.write(chunk)
    finally:
        export.unlink(missing_ok=True)
    (staging / sets.SUMS_FILE).write_text("".join(f"{sets.sha256(staging / f)}  {f}\n" for f in DIRSRV_DUMPS))
    return list(DIRSRV_DUMPS)


def build(staging, timeout, cfg=None):
    """slapcat of both databases, compressed, and their checksums; the file names."""
    if cfg and cfg.get("server") == "389ds":
        return build_dirsrv(cfg, staging, timeout)
    for db, name in enumerate(DUMPS):
        with open(staging / name, "wb") as out:
            try:
                proc.run(["bash", "-o", "pipefail", "-c", 'slapcat -n "$1" | gzip -c', "bash", str(db)],
                         timeout=timeout, stdout=out)  # fmt: skip
            except proc.CalledProcessError as e:
                raise RuntimeError(f"slapcat -n {db} failed ({e.returncode})") from None
    (staging / sets.SUMS_FILE).write_text("".join(f"{sets.sha256(staging / f)}  {f}\n" for f in DUMPS))
    return list(DUMPS)


def backup(cfg):
    now = dt.datetime.now()
    stamp = int(now.timestamp())
    day = now.strftime("%Y-%m-%d")
    since = sets.weekly_since(now, cfg["weekly_day"])
    timeout = cfg["step_timeout"]
    values = {series("last_run_timestamp_seconds"): stamp}
    failed = False
    with sets.locked(cfg) as work, tempfile.TemporaryDirectory(prefix="backup-", dir=work) as tmp:
        staging = Path(tmp)
        try:
            files = build(staging, timeout, cfg)
        except sets.FAILURES as exc:
            print(f"building the backup: {exc}", file=sys.stderr)
            files = None
        for dest in cfg["destinations"]:
            where = {"destination": dest["path"]}
            try:
                if files is None:
                    raise RuntimeError("nothing to copy: building the backup failed")
                size = sets.deliver(dest, staging, files, day, since, timeout, PRODUCER, dumps(cfg))
                values[series("last_success_timestamp_seconds", **where)] = stamp
                values[series("last_size_bytes", **where)] = size
                values[series("last_status", **where)] = 1
            except sets.FAILURES as exc:
                if files is not None:
                    print(f"{dest['path']}: {exc}", file=sys.stderr)
                values[series("last_status", **where)] = 0
                failed = True
        sets.publish(cfg, values, PREFIX)
    return 1 if failed else 0


def entries(ldif):
    """The number of entries in LDIF text (bytes): its "dn:" lines (base64 "dn::" too)."""
    return len(re.findall(rb"^dn::? ", ldif, re.M))


def has_people(ldif, suffix):
    """Whether LDIF text (bytes) holds an entry under ou=people of SUFFIX."""
    return bool(re.search(rb"^dn: uid=[^,\n]+,ou=people," + re.escape(suffix.encode()) + rb"$", ldif, re.M))


def read_back(cfg, files):
    """389: what is wrong with the set in FILES, read without loading it."""
    conf, data = (gzip.decompress((files / name).read_bytes()) for name in DIRSRV_DUMPS)
    suffix = re.escape(cfg["suffix"].encode())
    problems = []
    if not re.search(rb"^nsslapd-suffix: " + suffix + rb"$", conf, re.M | re.I):
        problems.append(f"{DIRSRV_DUMPS[0]}: no backend serves {cfg['suffix']}")
    if not re.search(rb"^dn: " + suffix + rb"$", data, re.M | re.I):
        problems.append(f"{DIRSRV_DUMPS[1]}: no top entry {cfg['suffix']}")
    if not has_people(data, cfg["suffix"]):
        problems.append(f"{DIRSRV_DUMPS[1]}: no one under ou=people")
    return problems


def restore(cfg, files, scratch, timeout):
    """Load the set in FILES into a server directory under SCRATCH; the problems."""
    if cfg.get("server") == "389ds":
        return read_back(cfg, files)
    conf, data = (gzip.decompress((files / name).read_bytes()) for name in DUMPS)
    if len(DB_DIRECTORY.findall(conf)) != 1:
        return [f"{DUMPS[0]}: not one olcDbDirectory, so the restore cannot be kept off the live database"]
    (scratch / "db").mkdir()
    (scratch / "slapd.d").mkdir()
    (scratch / "config.ldif").write_bytes(
        DB_DIRECTORY.sub(f"olcDbDirectory: {scratch / 'db'}".encode(), conf)
    )
    (scratch / "tree.ldif").write_bytes(data)
    proc.run(["slapadd", "-n", "0", "-F", str(scratch / "slapd.d"), "-l", str(scratch / "config.ldif")],
             timeout=timeout, capture_output=True)  # fmt: skip
    proc.run(["slapadd", "-q", "-n", "1", "-F", str(scratch / "slapd.d"), "-l", str(scratch / "tree.ldif")],
             timeout=timeout, capture_output=True)  # fmt: skip
    back = proc.run(["slapcat", "-o", "ldif_wrap=no", "-n", "1", "-F", str(scratch / "slapd.d")],
                    timeout=timeout, capture_output=True).stdout  # fmt: skip
    problems = []
    if entries(back) != entries(data):
        problems.append(f"{entries(back)} entries restored of {entries(data)} in the dump")
    if not has_people(back, cfg["suffix"]):
        problems.append("no one under ou=people in the restored tree")
    return problems


def restore_test(cfg):
    """Fetch the first destination's newest set, verify it, restore it, count it."""
    timeout = cfg["step_timeout"]
    newest, problems = cfg["destinations"][0]["path"], []
    with sets.locked(cfg) as work, tempfile.TemporaryDirectory(prefix="restore-", dir=work) as tmp:
        fetched, scratch = Path(tmp) / "set", Path(tmp) / "server"
        fetched.mkdir()
        scratch.mkdir()
        try:
            newest, problems = sets.fetch_newest(
                cfg["destinations"][0], fetched, timeout, PRODUCER, dumps(cfg), dumps(cfg)
            )
            if not problems:
                problems = restore(cfg, fetched, scratch, timeout)
        except sets.FAILURES as exc:
            problems.append(str(exc))
        now = int(dt.datetime.now().timestamp())
        values = {
            series("restore_test_last_run_timestamp_seconds"): now,
            series("restore_test_status"): 0 if problems else 1,
        }
        if not problems:
            values[series("restore_test_last_success_timestamp_seconds")] = now
        sets.publish(cfg, values, PREFIX)
    for p in problems:
        print(f"{newest}: {p}", file=sys.stderr)
    print(f"restore test of {newest}: {'FAILED' if problems else 'ok'}")
    return 1 if problems else 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {
        "backup": backup,
        "restore-test": restore_test,
        "publish": lambda cfg: sets.publish(cfg, None, PREFIX),
    }
    if len(argv) != 2 or argv[0] not in commands:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        cfg = load_config(argv[1])
    except config.ConfigError as e:
        print(f"ldap-backup: {e}", file=sys.stderr)
        return 2
    try:
        return commands[argv[0]](cfg)
    except StillHeld as e:
        print(f"ldap-backup: {e}", file=sys.stderr)
        return e.status


if __name__ == "__main__":
    sys.exit(main())
