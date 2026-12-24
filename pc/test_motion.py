"""Deterministic CSI scenarios. These tests do not establish real-world accuracy."""

import math
import random
import unittest

from csi import Frame, SUBCARRIERS, demo_frame
from motion import MotionDetector


HZ = 20
STEP_US = 1_000_000 // HZ
WARMUP = 8 * HZ


def sample(seq, *, channel=6, time_us=None, moving=False, gain=1.0, missing=False):
    """Static frequency response, small receiver noise and optional moving ripples."""
    rng = random.Random(seq)
    if time_us is None:
        time_us = seq * STEP_US
    values = []
    for k in SUBCARRIERS:
        if missing and k == 1:
            values.append(None)
            continue
        level = 38 + 7 * math.sin(k * 0.31) + rng.uniform(-0.35, 0.35)
        if moving:
            level += 17 * math.sin(0.19 * k + math.tau * 1.8 * time_us / 1_000_000)
        values.append(gain * level)
    return Frame(seq, time_us, -55, channel, tuple(values))


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.detector = MotionDetector(sensitivity="标准")

    def feed(self, start, count, **kwargs):
        return [self.detector.update(sample(i, **kwargs)).state
                for i in range(start, start + count)]

    def calibrate(self):
        states = self.feed(0, WARMUP)
        self.assertIn("calibrating", states)
        self.assertNotIn("moving", states)
        self.assertEqual(states[-1], "quiet")

    def test_static_noise(self):
        self.calibrate()
        self.assertEqual(set(self.feed(WARMUP, 6 * HZ)), {"quiet"})

    def test_common_gain_change(self):
        self.calibrate()
        # Every carrier scales together, as in a receiver gain change.
        for i in range(WARMUP, WARMUP + 4 * HZ):
            gain = (0.65, 1.4, 0.95)[(i // 4) % 3]
            self.assertEqual(self.detector.update(sample(i, gain=gain)).state, "quiet")

    def test_gain_switch_with_int8_quantization(self):
        for i in range(WARMUP + 6 * HZ):
            gain = 1 if i < WARMUP else (0.85, 1.15)[(i // 4) % 2]
            values = []
            for k in SUBCARRIERS:
                a = gain * 20 * (1 + 0.2 * math.sin(0.31 * k))
                values.append(math.hypot(round(a * math.sin(.82 * k)), round(a * math.cos(.82 * k))))
            result = self.detector.update(Frame(i, i * STEP_US, -56, 6, tuple(values)))
            if i >= WARMUP:
                self.assertEqual(result.state, "quiet")

    def test_period_equal_to_longer_lag(self):
        self.calibrate()
        for i in range(WARMUP, WARMUP + 3 * HZ):
            levels = tuple(38 + 12 * math.sin(k * .3 + math.tau * i / 4) for k in SUBCARRIERS)
            result = self.detector.update(Frame(i, i * STEP_US, -50, 6, levels))
        self.assertEqual(result.state, "moving")

    def test_demo_changes_state_from_data(self):
        states = [self.detector.update(demo_frame(i)).state for i in range(17 * HZ)]
        self.assertEqual([states[i * HZ] for i in (1, 6, 10, 15)],
                         ["calibrating", "quiet", "moving", "quiet"])

    def test_single_outlier_does_not_trigger_motion(self):
        self.calibrate()
        states = self.feed(WARMUP, 1, moving=True)
        states += self.feed(WARMUP + 1, 3 * HZ)
        self.assertNotIn("moving", states)
        self.assertEqual(states[-1], "quiet")

    def test_sustained_changes_and_recovery(self):
        self.calibrate()
        active = [self.detector.update(sample(i, moving=True))
                  for i in range(WARMUP, WARMUP + 4 * HZ)]
        self.assertIn("moving", {result.state for result in active[-HZ:]})
        self.assertTrue(any(result.state == "moving" and result.score > result.threshold
                            for result in active))
        recovery = self.feed(WARMUP + 4 * HZ, 6 * HZ)
        self.assertEqual(set(recovery[-HZ:]), {"quiet"})

    def test_intermittent_invalid_first_word(self):
        self.calibrate()
        for i in range(WARMUP, WARMUP + 4 * HZ):
            result = self.detector.update(sample(i, missing=(i % 2 == 0)))
            self.assertEqual(result.state, "quiet")

    def test_channel_change(self):
        self.calibrate()
        states = self.feed(WARMUP, WARMUP, channel=11)
        self.assertIn(states[0], {"waiting", "calibrating", "insufficient"})
        self.assertIn("calibrating", states)
        self.assertEqual(states[-1], "quiet")

    def test_timestamp_rollback(self):
        self.calibrate()
        # Preserve the sequence number to exercise time discontinuity alone.
        states = [self.detector.update(sample(WARMUP + i, time_us=i * STEP_US)).state
                  for i in range(WARMUP)]
        self.assertIn(states[0], {"waiting", "calibrating", "insufficient"})
        self.assertIn("calibrating", states)
        self.assertEqual(states[-1], "quiet")

    def test_long_gap_clears_previous_motion(self):
        self.calibrate()
        states = self.feed(WARMUP, 4 * HZ, moving=True)
        self.assertIn("moving", states)
        after = self.feed(WARMUP + 7 * HZ, WARMUP)
        self.assertIn(after[0], {"waiting", "calibrating", "insufficient"})
        self.assertNotIn("moving", after)
        self.assertEqual(after[-1], "quiet")

    def test_zero_amplitudes(self):
        states = self.feed(0, WARMUP, gain=0.0)
        self.assertTrue(set(states).isdisjoint({"quiet", "moving"}))
        self.assertEqual(states[-1], "insufficient")

    def test_low_frame_rate(self):
        for step in (500_000, 1_000_000):
            self.detector.reset()
            states = [self.detector.update(sample(i, time_us=i * step)).state
                      for i in range(25)]
            self.assertTrue(set(states).isdisjoint({"quiet", "moving"}))
            self.assertEqual(states[-1], "insufficient")

    def test_low_rate_recovery_does_not_revive_stale_motion(self):
        self.calibrate()
        active = self.feed(WARMUP, 4 * HZ, moving=True)
        self.assertEqual(active[-1], "moving")
        seq = WARMUP + 4 * HZ - 1
        now = seq * STEP_US
        # The link stays alive but is too sparse to score for ten seconds.
        for _ in range(40):
            seq += 1
            now += 250_000
            result = self.detector.update(sample(seq, time_us=now))
        self.assertEqual(result.state, "insufficient")
        recovery = [self.detector.update(sample(seq + i, time_us=now + i * STEP_US)).state
                    for i in range(1, WARMUP + 1)]
        self.assertNotIn("moving", recovery)
        self.assertEqual(recovery[-1], "quiet")

    def test_short_recurring_gaps_allow_calibration(self):
        # A 400 ms frame interval every four seconds leaves ample quiet data.
        states = []
        for i in range(20 * HZ):
            now = i * STEP_US + (i // (4 * HZ)) * (400_000 - STEP_US)
            states.append(self.detector.update(sample(i, time_us=now)).state)
        self.assertNotIn("moving", states)
        self.assertIn("quiet", states)
        self.assertEqual(states[-1], "quiet")

    def test_manual_recalibration(self):
        self.calibrate()
        self.detector.reset()
        states = self.feed(WARMUP, WARMUP)
        self.assertIn(states[0], {"waiting", "calibrating"})
        self.assertIn("calibrating", states)
        self.assertEqual(states[-1], "quiet")

    def test_sensitivity_threshold_order(self):
        thresholds = []
        for setting in ("低", "标准", "高"):
            detector = MotionDetector(sensitivity="标准")
            detector.set_sensitivity(setting)
            for i in range(WARMUP):
                result = detector.update(sample(i))
            self.assertEqual(result.state, "quiet")
            thresholds.append(result.threshold)
        low, standard, high = thresholds
        self.assertGreater(low, standard)
        self.assertGreater(standard, high)


if __name__ == "__main__":
    unittest.main()
