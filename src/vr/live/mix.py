"""Stem mixing controls and live harness statistics."""

import threading
from dataclasses import dataclass
from typing import Tuple


@dataclass
class Stats:
    started_at: float
    captured_blocks: int = 0
    played_blocks: int = 0
    dropped_blocks: int = 0
    underflow_blocks: int = 0
    max_queue_depth: int = 0
    input_peak: float = 0.0
    output_peak: float = 0.0
    processed_blocks: int = 0
    bypass_blocks: int = 0
    processor_errors: int = 0
    processor_process_ms_total: float = 0.0
    processor_process_ms_peak: float = 0.0
    vocals_peak: float = 0.0
    instrumental_peak: float = 0.0


class StemMixController:
    def __init__(self, vocal_mix: float = 0.2, mode: str = "add-vocals") -> None:
        self._lock = threading.Lock()
        self.mode = mode
        self._vocal_mix = 0.2
        self.set_vocal_mix(vocal_mix)

    def set_vocal_mix(self, value: float) -> None:
        with self._lock:
            self._vocal_mix = min(1.0, max(0.0, float(value)))

    def get_vocal_mix(self) -> float:
        with self._lock:
            return self._vocal_mix

    def get_gains(self) -> Tuple[float, float]:
        v = self.get_vocal_mix()
        # Complementary gains: as vocal gain goes down, instrumental gain
        # scales up (constant sum; passthrough at mix=1.0 unchanged).
        return v, 2.0 - v
