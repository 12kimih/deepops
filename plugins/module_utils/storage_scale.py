"""IBM Storage Scale's machine-readable output (the -Y option of its mm* commands).

Every mm* listing command takes -Y and then prints colon-separated records: per record
type, one HEADER line naming the fields, then one line per item, each value
percent-encoded (":" as %3A, "/" as %2F), "-" or "" for no value. IBM's command
reference states it for each command ("-Y: Displays the command output in a parseable
format with a colon (:) as a field delimiter. Each column is described by a header.");
the first fields are the command, the record type, then HEADER or the record's version.
Standard library only: Ansible filters (plugins/filter/storage_scale.py) read it.
"""

from urllib.parse import unquote


def records(text):
    """The records of -Y TEXT, each a dict {field: value} keyed by its header's names,
    values decoded; HEADER lines name the fields of the lines of their record type after
    them. A line of a type whose header has not appeared is refused."""
    headers, out = {}, []
    for line in str(text).splitlines():
        if not line.strip():
            continue
        fields = line.split(":")
        if len(fields) < 3:
            raise ValueError(f"not a -Y record: {line!r}")
        kind = (fields[0], fields[1])
        if fields[2] == "HEADER":
            headers[kind] = fields
            continue
        names = headers.get(kind)
        if names is None:
            raise ValueError(f"a -Y record before its HEADER line: {line!r}")
        out.append({name: unquote(value) for name, value in zip(names, fields) if name})
    return out


def filesets(text):
    """`mmlsfileset DEVICE -L -Y` TEXT as {fileset name: {status, path, inode_space,
    inode_space_owner, max_inodes, alloc_inodes, comment}}: status Linked or Unlinked,
    path "" while unlinked, inode_space_owner whether it is an independent fileset (its
    own inode space)."""
    out = {}
    for rec in records(text):
        if rec.get("filesetName") is None:
            continue
        path = rec.get("path", "")
        out[rec["filesetName"]] = {
            "status": rec.get("status", ""),
            "path": "" if path in ("-", "--") else path,
            "inode_space": int(rec.get("inodeSpace") or 0),
            "inode_space_owner": rec.get("isInodeSpaceOwner") == "1",
            "max_inodes": int(rec.get("maxInodes") or 0),
            "alloc_inodes": int(rec.get("allocInodes") or 0),
            "comment": rec.get("comment", ""),
        }
    return out


def fileset_quota(text):
    """`mmlsquota -j FILESET -Y DEVICE` TEXT as {block_soft, block_hard} in bytes (the
    command reports KiB; 0 for no limit), from its FILESET record."""
    for rec in records(text):
        if rec.get("quotaType") == "FILESET":
            return {
                "block_soft": int(rec.get("blockQuota") or 0) * 1024,
                "block_hard": int(rec.get("blockLimit") or 0) * 1024,
            }
    raise ValueError("no FILESET record in the mmlsquota output")
