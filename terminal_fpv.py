#!/usr/bin/env python3
"""
ASCII FPV · CITY RUSH — Terminal Edition

A pure-standard-library terminal port of YshAndrew/ASCII-FPV (Index.html).
Renders a pseudo-3D procedural city into ASCII cells with a z-buffer and
ANSI colors. Runs on Windows Terminal / PowerShell / CMD (Win10+), Linux
and macOS without third-party packages.

Usage:
    python terminal_fpv.py
    python3 terminal_fpv.py
    python terminal_fpv.py --color truecolor
    python terminal_fpv.py --benchmark 3
    python terminal_fpv.py --dump-frame frame.txt
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import select
import shutil
import sys
import time
from pathlib import Path

DEG = math.pi / 180.0
BLOCK = 64
ROADW = 16
TILES = 24
NEAR = 0.45
VIEW = 620.0
FOGD = 420.0
LEVELS = 14

PITCH_RATE = 28.0
ROLL_RATE = 72.0
ACC = 9.0
LIMIT = 45.0
YAW_AT_LIMIT = 90.0
NOVICE_TURN = 115.0
NOVICE_BANK = 175.0

START = dict(x=ROADW * 0.5, y=48.0, z=-56.0, yaw=0.0, pitch=0.0, roll=0.0, spd=26.0)
CHARS = tuple(chr(i) for i in range(256))

# Material ramps (ASCII only, so every cell is guaranteed one column wide).
WALLRAMP = " .:-=+*###"
ROOFRAMP = " ...::;;;++"
WINLRAMP = " ..:=+*#%@@"
WINDRAMP = " ...:::;;;;"
ROADRAMP = " ..::----=="
WALKRAMP = " ...::::;;;"
MARKRAMP = " ..::====##"
GRASSRAMP = "  ...,,,,'''"[0:11]
LEAFRAMP = " .,:;o*&%@@"
TRUNKRAMP = " ..::||||##"


def clamp(v: float, a: float, b: float) -> float:
    return a if v < a else (b if v > b else v)


def mod(a: float, n: float) -> float:
    return a % n


def mulberry32(a: int):
    state = a & 0xFFFFFFFF

    def rnd() -> float:
        nonlocal state
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = state
        t = ((t ^ (t >> 15)) * (1 | t)) & 0xFFFFFFFF
        t = (t ^ (t + ((t ^ (t >> 7)) * (61 | t)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        # Match JS: t ^ (t >>> 14)
        t = (t ^ (t >> 14)) & 0xFFFFFFFF
        return t / 4294967296.0

    return rnd


def hash3(a: int, b: int, c: int) -> float:
    h = ((a ^ 0x9E3779B9) * 2246822519) & 0xFFFFFFFF
    h = ((h ^ b ^ 0x85EBCA6B) * 3266489917) & 0xFFFFFFFF
    h = ((h ^ c ^ 0x27D4EB2F) * 668265263) & 0xFFFFFFFF
    h ^= h >> 15
    return (h & 0xFFFFFFFF) / 4294967296.0


# Shared deterministic noise table for foliage/grass detail (fast lookup).
_NOISE = tuple(int(hash3(i, j, 91) * 255) for j in range(64) for i in range(64))


def rgb_to_256(r: int, g: int, b: int) -> int:
    """Quantize RGB to the xterm 256-color cube/grayscale ramp."""
    if abs(r - g) < 10 and abs(g - b) < 10:
        v = (r + g + b) // 3
        if v < 8:
            return 16
        if v > 238:
            return 231
        return 232 + (v - 8) // 10
    ri = 0 if r < 48 else (1 if r < 115 else (r - 35) // 40)
    gi = 0 if g < 48 else (1 if g < 115 else (g - 35) // 40)
    bi = 0 if b < 48 else (1 if b < 115 else (b - 35) // 40)
    return 16 + 36 * clamp(ri, 0, 5) + 6 * clamp(gi, 0, 5) + int(clamp(bi, 0, 5))


class Material:
    __slots__ = ("base_r", "base_g", "base_b", "ramp", "ambient", "codes", "luts", "hash_luts")

    def __init__(self, rgb, ramp: str, ambient: float = 0.26):
        self.base_r, self.base_g, self.base_b = rgb
        self.ramp = ramp
        self.ambient = ambient
        # Filled by Palette: codes[level] = packed (style << 8 | char)
        self.codes = []
        self.luts = []       # brightness -> default ramp character
        self.hash_luts = []  # brightness -> '#' edge character with matching shade


class Palette:
    """Precomputed material lookup tables and ANSI escape strings."""

    MODES = ("256", "truecolor", "mono")

    def __init__(self, mode: str = "256"):
        self.mode = mode
        self.style_esc = []
        self._build()

    def _esc(self, r: int, g: int, b: int) -> str:
        if self.mode == "mono":
            return "\x1b[40m"
        if self.mode == "truecolor":
            return f"\x1b[40m\x1b[38;2;{r};{g};{b}m"
        return f"\x1b[40m\x1b[38;5;{rgb_to_256(r, g, b)}m"

    def _build(self) -> None:
        self.materials = {
            "wall0": Material((150, 172, 208), WALLRAMP),
            "wall1": Material((200, 180, 156), WALLRAMP),
            "wall2": Material((138, 146, 160), WALLRAMP),
            "wall3": Material((118, 168, 182), WALLRAMP),
            "roof": Material((132, 106, 88), ROOFRAMP),
            "winl": Material((255, 214, 118), WINLRAMP),
            "wind": Material((46, 62, 96), WINDRAMP),
            "road": Material((78, 90, 116), ROADRAMP),
            "walk": Material((176, 176, 182), WALKRAMP),
            "mark": Material((238, 200, 84), MARKRAMP),
            "grass": Material((60, 94, 56), GRASSRAMP),
            "leaf": Material((88, 184, 92), LEAFRAMP),
            "trunk": Material((140, 100, 62), TRUNKRAMP),
        }
        self.walls = [self.materials[f"wall{i}"] for i in range(4)]
        self.style_esc.append("")  # 0 = default terminal fg
        for m in self.materials.values():
            m.codes = []
            for lv in range(LEVELS):
                t = lv / (LEVELS - 1)
                k = m.ambient + (1.0 - m.ambient) * t
                r = min(255, int(m.base_r * k))
                g = min(255, int(m.base_g * k))
                b = min(255, int(m.base_b * k))
                st = len(self.style_esc)
                self.style_esc.append(self._esc(r, g, b))
                ch = m.ramp[min(len(m.ramp) - 1, round(t * (len(m.ramp) - 1)))]
                m.codes.append((st << 8) | ord(ch))
            # LUTs cover brightness [0, 4) in 2048 steps.
            m.luts = [0] * 2048
            m.hash_luts = [0] * 2048
            for i in range(2048):
                lv = int((i / 512.0) * LEVELS)
                if lv < 0:
                    lv = 0
                elif lv >= LEVELS:
                    lv = LEVELS - 1
                code = m.codes[lv]
                m.luts[i] = code
                m.hash_luts[i] = (code & ~0xFF) | 35  # '#'

    def solid(self, r: int, g: int, b: int) -> int:
        st = len(self.style_esc)
        self.style_esc.append(self._esc(r, g, b))
        return st


# Material brightness LUT index: clamp b to [0, 3.996]
def _lut_idx(b: float) -> int:
    i = int(b * 512.0)
    return 0 if i < 0 else (2047 if i >= 2048 else i)


# ============================================================================
# World generation — direct port of Index.html
# ============================================================================


class World:
    def __init__(self):
        self.blocks = []
        self.gen_world()

    def gen_world(self) -> None:
        for bz in range(TILES):
            for bx in range(TILES):
                rnd = mulberry32(((bx * 73856093) ^ (bz * 19349663) ^ 0x5F3A71) & 0xFFFFFFFF)
                buildings = []
                trees = []
                dh = (math.sin(bx * 0.62 + 0.7) * math.cos(bz * 0.51 - 1.1) + 1) / 2
                i0 = ROADW + 5
                i1 = BLOCK - 3
                span = i1 - i0

                def hgt(big: bool) -> float:
                    h = 11 + (dh ** 1.7) * (155 if big else 96) * (0.55 + 0.9 * rnd())
                    if dh > 0.72 and rnd() > 0.72:
                        h *= 1.45
                    return min(h, 215.0)

                def push(x, z, w, d, h):
                    buildings.append((
                        x, z, w, d, h, int(rnd() * 4) & 3, int(rnd() * 1e9), 0.14 + rnd() * 0.42
                    ))

                if rnd() < 0.20:
                    w = span * (0.68 + 0.30 * rnd())
                    d = span * (0.68 + 0.30 * rnd())
                    push(i0 + (span - w) * rnd(), i0 + (span - d) * rnd(), w, d, hgt(True))
                else:
                    half = span / 2
                    for q in range(4):
                        qx = i0 + (q & 1) * half
                        qz = i0 + (q >> 1) * half
                        if rnd() < 0.20:
                            nt = 2 + int(rnd() * 4)
                            for _ in range(nt):
                                tx = qx + 2 + rnd() * (half - 4)
                                tz = qz + 2 + rnd() * (half - 4)
                                th = 7 + rnd() * 7.5
                                trees.append((tx, tz, th, th * (0.28 + 0.10 * rnd()), int(rnd() * 1e9)))
                            continue
                        bw = half * (0.52 + 0.42 * rnd())
                        bd = half * (0.52 + 0.42 * rnd())
                        push(qx + (half - 2 - bw) * rnd(), qz + (half - 2 - bd) * rnd(), bw, bd, hgt(False))

                line = ROADW - 1.4
                for t in range(7):
                    p = ROADW + 4 + t * 8.6
                    if p > BLOCK - 3:
                        break
                    if rnd() < 0.62:
                        tx = p + rnd() * 1.6
                        tz = line - rnd() * 1.2
                        th = 7 + rnd() * 7.5
                        trees.append((tx, tz, th, th * (0.28 + 0.10 * rnd()), int(rnd() * 1e9)))
                    if rnd() < 0.62:
                        tx = line - rnd() * 1.2
                        tz = p + rnd() * 1.6
                        th = 7 + rnd() * 7.5
                        trees.append((tx, tz, th, th * (0.28 + 0.10 * rnd()), int(rnd() * 1e9)))
                self.blocks.append((buildings, trees))

    def block_at(self, bx: int, bz: int):
        return self.blocks[mod(bz, TILES) * TILES + mod(bx, TILES)]


# ============================================================================
# Flight physics — direct port of Index.html
# ============================================================================


class Flight:
    def __init__(self, best: float = 0.0):
        self.best = best
        self.flight_mode = "novice"
        self.invert_pitch = False
        self.invert_roll = False
        self.hud_on = True
        self.collide_on = True
        self.respawn()

    def respawn(self) -> None:
        self.x = START["x"]
        self.y = START["y"]
        self.z = START["z"]
        self.yaw = START["yaw"]
        self.pitch = START["pitch"]
        self.roll = START["roll"]
        self.spd = START["spd"]
        self.target_spd = START["spd"]
        self.flown = 0.0
        self.crashed = 0
        self.update_basis()

    def update_basis(self) -> None:
        sy = math.sin(self.yaw * DEG)
        cy = math.cos(self.yaw * DEG)
        sp = math.sin(self.pitch * DEG)
        cp = math.cos(self.pitch * DEG)
        sr = math.sin(self.roll * DEG)
        cr = math.cos(self.roll * DEG)
        f0x, f0z = sy, cy
        r0x, r0z = cy, -sy
        self.fwX, self.fwY, self.fwZ = f0x * cp, sp, f0z * cp
        u1x, u1y, u1z = -f0x * sp, cp, -f0z * sp
        self.rtX = r0x * cr - u1x * sr
        self.rtY = -u1y * sr
        self.rtZ = r0z * cr - u1z * sr
        self.upX = u1x * cr + r0x * sr
        self.upY = u1y * cr
        self.upZ = u1z * cr + r0z * sr

    def physics(self, dt: float, keys, world: World) -> None:
        """Advance flight. keys is a set/dict-like container of active controls."""
        if self.crashed:
            return
        ip = -1.0 if self.invert_pitch else 1.0
        ir = -1.0 if self.invert_roll else 1.0
        k_left = ("a" in keys) or ("left" in keys)
        k_right = ("d" in keys) or ("right" in keys)
        k_up = ("w" in keys) or ("up" in keys)
        k_dn = ("s" in keys) or ("down" in keys)
        k_z = "z" in keys
        k_x = "x" in keys

        if self.flight_mode == "novice":
            if k_left and not k_right:
                self.yaw -= NOVICE_TURN * dt
                bank_t = -LIMIT if ir > 0 else LIMIT
            elif k_right and not k_left:
                self.yaw += NOVICE_TURN * dt
                bank_t = LIMIT if ir > 0 else -LIMIT
            else:
                # Terminal auto-coordination: release A/D to level wings.
                bank_t = 0.0
            rd = bank_t - self.roll
            rs = NOVICE_BANK * dt
            if rd > rs:
                self.roll += rs
            elif rd < -rs:
                self.roll -= rs
            else:
                self.roll = bank_t
        else:
            if k_left and not k_right:
                self.roll -= ROLL_RATE * dt * ir
            if k_right and not k_left:
                self.roll += ROLL_RATE * dt * ir
            self.roll = clamp(self.roll, -LIMIT, LIMIT)
            self.yaw = mod(self.yaw + (self.roll / LIMIT) * YAW_AT_LIMIT * dt, 360)

        if k_up and not k_dn:
            self.pitch -= PITCH_RATE * dt * ip
        if k_dn and not k_up:
            self.pitch += PITCH_RATE * dt * ip
        if "space" in keys:
            # One-key wing/level assist.
            ps = 95.0 * dt
            self.pitch = self.pitch + ps if self.pitch < 0 else max(0.0, self.pitch - ps)
            self.roll = self.roll + ps if self.roll < 0 else max(0.0, self.roll - ps)
        self.pitch = clamp(self.pitch, -LIMIT, LIMIT)
        self.yaw = mod(self.yaw, 360)

        if k_z:
            self.target_spd += ACC * dt
        if k_x:
            self.target_spd -= ACC * dt
        self.target_spd = clamp(self.target_spd, 10.0, 50.0)
        diff = self.target_spd - self.spd
        if diff > 0.3:
            self.spd += ACC * dt
        elif diff < -0.3:
            self.spd -= ACC * dt
        else:
            self.spd = self.target_spd
        self.spd = clamp(self.spd, 10.0, 50.0)

        self.update_basis()
        self.x += self.fwX * self.spd * dt
        self.y += self.fwY * self.spd * dt
        self.z += self.fwZ * self.spd * dt
        self.flown += self.spd * dt
        if self.flown > self.best:
            self.best = self.flown

        if self.y > 480.0:
            self.y = 480.0
            if self.pitch > 0:
                self.pitch = 0
        if self.collide_on:
            hit = self.collide(world)
            if hit:
                self.crashed = hit
        elif self.y < 1.2:
            self.y = 1.2
            if self.pitch < 0:
                self.pitch = 0

    def collide(self, world: World) -> int:
        if self.y < 1.2:
            return 1
        bx_a = math.floor(self.x / BLOCK)
        bz_a = math.floor(self.z / BLOCK)
        for j in range(-1, 2):
            for i in range(-1, 2):
                buildings, _ = world.block_at(bx_a + i, bz_a + j)
                ox = (bx_a + i) * BLOCK
                oz = (bz_a + j) * BLOCK
                for b in buildings:
                    bx, bz, bw, bd, bh = b[:5]
                    if (ox + bx - 1.1 < self.x < ox + bx + bw + 1.1 and
                            oz + bz - 1.1 < self.z < oz + bz + bd + 1.1 and
                            self.y < bh + 0.7):
                        return 2
        return 0


# ============================================================================
# Gate Rush — endless checkpoint route along road centerlines
# ============================================================================


class GateRush:
    """Generates reachable square neon gates along city avenues."""

    def __init__(self, seed: int = None):
        self.rng = random.Random(seed)
        # Lattice coordinates: world road center = 8 + 64 * lattice index.
        self.ix = 0
        self.iz = 0
        self.dir_x = 0
        self.dir_z = 1
        self.alt = 42.0
        self.gates = []
        self.next_id = 1
        self._seed_initial()

    def _seed_initial(self) -> None:
        # First 3 gates are straight ahead along the starting avenue (x=8, +z),
        # so the player can learn pitch/throttle before turns begin.
        for i, alt in enumerate((40.0, 36.0, 44.0)):
            self.gates.append({
                "id": self.next_id,
                "x": 8.0, "y": alt, "z": 72.0 + i * 128.0,
                "dx": 0.0, "dz": 1.0,
                "hw": 11.0, "hh": 11.0,
            })
            self.next_id += 1
            self.iz = (i + 1) * 2
        self.alt = 44.0
        self._extend(21)

    def _choose_dir(self):
        # Prefer straight, occasionally turn 90 deg; never reverse.
        r = self.rng.random()
        dx, dz = self.dir_x, self.dir_z
        if r < 0.48:
            nd = (dx, dz)
        elif r < 0.74:
            nd = (dz, -dx)  # right
        else:
            nd = (-dz, dx)  # left
        # Avoid running straight along the same axis forever after many turns:
        if self.gates and self.next_id > 6 and self.next_id % 7 == 0:
            nd = (dz, -dx) if self.rng.random() < 0.5 else (-dz, dx)
        self.dir_x, self.dir_z = nd

    def _extend(self, count: int) -> None:
        for _ in range(count):
            self._choose_dir()
            # Step 2 lattice blocks (128 m) per leg; midpoint sits mid-block on a road.
            nx = self.ix + self.dir_x * 2
            nz = self.iz + self.dir_z * 2
            mx = 8 + 64 * (self.ix + nx) * 0.5
            mz = 8 + 64 * (self.iz + nz) * 0.5
            self.alt = clamp(self.alt + self.rng.uniform(-18.0, 18.0), 24.0, 92.0)
            if self.next_id <= 3:
                self.alt = (40.0, 36.0, 44.0)[self.next_id - 1]
            self.gates.append({
                "id": self.next_id,
                "x": mx, "y": self.alt, "z": mz,
                "dx": float(self.dir_x), "dz": float(self.dir_z),
                "hw": 11.0, "hh": 11.0,
            })
            self.next_id += 1
            self.ix, self.iz = nx, nz

    def current(self):
        while len(self.gates) < 4:
            self._extend(8)
        # gates[0] is always the current target (pop on pass)
        return self.gates[0]

    def pop_current(self) -> None:
        self.gates.pop(0)
        if len(self.gates) < 12:
            self._extend(16)

    def peek(self, n: int):
        while len(self.gates) < n:
            self._extend(16)
        return self.gates[:n]


# ============================================================================
# ASCII Renderer — perspective-correct polygon rasterizer + z-buffer + HUD
# ============================================================================


class Renderer:
    CELL_ASPECT = 0.50  # cell width / cell height (typical terminal font)

    def __init__(self, cols: int, rows: int, palette: Palette, world: World, fov: float = 86.0):
        self.palette = palette
        self.world = world
        self.cols = 0
        self.rows = 0
        self.set_size(cols, rows)
        self.fovx = fov * DEG
        self.cx_f = self.cols * 0.5
        self.cy_f = self.rows * 0.5
        self.sx_s = (self.cols * 0.5) / math.tan(self.fovx * 0.5)
        self.sy_s = self.sx_s * self.CELL_ASPECT
        self.h_tan = (self.cols * 0.5) / self.sx_s * 1.15
        self.v_tan = (self.rows * 0.5) / self.sy_s * 1.15
        self.fps_val = 0
        self.hud_size_note = ""
        # Keep default style on a black background too.
        self.palette.style_esc[0] = "\x1b[40m" if self.palette.mode == "mono" else "\x1b[40m\x1b[38;5;255m"
        # Fixed HUD palette indices
        pal = self.palette
        self.C_HUD = pal.solid(70, 255, 158)
        self.C_HUD2 = pal.solid(24, 132, 82)
        self.C_WARN = pal.solid(255, 92, 68)
        self.C_WHT = pal.solid(214, 240, 255)
        self.C_AMB = pal.solid(255, 190, 70)
        self.C_CYAN = pal.solid(80, 220, 255)
        self.C_MAG = pal.solid(255, 110, 220)
        self.C_PANEL = pal.solid(40, 180, 110)
        self.face = {}

    def set_size(self, cols: int, rows: int) -> None:
        self.cols = max(20, int(cols))
        self.rows = max(10, int(rows))
        n = self.cols * self.rows
        self.chars = [0] * n  # packed (style << 8 | char)
        self.zbuf = [0.0] * n
        self.hud = [0] * n    # packed (style << 8 | char), 0 = transparent
        self.cx_f = self.cols * 0.5
        self.cy_f = self.rows * 0.5
        if hasattr(self, "fovx"):
            self.sx_s = (self.cols * 0.5) / math.tan(self.fovx * 0.5)
            self.sy_s = self.sx_s * self.CELL_ASPECT
            self.h_tan = (self.cols * 0.5) / self.sx_s * 1.15
            self.v_tan = (self.rows * 0.5) / self.sy_s * 1.15
        else:
            self.sx_s = (self.cols * 0.5) / math.tan(86 * DEG * 0.5)
            self.sy_s = self.sx_s * self.CELL_ASPECT
            self.h_tan = (self.cols * 0.5) / self.sx_s * 1.15
            self.v_tan = (self.rows * 0.5) / self.sy_s * 1.15

    def set_cam(self, x, y, z, yaw, pitch, roll) -> None:
        self.camX, self.camY, self.camZ = x, y, z
        self.yaw, self.pitch, self.roll = yaw, pitch, roll
        sy = math.sin(yaw * DEG)
        cy = math.cos(yaw * DEG)
        sp = math.sin(pitch * DEG)
        cp = math.cos(pitch * DEG)
        sr = math.sin(roll * DEG)
        cr = math.cos(roll * DEG)
        f0x, f0z = sy, cy
        r0x, r0z = cy, -sy
        self.fwX, self.fwY, self.fwZ = f0x * cp, sp, f0z * cp
        u1x, u1y, u1z = -f0x * sp, cp, -f0z * sp
        self.rtX = r0x * cr - u1x * sr
        self.rtY = -u1y * sr
        self.rtZ = r0z * cr - u1z * sr
        self.upX = u1x * cr + r0x * sr
        self.upY = u1y * cr
        self.upZ = u1z * cr + r0z * sr

    # ---------------------- Low-level drawing ----------------------

    def _pv(self, wx, wy, wz, u, v):
        dx, dy, dz = wx - self.camX, wy - self.camY, wz - self.camZ
        x = dx * self.rtX + dy * self.rtY + dz * self.rtZ
        y = dx * self.upX + dy * self.upY + dz * self.upZ
        z = dx * self.fwX + dy * self.fwY + dz * self.fwZ
        return (x, y, z, u, v)

    def draw_poly(self, pts) -> None:
        n = len(pts)
        cnt = 0
        need = any(p[2] < NEAR for p in pts)
        if need:
            src = []
            for i in range(n):
                a = pts[i]
                b = pts[(i + 1) % n]
                ia = a[2] >= NEAR
                ib = b[2] >= NEAR
                if ia:
                    src.append(a)
                    cnt += 1
                    if cnt >= 11:
                        break
                if ia != ib:
                    t = (NEAR - a[2]) / (b[2] - a[2])
                    src.append((
                        a[0] + (b[0] - a[0]) * t,
                        a[1] + (b[1] - a[1]) * t,
                        NEAR,
                        a[3] + (b[3] - a[3]) * t,
                        a[4] + (b[4] - a[4]) * t,
                    ))
                    cnt += 1
                    if cnt >= 11:
                        break
            if cnt < 3:
                return
        else:
            src = pts
            cnt = n

        sx_s, sy_s, cx_f, cy_f = self.sx_s, self.sy_s, self.cx_f, self.cy_f
        proj = []
        for a in src:
            iz = 1.0 / a[2]
            proj.append((cx_f + a[0] * iz * sx_s, cy_f - a[1] * iz * sy_s, iz, a[3] * iz, a[4] * iz))
        for i in range(1, cnt - 1):
            self.raster_tri(proj[0], proj[i], proj[i + 1])

    def raster_tri(self, A, B, C) -> None:
        ax, ay = A[0], A[1]
        minx = max(0, int(math.floor(min(ax, B[0], C[0]))))
        maxx = min(self.cols - 1, int(math.ceil(max(ax, B[0], C[0]))))
        miny = max(0, int(math.floor(min(ay, B[1], C[1]))))
        maxy = min(self.rows - 1, int(math.ceil(max(ay, B[1], C[1]))))
        if minx > maxx or miny > maxy:
            return
        area = (B[0] - ax) * (C[1] - ay) - (B[1] - ay) * (C[0] - ax)
        if -1e-9 < area < 1e-9:
            return

        # Gradients of perspective-correct linear quantities (iz, u*iz, v*iz).
        inv_area = 1.0 / area
        bx_a, by_a = B[0] - ax, B[1] - ay
        cx_a, cy_a = C[0] - ax, C[1] - ay
        # Solve using linear system in local offsets dx = px - ax, dy = py - ay:
        # q(dx,dy) = Aq + dq_dx*dx + dq_dy*dy
        denom = 1.0 / area
        def grad(qa, qb, qc):
            dq_b, dq_c = qb - qa, qc - qa
            dqx = (dq_b * cy_a - dq_c * by_a) * denom
            dqy = (dq_c * bx_a - dq_b * cx_a) * denom
            return qa, dqx, dqy

        iz0, diz_x, diz_y = grad(A[2], B[2], C[2])
        un0, dun_x, dun_y = grad(A[3], B[3], C[3])
        vn0, dvn_x, dvn_y = grad(A[4], B[4], C[4])

        # Barycentric w0, w1 for face shading UV if needed are implicit in un/vn.
        iz_base = iz0 - diz_x * ax - diz_y * ay
        un_base = un0 - dun_x * ax - dun_y * ay
        vn_base = vn0 - dvn_x * ax - dvn_y * ay

        f = self.face
        kind = f["kind"]
        lut = f["mat"].luts
        chars_mat = f["mat"].codes
        hash_lut = f["mat"].hash_luts
        winl_codes = f["winl"].codes if kind == 0 else None
        wind_codes = f["wind"].codes if kind == 0 else None
        seed = f["seed"]
        lit = f["lit"]
        u_max, v_max = f["uMax"], f["vMax"]
        light = f["light"]
        sx_s = self.sx_s
        zbuf = self.zbuf
        chars = self.chars
        cols = self.cols
        h3 = hash3

        px_start = minx + 0.5
        for y in range(miny, maxy + 1):
            py = y + 0.5
            dy_py = py  # absolute screen coordinate for linear eq
            iz_row = iz_base + diz_x * px_start + diz_y * dy_py
            un_row = un_base + dun_x * px_start + dun_y * dy_py
            vn_row = vn_base + dvn_x * px_start + dvn_y * dy_py
            row_off = y * cols
            iz = iz_row
            un = un_row
            vn = vn_row
            # Precompute row bounds in local loop variables
            for x in range(minx, maxx + 1):
                idx = row_off + x
                zi = zbuf[idx]
                if iz > zi:
                    depth = 1.0 / iz
                    fg = math.exp(-depth / FOGD)
                    u = un / iz
                    v = vn / iz
                    if kind == 0:
                        b = light * fg
                        ppc = depth / sx_s
                        ew = 2.4 if 0.5 + 0.55 * ppc > 2.4 else 0.5 + 0.55 * ppc
                        if u < ew or u > u_max - ew or v > v_max - ew:
                            code = hash_lut[_lut_idx(b * 1.55 + 0.10)]
                        elif 4.4 < v < v_max - 2.0 and ppc < 2.6:
                            wu = u - int(u / 4.6) * 4.6 if u >= 0 else u % 4.6
                            wv = v - int(v / 3.7) * 3.7
                            if 1.15 < wu < 3.45 and 0.95 < wv < 2.7:
                                ui_w = int(math.floor(u / 4.6))
                                vi_w = int(math.floor(v / 3.7))
                                if h3(seed, ui_w, vi_w) < lit:
                                    lv = int(fg * 1.05 * 14)
                                    code = winl_codes[13 if lv > 13 else lv]
                                else:
                                    lv = int(fg * 0.5 * 14)
                                    code = wind_codes[13 if lv > 13 else (0 if lv < 0 else lv)]
                            else:
                                code = lut[_lut_idx(b)]
                        else:
                            code = lut[_lut_idx(b)]
                    else:
                        rb = light * fg
                        pw = 3.6 if 0.9 + 0.8 * (depth / sx_s) > 3.6 else 0.9 + 0.8 * (depth / sx_s)
                        if u < pw or u > u_max - pw or v < pw or v > v_max - pw:
                            code = hash_lut[_lut_idx(rb * 1.3 + 0.08)]
                        else:
                            n = hash3(seed ^ 0x77, int(u * 0.5), int(v * 0.5))
                            if n > 0.9:
                                code = chars_mat[12]
                            else:
                                code = lut[_lut_idx(rb * (0.78 + 0.3 * n))]
                    chars[idx] = code
                    zbuf[idx] = iz
                iz += diz_x
                un += dun_x
                vn += dvn_x

    def draw_ground(self) -> None:
        if self.camY <= 0.05:
            return
        cols, rows = self.cols, self.rows
        sx_s, sy_s, cx_f, cy_f = self.sx_s, self.sy_s, self.cx_f, self.cy_f
        rtX, rtY, rtZ = self.rtX, self.rtY, self.rtZ
        upX, upY, upZ = self.upX, self.upY, self.upZ
        fwX, fwY, fwZ = self.fwX, self.fwY, self.fwZ
        camX, camY, camZ = self.camX, self.camY, self.camZ
        zbuf, chars = self.zbuf, self.chars
        pal = self.palette
        walk_lut = pal.materials["walk"].luts
        road_lut = pal.materials["road"].luts
        mark_lut = pal.materials["mark"].luts
        grass_lut = pal.materials["grass"].luts
        noise = _NOISE
        sqrt = math.sqrt
        exp = math.exp

        for y in range(rows):
            b = (cy_f - (y + 0.5)) / sy_s
            dy_r = b * upY
            by_x, by_z = b * upX, b * upZ
            row = y * cols
            for x in range(cols):
                a = ((x + 0.5) - cx_f) / sx_s
                d_y = a * rtY + dy_r + fwY
                if d_y > -1e-4:
                    continue
                t = camY / -d_y
                if t < NEAR or t > VIEW:
                    continue
                wx = camX + t * (a * rtX + by_x + fwX)
                wz = camZ + t * (a * rtZ + by_z + fwZ)
                dist = t * sqrt(a * a + b * b + 1)
                fg = exp(-dist / FOGD)
                mx = wx % BLOCK
                mz = wz % BLOCK
                r_x = mx < ROADW
                r_z = mz < ROADW
                if r_x or r_z:
                    sw = 1.7 + 0.55 * (dist / sx_s)
                    if sw > 3.4:
                        sw = 3.4
                    e_x = (mx if mx < ROADW - mx else ROADW - mx) if r_x else 99.0
                    e_z = (mz if mz < ROADW - mz else ROADW - mz) if r_z else 99.0
                    if (e_x if e_x < e_z else e_z) < sw:
                        code = walk_lut[int(fg * 487) if fg * 487 < 2048 else 2047]
                    elif dist < 175 and ((r_x and not r_z and abs(mx - 8.0) < 0.6 and (wz % 9.0) < 4.5) or
                                         (r_z and not r_x and abs(mz - 8.0) < 0.6 and (wx % 9.0) < 4.5)):
                        code = mark_lut[int(fg * 563) if fg * 563 < 2048 else 2047]
                    else:
                        idx = int(fg * 450)
                        code = road_lut[idx if idx < 2048 else 2047]
                else:
                    det = 1.0 if dist < 110 else (0.0 if dist > 280 else 1.0 - (dist - 110) / 170)
                    gs = 0.55 / (1.0 + dist / 220)
                    n0 = noise[(int(wz * gs) & 63) * 64 + (int(wx * gs) & 63)] * (1.0 / 255.0)
                    if n0 < 0.40:
                        code = grass_lut[0]
                    else:
                        nn = 0.5 + (n0 - 0.5) * det
                        bi = int(fg * (0.45 + 0.6 * nn) * 512)
                        code = grass_lut[bi if bi < 2048 else 2047]
                chars[row + x] = code
                zbuf[row + x] = 1.0 / t

    def quad_wall(self, xa, za, xb, zb, h, mat, b, light) -> None:
        length = math.sqrt((xb - xa) ** 2 + (zb - za) ** 2)
        self.face = {
            "kind": 0, "mat": mat, "winl": self.palette.materials["winl"],
            "wind": self.palette.materials["wind"], "light": light,
            "uMax": length, "vMax": h, "seed": b[6], "lit": b[7],
        }
        self.draw_poly([
            self._pv(xa, 0, za, 0, 0),
            self._pv(xb, 0, zb, length, 0),
            self._pv(xb, h, zb, length, h),
            self._pv(xa, h, za, 0, h),
        ])

    def draw_building(self, b, ox, oz) -> None:
        x0, z0, w, d, h = ox + b[0], oz + b[1], b[2], b[3], b[4]
        x1, z1 = x0 + w, z0 + d
        mat = self.palette.walls[b[5]]
        if self.camX > x1:
            self.quad_wall(x1, z0, x1, z1, h, mat, b, 0.88)
        if self.camX < x0:
            self.quad_wall(x0, z1, x0, z0, h, mat, b, 0.50)
        if self.camZ > z1:
            self.quad_wall(x1, z1, x0, z1, h, mat, b, 0.45)
        if self.camZ < z0:
            self.quad_wall(x0, z0, x1, z0, h, mat, b, 0.72)
        if self.camY > h:
            self.face = {
                "kind": 1, "mat": self.palette.materials["roof"], "light": 1.0,
                "uMax": w, "vMax": d, "seed": b[6], "lit": b[7],
            }
            self.draw_poly([
                self._pv(x0, h, z0, 0, 0),
                self._pv(x1, h, z0, w, 0),
                self._pv(x1, h, z1, w, d),
                self._pv(x0, h, z1, 0, d),
            ])

    def draw_tree(self, t, ox, oz) -> None:
        wx, wz = ox + t[0], oz + t[1]
        th, tr, seed = t[2], t[3], t[4]
        fyc = th * 0.70
        dx, dy, dz = wx - self.camX, fyc - self.camY, wz - self.camZ
        zc = dx * self.fwX + dy * self.fwY + dz * self.fwZ
        if zc < NEAR + tr:
            return
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        if dist > 230:
            return
        xc = dx * self.rtX + dy * self.rtY + dz * self.rtZ
        yc = dx * self.upX + dy * self.upY + dz * self.upZ
        px, py = self.cx_f + xc / zc * self.sx_s, self.cy_f - yc / zc * self.sy_s
        rpx, rpy = self.sx_s * tr / zc, self.sy_s * tr / zc
        if px < -rpx - 2 or px > self.cols + rpx + 2 or py < -rpy - 2 or py > self.rows + rpy + 2:
            return
        fg = math.exp(-dist / FOGD)
        ex = 0.5 if rpx < 0.5 else rpx
        ey = 0.5 if rpy < 0.5 else rpy
        x0 = max(0, int(math.floor(px - ex)))
        x1 = min(self.cols - 1, int(math.ceil(px + ex)))
        y0 = max(0, int(math.floor(py - ey)))
        y1 = min(self.rows - 1, int(math.ceil(py + ey)))
        leaf_codes = self.palette.materials["leaf"].codes
        zbuf, chars, cols = self.zbuf, self.chars, self.cols
        s_off = seed & 63
        for y in range(y0, y1 + 1):
            ny = (y + 0.5 - py) / ey
            for x in range(x0, x1 + 1):
                nx = (x + 0.5 - px) / ex
                q = nx * nx + ny * ny
                if q > 1.0:
                    continue
                zz = zc - tr * math.sqrt(1.0 - q) * 0.9
                iz = 1.0 / zz
                idx = y * cols + x
                if iz <= zbuf[idx]:
                    continue
                nse = _NOISE[((int(ny * 7 + 16) & 63) * 64) + ((int(nx * 7 + 16) + s_off) & 63)] * (1.0 / 255.0)
                b_val = fg * (0.55 + 0.45 * (1 - q)) * (0.72 + 0.5 * nse)
                lv = int(b_val * LEVELS)
                if lv >= LEVELS:
                    lv = LEVELS - 1
                chars[idx] = leaf_codes[lv]
                zbuf[idx] = iz
        if rpx > 0.9:
            self.draw_line3d(wx, 0, wz, wx, th * 0.62, wz, 124, self.palette.materials["trunk"], 0.95)

    def draw_city(self) -> None:
        range_ = VIEW + 40
        bx0 = math.floor((self.camX - range_) / BLOCK)
        bx1 = math.floor((self.camX + range_) / BLOCK)
        bz0 = math.floor((self.camZ - range_) / BLOCK)
        bz1 = math.floor((self.camZ + range_) / BLOCK)
        camX, camY, camZ = self.camX, self.camY, self.camZ
        fwX, fwY, fwZ = self.fwX, self.fwY, self.fwZ
        visible = []
        for bz in range(bz0, bz1 + 1):
            oz = bz * BLOCK
            for bx in range(bx0, bx1 + 1):
                ox = bx * BLOCK
                dx = ox + BLOCK * 0.5 - camX
                dz = oz + BLOCK * 0.5 - camZ
                if dx * dx + dz * dz > (range_ + 50) ** 2:
                    continue
                dy = 45 - camY
                if dx * fwX + dy * fwY + dz * fwZ < -95:
                    continue
                blk = self.world.block_at(bx, bz)
                for b in blk[0]:
                    # Frustum and range cull per building before drawing.
                    bdx = ox + b[0] + b[2] * 0.5 - camX
                    bdy = b[4] * 0.5 - camY
                    bdz = oz + b[1] + b[3] * 0.5 - camZ
                    rad = 0.5 * math.sqrt(b[2] ** 2 + b[3] ** 2 + b[4] ** 2)
                    zc = bdx * fwX + bdy * fwY + bdz * fwZ
                    if zc < -rad:
                        continue
                    d2 = bdx * bdx + bdy * bdy + bdz * bdz
                    if d2 > (VIEW + rad) ** 2:
                        continue
                    lim = zc if zc > 1 else 1
                    if abs(bdx * self.rtX + bdy * self.rtY + bdz * self.rtZ) - rad > lim * self.h_tan:
                        continue
                    if abs(bdx * self.upX + bdy * self.upY + bdz * self.upZ) - rad > lim * self.v_tan:
                        continue
                    visible.append((d2, b, ox, oz))
        # Front-to-back reduces overdraw shading cost and speeds z-buffer rejects.
        visible.sort(key=lambda item: item[0])
        for _, b, ox, oz in visible:
            self.draw_building(b, ox, oz)
        if self.camY < 260:
            trange2 = 230 * 230
            for bz in range(bz0, bz1 + 1):
                oz = bz * BLOCK
                for bx in range(bx0, bx1 + 1):
                    ox = bx * BLOCK
                    trees = self.world.block_at(bx, bz)[1]
                    for t in trees:
                        wx, wz = ox + t[0], oz + t[1]
                        ddx, ddz = wx - camX, wz - camZ
                        if ddx * ddx + ddz * ddz < trange2:
                            self.draw_tree(t, ox, oz)

    def draw_line3d(self, ax, ay, az, bx, by, bz, ch, mat, bright, fixed_style=None) -> None:
        x0, y0, z0 = ax - self.camX, ay - self.camY, az - self.camZ
        X0 = x0 * self.rtX + y0 * self.rtY + z0 * self.rtZ
        Y0 = x0 * self.upX + y0 * self.upY + z0 * self.upZ
        Z0 = x0 * self.fwX + y0 * self.fwY + z0 * self.fwZ
        x1, y1, z1 = bx - self.camX, by - self.camY, bz - self.camZ
        X1 = x1 * self.rtX + y1 * self.rtY + z1 * self.rtZ
        Y1 = x1 * self.upX + y1 * self.upY + z1 * self.upZ
        Z1 = x1 * self.fwX + y1 * self.fwY + z1 * self.fwZ
        if Z0 < NEAR and Z1 < NEAR:
            return
        if Z0 < NEAR:
            t = (NEAR - Z0) / (Z1 - Z0)
            X0 += (X1 - X0) * t
            Y0 += (Y1 - Y0) * t
            Z0 = NEAR
        elif Z1 < NEAR:
            t = (NEAR - Z1) / (Z0 - Z1)
            X1 += (X0 - X1) * t
            Y1 += (Y0 - Y1) * t
            Z1 = NEAR
        p0x, p0y, i0 = self.cx_f + X0 / Z0 * self.sx_s, self.cy_f - Y0 / Z0 * self.sy_s, 1 / Z0
        p1x, p1y, i1 = self.cx_f + X1 / Z1 * self.sx_s, self.cy_f - Y1 / Z1 * self.sy_s, 1 / Z1
        n = math.ceil(max(abs(p1x - p0x), abs(p1y - p0y)))
        if n < 1:
            n = 1
        if n > 400:
            return
        code_ch = ord(ch) if isinstance(ch, str) else ch
        codes = mat.codes if mat is not None else None
        cols, zbuf, chars = self.cols, self.zbuf, self.chars
        for kk in range(n + 1):
            tt = kk / n
            px = p0x + (p1x - p0x) * tt
            py = p0y + (p1y - p0y) * tt
            iz = i0 + (i1 - i0) * tt
            xi, yi = int(px), int(py)
            if xi < 0 or yi < 0 or xi >= cols or yi >= self.rows:
                continue
            idx = yi * cols + xi
            if iz <= zbuf[idx]:
                continue
            if fixed_style is not None:
                code = (fixed_style << 8) | code_ch
            else:
                bval = bright * math.exp(-(1.0 / iz) / FOGD)
                lv = int(bval * LEVELS)
                lv = 0 if lv < 0 else (LEVELS - 1 if lv >= LEVELS else lv)
                code = codes[lv]
            chars[idx] = code
            zbuf[idx] = iz

    # ---------------------- HUD helpers ----------------------

    def hud_ch(self, x, y, ch, st) -> None:
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < self.cols and 0 <= yi < self.rows:
            c = ord(ch) if isinstance(ch, str) else ch
            self.hud[yi * self.cols + xi] = (st << 8) | c

    def hud_str(self, x, y, s, st, clear_spaces=True) -> None:
        x = int(x)
        y = int(y)
        for i, ch in enumerate(s):
            if ch != " " or clear_spaces:
                self.hud_ch(x + i, y, ch, st)

    def hud_row(self, y, ch, st) -> None:
        if 0 <= y < self.rows:
            row = y * self.cols
            code = (st << 8) | (ord(ch) if isinstance(ch, str) else ch)
            for i in range(self.cols):
                self.hud[row + i] = code

    def hud_box(self, x, y, w, h, st=None, fill=True) -> None:
        st = self.C_PANEL if st is None else st
        for j in range(h + 1):
            for i in range(w + 1):
                ch = " "
                if (j == 0 or j == h) and (i == 0 or i == w):
                    ch = "+"
                elif j == 0 or j == h:
                    ch = "-"
                elif i == 0 or i == w:
                    ch = "|"
                elif fill:
                    # Dark filled panel: use spaces with default black bg on HUD layer.
                    ch = " "
                if ch != " " or (fill and 0 < i < w and 0 < j < h):
                    # For interior fill, store a special negative marker so compositor clears cell.
                    if ch == " " and fill:
                        xi, yi = int(x + i), int(y + j)
                        if 0 <= xi < self.cols and 0 <= yi < self.rows:
                            self.hud[yi * self.cols + xi] = -1
                    else:
                        self.hud_ch(x + i, y + j, ch, st)

    def ladder_pt(self, az_deg, el_deg):
        ca, sa = math.cos(az_deg * DEG), math.sin(az_deg * DEG)
        ce, se = math.cos(el_deg * DEG), math.sin(el_deg * DEG)
        dx, dy, dz = sa * ce, se, ca * ce
        z = dx * self.fwX + dy * self.fwY + dz * self.fwZ
        if z < 0.08:
            return None
        return (self.cx_f + (dx * self.rtX + dy * self.rtY + dz * self.rtZ) / z * self.sx_s,
                self.cy_f - (dx * self.upX + dy * self.upY + dz * self.upZ) / z * self.sy_s)

    def draw_horizon(self) -> None:
        ux, uy, uz = self.rtY, self.upY, self.fwY
        cols, rows, cx_f, cy_f, sx_s, sy_s = self.cols, self.rows, self.cx_f, self.cy_f, self.sx_s, self.sy_s
        if abs(uy) >= abs(ux) * 0.55 and abs(uy) > 1e-6:
            for i in range(cols):
                a = (i + 0.5 - cx_f) / sx_s
                bb = -(uz + a * ux) / uy
                py = round(cy_f - bb * sy_s - 0.5)
                if abs(i - cx_f) >= 4.5:
                    self.hud_ch(i, py, "-", self.C_HUD2)
        elif abs(ux) > 1e-6:
            for i in range(rows):
                b2 = (cy_f - (i + 0.5)) / sy_s
                aa = -(uz + b2 * uy) / ux
                pxx = round(cx_f + aa * sx_s - 0.5)
                if abs(i - cy_f) >= 2.5:
                    self.hud_ch(pxx, i, "|", self.C_HUD2)

    def draw_ladder(self) -> None:
        for k in range(-40, 41, 10):
            if k == 0:
                continue
            for s in (-1, 1):
                p0 = self.ladder_pt(self.yaw + s * 4.5, k)
                p1 = self.ladder_pt(self.yaw + s * 14, k)
                if p0 is None or p1 is None:
                    continue
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                n = math.ceil(max(abs(dx), abs(dy)))
                if n < 1 or n > 120:
                    continue
                for i in range(n + 1):
                    if k < 0 and (i & 1):
                        continue
                    t = i / n
                    py = p0[1] + dy * t
                    if 3 <= py <= self.rows - 4:
                        self.hud_ch(p0[0] + dx * t, py, "-" if k > 0 else ".", self.C_HUD2)
                if 4 <= p1[1] <= self.rows - 8:
                    lb = f"{abs(k):02d}"
                    self.hud_str(int(p1[0] + (1 if s > 0 else -3)), int(p1[1]), lb, self.C_HUD2)

    def draw_gates(self, rush: GateRush) -> None:
        gates = rush.peek(3)
        pal_styles = [(self.C_AMB, "@"), (self.C_CYAN, "+"), (self.C_HUD2, ".")]
        for gi, g in enumerate(gates):
            st, ch = pal_styles[gi]
            mat = None if gi == 0 else self.palette.materials["winl"]
            # Gate lies in plane perpendicular to horizontal forward (dx, dz).
            nx, nz = g["dx"], g["dz"]
            rx, rz = nz, -nx  # right vector
            cx, cy, cz = g["x"], g["y"], g["z"]
            hw, hh = g["hw"], g["hh"]
            # Octagonal neon ring (8 segments).
            corners = [
                (-0.55, 1.0), (0.55, 1.0), (1.0, 0.55), (1.0, -0.55),
                (0.55, -1.0), (-0.55, -1.0), (-1.0, -0.55), (-1.0, 0.55),
            ]
            pts = [(cx + rx * ux * hw, cy + uy * hh, cz + rz * ux * hw) for ux, uy in corners]
            for k in range(8):
                a, b = pts[k], pts[(k + 1) % 8]
                self.draw_line3d(a[0], a[1], a[2], b[0], b[1], b[2], ch, mat, 1.0 if gi == 0 else 0.65, st)
            # Corner ticks extending outward for high visibility
            if gi == 0:
                for ux, uy in ((-1, 1), (1, 1), (-1, -1), (1, -1)):
                    px, py, pz = cx + rx * ux * (hw + 3), cy + uy * (hh + 3), cz + rz * ux * (hw + 3)
                    self.draw_line3d(px, py, pz, cx + rx * ux * hw, cy + uy * hh, cz + rz * ux * hw,
                                     "@", None, 1.0, self.C_AMB)

    def draw_target_marker(self, rush: GateRush) -> None:
        g = rush.current()
        dx, dy, dz = g["x"] - self.camX, g["y"] - self.camY, g["z"] - self.camZ
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        zc = dx * self.fwX + dy * self.fwY + dz * self.fwZ
        xc = dx * self.rtX + dy * self.rtY + dz * self.rtZ
        yc = dx * self.upX + dy * self.upY + dz * self.upZ
        cx, cy = self.cx_f - 0.5, self.cy_f - 0.5
        if zc > 1.0:
            px = cx + xc / zc * self.sx_s
            py = cy - yc / zc * self.sy_s
            if 4 < px < self.cols - 5 and 4 < py < self.rows - 8:
                # Subtle range tag above the gate without obscuring its opening.
                label = f"-- {int(dist)}m --"
                self.hud_str(px - len(label) // 2, py - 7, label, self.C_AMB)
                return
        # Off-screen or behind: directional bearing arrow along screen edge.
        angle = math.atan2(xc, zc)  # signed bearing left/right
        if zc < 0:
            angle = math.pi if angle >= 0 else -math.pi
        px = cx + math.sin(angle) * (self.cols * 0.40)
        py = cy - 4 - math.sin(math.atan2(dy, math.hypot(dx, dz))) * (self.rows * 0.22)
        px = max(3, min(self.cols - 6, px))
        py = max(4, min(self.rows - 6, py))
        arrow = ">" if px > cx + 4 else ("<" if px < cx - 4 else "^")
        self.hud_str(px - 2, py, f"[{arrow}]", self.C_AMB, True)
        self.hud_str(px - 3, py + 1, f"{int(dist)}m", self.C_AMB)

    def draw_hud(self, flight: Flight, game_mode: str, rush, time_left: float,
                 score: int, combo: int, notice: str, notice_style: int, paused: bool) -> None:
        cols, rows = self.cols, self.rows
        cx, cy = int(round(self.cx_f - 0.5)), int(round(self.cy_f - 0.5))
        hdg = int(mod(flight.yaw, 360)) % 360
        self.draw_horizon()
        if rows >= 24:
            self.draw_ladder()
        self.hud_str(cx - 10, cy, "-----", self.C_HUD)
        self.hud_str(cx + 6, cy, "-----", self.C_HUD)
        self.hud_str(cx - 2, cy, "[+]", self.C_HUD)

        half = min(38, cols >> 2)
        a0 = math.ceil((hdg - half * 2) / 10) * 10
        for a in range(a0, hdg + half * 2 + 1, 10):
            xx = cx + round((a - hdg) / 2)
            av = int(mod(a, 360)) % 360
            self.hud_ch(xx, 0, "|" if av % 30 == 0 else "'", self.C_HUD2)
            if av % 30 == 0:
                lab = {0: " N ", 90: " E ", 180: " S ", 270: " W "}.get(av, f"{av:03d}")
                self.hud_str(xx - 1, 1, lab, self.C_HUD2)
        self.hud_str(cx - 2, 2, f"[{hdg:03d}]", self.C_WHT, True)

        tx = 9
        rows_half = min(10, rows >> 2)
        self.hud_str(tx - 5, cy - rows_half - 2, "SPD", self.C_HUD2)
        for v in range(int(math.ceil((flight.spd - rows_half * 2) / 5) * 5), int(flight.spd + rows_half * 2) + 1, 5):
            if v < 0:
                continue
            vy = cy - round((v - flight.spd) / 2)
            if vy < 3 or vy > rows - 5:
                continue
            if v % 10 == 0:
                self.hud_str(tx - 1, vy, "--", self.C_HUD2)
                self.hud_str(tx - 5, vy, f"{v:3d}", self.C_HUD2)
            else:
                self.hud_ch(tx, vy, "-", self.C_HUD2)
        self.hud_str(tx - 5, cy, f"[{round(flight.spd):3d}]", self.C_WHT, True)

        ax = cols - 10
        self.hud_str(ax + 2, cy - rows_half - 2, "ALT", self.C_HUD2)
        alt = flight.y
        for h in range(int(math.ceil((alt - rows_half * 5) / 10) * 10), int(alt + rows_half * 5) + 1, 10):
            if h < 0:
                continue
            hy = cy - round((h - alt) / 5)
            if hy < 3 or hy > rows - 5:
                continue
            if h % 20 == 0:
                self.hud_str(ax - 1, hy, "--", self.C_HUD2)
                self.hud_str(ax + 2, hy, f"{h:3d}", self.C_HUD2)
            else:
                self.hud_ch(ax, hy, "-", self.C_HUD2)
        self.hud_str(ax + 1, cy, f"[{round(alt):3d}]", self.C_WHT, True)

        by = rows - 6
        if by > 4:
            sc = min(18, cols >> 3)
            for tick in (-45, -30, -15, 0, 15, 30, 45):
                self.hud_ch(cx + round(tick / 45 * sc), by, "+" if tick == 0 else "'", self.C_HUD2)
            self.hud_ch(cx + round(flight.roll / 45 * sc), by - 1, "\\" if flight.roll < 0 else ("v" if abs(flight.roll) > 10 else "^"),
                        self.C_AMB if abs(flight.roll) > 44 else self.C_HUD)

        self.hud_row(0, " ", self.C_HUD2)
        self.hud_row(1, " ", self.C_HUD2)
        self.hud_row(2, " ", self.C_HUD2)
        self.hud_row(rows - 3, "-", self.C_HUD2)
        self.hud_row(rows - 2, " ", self.C_HUD)
        self.hud_row(rows - 1, " ", self.C_HUD2)
        line = (f"SPD {flight.spd:4.1f} M/S   ALT {round(alt):3d} M   HDG {hdg:03d}   BNK {round(flight.roll):+03d}   "
                f"PIT {round(flight.pitch):+03d}   VS {round(flight.spd * math.sin(flight.pitch * DEG)):+03d} M/S   "
                f"DIST {flight.flown / 1000:.2f} KM   BEST {flight.best / 1000:.2f} KM")
        self.hud_str(1, rows - 2, line[:max(0, cols - 2)], self.C_HUD)

        if game_mode == "gate" and rush is not None:
            g = rush.current()
            info = (f"GATE RUSH  GATE {g['id']:03d}  TIME {max(0.0, time_left):04.1f}s  "
                    f"SCORE {score}  COMBO x{combo}")
            self.hud_row(3, " ", self.C_HUD2)
            self.hud_str(cx - len(info) // 2, 3, info[:cols - 2], self.C_AMB if time_left < 10 else self.C_HUD)
            hint = ("W/S PITCH  A/D " + ("TURN" if flight.flight_mode == "novice" else "ROLL") +
                    "  Z/X THR  SPACE LVL  T SKIP(-5s)  R RESTART  P PAUSE  Q QUIT")
            self.hud_str(1, rows - 1, hint[:cols - 2], self.C_HUD2)
            if not flight.crashed and not paused:
                self.draw_target_marker(rush)
        else:
            mode_name = "EXPERT" if flight.flight_mode == "expert" else "NOVICE"
            turn_label = "TURN" if mode_name == "NOVICE" else "ROLL"
            hint = (f"{mode_name}  W/S PITCH  A/D {turn_label}   "
                    f"Z/X THROTTLE  SPACE LEVEL  R RESET  H HUD  C CRASH:{'ON' if flight.collide_on else 'OFF'}  P PAUSE  Q QUIT")
            self.hud_str(1, rows - 1, hint[:cols - 2], self.C_HUD2)

        tag = f"{cols}x{rows} CHARS  {self.fps_val:3d} FPS"
        if cols - 2 - len(tag) > 70:
            self.hud_str(cols - 2 - len(tag), rows - 3, tag, self.C_HUD2)

        if abs(flight.roll) > 44.5:
            self.hud_str(cx - 4, cy - 3, "BANK LIM", self.C_AMB)
        if abs(flight.pitch) > 44.5:
            self.hud_str(cx - 5, cy + 3, "PITCH LIM", self.C_AMB)
        if alt < 25 and not flight.crashed:
            self.hud_str(cx - 4, cy + 5, "LOW ALT", self.C_WARN)
        if notice:
            self.hud_str(cx - len(notice) // 2, cy - 6, notice, notice_style)

    def draw_crash(self, flight: Flight, game_mode: str, score: int, gates_passed: int, timeout: bool = False) -> None:
        cx, cy = int(round(self.cx_f - 0.5)), int(round(self.cy_f - 0.5))
        w, h = 36, 8
        x, y = max(1, cx - (w >> 1)), max(1, cy - (h >> 1))
        self.hud_box(x, y, w, h, self.C_WARN, True)
        if timeout:
            self.hud_str(x + 10, y + 1, "* OUT OF TIME *", self.C_WARN)
        else:
            self.hud_str(x + 10, y + 1, "* CRASHED *", self.C_WARN)
        if game_mode == "gate":
            self.hud_str(x + 3, y + 3, f"SCORE {score}   GATES {gates_passed}", self.C_WHT)
        else:
            self.hud_str(x + 3, y + 3, f"DIST {(flight.flown / 1000):.2f} KM", self.C_WHT)
        self.hud_str(x + 3, y + 4, f"BEST {(flight.best / 1000):.2f} KM", self.C_WHT)
        self.hud_str(x + 3, y + 6, "R / ENTER RESTART   TAB MENU", self.C_AMB)

    # ---------------------- Overlays & compositing ----------------------

    def draw_panel_text(self, lines, title: str = "", width: int = 0) -> None:
        max_line = max((len(s) for s in lines), default=0)
        w = max(max_line + 4, len(title) + 8, width)
        w = min(w, self.cols - 2)
        h = len(lines) + (3 if title else 1) + 1
        if h > self.rows - 2:
            h = max(5, self.rows - 2)
        x = max(0, (self.cols - w) // 2)
        y = max(0, (self.rows - h) // 2)
        self.hud_box(x, y, w, h, self.C_PANEL, True)
        yy = y + 1
        if title and yy <= y + h - 1:
            self.hud_str(x + max(1, (w - len(title)) // 2), yy, title[:w - 2], self.C_HUD, True)
            yy += 2
        for line in lines:
            if yy >= y + h:
                break
            self.hud_str(x + 2, yy, line[:w - 4], self.C_HUD, False)
            yy += 1

    def draw_menu(self, selected_mode: str, flight: Flight, save_data: dict) -> None:
        m_sel = "[2] GATE RUSH" if selected_mode == "gate" else "[1] FREE FLIGHT"
        o_sel = "[1] FREE FLIGHT" if selected_mode == "gate" else "[2] GATE RUSH"
        fmode = "NOVICE (A/D turn, auto-level)" if flight.flight_mode == "novice" else "EXPERT (A/D roll, bank turn)"
        lines = [
            f"SELECTED: {m_sel}     OTHER: {o_sel}",
            "  Tab / Left / Right switch mode   Enter / Space TAKE OFF",
            "",
            f"  Flight setup: {fmode}  (M switch)",
            f"  Best distance: {flight.best / 1000:.2f} km   Gate best: {save_data.get('best_score', 0)} pts",
            "",
            "  W / S  or Up/Down : pitch down / up (45 deg limit)",
            "  A / D  or L/R     : novice turn / expert roll",
            "  Z / X             : throttle up / down (10-50 m/s)",
            "  Space             : auto-level pitch & roll",
            "  R respawn  H HUD  C collision  P/Esc pause",
            "  [ ] resolution    O / F1 settings    Q quit",
            "",
            "  Blue # walls (amber windows) | & trees | = roads",
        ]
        self.draw_panel_text(lines, "ASCII FPV  -  CITY RUSH  [TERMINAL]", width=66)
        if self.cols < 58 or self.rows < 20:
            self.hud_str(1, 0, "Resize terminal >= 70x26 recommended", self.C_WARN)

    def draw_pause(self, selected_hint: bool = False) -> None:
        lines = [
            "  P / Esc        Resume flight",
            "  R              Restart / respawn",
            "  M              Switch NOVICE / EXPERT",
            "  O              Settings",
            "  Tab            Back to main menu",
            "  Q              Quit to shell",
        ]
        self.draw_panel_text(lines, "// PAUSED //", width=40)

    def draw_settings(self, flight: Flight, render_scale: float, color_mode: str) -> None:
        lines = [
            f"  M   Flight mode     : {flight.flight_mode.upper()}",
            f"  I   Invert pitch    : {'ON' if flight.invert_pitch else 'OFF'}",
            f"  U   Invert roll     : {'ON' if flight.invert_roll else 'OFF'}",
            f"  C   Collision       : {'ON' if flight.collide_on else 'OFF'}",
            f"  H   HUD             : {'ON' if flight.hud_on else 'OFF'}",
            f"  [ ] Render scale    : {int(round(render_scale * 100)):3d}%",
            f"  V   Color preset    : {color_mode.upper()}",
            "",
            "  O / F1 / Esc / Enter : close settings",
        ]
        self.draw_panel_text(lines, "// FLIGHT SETUP //", width=44)

    def render(self, flight: Flight, hud_on: bool, game_mode: str = "free", rush: GateRush = None,
               time_left: float = 0.0, score: int = 0, combo: int = 0, gates_passed: int = 0,
               paused: bool = False, timeout: bool = False, notice: str = "", notice_style: int = 0) -> None:
        self.set_cam(flight.x, flight.y, flight.z, flight.yaw, flight.pitch, flight.roll)
        blank = 32  # space with style 0
        for i in range(len(self.chars)):
            self.chars[i] = blank
            self.zbuf[i] = 0.0
        self.hud = [0] * len(self.hud)
        self.draw_ground()
        self.draw_city()
        if game_mode == "gate" and rush is not None:
            self.draw_gates(rush)
        if hud_on:
            self.draw_hud(flight, game_mode, rush, time_left, score, combo, notice, notice_style, paused)
        if flight.crashed or timeout:
            self.draw_crash(flight, game_mode, score, gates_passed, timeout)
        if paused:
            self.draw_pause()

    def plain_lines(self) -> list:
        out = []
        chars, cols = self.chars, self.cols
        for y in range(self.rows):
            row = chars[y * cols:(y + 1) * cols]
            out.append("".join(CHARS[c & 255] if c != 0 else " " for c in row))
        # Merge HUD
        lines = [list(s) for s in out]
        for y in range(self.rows):
            for x in range(cols):
                h = self.hud[y * cols + x]
                if h == -1:
                    lines[y][x] = " "
                elif h:
                    lines[y][x] = CHARS[h & 255]
        return ["".join(line).rstrip() for line in lines]

    def ansi_lines(self) -> list:
        escs = self.palette.style_esc
        default_esc = escs[self.C_HUD] if self.C_HUD < len(escs) else ""
        chars, hud, cols = self.chars, self.hud, self.cols
        out = []
        for y in range(self.rows):
            row = y * cols
            parts = []
            cur_esc = None
            for x in range(cols):
                h = hud[row + x]
                if h == -1:
                    st, code_ch = 0, 32
                elif h:
                    st, code_ch = h >> 8, h & 255
                else:
                    c = chars[row + x]
                    st, code_ch = c >> 8, c & 255
                esc = escs[st]
                if esc != cur_esc:
                    parts.append(esc)
                    cur_esc = esc
                parts.append(CHARS[code_ch])
            parts.append("\x1b[0m")
            out.append("".join(parts))
        return out


# ============================================================================
# Persistent records
# ============================================================================


SAVE_PATH = Path.home() / ".asciifpv_terminal.json"


def load_save() -> dict:
    try:
        with open(SAVE_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return {
                "best_distance": float(d.get("best_distance", 0) or 0),
                "best_score": int(d.get("best_score", 0) or 0),
                "best_gates": int(d.get("best_gates", 0) or 0),
            }
    except (OSError, ValueError):
        pass
    return {"best_distance": 0.0, "best_score": 0, "best_gates": 0}


def write_save(data: dict) -> None:
    try:
        with open(SAVE_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


# ============================================================================
# Cross-platform terminal input & screen session
# ============================================================================


class TerminalSession:
    """Raw terminal + alternate screen on POSIX; VT console on Windows."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled and sys.stdout.isatty()
        self.posix = os.name != "nt"
        self.old_termios = None
        self.kitty_pushed = False
        self._vt = None

    def __enter__(self):
        if self.posix and sys.stdin.isatty():
            import termios
            import tty
            fd = sys.stdin.fileno()
            self.old_termios = termios.tcgetattr(fd)
            tty.setraw(fd)
        elif not self.posix:
            self._enable_windows_vt()
        if self.enabled:
            # Alternate screen, black background, hide cursor, clear.
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[40m\x1b[2J\x1b[H")
            sys.stdout.flush()
        if self.posix and sys.stdin.isatty():
            # Kitty keyboard protocol: disambiguate (1) + report event types (2).
            # Unsupported terminals silently ignore this CSI sequence.
            sys.stdout.write("\x1b[>3u")
            sys.stdout.flush()
            self.kitty_pushed = True
        return self

    def _enable_windows_vt(self) -> None:
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            h = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(h, ctypes.byref(mode)):
                kernel32.SetConsoleMode(h, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except Exception:
            self._vt = None

    def close(self) -> None:
        if self.kitty_pushed:
            sys.stdout.write("\x1b[<u")
            self.kitty_pushed = False
        sys.stdout.write("\x1b[0m\x1b[?25h")
        if self.enabled:
            sys.stdout.write("\x1b[?1049l")
        sys.stdout.flush()
        if self.old_termios is not None:
            import termios
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self.old_termios)
            self.old_termios = None
        if self._vt is not None and not self.posix:
            try:
                import ctypes
                ctypes.windll.kernel32.SetConsoleMode(ctypes.windll.kernel32.GetStdHandle(-10), self._vt)
            except Exception:
                pass
            self._vt = None

    def __exit__(self, exc_type, exc, tb):
        self.close()


class InputHandler:
    """Continuous flight controls + discrete UI action queue."""

    CONT_KEYS = {"w", "a", "s", "d", "z", "x", "up", "down", "left", "right", "space"}

    def __init__(self, hold_time: float = 0.18):
        self.hold_time = hold_time
        self.buf = b""
        self.down = set()
        self.exact = set()  # keys with known keyup (Windows polling or kitty release)
        self.hold_until = {}
        self.events = []
        self.kitty_seen = False
        self.esc_since = None
        self._last_action = {}
        self.is_win = os.name == "nt"
        self._win_special = False

    def _emit(self, action: str, now: float, debounce: float = 0.18, allow_repeat: bool = False) -> None:
        last = self._last_action.get(action, -10.0)
        if allow_repeat or now - last >= debounce:
            self.events.append(action)
            self._last_action[action] = now

    def _press(self, key: str, now: float, exact: bool = False, is_repeat: bool = False) -> None:
        self.down.add(key)
        if exact:
            self.exact.add(key)
            self.hold_until.pop(key, None)
        else:
            self.hold_until[key] = now + self.hold_time
        if key in self.CONT_KEYS:
            # Arrow keys also serve as menu navigation; space starts from menu.
            if key == "space" and not is_repeat:
                self._emit("space", now, 0.2)
            elif key in ("up", "down", "left", "right"):
                self._emit(key, now, 0.12, allow_repeat=is_repeat)
            return
        mapping = {
            "up": "up", "down": "down", "left": "left", "right": "right",
            "escape": "escape", "enter": "enter", "tab": "tab",
        }
        self._emit(mapping.get(key, key), now)

    def _release(self, key: str) -> None:
        self.down.discard(key)
        self.exact.discard(key)
        self.hold_until.pop(key, None)

    def _parse_posix(self, now: float) -> None:
        import re
        while self.buf:
            b0 = self.buf[0]
            if b0 == 0x1B:
                if len(self.buf) == 1:
                    # Lone ESC: emit after a short grace period in case CSI bytes follow.
                    now_mono = time.monotonic()
                    if self.esc_since is None:
                        self.esc_since = now_mono
                    elif now_mono - self.esc_since > 0.04:
                        self.buf = b""
                        self.esc_since = None
                        self._press("escape", now_mono)
                    return
                self.esc_since = None
                if self.buf[1] == ord("["):
                    # Find CSI final byte (0x40..0x7E), respecting parameter bytes.
                    end = -1
                    for i in range(2, min(len(self.buf), 32)):
                        ch = self.buf[i]
                        if 0x40 <= ch <= 0x7E:
                            end = i
                            break
                    if end == -1:
                        if len(self.buf) >= 32:
                            self.buf = self.buf[1:]
                            continue
                        return
                    seq = self.buf[:end + 1].decode("ascii", "ignore")
                    self.buf = self.buf[end + 1:]
                    body = seq[2:]
                    fin = body[-1] if body else ""
                    params = body[:-1]
                    if fin == "u":
                        self.kitty_seen = True
                        # params like "119;1:3" or "27;1:3"
                        p0 = params.split(";")
                        code_str = p0[0].split(":")[0]
                        ev_type = 1
                        mods = 0
                        if len(p0) > 1:
                            mparts = p0[1].split(":")
                            try:
                                mods = int(mparts[0] or "1") - 1
                            except ValueError:
                                mods = 0
                            if len(mparts) > 1:
                                try:
                                    ev_type = int(mparts[1])
                                except ValueError:
                                    ev_type = 1
                        try:
                            code = int(code_str)
                        except ValueError:
                            continue
                        key = {27: "escape", 13: "enter", 32: "space", 9: "tab"}.get(code)
                        if key is None and 32 <= code < 127:
                            key = chr(code).lower()
                        if (mods & 4) and key == "c":  # Ctrl-C
                            self._emit("quit", now)
                            continue
                        if key:
                            if ev_type == 3:
                                self._release(key)
                            else:
                                self._press(key, now, exact=True, is_repeat=(ev_type == 2))
                    elif fin in ("A", "B", "C", "D") and (params == "" or params.split(";")[0] in ("", "1")):
                        key = {"A": "up", "B": "down", "C": "right", "D": "left"}[fin]
                        p1 = params.split(";")[1] if ";" in params else ""
                        ev_t = int(p1.split(":")[1]) if ":" in p1 and p1.split(":")[1].isdigit() else 1
                        exact_k = ":" in p1
                        if ev_t == 3:
                            self._release(key)
                        else:
                            self._press(key, now, exact=exact_k, is_repeat=(ev_t == 2))
                    elif seq in ("\x1bOP", "\x1b[[A"):
                        self._emit("f1", now)
                    elif fin == "~" and params in ("15",):
                        self._emit("f1", now)
                    # Other CSI (mouse, focus, etc.) ignored.
                    continue
                if self.buf[1] == ord("O"):
                    if len(self.buf) < 3:
                        return
                    seq = self.buf[:3].decode("ascii", "ignore")
                    self.buf = self.buf[3:]
                    if seq in ("\x1bOA",):
                        self._press("up", now)
                    elif seq in ("\x1bOB",):
                        self._press("down", now)
                    elif seq in ("\x1bOC",):
                        self._press("right", now)
                    elif seq in ("\x1bOD",):
                        self._press("left", now)
                    elif seq == "\x1bOP":
                        self._emit("f1", now)
                    continue
                # Alt+key or lone Escape
                self.buf = self.buf[1:]
                self._press("escape", now)
                continue

            self.buf = self.buf[1:]
            ch = chr(b0)
            if ch in ("\r", "\n"):
                self._emit("enter", now, 0.2)
            elif ch == "\t":
                self._emit("tab", now)
            elif ch == " ":
                self._press("space", now)
            elif b0 == 3:  # Ctrl-C in raw mode
                self._emit("quit", now)
            elif b0 == 127 or b0 == 8:
                self._emit("backspace", now)
            elif 32 <= b0 < 127:
                k = ch.lower()
                if k in self.CONT_KEYS:
                    # Key repeat in legacy terminals arrives as repeated bytes.
                    is_rep = k in self.down and (now - self.hold_until.get(k, 0) < self.hold_time - 0.05)
                    self._press(k, now, exact=False, is_repeat=is_rep)
                else:
                    self._emit(k, now)

    def _poll_windows(self, now: float) -> None:
        import ctypes
        import msvcrt
        user32 = ctypes.windll.user32
        # Continuous physical keys via GetAsyncKeyState (true keyup support).
        vk_map = {
            ord("W"): "w", ord("A"): "a", ord("S"): "s", ord("D"): "d",
            ord("Z"): "z", ord("X"): "x",
            0x26: "up", 0x28: "down", 0x25: "left", 0x27: "right",
        }
        for vk, key in vk_map.items():
            pressed = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            if pressed:
                self.down.add(key)
            else:
                self.down.discard(key)
        # Space is handled via msvcrt so menu start / level assist both work cleanly.

        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                ch2 = msvcrt.getwch()
                mp = {"H": "up", "P": "down", "M": "right", "K": "left", ";": "f1"}
                if ch2 in mp and mp[ch2] != "f1":
                    self._press(mp[ch2], now, exact=True)
                elif ch2 == ";":
                    self._emit("f1", now)
                continue
            if ch == "\r":
                self._emit("enter", now, 0.2)
            elif ch == "\x1b":
                self._press("escape", now)
            elif ch == "\t":
                self._emit("tab", now)
            elif ch == " ":
                if self.events or True:
                    self.down.add("space")
                    self.hold_until["space"] = now + self.hold_time
                self._emit("space", now, 0.2)
            elif ch == "\x03":
                self._emit("quit", now)
            elif ch.isprintable():
                k = ch.lower()
                if k in ("z", "x"):
                    # Z/X also come from GetAsyncKeyState; keep continuous only.
                    continue
                self._emit(k, now)

    def poll(self, timeout: float = 0.0) -> list:
        now = time.monotonic()
        if self.is_win:
            self._poll_windows(now)
            # Expire space hold
            if "space" in self.down and self.hold_until.get("space", 0) < now:
                self.down.discard("space")
        else:
            if select.select([sys.stdin], [], [], timeout)[0]:
                try:
                    data = os.read(sys.stdin.fileno(), 4096)
                    if data:
                        self.buf += data
                except BlockingIOError:
                    pass
            self._parse_posix(now)
            if not self.buf or self.buf[0] != 0x1B:
                self.esc_since = None
            elif self.buf == b"\x1b" and self.esc_since is not None and now - self.esc_since > 0.04:
                self.buf = b""
                self.esc_since = None
                self._press("escape", now)
            # Expire legacy held keys that use hold_until.
            for k in list(self.hold_until.keys()):
                if self.hold_until[k] <= now:
                    del self.hold_until[k]
                    if k not in self.exact:
                        self.down.discard(k)
            # In legacy mode continuous keys stay in self.down only via hold_until;
            # clean up non-exact keys whose hold expired even if another key refreshed.
            for k in list(self.down):
                if k not in self.exact and k not in self.hold_until and not self.is_win:
                    self.down.discard(k)

    def drain_events(self) -> list:
        ev = self.events
        self.events = []
        return ev

    def active_controls(self) -> set:
        if self.is_win:
            # Include active hold space on Windows.
            s = set(self.down)
            if self.hold_until.get("space", 0) > time.monotonic():
                s.add("space")
            return s
        active = set(self.exact)
        now = time.monotonic()
        for k, until in self.hold_until.items():
            if until > now:
                active.add(k)
        return active

    def clear_motion(self) -> None:
        self.down.clear()
        self.exact.clear()
        self.hold_until.clear()
        self.buf = b""


# ============================================================================
# Game application & loop
# ============================================================================


class App:
    def __init__(self, color_mode: str = "256", max_cols: int = 128, max_rows: int = 44,
                 render_scale: float = 1.0, fov: float = 86.0, hold_time: float = 0.18,
                 fixed_size: tuple = None):
        self.world = World()
        self.save_data = load_save()
        self.color_mode = color_mode
        self.palette = Palette(color_mode)
        self.flight = Flight(best=self.save_data["best_distance"])
        self.max_cols = max_cols
        self.max_rows = max_rows
        self.render_scale = render_scale
        self.fov = fov
        self.fixed_size = fixed_size

        tw, th = self._terminal_size()
        cols, rows = self._compute_grid(tw, th)
        self.renderer = Renderer(cols, rows, self.palette, self.world, fov)
        self.term_size = (tw, th)

        self.state = "menu"  # menu | playing | settings
        self.settings_return = "menu"
        self.selected_mode = "free"
        self.game_mode = "free"
        self.paused = False
        self.rush = None
        self.time_left = 0.0
        self.score = 0
        self.combo = 0
        self.gates_passed = 0
        self.timeout = False
        self.notice = ""
        self.notice_style = 0
        self.notice_until = 0.0
        self.started_once = False
        self.fps_val = 0
        self.prev_lines = None
        self.input = InputHandler(hold_time=hold_time)
        self.last_save = 0.0

    def _terminal_size(self) -> tuple:
        if self.fixed_size:
            return self.fixed_size
        sz = shutil.get_terminal_size((120, 36))
        return sz.columns, sz.lines

    def _compute_grid(self, tw: int, th: int) -> tuple:
        cols = min(tw, self.max_cols, max(20, int(tw * self.render_scale)))
        rows = min(th, self.max_rows, max(12, int(th * self.render_scale)))
        return max(20, min(tw, cols)), max(10, min(th, rows))

    def _check_resize(self) -> bool:
        tw, th = self._terminal_size()
        cols, rows = self._compute_grid(tw, th)
        if (tw, th) != self.term_size or cols != self.renderer.cols or rows != self.renderer.rows:
            self.term_size = (tw, th)
            self.renderer.set_size(cols, rows)
            self.prev_lines = None
            return True
        return False

    def set_notice(self, text: str, dur: float = 1.4, style: str = "amb") -> None:
        self.notice = text
        self.notice_style = {"amb": self.renderer.C_AMB, "hud": self.renderer.C_HUD, "warn": self.renderer.C_WARN}.get(style, self.renderer.C_AMB)
        self.notice_until = time.monotonic() + dur

    def start_run(self, mode: str) -> None:
        self.game_mode = mode
        self.selected_mode = mode
        self.flight.respawn()
        self.flight.best = max(self.flight.best, self.save_data.get("best_distance", 0.0))
        self.paused = False
        self.timeout = False
        self.rush = GateRush() if mode == "gate" else None
        self.time_left = 45.0
        self.score = 0
        self.combo = 0
        self.gates_passed = 0
        self.state = "playing"
        self.started_once = True
        self.notice = ""
        self._frame_prev_pos = (self.flight.x, self.flight.y, self.flight.z)
        self.prev_lines = None
        self.input.clear_motion()

    def _save_records(self) -> None:
        changed = False
        if self.flight.best > self.save_data.get("best_distance", 0):
            self.save_data["best_distance"] = self.flight.best
            changed = True
        if self.score > self.save_data.get("best_score", 0):
            self.save_data["best_score"] = self.score
            changed = True
        if self.gates_passed > self.save_data.get("best_gates", 0):
            self.save_data["best_gates"] = self.gates_passed
            changed = True
        if changed:
            write_save(self.save_data)

    def _cycle_color(self) -> None:
        modes = Palette.MODES
        idx = modes.index(self.color_mode)
        self.color_mode = modes[(idx + 1) % len(modes)]
        self.palette = Palette(self.color_mode)
        cols, rows = self.renderer.cols, self.renderer.rows
        self.renderer = Renderer(cols, rows, self.palette, self.world, self.fov)
        self.prev_lines = None

    def _adjust_scale(self, delta: float) -> None:
        self.render_scale = clamp(round((self.render_scale + delta) * 100) / 100, 0.5, 1.0)
        self._check_resize()
        # Force recompute even if terminal size unchanged.
        cols, rows = self._compute_grid(*self.term_size)
        self.renderer.set_size(cols, rows)
        self.prev_lines = None

    def handle_events(self, events: list) -> bool:
        """Returns False if the application should exit."""
        now = time.monotonic()
        for ev in events:
            if ev == "quit":
                self._save_records()
                return False
            if self.state == "menu":
                if ev in ("q", "escape"):
                    self._save_records()
                    return False
                elif ev == "1":
                    self.start_run("free")
                elif ev == "2":
                    self.start_run("gate")
                elif ev in ("tab", "left", "right"):
                    self.selected_mode = "gate" if self.selected_mode == "free" else "free"
                elif ev in ("enter", "space"):
                    self.start_run(self.selected_mode)
                elif ev == "m":
                    self.flight.flight_mode = "expert" if self.flight.flight_mode == "novice" else "novice"
                elif ev in ("o", "f1"):
                    self.settings_return = "menu"
                    self.state = "settings"
                elif ev in ("[", "]"):
                    self._adjust_scale(0.1 if ev == "]" else -0.1)

            elif self.state == "settings":
                if ev in ("o", "f1", "escape", "enter", "q"):
                    self.state = self.settings_return
                    if self.state == "playing":
                        self.paused = True
                    self.input.clear_motion()
                elif ev == "m":
                    self.flight.flight_mode = "expert" if self.flight.flight_mode == "novice" else "novice"
                elif ev == "i":
                    self.flight.invert_pitch = not self.flight.invert_pitch
                elif ev == "u":
                    self.flight.invert_roll = not self.flight.invert_roll
                elif ev == "c":
                    self.flight.collide_on = not self.flight.collide_on
                    self.flight.crashed = 0
                elif ev == "h":
                    self.flight.hud_on = not self.flight.hud_on
                elif ev == "v":
                    self._cycle_color()
                elif ev in ("[", "]", "left", "right"):
                    self._adjust_scale(0.1 if ev in ("]", "right") else -0.1)

            elif self.state == "playing":
                if self.flight.crashed or self.timeout:
                    if ev in ("r", "enter", "space"):
                        self.start_run(self.game_mode)
                    elif ev in ("tab", "escape"):
                        self._save_records()
                        self.state = "menu"
                    elif ev == "q":
                        self._save_records()
                        return False
                    continue

                if ev == "q":
                    self._save_records()
                    return False
                elif ev in ("p", "escape"):
                    self.paused = not self.paused
                    self.input.clear_motion()
                elif ev == "r":
                    self.start_run(self.game_mode)
                elif ev == "tab" and self.paused:
                    self._save_records()
                    self.paused = False
                    self.state = "menu"
                elif ev in ("o", "f1"):
                    self.paused = True
                    self.settings_return = "playing"
                    self.state = "settings"
                elif ev == "m":
                    self.flight.flight_mode = "expert" if self.flight.flight_mode == "novice" else "novice"
                    self.set_notice("MODE: " + self.flight.flight_mode.upper())
                elif ev == "h":
                    self.flight.hud_on = not self.flight.hud_on
                elif ev == "c":
                    self.flight.collide_on = not self.flight.collide_on
                    self.flight.crashed = 0
                    self.set_notice("COLLISION " + ("ON" if self.flight.collide_on else "OFF"))
                elif ev == "[":
                    self._adjust_scale(-0.1)
                elif ev == "]":
                    self._adjust_scale(0.1)
                elif ev == "t" and self.game_mode == "gate" and not self.paused:
                    self.rush.pop_current()
                    self.time_left = max(0.0, self.time_left - 5.0)
                    self.combo = 0
                    self.set_notice("SKIP GATE  -5s", 1.2, "warn")
        return True

    def _update_game(self, dt: float) -> None:
        if self.state != "playing" or self.paused or self.flight.crashed or self.timeout:
            return
        controls = self.input.active_controls()
        step = 1.0 / 120.0
        if not hasattr(self, "_acc"):
            self._acc = 0.0
        self._acc = min(self._acc + dt, 0.12)
        prev_x, prev_y, prev_z = self.flight.x, self.flight.y, self.flight.z
        while self._acc >= step:
            self.flight.physics(step, controls, self.world)
            self._acc -= step
            if self.flight.crashed:
                break

        now = time.monotonic()
        if now >= self.last_save and self.flight.best > self.save_data.get("best_distance", 0) + 100:
            self.last_save = now + 3.0
            self._save_records()

        if self.game_mode == "gate" and self.rush is not None and not self.flight.crashed:
            self.time_left -= dt
            # Check crossing of the current gate plane along forward normal.
            g = self.rush.current()
            if self.time_left <= 0:
                self.time_left = 0.0
                self.timeout = True
                self._save_records()
                return
            # Segment crossing test using straight interpolation from frame start.
            x0, y0, z0 = getattr(self, "_frame_prev_pos", (prev_x, prev_y, prev_z))
            nx, nz = g["dx"], g["dz"]
            s0 = (x0 - g["x"]) * nx + (z0 - g["z"]) * nz
            s1 = (self.flight.x - g["x"]) * nx + (self.flight.z - g["z"]) * nz
            if s0 <= 0.0 < s1 and (s1 - s0) > 1e-6:
                t = -s0 / (s1 - s0)
                px = x0 + (self.flight.x - x0) * t
                py = y0 + (self.flight.y - y0) * t
                pz = z0 + (self.flight.z - z0) * t
                rx, rz = nz, -nx
                du = (px - g["x"]) * rx + (pz - g["z"]) * rz
                dv = py - g["y"]
                if abs(du) <= g["hw"] + 3.0 and abs(dv) <= g["hh"] + 3.0:
                    self.gates_passed += 1
                    self.combo += 1
                    bonus_time = max(6.5, 10.0 - min(3.0, self.gates_passed * 0.05))
                    self.time_left = min(65.0, self.time_left + bonus_time)
                    gained = 1000 + self.combo * 100 + int(self.time_left * 10)
                    self.score += gained
                    self.rush.pop_current()
                    self.set_notice(f"CHECKPOINT! +{int(bonus_time)}s  +{gained}", 1.3, "hud")
                    self._save_records()
                else:
                    self.combo = 0
                    self.set_notice("MISSED GATE - TURN BACK", 1.5, "warn")
        self._frame_prev_pos = (self.flight.x, self.flight.y, self.flight.z)

    def _draw_menu_background(self, t: float) -> None:
        # Gentle cinematic flyover behind the menu panel.
        mx = 8 + math.sin(t * 0.10) * 30
        my = 68 + math.sin(t * 0.17) * 8
        mz = -40 + math.cos(t * 0.08) * 30
        myaw = math.sin(t * 0.12) * 28
        mpitch = -10 + math.sin(t * 0.2) * 3
        mroll = math.sin(t * 0.15) * 8
        f = self.flight
        old = (f.x, f.y, f.z, f.yaw, f.pitch, f.roll)
        f.x, f.y, f.z, f.yaw, f.pitch, f.roll = mx, my, mz, myaw, mpitch, mroll
        self.renderer.render(f, False, "free")
        f.x, f.y, f.z, f.yaw, f.pitch, f.roll = old
        self.renderer.draw_menu(self.selected_mode, self.flight, self.save_data)

    def frame_lines(self, t: float = None) -> list:
        if t is None:
            t = time.monotonic()
        if self.state == "menu":
            self._draw_menu_background(t)
        else:
            notice = self.notice if time.monotonic() < self.notice_until else ""
            self.renderer.render(
                self.flight, self.flight.hud_on, self.game_mode, self.rush,
                self.time_left, self.score, self.combo, self.gates_passed,
                self.paused, self.timeout, notice, self.notice_style,
            )
            if self.state == "settings":
                self.renderer.draw_settings(self.flight, self.render_scale, self.color_mode)
        return self.renderer.ansi_lines()

    def draw_to_stdout(self) -> None:
        lines = self.frame_lines()
        # Center smaller internal grid inside terminal, never exceed terminal bounds.
        tw, th = self.term_size
        top_pad = max(0, (th - len(lines)) // 2)
        left_pad = max(0, (tw - self.renderer.cols) // 2)
        if self.prev_lines is None or len(self.prev_lines) != len(lines):
            out = ["\x1b[40m\x1b[H\x1b[2J"]
            for y, line in enumerate(lines[:th]):
                out.append(f"\x1b[{y + top_pad + 1};1H" + " " * left_pad + line)
            self.prev_lines = lines
        else:
            out = []
            for y, line in enumerate(lines):
                if y < th and line != self.prev_lines[y]:
                    out.append(f"\x1b[{y + top_pad + 1};1H" + " " * left_pad + line)
            self.prev_lines = lines
        if out:
            sys.stdout.write("".join(out))
            sys.stdout.flush()

    def run(self, target_fps: float = 30.0) -> None:
        last = time.monotonic()
        fps_t, fps_n = 0.0, 0
        frame_interval = 1.0 / max(1.0, target_fps)
        with TerminalSession(True):
            try:
                self.prev_lines = None
                self.draw_to_stdout()
                while True:
                    loop_start = time.monotonic()
                    dt = loop_start - last
                    last = loop_start
                    if not (0 < dt < 0.25):
                        dt = 1.0 / target_fps
                    self._check_resize()
                    self.input.poll(0.0)
                    events = self.input.drain_events()
                    if not self.handle_events(events):
                        break
                    self._update_game(dt)
                    self.renderer.fps_val = self.fps_val
                    self.draw_to_stdout()
                    fps_n += 1
                    fps_t += dt
                    if fps_t >= 0.5:
                        self.fps_val = round(fps_n / fps_t)
                        fps_t, fps_n = 0.0, 0
                    elapsed = time.monotonic() - loop_start
                    sleep_s = frame_interval - elapsed
                    if sleep_s > 0.001:
                        # Sleep in short slices so keyboard input stays responsive.
                        deadline = time.monotonic() + sleep_s
                        while time.monotonic() < deadline:
                            rem = deadline - time.monotonic()
                            self.input.poll(min(0.01, max(0.0, rem)))
                            # Drain through the shared queue so no events are dropped.
                            evs = self.input.drain_events()
                            if evs and not self.handle_events(evs):
                                return
            finally:
                self._save_records()


# ============================================================================
# CLI entry & headless diagnostics
# ============================================================================


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="terminal_fpv",
        description="ASCII FPV: CITY RUSH — terminal edition (pure Python stdlib).",
    )
    p.add_argument("--color", choices=("256", "truecolor", "mono"), default="256",
                   help="ANSI color palette mode (default: 256).")
    p.add_argument("--max-cols", type=int, default=128, help="Maximum internal render columns (default: 128).")
    p.add_argument("--max-rows", type=int, default=44, help="Maximum internal render rows (default: 44).")
    p.add_argument("--scale", type=float, default=1.0, help="Initial render scale 0.5-1.0 relative to terminal.")
    p.add_argument("--fov", type=float, default=86.0, help="Horizontal field of view in degrees (default: 86).")
    p.add_argument("--fps", type=float, default=30.0, help="Target frame rate (default: 30).")
    p.add_argument("--hold", type=float, default=0.18,
                   help="POSIX hold duration per key repeat in seconds, used on terminals without key-release events.")
    p.add_argument("--no-color", action="store_true", help="Shortcut for --color mono.")
    p.add_argument("--benchmark", type=float, default=0.0, metavar="SECONDS",
                   help="Run headless render+physics benchmark and exit.")
    p.add_argument("--dump-frame", metavar="PATH", help="Render one gameplay frame to plain text and exit.")
    p.add_argument("--gate-demo", action="store_true", help="Use Gate Rush mode for --dump-frame/--benchmark.")
    return p


def main(argv=None) -> int:
    args = build_arg_parser().parse_args(argv)
    color_mode = "mono" if args.no_color else args.color
    fixed = (args.max_cols, args.max_rows) if (args.benchmark or args.dump_frame) else None
    app = App(color_mode=color_mode, max_cols=args.max_cols, max_rows=args.max_rows,
              render_scale=clamp(args.scale, 0.5, 1.0), fov=args.fov, hold_time=args.hold,
              fixed_size=fixed)

    if args.benchmark > 0:
        app.start_run("gate" if args.gate_demo else "free")
        # Warm up
        for _ in range(3):
            app.frame_lines()
        frames = 0
        t0 = time.perf_counter()
        t = 0.0
        while time.perf_counter() - t0 < args.benchmark:
            t += 1 / 30
            app.flight.physics(1 / 30, {"z"} if app.flight.spd < 32 else set(), app.world)
            if app.flight.crashed:
                app.flight.respawn()
            app.frame_lines(t)
            frames += 1
        elapsed = time.perf_counter() - t0
        print(f"Grid: {app.renderer.cols}x{app.renderer.rows} ({app.renderer.cols * app.renderer.rows} cells)")
        print(f"Frames: {frames} in {elapsed:.3f}s -> {frames / elapsed:.1f} FPS (render+physics)")
        return 0

    if args.dump_frame:
        mode = "gate" if args.gate_demo else "free"
        app.start_run(mode)
        # Advance slightly into the city for a representative frame.
        for _ in range(90):
            app.flight.physics(1 / 120, {"z"} if app.flight.spd < 30 else set(), app.world)
        app.frame_lines(1.0)
        text = "\n".join(app.renderer.plain_lines()) + "\n"
        Path(args.dump_frame).write_text(text, encoding="utf-8")
        print(f"Wrote {args.dump_frame} ({app.renderer.cols}x{app.renderer.rows})")
        return 0

    # Safety check: interactive play requires a real terminal on stdin/stdout.
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("ASCII FPV terminal game needs an interactive terminal (stdin & stdout TTY).", file=sys.stderr)
        print("To test headlessly, use --benchmark 3 or --dump-frame frame.txt", file=sys.stderr)
        return 2

    try:
        app.run(args.fps)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
