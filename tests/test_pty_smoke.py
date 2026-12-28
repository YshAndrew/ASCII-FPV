"""Pseudo-terminal integration tests (POSIX only, skipped on Windows)."""

import os
import sys
import unittest

if os.name != "nt":
    import fcntl
    import pty
    import select
    import signal
    import struct
    import subprocess
    import termios
    import time

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "terminal_fpv.py")


@unittest.skipIf(os.name == "nt", "PTY test requires POSIX terminal")
class PTYSmokeTests(unittest.TestCase):
    @staticmethod
    def _pump(master, dur, out):
        end = time.time() + dur
        while time.time() < end:
            r, _, _ = select.select([master], [], [], max(0.0, min(0.05, end - time.time())))
            if r:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    return
                if not data:
                    return
                out.extend(data)

    def _wait_exit(self, proc, master, out, timeout=6.0):
        end = time.time() + timeout
        while time.time() < end:
            if proc.poll() is not None:
                self._pump(master, 0.15, out)
                return proc.returncode
            self._pump(master, 0.1, out)
        raise AssertionError("child process did not exit cleanly")

    def test_full_key_and_resize_session_restores_terminal(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 110, 0, 0))
        before = termios.tcgetattr(slave)
        after = None
        proc = subprocess.Popen(
            [sys.executable, SCRIPT, "--color", "mono"],
            stdin=slave, stdout=slave, stderr=slave,
            close_fds=True, start_new_session=True,
        )
        out = bytearray()
        try:
            self._pump(master, 0.7, out)
            seq = [
                (0.4, b"2"),       # start Gate Rush
                (0.3, b"zzzz"),    # throttle up
                (0.3, b"\x1b[C"),  # right arrow
                (0.3, b"p"),       # pause
                (0.3, b"o"),       # settings
                (0.2, b"m"),       # toggle novice/expert
                (0.3, b"\x1b"),    # lone Esc closes settings
                (0.2, b"p"),       # resume
            ]
            for delay, payload in seq:
                os.write(master, payload)
                self._pump(master, delay, out)

            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 26, 92, 0, 0))
            os.killpg(proc.pid, signal.SIGWINCH)
            self._pump(master, 0.5, out)
            os.write(master, b"q")
            rc = self._wait_exit(proc, master, out)
            after = termios.tcgetattr(slave)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            os.close(slave)
            os.close(master)

        text = bytes(out)
        self.assertEqual(rc, 0)
        self.assertNotIn(b"Traceback", text)
        self.assertIn(b"\x1b[?1049l", text)  # left alternate screen
        self.assertIn(b"\x1b[?25h", text)    # cursor restored
        self.assertIn(b"PAUSED", text)
        self.assertIn(b"FLIGHT SETUP", text)
        self.assertEqual(before, after)

    def test_termios_restored_exactly(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        before = termios.tcgetattr(slave)
        proc = subprocess.Popen(
            [sys.executable, SCRIPT],
            stdin=slave, stdout=slave, stderr=slave,
            close_fds=True, start_new_session=True,
        )
        out = bytearray()
        try:
            self._pump(master, 0.6, out)
            os.write(master, b"\x03")  # Ctrl-C in raw mode
            rc = self._wait_exit(proc, master, out)
            after = termios.tcgetattr(slave)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            os.close(slave)
            os.close(master)
        self.assertEqual(rc, 0)
        self.assertNotIn(b"Traceback", bytes(out))
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
