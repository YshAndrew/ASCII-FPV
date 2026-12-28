"""Unit tests for terminal_fpv.py (stdlib unittest only)."""

import ctypes
import math
import os
import re
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import terminal_fpv as t  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class WorldAndPaletteTests(unittest.TestCase):
    def test_rng_and_hash_ranges(self):
        r1 = t.mulberry32(12345)
        r2 = t.mulberry32(12345)
        vals = [r1() for _ in range(100)]
        self.assertEqual(vals, [r2() for _ in range(100)])
        self.assertTrue(all(0.0 <= v < 1.0 for v in vals))
        for a, b, c in ((0, 0, 0), (-5, 12, 999), (123456789, -999, 42)):
            self.assertTrue(0.0 <= t.hash3(a, b, c) < 1.0)

    def test_world_deterministic_and_tiled(self):
        w = t.World()
        self.assertEqual(len(w.blocks), t.TILES * t.TILES)
        self.assertIs(w.block_at(0, 0), w.block_at(t.TILES, 0))
        total_b = sum(len(b[0]) for b in w.blocks)
        self.assertGreater(total_b, 1500)

    def test_palette_modes_and_256(self):
        for mode in t.Palette.MODES:
            p = t.Palette(mode)
            self.assertGreater(len(p.style_esc), 100)
            self.assertEqual(len(p.walls), 4)
            self.assertEqual(len(p.walls[0].luts), 2048)
        for rgb in ((0, 0, 0), (255, 255, 255), (255, 190, 70), (70, 255, 158), (60, 94, 56)):
            self.assertTrue(16 <= t.rgb_to_256(*rgb) <= 255)


class FlightPhysicsTests(unittest.TestCase):
    def setUp(self):
        self.world = t.World()

    def test_pitch_throttle_limits_and_novice_turn(self):
        f = t.Flight()
        f.collide_on = False
        # Isolate attitude/throttle integration from the ground-floor pull-up.
        for _ in range(600):
            f.y = 300.0
            f.physics(1 / 120, {"w", "z"}, self.world)
        self.assertAlmostEqual(f.pitch, -45.0, places=3)
        self.assertAlmostEqual(f.target_spd, 50.0, places=3)
        for _ in range(600):
            f.y = 300.0
            f.physics(1 / 120, {"s", "x"}, self.world)
        self.assertAlmostEqual(f.pitch, 45.0, places=3)
        self.assertAlmostEqual(f.target_spd, 10.0, places=3)

        f2 = t.Flight()
        f2.collide_on = False
        y0 = f2.yaw
        for _ in range(60):
            f2.physics(1 / 120, {"d"}, self.world)
        self.assertGreater(f2.yaw, y0)
        self.assertGreater(f2.roll, 20.0)
        # Novice auto-levels roll once A/D are released.
        for _ in range(60):
            f2.physics(1 / 120, set(), self.world)
        self.assertAlmostEqual(f2.roll, 0.0, places=3)

    def test_expert_roll_coordinates_turn(self):
        f = t.Flight()
        f.collide_on = False
        f.flight_mode = "expert"
        for _ in range(90):
            f.physics(1 / 120, {"a"}, self.world)
        self.assertAlmostEqual(f.roll, -45.0, places=3)
        self.assertNotEqual(f.yaw % 360, 0.0)
        # Roll persists after release (expert), Space levels it.
        roll_after = f.roll
        f.physics(1 / 120, set(), self.world)
        self.assertAlmostEqual(f.roll, roll_after, places=5)
        for _ in range(120):
            f.physics(1 / 120, {"space"}, self.world)
        self.assertAlmostEqual(f.roll, 0.0, places=2)

    def test_collision_ground_and_building(self):
        f = t.Flight()
        f.y = 0.5
        self.assertEqual(f.collide(self.world), 1)
        # Find a real building and put camera inside it.
        placed = False
        for bz in range(3):
            for bx in range(3):
                for b in self.world.block_at(bx, bz)[0]:
                    f.x = bx * t.BLOCK + b[0] + b[2] * 0.5
                    f.z = bz * t.BLOCK + b[1] + b[3] * 0.5
                    f.y = min(10.0, b[4] * 0.5)
                    if f.collide(self.world) == 2:
                        placed = True
                        break
                if placed:
                    break
            if placed:
                break
        self.assertTrue(placed)
        f.collide_on = False
        f.pitch = -20
        for _ in range(240):
            f.physics(1 / 120, {"s"}, self.world)  # no ground crash
        self.assertFalse(f.crashed)


