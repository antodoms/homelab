"""Starts one sandboxed run of model-written code.

Run as: python3 -I sandbox_boot.py <offline|online> <python|bash> <script>

Before any of the script runs, this process locks itself down, and every
process it starts inherits the same limits:
  - resource limits (memory, CPU time, file size, open files, processes)
  - a seccomp filter refusing ptrace, namespaces, mounts, BPF, keyrings,
    perf and io_uring, and in offline mode also every network socket. It
    needs no capability: any process with no_new_privs may filter itself,
    so it works without Cilium.
Then it runs the script (Python via runpy, bash via exec).
"""

import ctypes
import os
import resource
import runpy
import struct
import sys

MB = 1024 * 1024


def _limit(name, value):
    resource.setrlimit(name, (value, value))


def apply_limits():
    _limit(resource.RLIMIT_AS, int(os.environ.get("SANDBOX_MEMORY_MB", "2048")) * MB)
    _limit(resource.RLIMIT_CPU, int(os.environ.get("SANDBOX_CPU_SECONDS", "120")))
    _limit(resource.RLIMIT_FSIZE, 200 * MB)
    _limit(resource.RLIMIT_NOFILE, 512)
    _limit(resource.RLIMIT_NPROC, 128)
    _limit(resource.RLIMIT_CORE, 0)


AUDIT_ARCH_X86_64 = 0xC000003E
X32_SYSCALL_BIT = 0x40000000

# x86_64 syscall numbers refused in both modes.
ALWAYS_DENIED = {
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
    # io_uring can open sockets without socket(2).
    425: "io_uring_setup",
    426: "io_uring_enter",
    427: "io_uring_register",
    428: "open_tree",
    429: "move_mount",
    430: "fsopen",
    432: "fsmount",
}
# Refused offline: no socket of any kind can be made, so nothing can be
# sent anywhere (not the internet, the home network, the cluster, nor
# LibreChat or Mongo next door).
NETWORK = {41: "socket", 42: "connect", 49: "bind", 53: "socketpair"}

BPF_LD_W_ABS = 0x20
BPF_JEQ_K = 0x15
BPF_JGE_K = 0x35
BPF_RET_K = 0x06
SECCOMP_RET_KILL_PROCESS = 0x80000000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_ALLOW = 0x7FFF0000
EPERM = 1
PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2


def _insn(code, jt, jf, k):
    return struct.pack("HBBI", code, jt, jf, k)


def build_filter(denied):
    denied = sorted(denied)
    n = len(denied)
    prog = [
        # Native x86_64 calls only; 32-bit int 0x80 calls kill the process.
        _insn(BPF_LD_W_ABS, 0, 0, 4),
        _insn(BPF_JEQ_K, 1, 0, AUDIT_ARCH_X86_64),
        _insn(BPF_RET_K, 0, 0, SECCOMP_RET_KILL_PROCESS),
        _insn(BPF_LD_W_ABS, 0, 0, 0),
        # x32 ABI calls: refused.
        _insn(BPF_JGE_K, n + 1, 0, X32_SYSCALL_BIT),
    ]
    for i, nr in enumerate(denied):
        prog.append(_insn(BPF_JEQ_K, n - i, 0, nr))
    prog.append(_insn(BPF_RET_K, 0, 0, SECCOMP_RET_ALLOW))
    prog.append(_insn(BPF_RET_K, 0, 0, SECCOMP_RET_ERRNO | EPERM))
    return prog


class SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def apply_seccomp(offline):
    if os.uname().machine != "x86_64":
        raise SystemExit("sandbox: only x86_64 is supported")
    denied = dict(ALWAYS_DENIED)
    if offline:
        denied.update(NETWORK)
    prog = build_filter(denied)
    buf = ctypes.create_string_buffer(b"".join(prog))
    fprog = SockFprog(len(prog), ctypes.cast(buf, ctypes.c_void_p))
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise SystemExit("sandbox: no_new_privs failed: %s" % os.strerror(ctypes.get_errno()))
    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.addressof(fprog), 0, 0) != 0:
        raise SystemExit("sandbox: seccomp failed: %s" % os.strerror(ctypes.get_errno()))


def main():
    if len(sys.argv) != 4 or sys.argv[1] not in ("offline", "online") or sys.argv[2] not in ("python", "bash"):
        raise SystemExit("usage: sandbox_boot.py <offline|online> <python|bash> <script>")
    mode, lang, script = sys.argv[1], sys.argv[2], os.path.abspath(sys.argv[3])
    apply_limits()
    apply_seccomp(offline=(mode == "offline"))
    if lang == "bash":
        os.execv("/bin/bash", ["bash", "--noprofile", "--norc", script])
    # -I dropped the user site-packages; the sandbox's own pip installs live
    # there (PYTHONUSERBASE), so add them back, and the script's folder.
    import site

    user_site = site.getusersitepackages()
    if os.path.isdir(user_site):
        sys.path.insert(0, user_site)
    sys.path.insert(0, os.path.dirname(script))
    sys.argv = [script]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
