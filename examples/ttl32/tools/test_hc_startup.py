"""Unit checks for boot latency comparisons without building a kernel."""

import unittest
from pathlib import Path
from unittest.mock import patch

from hc_startup import compare, measure


class Startup(unittest.TestCase):
    def setUp(self):
        self.run = {
            "clock": {"cpu_hz": 500000, "timebase_hz": 500000},
            "handoff": {"image_bytes": 1024},
            "first_fetch_clock": 100,
            "uart_clocks": {"welcome": 1750, "login": 2000, "shell": 2500, "checked": 3000},
            "clocks": 6000,
        }

    def test_serial_milestones_use_board_clock(self):
        r = measure(self.run)
        self.assertEqual(r["shell_seconds"], 0.005)
        self.assertEqual(r["login_to_shell_seconds"], 0.001)
        self.assertNotIn("irq_window_percent_to_shell", r)
        self.run["boot_observations"] = {"init_message": 750, "irq_clocks_at_shell": 1000}
        r = measure(self.run)
        self.assertEqual(r["init_to_login_seconds"], 0.0025)
        self.assertEqual(r["irq_window_percent_to_shell"], 40)

    def test_invalid_measurement_is_rejected(self):
        for field in ("shell", "login", "welcome", "checked"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                measure(dict(self.run, uart_clocks={**self.run["uart_clocks"], field: 0}))
        self.run["clock"]["timebase_hz"] = 100000
        with self.assertRaisesRegex(ValueError, "same rate"):
            measure(self.run)

    def test_like_for_like(self):
        paths = [Path("base"), Path("lean")]
        r = measure(self.run)
        with patch("hc_startup.read_run", side_effect=[("A", r), ("B", r)]):
            with self.assertRaisesRegex(ValueError, "changed"):
                compare(paths)
        self.run["uart_clocks"]["shell"] = 2250
        with patch("hc_startup.read_run", side_effect=[("A", r), ("A", measure(self.run))]):
            lean = compare(paths)[1]
            self.assertEqual(lean["percent_saved"], 10.0)
            self.assertEqual(lean["seconds_saved"], 0.0005)


if __name__ == "__main__":
    unittest.main()
