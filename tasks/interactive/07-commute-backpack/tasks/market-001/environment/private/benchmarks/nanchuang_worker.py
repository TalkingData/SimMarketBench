"""Run one submitted decide(observation) function in a persistent Python process."""
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import pwd
import resource
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

SOURCE_LIMIT = 128 * 1024
ACTION_LIMIT = 256 * 1024
OBSERVATION_LIMIT = 4 * 1024 * 1024
STEP_SECONDS = 3.0
TOTAL_SECONDS = 30.0
POLICY_USER = "nanchuang-policy"


class StrategyError(ValueError):
    """A submission could not return a valid response within the limits."""


def _read_submission(path):
    # On the privileged verifier every component is opened relative to the
    # previous directory descriptor, so a replaced directory cannot retarget us.
    path = Path(path).absolute()
    directory = None
    try:
        if os.geteuid() == 0:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory = os.open(path.anchor, flags)
            for part in path.parts[1:-1]:
                if part == "..":
                    raise StrategyError("submission path must not contain '..'")
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
        fd = os.open(path if directory is None else path.name,
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise StrategyError("submission must be a regular Python file")
            if os.geteuid() == 0 and info.st_nlink != 1:
                raise StrategyError("submission must be a file with exactly one hard link")
            source = stream.read(SOURCE_LIMIT + 1)
    except OSError as error:
        raise StrategyError(f"cannot open submission: {error.strerror}") from error
    finally:
        if directory is not None:
            os.close(directory)
    if len(source) > SOURCE_LIMIT:
        raise StrategyError("strategy.py exceeds 128 KiB")
    return source


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError(f"invalid JSON number: {value}")


class StrategyProcess:
    """The Linux root verifier drops to POLICY_USER. Nonroot use is for trusted local files."""

    def __init__(self, path, *, read_only=False):
        self.path = path
        self.read_only = read_only
        self.temp = None
        self.process = None
        self.remaining = TOTAL_SECONDS
        self.source_sha256 = None

    def __enter__(self):
        try:
            source = _read_submission(self.path)
        except StrategyError as error:
            if self.read_only:
                raise RuntimeError("cannot read verifier-owned frozen strategy") from error
            raise
        self.source_sha256 = hashlib.sha256(source).hexdigest()
        isolated = os.geteuid() == 0
        credentials = {}
        if isolated:
            if not sys.platform.startswith("linux"):
                raise RuntimeError("the privileged verifier requires Linux")
            try:
                user = pwd.getpwnam(POLICY_USER)
            except KeyError as error:
                raise RuntimeError(f"missing verifier policy user {POLICY_USER}") from error
            if not user.pw_uid or not user.pw_gid:
                raise RuntimeError("policy user must be unprivileged")
            credentials = dict(user=user.pw_uid, group=user.pw_gid, extra_groups=[])
        self.temp = tempfile.TemporaryDirectory(prefix="nanchuang-policy-")
        try:
            directory = Path(self.temp.name)
            submission = directory / "strategy.py"
            submission.write_bytes(source)
            driver = directory / "driver.py"
            shutil.copyfile(__file__, driver)
            if isolated:
                # The policy can read its own files, while only the verifier can
                # replace them or add another file in this directory.
                for path, mode in ((directory, 0o750), (submission, 0o440), (driver, 0o440)):
                    os.chown(path, 0, user.pw_gid)
                    os.chmod(path, mode)
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", "-u", "driver.py",
                 ("isolated-readonly" if self.read_only else "isolated") if isolated else "local"],
                cwd=directory, env={"LANG": "C", "LC_ALL": "C"},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0, start_new_session=True, umask=0o077, **credentials)
            os.set_blocking(self.process.stdin.fileno(), False)
            os.set_blocking(self.process.stdout.fileno(), False)
            try:
                handshake = self._exchange(b"", initializing=True)
            except StrategyError as error:
                if self.read_only:
                    raise RuntimeError("policy driver failed before loading the strategy") from error
                raise
            if handshake != {"worker": True}:
                raise RuntimeError("policy driver failed to start")
            if self._exchange(b"{}\n") != {"ready": True}:
                raise StrategyError("invalid initialization response")
        except BaseException:
            self.close()
            raise
        return self

    def _exchange(self, data, *, initializing=False):
        started = time.monotonic()
        deadline = started + min(STEP_SECONDS, self.remaining)
        reader = self.process.stdout.fileno()
        writer = self.process.stdin.fileno()
        pending = memoryview(data)
        reply = bytearray()
        try:
            while True:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    raise StrategyError("strategy exceeded its response or cumulative time limit")
                reads, writes, _ = select.select([reader], [writer] if pending else [], [], wait)
                if writer in writes:
                    try:
                        pending = pending[os.write(writer, pending):]
                    except BrokenPipeError:
                        # The exit diagnostic may already be sitting in the output pipe.
                        pending = pending[:0]
                if reader not in reads:
                    continue
                block = os.read(reader, 65536)
                if not block:
                    raise StrategyError("strategy exited before returning a complete response")
                reply.extend(block)
                if len(reply) > ACTION_LIMIT:
                    raise StrategyError("strategy response exceeds 256 KiB")
                if b"\n" in block:
                    break
            if pending or not reply.endswith(b"\n") or reply.count(b"\n") != 1:
                raise StrategyError("invalid strategy response framing")
            result = json.loads(reply.decode("utf-8"), object_pairs_hook=_unique_keys,
                                parse_constant=_invalid_number)
            if not isinstance(result, dict):
                raise StrategyError("invalid strategy response envelope")
            if initializing and "verifier_error" in result:
                raise RuntimeError(f"policy isolation failed: {str(result['verifier_error'])[:400]}")
            if "error" in result:
                raise StrategyError(f"strategy failed: {str(result['error'])[:400]}")
            return result
        except StrategyError:
            raise
        except (OSError, ValueError, RecursionError) as error:
            raise StrategyError(f"invalid strategy response: {error}") from error
        finally:
            self.remaining -= time.monotonic() - started

    def decide(self, observation):
        if self.process is None:
            raise RuntimeError("strategy process is not running")
        payload = json.dumps(observation, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8") + b"\n"
        if len(payload) > OBSERVATION_LIMIT:
            raise RuntimeError("verifier observation exceeds 4 MiB")
        try:
            result = self._exchange(payload)
            if set(result) != {"action"} or not isinstance(result["action"], dict):
                raise StrategyError("decide must return one action dictionary")
            return result["action"]
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process is not None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait()
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None
        if self.temp is not None:
            self.temp.cleanup()
            self.temp = None

    def __exit__(self, *exc):
        self.close()


def _isolate(*, read_only=False):
    """Additional Linux verifier restrictions, applied after changing uid and before import."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "cannot set no_new_privs")
    sec = ctypes.CDLL("libseccomp.so.2")
    sec.seccomp_init.argtypes = [ctypes.c_uint32]
    sec.seccomp_init.restype = ctypes.c_void_p
    sec.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    sec.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    sec.seccomp_load.argtypes = [ctypes.c_void_p]
    sec.seccomp_release.argtypes = [ctypes.c_void_p]
    ctx = sec.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError("cannot create syscall filter")
    try:
        # Policies run one synchronous function and do not need networking or other processes.
        denied = ("socket", "socketpair", "socketcall", "clone", "clone3", "fork", "vfork",
                  "setsid", "setpgid", "unshare", "setns", "ptrace", "process_vm_readv",
                  "process_vm_writev", "pidfd_getfd", "pidfd_send_signal", "kill", "tkill",
                  "tgkill", "io_uring_setup")
        for name in denied:
            nr = sec.seccomp_syscall_resolve_name(name.encode())
            if nr >= 0 and sec.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, nr, 0) != 0:
                raise RuntimeError(f"cannot restrict {name}")
        if read_only:
            # A fresh process alone does not reset files shared by the policy UID.
            # Batch policies keep history in memory, never in /tmp or /dev/shm.
            mutations = ("creat", "openat2", "truncate", "ftruncate", "mkdir", "mkdirat",
                         "rmdir", "unlink", "unlinkat", "rename", "renameat", "renameat2",
                         "link", "linkat", "symlink", "symlinkat", "mknod", "mknodat",
                         "chmod", "fchmod", "fchmodat", "fchmodat2", "chown", "fchown",
                         "lchown", "fchownat", "utime", "utimes", "futimesat", "utimensat",
                         "setxattr", "lsetxattr", "fsetxattr", "removexattr", "lremovexattr",
                         "fremovexattr", "inotify_init", "inotify_init1",
                         "ipc", "shmget", "shmat", "shmdt", "shmctl", "semget", "semop",
                         "semctl", "semtimedop", "msgget", "msgsnd", "msgrcv", "msgctl",
                         "mq_open", "mq_unlink", "mq_notify", "mq_timedsend",
                         "mq_timedreceive", "mq_getsetattr")
            for name in mutations:
                nr = sec.seccomp_syscall_resolve_name(name.encode())
                if nr >= 0 and sec.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, nr, 0) != 0:
                    raise RuntimeError(f"cannot restrict {name}")

            class ArgCompare(ctypes.Structure):
                _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_int),
                            ("mask", ctypes.c_uint64), ("value", ctypes.c_uint64)]

            sec.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
                                                  ctypes.c_uint, ctypes.POINTER(ArgCompare)]
            for name, argument in (("open", 1), ("openat", 2)):
                nr = sec.seccomp_syscall_resolve_name(name.encode())
                if nr < 0:
                    continue
                for flag in (os.O_WRONLY, os.O_RDWR, os.O_CREAT, os.O_TRUNC, os.O_APPEND):
                    comparison = ArgCompare(argument, 7, flag, flag)  # SCMP_CMP_MASKED_EQ
                    if sec.seccomp_rule_add_array(ctx, 0x00050000 | errno.EPERM, nr, 1,
                                                  ctypes.byref(comparison)) != 0:
                        raise RuntimeError(f"cannot restrict writable {name}")
        if sec.seccomp_load(ctx) != 0:
            raise RuntimeError("cannot load syscall filter")
    finally:
        sec.seccomp_release(ctx)
    for limit, value in ((resource.RLIMIT_AS, 256 * 1024 * 1024),
                         (resource.RLIMIT_FSIZE, 1024 * 1024), (resource.RLIMIT_NOFILE, 32),
                         (resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, int(TOTAL_SECONDS + 2))):
        _, hard = resource.getrlimit(limit)
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(limit, (value, value))


def _serve(isolated, *, read_only=False):
    import importlib.util

    if os.geteuid() == 0:
        raise RuntimeError("refusing to import a policy as root")
    # Print diagnostics from the submission never go into the JSON protocol.
    protocol = sys.stdout.buffer
    sys.stdout = sys.stderr

    def send(envelope):
        encoded = json.dumps(envelope, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8") + b"\n"
        if len(encoded) > ACTION_LIMIT:
            raise ValueError("strategy response exceeds 256 KiB")
        protocol.write(encoded)
        protocol.flush()

    if isolated:
        try:
            _isolate(read_only=read_only)
        except Exception as error:
            send({"verifier_error": str(error)[:400]})
            return
    send({"worker": True})
    if sys.stdin.buffer.readline() != b"{}\n":
        return
    try:
        spec = importlib.util.spec_from_file_location("strategy", "strategy.py")
        strategy = importlib.util.module_from_spec(spec)
        sys.modules["strategy"] = strategy
        spec.loader.exec_module(strategy)
        if not callable(getattr(strategy, "decide", None)):
            raise TypeError("strategy.py must define decide(observation)")
        send({"ready": True})
        for line in sys.stdin.buffer:
            action = strategy.decide(json.loads(line))
            if not isinstance(action, dict):
                raise TypeError("decide must return an action dictionary")
            send({"action": action})
    except Exception as error:
        send({"error": f"{type(error).__name__}: {error}"[:400]})


if __name__ == "__main__":
    _serve(sys.argv[1:] in (["isolated"], ["isolated-readonly"]),
           read_only=sys.argv[1:] == ["isolated-readonly"])
