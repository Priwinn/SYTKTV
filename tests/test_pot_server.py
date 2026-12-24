"""POT server job object and log handling (checked without Windows)."""

import ctypes
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from backend.services.preprocess import pot_server


class FakeKernel32:
    def __init__(self, set_ok=True):
        self.set_ok = set_ok
        self.set_call = None
        self.assigned = []
        self.closed = []

    def CreateJobObjectW(self, attributes, name):
        return 11

    def SetInformationJobObject(self, job, info_class, pointer, size):
        info = pointer._obj
        self.set_call = (
            job, info_class, size, info.BasicLimitInformation.LimitFlags
        )
        return self.set_ok

    def AssignProcessToJobObject(self, job, process):
        self.assigned.append((job, process))
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1


class JobObjectTests(unittest.TestCase):
    @unittest.skipUnless(ctypes.sizeof(ctypes.c_void_p) == 8, "64-bit only")
    def test_structure_sizes_match_win64(self):
        self.assertEqual(ctypes.sizeof(pot_server._BasicLimitInformation), 64)
        self.assertEqual(ctypes.sizeof(pot_server._IoCounters), 48)
        self.assertEqual(
            ctypes.sizeof(pot_server._ExtendedLimitInformation), 144
        )

    def test_sets_extended_limits_with_kill_on_close(self):
        k32 = FakeKernel32()
        job = pot_server._KillOnCloseJob(kernel32=k32)
        size = ctypes.sizeof(pot_server._ExtendedLimitInformation)
        self.assertEqual(k32.set_call, (11, 9, size, 0x2000))
        self.assertTrue(job.assign(mock.Mock(_handle=22)))
        self.assertEqual(k32.assigned, [(11, 22)])
        job.close()
        self.assertEqual(k32.closed, [11])
        self.assertIsNone(job.handle)

    def test_failure_closes_handle_and_logs_once(self):
        output = io.StringIO()
        with mock.patch.object(pot_server, "_job_failure_logged", False), \
                redirect_stdout(output):
            for _ in range(2):
                k32 = FakeKernel32(set_ok=False)
                job = pot_server._KillOnCloseJob(kernel32=k32)
                self.assertIsNone(job.handle)
                self.assertEqual(k32.closed, [11])
        self.assertEqual(output.getvalue().count("job object unavailable"), 1)


class PotLogTests(unittest.TestCase):
    def test_reopen_closes_previous_handle_and_caps_size(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "pot_server.log")
            server = pot_server.PotServerMixin()
            server.root, server._pot_log = root, None
            with open(path, "wb") as f:
                f.write(b"old\n")

            server._open_pot_log()
            first = server._pot_log
            self.assertEqual(os.path.getsize(path), 4)
            with mock.patch.object(pot_server, "_POT_LOG_MAX_BYTES", 3):
                server._open_pot_log()

            self.assertTrue(first.closed)
            self.assertEqual(os.path.getsize(path), 0)
            server._close_pot_log()


if __name__ == "__main__":
    unittest.main()
