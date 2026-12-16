"""user_quota: what one account holds on a mounted filesystem and the limit it has there,
as the kernel counts it (quotactl_fd(2), Q_GETQUOTA), from any path on the filesystem.

An account may ask for its own figures, root for anyone's: no setuid program, no device
name (a bind mount has none a person can open). XFS and ext4 answer alike, in blocks of
1 KiB. Python 3.9 or newer, standard library only.
"""

import ctypes
import os
import struct
from typing import NamedTuple

# One number on every architecture (new system calls since Linux 5.1 are); Linux 5.14.
SYS_QUOTACTL_FD = 443
Q_GETQUOTA = 0x800007
USRQUOTA = 0
BLOCK = 1024  # QIF_DQBLKSIZE: the unit of the block limits
# struct if_dqblk (linux/quota.h): the block hard and soft limits, the bytes held, the
# inode hard and soft limits, the inodes held, two grace times, a mask.
DQBLK = struct.Struct("=8QI4x")


class Held(NamedTuple):
    """What an account holds and its hard limits; 0 for no limit."""

    bytes: int
    files: int
    hard_bytes: int
    hard_files: int


def held(path, uid, call=None):
    """UID's Held on PATH's filesystem. PermissionError for another's figures asked by
    anyone but root; any other OSError where there is none to read (no quota there: ESRCH,
    a filesystem without them: ENOSYS, an older kernel)."""
    call = call or _quotactl_fd
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        buffer = ctypes.create_string_buffer(DQBLK.size)
        call(fd, (Q_GETQUOTA << 8) | USRQUOTA, uid, buffer)
    finally:
        os.close(fd)
    hard_blocks, _, used, hard_inodes, _, inodes, *_ = DQBLK.unpack(buffer.raw)
    return Held(used, inodes, hard_blocks * BLOCK, hard_inodes)


def _quotactl_fd(fd, command, uid, buffer):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.syscall(SYS_QUOTACTL_FD, fd, command, uid, buffer):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
