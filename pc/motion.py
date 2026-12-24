"""Estimate motion from CSI amplitude changes using the device clock."""

from collections import deque
from dataclasses import dataclass
import math
from statistics import median

from csi import Frame, SUBCARRIERS


CALIBRATION_US = 5_000_000
MAX_GAP_US = 350_000
RESET_GAP_US = 1_000_000
LAGS_US = (100_000, 200_000)
SMOOTH_US = 450_000
SENSITIVITY = {"低": 1.6, "标准": 1.0, "高": 0.60}
# Carrier +1 may be invalid on alternate frames. Use the same set in every pair.
BINS = tuple(i for i, k in enumerate(SUBCARRIERS) if k != 1)


@dataclass(frozen=True)
class MotionReading:
    state: str
    score: float | None = None
    threshold: float | None = None
    progress: float = 0.0


def normalized(frame: Frame):
    levels = [frame.amplitudes[i] for i in BINS]
    if any(x is None or not math.isfinite(x) or x < 0 for x in levels):
        return None
    ordered = sorted(levels)
    if ordered[len(ordered) // 2] <= 0:
        return None
    # Trim deep fades and peaks when estimating the gain shared by all carriers.
    scale = sum(ordered[5:-5]) / (len(ordered) - 10)
    return scale, tuple(x / scale for x in levels)


def distance(current, reference):
    scale, a = current
    ref_scale, b = reference
    change = median(abs(x - y) for x, y in zip(a, b)) * 100
    # Integer I/Q rounding affects weak carriers when gain switches. Allow
    # roughly half an amplitude unit at the lower gain in that case.
    if max(scale, ref_scale) > 1.1 * min(scale, ref_scale):
        change = max(0.0, change - 50 / min(scale, ref_scale))
    return change


class MotionDetector:
    """Five-second quiet calibration, robust lagged changes and two trip delays."""

    def __init__(self, sensitivity="标准"):
        self.reset()
        self.set_sensitivity(sensitivity)

    def reset(self):
        self.reading = MotionReading("waiting")
        self._last = self._channel = self._start = None
        self._calibration_us = 0
        self._calibration = []
        self._baseline = self._margin = None
        self._reset_window()

    def _reset_window(self):
        self._history = deque(maxlen=32)
        self._changes = deque(maxlen=64)
        self._moving = False
        self._pending = None

    def set_sensitivity(self, sensitivity):
        if sensitivity not in SENSITIVITY:
            raise ValueError("未知灵敏度")
        self.sensitivity = sensitivity
        self._pending = None
        if self._baseline is not None:
            self.reading = MotionReading(self.reading.state, self.reading.score, self.threshold, 1)

    @property
    def threshold(self):
        if self._baseline is None:
            return None
        return self._baseline + SENSITIVITY[self.sensitivity] * self._margin

    def update(self, frame: Frame) -> MotionReading:
        now = frame.time_us
        gap = 0 if self._last is None else now - self._last
        if self._last is not None and (gap <= 0 or gap >= RESET_GAP_US or
                                       self._channel != frame.channel):
            self.reset()
        elif gap > MAX_GAP_US:
            self._reset_window()
        values = normalized(frame)
        if values is None:
            self._reset_window()
            self.reading = MotionReading("insufficient")
            return self.reading
        self._last, self._channel = now, frame.channel
        if self._start is None:
            self._start = now
        # Two lags reduce blind spots for changes periodic at a single lag.
        # Device timestamps also work when a serial read contains several frames.
        while len(self._history) >= 2 and self._history[1][0] <= now - max(LAGS_US):
            self._history.popleft()
        if self._history and now - self._history[0][0] >= max(LAGS_US):
            refs = [min(self._history, key=lambda p: abs(now - p[0] - lag))[1]
                    for lag in LAGS_US]
            change = max(distance(values, ref) for ref in refs)
            self._changes.append((now, change))
        self._history.append((now, values))
        while self._changes and self._changes[0][0] < now - SMOOTH_US:
            self._changes.popleft()
        if len(self._changes) < 3 or now - self._changes[0][0] < 200_000:
            self._moving = False
            self._pending = None
            warmup = now - self._start < 700_000 and gap <= MAX_GAP_US
            self.reading = MotionReading("calibrating" if warmup else "insufficient")
            return self.reading

        score = median(value for _, value in self._changes)
        if self._baseline is None:
            self._calibration.append(score)
            self._calibration_us += gap
            if self._calibration_us < CALIBRATION_US or len(self._calibration) < 20:
                self.reading = MotionReading("calibrating", score,
                                             progress=min(self._calibration_us / CALIBRATION_US, 0.99))
                return self.reading
            self._baseline = median(self._calibration)
            mad = median(abs(x - self._baseline) for x in self._calibration)
            self._margin = max(1.2, 0.35 * self._baseline, 6 * 1.4826 * mad)
            self._calibration.clear()
        # Require sustained evidence in either direction. The lower release
        # threshold and longer release time prevent flicker between footsteps.
        threshold = self.threshold
        release = self._baseline + 0.60 * (threshold - self._baseline)
        transition = score < release if self._moving else score > threshold
        if not transition:
            self._pending = None
        elif self._pending is None:
            self._pending = now
        elif now - self._pending >= (900_000 if self._moving else 300_000):
            self._moving = not self._moving
            self._pending = None
        self.reading = MotionReading("moving" if self._moving else "quiet", score, threshold, 1)
        return self.reading