class GateRushTests(unittest.TestCase):
    def make_app(self):
        with mock.patch.object(t, "write_save", return_value=None):
            app = t.App(max_cols=100, max_rows=32, fixed_size=(100, 32))
        return app

    def test_initial_gates_straight_ahead(self):
        rush = t.GateRush(seed=1)
        first = [rush.gates[i] for i in range(3)]
        self.assertEqual([g["x"] for g in first], [8.0, 8.0, 8.0])
        self.assertEqual([g["z"] for g in first], [72.0, 200.0, 328.0])
        self.assertEqual([g["id"] for g in first], [1, 2, 3])
        self.assertTrue(all(g["dx"] == 0 and g["dz"] == 1 for g in first))

    def test_flying_straight_passes_first_gates(self):
        app = self.make_app()
        with mock.patch.object(t, "write_save", return_value=None):
            app.start_run("gate")
            for _ in range(600):  # 10 seconds at 60 Hz
                app.input.hold_until["z"] = time.monotonic() + 0.2 if app.flight.spd < 32 else 0
                app._update_game(1 / 60)
                if app.flight.crashed:
                    break
        self.assertFalse(app.flight.crashed)
        self.assertGreaterEqual(app.gates_passed, 2)
        self.assertGreater(app.score, 0)
        self.assertGreater(app.time_left, 45.0)
        self.assertEqual(app.rush.gates[0]["id"], app.gates_passed + 1)

    def test_skip_penalty_and_timeout_restart(self):
        app = self.make_app()
        with mock.patch.object(t, "write_save", return_value=None):
            app.start_run("gate")
            app._frame_prev_pos = (app.flight.x, app.flight.y, app.flight.z)
            first_id = app.rush.current()["id"]
            t_left = app.time_left
            self.assertTrue(app.handle_events(["t"]))
            self.assertAlmostEqual(app.time_left, t_left - 5.0)
            self.assertEqual(app.rush.current()["id"], first_id + 1)

            app.time_left = 0.001
            app._frame_prev_pos = (app.flight.x, app.flight.y, app.flight.z)
            app._update_game(0.1)
            self.assertTrue(app.timeout)
            self.assertTrue(app.handle_events(["r"]))
            self.assertFalse(app.timeout)
            self.assertEqual(app.gates_passed, 0)
            self.assertEqual(app.time_left, 45.0)

    def test_off_center_miss_detected(self):
        app = self.make_app()
        with mock.patch.object(t, "write_save", return_value=None):
            app.start_run("gate")
            # Teleport just before gate 1, but far below its opening.
            g = app.rush.current()
            app.flight.z = g["z"] - 1.0
            app.flight.y = g["y"] - 40.0
            app.flight.spd = 30.0
            app._frame_prev_pos = (app.flight.x, app.flight.y, app.flight.z)
            app.flight.collide_on = False
            for _ in range(30):
                app._update_game(1 / 60)
            self.assertEqual(app.gates_passed, 0)
            self.assertIn("MISSED", app.notice)


class RendererAndInputTests(unittest.TestCase):
    def test_all_states_never_wrap_terminal_grid(self):
        with mock.patch.object(t, "write_save", return_value=None):
            for tw, th in ((40, 14), (60, 20), (80, 24), (128, 44), (160, 50)):
                app = t.App(max_cols=128, max_rows=44, fixed_size=(tw, th))

                def check(tag):
                    lines = app.frame_lines(1.0)
                    self.assertEqual(len(lines), app.renderer.rows, (tw, th, tag))
                    for ln in lines:
                        self.assertEqual(len(ANSI_RE.sub("", ln)), app.renderer.cols, (tw, th, tag))
                    plain = app.renderer.plain_lines()
                    self.assertTrue(all(len(s) <= app.renderer.cols for s in plain))

                check("menu")
                app.start_run("free")
                app.frame_lines(1.0)
                check("free")
                app.handle_events(["p"])
                check("paused")
                app.handle_events(["p", "o"])
                check("settings")
                app.start_run("gate")
                check("gate")
                app.flight.crashed = 2
                app.renderer.render(app.flight, True, "gate", app.rush)
                check("crash")

    def test_posix_legacy_and_kitty_key_parsing(self):
        h = t.InputHandler(hold_time=0.18)
        now = time.monotonic()
        h.buf = b"w"
        h._parse_posix(now)
        self.assertIn("w", h.active_controls())
        h.hold_until["w"] = time.monotonic() - 1
        self.assertNotIn("w", h.active_controls())

        # Arrow key CSI sequence emits menu event and flight hold.
        h.buf = b"\x1b[D"
        h._parse_posix(now)
        self.assertIn("left", h.events)
        self.assertIn("left", h.active_controls())

        # Kitty CSI u exact press and release.
        h2 = t.InputHandler(hold_time=0.18)
        h2.buf = b"\x1b[119;1u"
        h2._parse_posix(now)
        self.assertIn("w", h2.active_controls())
        h2.buf = b"\x1b[119;1:3u"
        h2._parse_posix(now)
        self.assertNotIn("w", h2.active_controls())

        # Ctrl-C in CSI u reports quit rather than toggling 'c'.
        h2.buf = b"\x1b[99;5u"
        h2._parse_posix(now)
        self.assertIn("quit", h2.events)

        # Lone ESC is emitted after grace period.
        h3 = t.InputHandler()
        h3.buf = b"\x1b"
        h3._parse_posix(now)
        self.assertEqual(h3.events, [])
        h3.esc_since = time.monotonic() - 1.0
        h3._parse_posix(time.monotonic())
        self.assertIn("escape", h3.events)

    def test_windows_polling_with_mocks(self):
        fake_msvcrt = types.ModuleType("msvcrt")
        chars = ["h", "q"]
        fake_msvcrt.kbhit = lambda: bool(chars)
        fake_msvcrt.getwch = lambda: chars.pop(0) if chars else ""

        class FakeUser32:
            @staticmethod
            def GetAsyncKeyState(vk):
                return 0x8000 if vk in (ord("W"), ord("D")) else 0

        fake_windll = types.SimpleNamespace(user32=FakeUser32())
        h = t.InputHandler()
        h.is_win = True
        with mock.patch.dict(sys.modules, {"msvcrt": fake_msvcrt}):
            with mock.patch.object(ctypes, "windll", fake_windll, create=True):
                h.poll(0)
                ev = h.drain_events()
        self.assertIn("w", h.active_controls())
        self.assertIn("d", h.active_controls())
        self.assertIn("h", ev)
        self.assertIn("q", ev)


if __name__ == "__main__":
    unittest.main(verbosity=2)
