"""Gemini per-model RPM/RPD quota tracking, limit rules and backoff."""

import datetime
import fnmatch
import json
import os
import random
import re
import threading
import time

from backend.lyrics import config as _config
from backend.lyrics.config import _DEFAULT_RPD, _DEFAULT_RPM

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None


_REPO_ROOT = os.path.dirname(
    os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
)
_QUOTA_STATE_PATH = os.path.join(_REPO_ROOT, "data", "llm_quota_state.json")


def _pacific_date_str():
    if ZoneInfo is not None:
        try:
            return datetime.datetime.now(
                ZoneInfo("America/Los_Angeles")
            ).strftime("%Y-%m-%d")
        except Exception:
            pass
    tz = datetime.timezone(datetime.timedelta(hours=-8))
    return datetime.datetime.now(tz).strftime("%Y-%m-%d")


def _backoff_delay(attempt, base=1.0, cap=8.0, min_delay=0.0):
    """Exponential backoff with +/-20% jitter."""
    raw = min(float(cap), float(base) * (2 ** max(0, int(attempt))))
    jittered = raw * random.uniform(0.8, 1.2)
    return max(float(min_delay), min(float(cap), jittered))


class _ModelQuotaTracker:
    """Thread-safe per-model RPM/RPD tracker with Pacific-date persistence."""

    def __init__(self, state_path=_QUOTA_STATE_PATH):
        self._lock = threading.Lock()
        self._state_path = state_path
        self._date = None
        self._daily = {}  # model -> {"count": int, "exhausted": bool}
        self._rpm_times = {}  # model -> list[float] (monotonic)
        self._cooldown_until = {}  # model -> float (monotonic)
        self._fail_streak = {}  # model -> int consecutive failures
        self._loaded = False

    def _load_locked(self):
        today = _pacific_date_str()
        if self._loaded and self._date == today:
            return
        self._date = today
        self._daily = {}
        try:
            if self._state_path and os.path.exists(self._state_path):
                with open(self._state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("date") == today:
                    models = data.get("models") or {}
                    if isinstance(models, dict):
                        for k, v in models.items():
                            if isinstance(v, dict):
                                self._daily[str(k)] = {
                                    "count": max(0, int(v.get("count") or 0)),
                                    "exhausted": bool(v.get("exhausted")),
                                }
        except Exception:
            pass
        self._loaded = True

    def _save_locked(self):
        if not self._state_path:
            return
        try:
            parent = os.path.dirname(os.path.abspath(self._state_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = self._state_path + ".tmp"
            payload = {"date": self._date, "models": self._daily}
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._state_path)
        except Exception:
            pass

    @staticmethod
    def get_limits(model):
        def_rpm = _config._parse_int_env("SYTKTV_LLM_DEFAULT_RPM", _DEFAULT_RPM)
        def_rpd = _config._parse_int_env("SYTKTV_LLM_DEFAULT_RPD", _DEFAULT_RPD)
        m_low = str(model or "").strip().lower()
        for pat, rpm, rpd in _config._parse_model_limit_rules():
            if fnmatch.fnmatchcase(m_low, pat):
                return rpm, rpd
        return def_rpm, def_rpd

    def _entry_locked(self, model):
        self._load_locked()
        if model not in self._daily:
            self._daily[model] = {"count": 0, "exhausted": False}
        return self._daily[model]

    def acquire(self, model, wait_budget=20.0):
        """Reserve one request slot for ``model``.

        Returns (True, 0.0) if acquired, or (False, reason) if RPD-exhausted
        or waiting for RPM would exceed ``wait_budget``.
        """
        rpm, rpd = self.get_limits(model)
        while True:
            sleep_for = 0.0
            with self._lock:
                entry = self._entry_locked(model)
                if entry["exhausted"] or (rpd > 0 and entry["count"] >= rpd):
                    return False, "rpd"
                now = time.monotonic()
                cd = self._cooldown_until.get(model, 0.0)
                if cd > now:
                    rem = cd - now
                    if rem <= min(float(wait_budget), 5.0):
                        sleep_for = rem
                    else:
                        return False, "cooldown"
                if sleep_for == 0.0 and rpm > 0:
                    times = [t for t in self._rpm_times.get(model, []) if now - t < 60.0]
                    self._rpm_times[model] = times
                    if len(times) >= rpm:
                        wait_sec = (times[0] + 60.1) - now
                        if wait_sec <= float(wait_budget):
                            sleep_for = max(0.05, wait_sec)
                        else:
                            return False, "rpm"
                if sleep_for == 0.0:
                    entry["count"] += 1
                    self._rpm_times.setdefault(model, []).append(now)
                    self._save_locked()
                    return True, 0.0
            time.sleep(sleep_for)
            wait_budget = max(0.0, float(wait_budget) - sleep_for)

    def record_429(self, model, body_text="", retry_after=None):
        """Update quota state from an HTTP 429 response.

        Returns (is_daily_or_zero, retry_delay_sec).
        """
        low = str(body_text or "").lower()
        is_daily_or_zero = any(
            tok in low
            for tok in (
                "perday",
                "per_day",
                "generaterequestsperday",
                "requests_per_day",
                '"limit": "0"',
                '"limit": 0',
                "quota_limit_value\": \"0\"",
                "free_tier_requests, limit: 0",
            )
        )
        api_delay = None
        m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', str(body_text or ""))
        if m:
            try:
                api_delay = float(m.group(1))
            except Exception:
                api_delay = None
        if api_delay is None and retry_after:
            try:
                api_delay = float(retry_after)
            except Exception:
                api_delay = None

        with self._lock:
            entry = self._entry_locked(model)
            if is_daily_or_zero:
                entry["exhausted"] = True
                self._save_locked()
                return True, 0.0
            streak = self._fail_streak.get(model, 0) + 1
            self._fail_streak[model] = streak
            base_cd = 60.0 if ("perminute" in low or "per_minute" in low) else 15.0
            exp_cd = min(300.0, base_cd * (2 ** (streak - 1))) * random.uniform(0.85, 1.15)
            if api_delay is not None:
                delay = api_delay if streak == 1 else max(api_delay, min(300.0, 10.0 * (2 ** (streak - 1))))
            else:
                delay = exp_cd
            delay = max(1.0, float(delay))
            self._cooldown_until[model] = time.monotonic() + delay
        return False, float(delay)

    def record_success(self, model):
        """Reset failure streak and cooldown after a successful response."""
        with self._lock:
            self._fail_streak[model] = 0
            self._cooldown_until.pop(model, None)

    def record_transient_failure(self, model, base_sec=15.0, cap_sec=300.0):
        """Apply per-model exponential backoff cooldown after 5xx/timeout."""
        with self._lock:
            streak = self._fail_streak.get(model, 0) + 1
            self._fail_streak[model] = streak
            cd = min(float(cap_sec), float(base_sec) * (2 ** (streak - 1))) * random.uniform(0.85, 1.15)
            cd = max(5.0, cd)
            self._cooldown_until[model] = max(
                self._cooldown_until.get(model, 0.0),
                time.monotonic() + cd,
            )
            return cd

    def refund(self, model):
        """Refund a reserved slot when a request failed before reaching API."""
        with self._lock:
            self._load_locked()
            ent = self._daily.get(model)
            if ent and ent["count"] > 0:
                ent["count"] -= 1
                self._save_locked()
            times = self._rpm_times.get(model)
            if times:
                times.pop()

    def status(self, models=None):
        with self._lock:
            self._load_locked()
            now = time.monotonic()
            out = {"date_pt": self._date, "models": {}}
            names = list(models or self._daily.keys())
            for m in names:
                rpm, rpd = self.get_limits(m)
                ent = self._daily.get(m, {"count": 0, "exhausted": False})
                recent = [t for t in self._rpm_times.get(m, []) if now - t < 60.0]
                out["models"][m] = {
                    "rpm_used": len(recent),
                    "rpm_limit": rpm,
                    "rpd_used": ent["count"],
                    "rpd_limit": rpd,
                    "exhausted": ent["exhausted"],
                    "fail_streak": self._fail_streak.get(m, 0),
                    "cooldown_sec": round(max(0.0, self._cooldown_until.get(m, 0.0) - now), 1),
                }
            return out


_QUOTA_TRACKER = _ModelQuotaTracker()


def get_quota_status(models=None):
    """Return tracked RPM/RPD usage per model for the current Pacific day."""
    return _QUOTA_TRACKER.status(models or _config._llm_correction_models())
