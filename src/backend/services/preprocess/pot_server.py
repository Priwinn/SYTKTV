"""bgutil POT server lifecycle and Windows kill-on-close job helper."""

import ctypes
import glob
import os
import shutil
import socket
import subprocess
import time

from . import common


def _find_deno():
    env = os.getenv("SYTKTV_DENO_PATH", "").strip()
    if env and os.path.exists(env):
        return env
    w = shutil.which("deno")
    if w:
        return w
    for cand in glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\DenoLand.Deno_*\deno.exe")):
        return cand
    return None


# Win32 job object structures (winnt.h), with fixed-width types so their layout
# can be checked on any platform.
_DWORD = ctypes.c_uint32
_SIZE_T = ctypes.c_size_t
_HANDLE = ctypes.c_void_p
_BOOL = ctypes.c_int32

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_POT_LOG_MAX_BYTES = 5 * 1024 * 1024


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", _DWORD),
        ("MinimumWorkingSetSize", _SIZE_T),
        ("MaximumWorkingSetSize", _SIZE_T),
        ("ActiveProcessLimit", _DWORD),
        ("Affinity", _SIZE_T),
        ("PriorityClass", _DWORD),
        ("SchedulingClass", _DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", _SIZE_T),
        ("JobMemoryLimit", _SIZE_T),
        ("PeakProcessMemoryUsed", _SIZE_T),
        ("PeakJobMemoryUsed", _SIZE_T),
    ]


_job_failure_logged = False


def _log_job_failure(reason):
    global _job_failure_logged
    if not _job_failure_logged:
        _job_failure_logged = True
        print(
            f"[preprocess] POT server job object unavailable ({reason}); "
            "the server may outlive a crash",
            flush=True,
        )


def _win32_error(call):
    last = getattr(ctypes, "get_last_error", None)
    return f"{call} failed, error {last() if last else 'unknown'}"


def _load_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, restype, argtypes in (
        ("CreateJobObjectW", _HANDLE, [ctypes.c_void_p, ctypes.c_wchar_p]),
        ("SetInformationJobObject", _BOOL,
         [_HANDLE, ctypes.c_int, ctypes.c_void_p, _DWORD]),
        ("AssignProcessToJobObject", _BOOL, [_HANDLE, _HANDLE]),
        ("CloseHandle", _BOOL, [_HANDLE]),
    ):
        function = getattr(k32, name)
        function.restype = restype
        function.argtypes = argtypes
    return k32


class _KillOnCloseJob:
    """Windows Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (best effort)."""

    def __init__(self, kernel32=None):
        self.handle = None
        if kernel32 is None and os.name != "nt":
            return
        try:
            k32 = kernel32 or _load_kernel32()
            job = k32.CreateJobObjectW(None, None)
            if not job:
                _log_job_failure(_win32_error("CreateJobObjectW"))
                return
            info = _ExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not k32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(info),
                ctypes.sizeof(info),
            ):
                _log_job_failure(_win32_error("SetInformationJobObject"))
                k32.CloseHandle(job)
                return
            self.handle = job
            self._k32 = k32
        except Exception as e:
            _log_job_failure(e)

    def assign(self, popen):
        if not self.handle:
            return False
        try:
            h = getattr(popen, "_handle", None)
            if not h:
                return False
            if self._k32.AssignProcessToJobObject(self.handle, h):
                return True
            _log_job_failure(_win32_error("AssignProcessToJobObject"))
        except Exception as e:
            _log_job_failure(e)
        return False

    def close(self):
        if self.handle:
            try:
                self._k32.CloseHandle(self.handle)
            except Exception:
                pass
            self.handle = None


class PotServerMixin:
    """POT server management methods mixed into PreprocessManager."""

    def _pot_responding(self, timeout=0.5):
        try:
            with socket.create_connection(
                ("127.0.0.1", common.facade().POT_PORT), timeout=timeout
            ):
                return True
        except Exception:
            return False

    def _pot_server_home(self):
        env = os.getenv("SYTKTV_BGUTIL_HOME", "").strip()
        candidates = []
        if env:
            candidates.append(env)
        candidates.append(
            os.path.join(common._REPO_ROOT, "tools", "bgutil-pot-provider", "server")
        )
        for cand in candidates:
            if os.path.exists(os.path.join(cand, "src", "main.ts")):
                return cand
        return None

    def _close_pot_log(self):
        if self._pot_log:
            try:
                self._pot_log.close()
            except Exception:
                pass
            self._pot_log = None

    def _open_pot_log(self):
        """(Re)open the server log, starting it over once it has grown large."""
        self._close_pot_log()
        path = os.path.join(self.root, "pot_server.log")
        try:
            too_big = os.path.getsize(path) > _POT_LOG_MAX_BYTES
        except OSError:
            too_big = False
        self._pot_log = open(path, "wb" if too_big else "ab")

    def ensure_pot_server(self):
        """Reuse a responding server, else spawn our own (owned, job-killed)."""
        if self._pot_responding():
            return True
        if self._pot_proc and self._pot_proc.poll() is None:
            for _ in range(30):
                if self._pot_responding():
                    return True
                time.sleep(0.5)
            return False
        f = common.facade()
        deno = f._find_deno()
        home = self._pot_server_home()
        node_modules = os.path.join(home, "node_modules") if home else None
        if not deno or not home or not os.path.isdir(node_modules):
            print("[preprocess] POT server unavailable (deno or bgutil server not found)", flush=True)
            return False
        try:
            self._open_pot_log()
            self._pot_proc = subprocess.Popen(
                [deno, "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.", "../src/main.ts"],
                cwd=node_modules,
                stdout=self._pot_log, stderr=self._pot_log,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            self._pot_owned = True
            self._pot_job = f._KillOnCloseJob()
            if self._pot_job.handle:
                self._pot_job.assign(self._pot_proc)
            print(f"[preprocess] POT server spawning (pid {self._pot_proc.pid})", flush=True)
        except Exception as e:
            print(f"[preprocess] POT server spawn failed: {e}", flush=True)
            return False
        for _ in range(40):
            if self._pot_responding():
                print("[preprocess] POT server ready on 4416", flush=True)
                return True
            if self._pot_proc.poll() is not None:
                break
            time.sleep(0.5)
        print("[preprocess] POT server did not come up", flush=True)
        return False

    def stop_pot_server(self):
        self._close_pot_log()
        if self._pot_owned and self._pot_proc:
            try:
                self._pot_proc.terminate()
                self._pot_proc.wait(timeout=3)
            except Exception:
                try:
                    self._pot_proc.kill()
                except Exception:
                    pass
            self._pot_proc = None
        self._pot_owned = False
        if self._pot_job:
            self._pot_job.close()
            self._pot_job = None
