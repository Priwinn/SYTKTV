"""bgutil POT server lifecycle and Windows kill-on-close job helper."""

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


class _KillOnCloseJob:
    """Windows Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (best effort)."""

    def __init__(self):
        self.handle = None
        try:
            import ctypes

            class BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTime", ctypes.c_int64),
                    ("PerJobUserTime", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_ulong),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_ulong),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_ulong),
                    ("SchedulingClass", ctypes.c_ulong),
                ]

            k32 = ctypes.windll.kernel32
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = BASIC_LIMIT()
            info.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 2, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return
            self.handle = job
            self._k32 = k32
        except Exception:
            self.handle = None

    def assign(self, popen):
        if not self.handle:
            return False
        try:
            h = getattr(popen, "_handle", None)
            if not h:
                return False
            return bool(self._k32.AssignProcessToJobObject(self.handle, h))
        except Exception:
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
            self._pot_log = open(os.path.join(self.root, "pot_server.log"), "ab")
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
        if self._pot_log:
            try:
                self._pot_log.close()
            except Exception:
                pass
            self._pot_log = None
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
