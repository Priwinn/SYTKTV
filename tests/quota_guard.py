"""Keep the test suite away from the user's data/llm_quota_state.json.

Import this from any test that can reach the Gemini quota tracker. It detaches
the shared tracker from disk and makes a save to the real file raise.
"""

import os
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from backend.lyrics import gemini_quota as gq

_REAL_PATH = os.path.realpath(gq._QUOTA_STATE_PATH)
_original_save = gq._ModelQuotaTracker._save_locked


def _guarded_save(tracker):
    path = tracker._state_path
    if path and os.path.realpath(path) == _REAL_PATH:
        raise AssertionError("tests must not write " + _REAL_PATH)
    _original_save(tracker)


gq._ModelQuotaTracker._save_locked = _guarded_save
gq._QUOTA_TRACKER._state_path = ""
