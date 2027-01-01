"""Starts one sandboxed Python run for photo-tools.

Run as: python3 -I sandbox_boot.py <script.py> [args...]

Before any of the script's code runs, this process locks itself down, and
every process it starts inherits the same limits:
  - resource limits (memory, CPU time, file size, open files, processes)
  - a seccomp filter that refuses network sockets, io_uring, ptrace,
    namespaces, mounts, BPF and keyrings. It works without Cilium or any
    capability: the kernel lets any process with no_new_privs filter itself.
Then it runs the script as __main__. Only the standard library and Pillow
are importable.
"""

import ctypes
import os
import resource
import runpy
import struct
import sys

PYLIB = "/opt/pylib"

# --- resource limits -------------------------------------------------------

MB = 1024 * 1024


def _limit(name, value):
    resource.setrlimit(name, (value, value))


def apply_limits():
    _limit(resource.RLIMIT_AS, int(os.environ.get("SANDBOX_MEMORY_MB", "1200")) * MB)
    _limit(resource.RLIMIT_CPU, int(os.environ.get("SANDBOX_CPU_SECONDS", "60")))
    _limit(resource.RLIMIT_FSIZE, 100 * MB)
    _limit(resource.RLIMIT_NOFILE, 256)
    _limit(resource.RLIMIT_NPROC, 64)
    _limit(resource.RLIMIT_CORE, 0)


# --- seccomp ---------------------------------------------------------------

AUDIT_ARCH_X86_64 = 0xC000003E
X32_SYSCALL_BIT = 0x40000000

# x86_64 syscall numbers.
DENIED = {
    41: "socket",
    42: "connect",
    49: "bind",
    101: "ptrace",
    135: "personality",
    165: "mount",
    166: "umount2",
    248: "add_key",
    249: "request_key",
    250: "keyctl",
    272: "unshare",
    298: "perf_event_open",
    308: "setns",
    310: "process_vm_readv",
    311: "process_vm_writev",
    321: "bpf",
    323: "userfaultfd",
    425: "io_uring_setup",
    426: "io_uring_enter",
    427: "io_uring_register",
    428: "open_tree",
    429: "move_mount",
    430: "fsopen",
    432: "fsmount",
}

BPF_LD_W_ABS = 0x20  # BPF_LD | BPF_W | BPF_ABS
BPF_JEQ_K = 0x15  # BPF_JMP | BPF_JEQ | BPF_K
BPF_JGE_K = 0x35  # BPF_JMP | BPF_JGE | BPF_K
BPF_RET_K = 0x06  # BPF_RET | BPF_K

SECCOMP_RET_KILL_PROCESS = 0x80000000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_ALLOW = 0x7FFF0000
EPERM = 1

PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2


def _insn(code, jt, jf, k):
    return struct.pack("HBBI", code, jt, jf, k)


def build_filter():
    denied = sorted(DENIED)
    prog = [
        # Only native x86_64 calls; 32-bit int 0x80 calls are killed.
        _insn(BPF_LD_W_ABS, 0, 0, 4),  # seccomp_data.arch
        _insn(BPF_JEQ_K, 1, 0, AUDIT_ARCH_X86_64),
        _insn(BPF_RET_K, 0, 0, SECCOMP_RET_KILL_PROCESS),
        _insn(BPF_LD_W_ABS, 0, 0, 0),  # seccomp_data.nr
    ]
    # x32 ABI calls: refuse. Jump over the denied list to the errno return.
    n = len(denied)
    prog.append(_insn(BPF_JGE_K, n + 1, 0, X32_SYSCALL_BIT))
    for i, nr in enumerate(denied):
        # On match jump to the errno return, which sits after the list + allow.
        prog.append(_insn(BPF_JEQ_K, n - i, 0, nr))
    prog.append(_insn(BPF_RET_K, 0, 0, SECCOMP_RET_ALLOW))
    prog.append(_insn(BPF_RET_K, 0, 0, SECCOMP_RET_ERRNO | EPERM))
    return prog


class SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def apply_seccomp():
    if os.uname().machine != "x86_64":
        raise SystemExit("sandbox: only x86_64 is supported")
    prog = build_filter()
    buf = ctypes.create_string_buffer(b"".join(prog))
    fprog = SockFprog(len(prog), ctypes.cast(buf, ctypes.c_void_p))
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise SystemExit("sandbox: no_new_privs failed: %s" % os.strerror(ctypes.get_errno()))
    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.addressof(fprog), 0, 0) != 0:
        raise SystemExit("sandbox: seccomp failed: %s" % os.strerror(ctypes.get_errno()))


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: sandbox_boot.py <script.py> [args...]")
    script = os.path.abspath(sys.argv[1])
    apply_limits()
    apply_seccomp()
    # -I leaves out PYTHONPATH and user site-packages; add Pillow's folder.
    sys.path.insert(0, PYLIB)
    sys.path.insert(0, os.path.dirname(script))
    sys.argv = [script] + sys.argv[2:]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
