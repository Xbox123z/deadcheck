#!/usr/bin/env python3
"""DeadCheck CI E2E: install -> import dc-rpg7 -> equip -> utility qty -> full match.

Target environment: Huawei Mate 70 (CLS-AL00) profile on a GitHub Actions
KVM emulator, API 35 google_apis x86_64 (ndk_translation). The phone is
1216x2688 portrait (~440 ppi, HarmonyOS 4.3, Kirin 9010, 12 GB RAM); the
game runs landscape, so the display is driven at 2688x1216 @ density 440
(overridable via DC_SCREEN_W / DC_SCREEN_H / DC_SCREEN_DENSITY).
Package com.deadcheck.redux.modmenu.zh, main activity
com.deadcheck.mod.DcMainActivity (confirmed in src/java/com/deadcheck/mod/).

Drives the game with adb taps/swipes at the 960x540-baseline coordinates from
verify/IMPORT-GAMEPLAY-PLAN.md, linearly scaled to the actual `wm size`
(sx = W/960, sy = H/540; at 2688x1216 that is sx=2.8, sy=2.2519), plus the
exceptions measured on the run10 2688x1216 evidence: IMGUI overlay
buttons (import_zip / pipe_plus5 / bomb_plus1) use the exact overlay
formula in E2E._overlay_xy (pipe +5 -> (684,987), bomb +1 -> (582,1116)
at 2688x1216; both collapse to the 960x540 baseline), and
utility_confirm / convenience_store / map_blue_block /
companion_dropdown / map_settings_below use absolute
2688x1216 reference points scaled by (W/2688, H/1216). Sibling
dc_test_helper.py subcommands
(dismiss-anr / screencap / pick-saf / logs). No OCR is available in CI, so
stage verdicts rely on logcat markers, pid liveness, screenshot validity
(helper non-black check) and screenshot byte-size changes. Stages that can
only be judged visually are reported as "unknown" with screenshot evidence,
never as a fabricated pass.

Contract: ALWAYS exits 0 so the CI artifact upload (shots/, logs/,
result.json) runs even when a stage fails. Every stage failure is recorded
in result.json. Stage gates (GAMEPLAY-AUTOMATION-REVIEW.md §4.5): a
utility_qty or map_hud failure stops the round -- later stages are marked
"skipped" instead of idling on the wrong screen (run10 burned 12 min
firing on the map selector). A match-loop timeout is a fail; the surrender
fallback is diagnostic only (fallback_used=true) and never counts as a
natural full-match clear.

Usage:
    python3 ci_e2e.py --apk path/to/deadcheck.apk [--zip path/to/dc-rpg7.zip]
                      [--out-dir ci-e2e-out] [--serial emulator-5554]
                      [--adb /path/to/adb] [--match-minutes 12]

Waits are the plan's TCG-emulator waits scaled to ~1/3 for KVM, with
generous polling timeouts on top (polling exits as soon as the marker
log line appears).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PKG = "com.deadcheck.redux.modmenu.zh"
ACTIVITY = "com.deadcheck.mod.DcMainActivity"
COMPONENT = f"{PKG}/{ACTIVITY}"

# Coordinate baseline: every XY entry below was measured at 960x540
# (IMPORT-GAMEPLAY-PLAN.md / dc_test_helper.py). Taps/swipes scale them to
# the actual display size read back from `wm size` (sx = W/960, sy = H/540).
BASE_W, BASE_H = 960, 540


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


# Huawei Mate 70 (CLS-AL00) landscape profile; workflow may override via env.
SCREEN_W = _env_int("DC_SCREEN_W", 2688)
SCREEN_H = _env_int("DC_SCREEN_H", 1216)
SCREEN_DENSITY = _env_int("DC_SCREEN_DENSITY", 440)
STRATEGY = os.environ.get("DC_STRATEGY", "touch")

# All 6 playable maps verified from Unity BuildSettings (globalgamemanagers),
# Menu.unity WeaponSelector.availableMaps (count=6), and 14-map-selector.png.
# Coordinates are @2688x1216 absolute reference points.
MAP_CONFIGS: Dict[str, Dict[str, Any]] = {
    "convenience_store": {
        "zh": "便利店",
        "en": "Convenience Store",
        "scene": "AnyThing",
        "build_index": 1,
        "tile_abs": (595, 280),
        "swat_game_sec": 120,
        "default_match_minutes": 45.0,
        "hold_sec": 5.5,
        "reload_wait": 45.0,
        "load_timeout": 90.0,
        "stage_timeout": 270.0,
        # Spawn (27.2,28.1,-1.8), CarCollider ahead at fwd=+6.6: strafe right (+Z)
        # to clear parked cars, then advance forward (-X) down clear aisle to Police (1).
        "opening_moves": [
            ("strafed-clear", (421, 921, 580, 921), 22.0),
            ("moved-step1", (421, 921, 421, 740), 20.0),
            ("moved-step2", (421, 921, 421, 740), 20.0),
            ("moved-forward", (421, 921, 421, 740), 20.0),
        ],
        "round1_move": (421, 921, 421, 740, 20.0),
    },
    "nightclub": {
        "zh": "夜店",
        "en": "Nightclub",
        "scene": "NightClub",
        "build_index": 2,
        "tile_abs": (842, 280),
        "swat_game_sec": 170,
        "default_match_minutes": 75.0,
        "hold_sec": 6.0,
        "reload_wait": 50.0,
        "load_timeout": 120.0,
        "stage_timeout": 300.0,
        # Spawn (24.2,28.1,17.6), parked cars immediately left (right=-2.3..-18).
        # Back up 6.5m to clear driving aisle (fwd=-6.5), then strafe left toward Swat(10)/(11).
        "opening_moves": [
            ("backed-clear", (421, 921, 421, 1100), 20.0),
            ("strafed-left-1", (421, 921, 260, 921), 25.0),
            ("moved-forward", (421, 921, 260, 921), 25.0),
        ],
        "round1_move": (421, 921, 260, 921, 20.0),
    },
    "community_center": {
        "zh": "社区中心",
        "en": "Community Center",
        "scene": "CommunityCenter",
        "build_index": 3,
        "tile_abs": (1089, 280),
        "swat_game_sec": 200,
        "default_match_minutes": 105.0,
        "hold_sec": 7.0,
        "reload_wait": 60.0,
        "load_timeout": 180.0,
        "stage_timeout": 420.0,
        # Spawn (-24.3,28.1,75.7) between walkway fences; open courtyard right behind,
        # Swat(2)/(3) spawn only 12.3m behind-right at local(fwd=-11, right=+5).
        "opening_moves": [
            ("backed-courtyard", (421, 921, 421, 1100), 22.0),
            ("moved-forward", (421, 921, 580, 921), 16.0),
        ],
        "round1_move": None,
    },
    "supermarket": {
        "zh": "超市",
        "en": "Supermarket",
        "scene": "SuperMarket",
        "build_index": 5,
        "tile_abs": (595, 594),
        "swat_game_sec": 180,
        "default_match_minutes": 90.0,
        "hold_sec": 6.5,
        "reload_wait": 55.0,
        "load_timeout": 150.0,
        "stage_timeout": 360.0,
        # Spawn (4.7,17.1,11.9) between Car(7)/Car(6); strafe right to open parking lot,
        # then back up into open lot facing Swat(8)-(11).
        "opening_moves": [
            ("strafed-clear", (421, 921, 580, 921), 18.0),
            ("backed-lot-1", (421, 921, 421, 1100), 25.0),
            ("moved-forward", (421, 921, 421, 1100), 25.0),
        ],
        "round1_move": (421, 921, 260, 921, 20.0),
    },
    "office": {
        "zh": "办公楼",
        "en": "Office",
        "scene": "Office",
        "build_index": 6,
        "tile_abs": (842, 594),
        "swat_game_sec": 160,
        "default_match_minutes": 75.0,
        "hold_sec": 6.0,
        "reload_wait": 50.0,
        "load_timeout": 120.0,
        "stage_timeout": 300.0,
        # Spawn (-33.9,28.6,136.3) inside elevator, open 3.3m doorway straight ahead.
        # Walk forward ~5.5m into lobby; 5 SWAT spawn at 0.5-1.9m inside elevator!
        "opening_moves": [
            ("moved-forward", (421, 921, 421, 740), 18.0),
        ],
        "round1_move": None,
    },
    "gas_station": {
        "zh": "加油站",
        "en": "Gas Station",
        "scene": "Gas Station",
        "build_index": 7,
        "tile_abs": (1089, 594),
        "swat_game_sec": 160,
        "default_match_minutes": 75.0,
        "hold_sec": 6.0,
        "reload_wait": 50.0,
        "load_timeout": 120.0,
        "stage_timeout": 300.0,
        # Spawn (5.0,0.6,11.5), Car(11) immediately behind (fwd=-2.2).
        # Step forward into open forecourt, strafe right clear of Car(11), then back to road.
        "opening_moves": [
            ("fwd-forecourt", (421, 921, 421, 740), 18.0),
            ("strafed-clear", (421, 921, 580, 921), 20.0),
            ("moved-forward", (421, 921, 421, 1100), 35.0),
        ],
        "round1_move": (421, 921, 421, 1100, 15.0),
    },
}

# Baseline 960x540 coordinates; NEVER tap these raw -- go through E2E.xy().
XY = {
    "import_zip": (687, 43),
    "play": (238, 192),
    "custom_weapons": (305, 509),
    "rpg7_item": (125, 255),
    "weapon_confirm": (831, 447),
    "pipe_plus5": (489, 423),      # 雷管 +5 : 1 -> 6 (xy: overlay formula)
    "bomb_plus1": (416, 487),      # 炸药包 +1 x2 : 1 -> 3 (xy: overlay formula)
    "utility_confirm": (845, 451),    # 960 ref only; xy: ABS_XY (2156,1016)@2688
    "convenience_store": (147, 125),  # 960 ref only; xy: ABS_XY (605,275)@2688
    "map_blue_block": (580, 191),     # 960 ref only; xy: ABS_XY (1623,423)@2688
    "companion_dropdown": (580, 134), # 960 ref only; xy: ABS_XY (1623,297)@2688
    "map_settings_below": (539, 436), # 960 ref only; xy: ABS_XY (1509,982)@2688
    "bag_hold": (886, 291),        # long-press >=3.2s to unpack
    "gun1": (387, 440),
    "gun2": (537, 440),
    "fire": (866, 386),
    "reload": (751, 362),
    "pipe_slot": (387, 492),
    "bomb_slot": (537, 492),
    "joystick": (112, 394),
    "joystick_fwd": (112, 324),
    "aim_from": (660, 220),
    "aim_to": (760, 220),
    "aim_down_from": (540, 200),
    "aim_down_to": (540, 380),
    "menu": (886, 54),
    "surrender": (203, 70),
    "back_to_menu": (767, 469),
}

# Absolute reference points measured on run10 screenshots at 2688x1216
# (CLS-AL00). xy() scales them by (W/2688, H/1216), so 960x540 stays
# proportional: utility_confirm -> (770,436), convenience_store ->
# (216,122), map_settings_below -> (539,436). Linear 960-baseline scaling
# put convenience_store at (412,281)@2688 -- left of the actual tile
# centre (605,275) -- and utility_confirm at (2366,1016), ~210px right of
# the actual confirm-button centre (2156,1016). The map selector has no
# visible confirm/start button (old probe (2156,982) was blank
# background); the unlabelled blue-grey block in the settings panel
# (~x1519-1728, y334-511, centre (1623,423)) is the prime start-button
# suspect, with the companion dropdown at (1623,297) as the other
# candidate (REVIEW §2 R2 / §4.2).
REF_W, REF_H = 2688, 1216
ABS_XY = {
    # run15/run17 measured @2688x1216 (sub-pixel verified via circle fits & level1 RectTransforms):
    # custom_weapons ~(696,1149); HUD joystick resting centre (421,921),
    # slots gun (1110/1487,1035), utility (1110/1487,1165), fire (2314,899),
    # reload (2023,839), bag (2363,661), end_op (335,106), surrender (649,106),
    # pause menu (2361,64), AfterMath BackToMenu (2063,1106).
    "custom_weapons": (696, 1149),
    "rpg7_item": (285, 574),
    "weapon_confirm": (2390, 1005),
    "bag_hold": (2363, 661),
    "gun1": (1110, 1035),
    "gun2": (1487, 1035),
    "fire": (2314, 899),
    "reload": (2023, 839),
    "pipe_slot": (1110, 1165),
    "bomb_slot": (1487, 1165),
    "joystick": (421, 921),
    "joystick_fwd": (421, 740),
    "aim_from": (1500, 500),
    "aim_to": (1700, 500),
    "aim_down_from": (1500, 450),
    "aim_down_to": (1500, 850),
    "menu": (2361, 64),
    "end_op": (335, 106),
    "surrender": (649, 106),
    "back_to_menu": (2063, 1106),
    "utility_confirm": (2156, 1016),
    "convenience_store": (595, 280),
    "map_convenience_store": (595, 280),
    "map_nightclub": (842, 280),
    "map_community_center": (1089, 280),
    "map_supermarket": (595, 594),
    "map_office": (842, 594),
    "map_gas_station": (1089, 594),
    "map_blue_block": (1623, 423),
    "map_confirm_abs": (1995, 985),
    "companion_dropdown": (1623, 297),
    "map_settings_below": (1509, 982),
}

IMPORT_LOG_MARKERS = [
    "SAF picked URI:",
    "Normalized mod ZIP: contentJsonCount=1",
    "Discovered custom mod [0]: id=dc-rpg7 name=RPG-7 type=weapon",
    "Mod.RefreshContent finished: total custom content packages = 1 (RPG-7)",
]
MAIN_MENU_MARKER = "Drawing top-right [导入模组 (ZIP)] button"
UTILITY_PANEL_MARKER = "Drawing custom utility quantity panel"
UTILITY_QTY_MARKER = "Custom utility quantities updated: 雷管=6, 炸药包=3"
UTILITY_QTY_RE = re.compile(r"Custom utility quantities updated: 雷管=(\d+), 炸药包=(\d+)")
RPG7_EQUIPPED_MARKERS = (
    "[MODS Content] Equipped dc-rpg7 in slot 1",
    "RPG-7 equipped in slot 1",
)
BAG_UNPACKED_MARKER = "WeaponManager.UnpackBag completed"
FIRST_SHOT_MARKER = "GameEventManager.TriggerFirstShot"
PIPE_THREW_MARKER = "Threw utility in slot 2 -> remaining=5"
BOMB_THREW_MARKER = "Threw utility in slot 3 -> remaining=2"
TAKE_DAMAGE_MARKER = "PlayerHealth.TakeDamage"
BACK_TO_MENU_MARKER = "UIManager.BackToMenu called"
# Crash lines only count when attributable to the game pid/package
# (REVIEW §4.5): run10 counted 2 ANRs of other apps (gms/wallpaper)
# while the game pid stayed alive the whole run.
CRASH_SIGNAL_RE = re.compile(
    r"(FATAL EXCEPTION|SIGSEGV|SIGABRT|SIGBUS|SIGILL|Abort message)")
TOMBSTONE_CRASH_RE = re.compile(r"received crash request for pid (\d+)")
LOG_PID_RE = re.compile(r"^\d\d-\d\d \d\d:\d\d:\d\d\.\d+\s+(\d+)\s+\d+\s+[VDIWEF]\s+")
LOG_REF_PID_RE = re.compile(r"\bpid[: ]+(\d+)")
AFTERMATH_MARKER = "AfterMath screen shown"
SCENE_MARKER_RE = re.compile(r"Active scene changed -> buildIndex=(\d+)")
LOG_TS_RE = re.compile(r"^(\d\d-\d\d \d\d:\d\d:\d\d\.\d+)")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_adb(explicit: Optional[str]) -> str:
    if explicit:
        return explicit
    cands = [os.environ.get("ADB", "")]
    for var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        root = os.environ.get(var, "")
        if root:
            cands.append(os.path.join(root, "platform-tools", "adb"))
    for cand in cands:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return shutil.which("adb") or "adb"


class E2E:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.adb_bin = resolve_adb(args.adb)
        self.serial = args.serial or os.environ.get("ANDROID_SERIAL") or None
        self.helper = Path(args.helper) if args.helper else Path(__file__).resolve().parent / "dc_test_helper.py"
        self.out_dir = Path(args.out_dir).resolve()
        self.shots_dir = self.out_dir / "shots"
        self.logs_dir = self.out_dir / "logs"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.time()
        self.shot_no = 0
        self.shots: List[Dict[str, Any]] = []
        self.stages: Dict[str, Dict[str, Any]] = {}
        self.errors: List[str] = []
        self.fallback_used = False
        self.game_pids: set = set()  # every pid pidof(PKG) ever returned
        self._logcat_cache: Tuple[float, str] = (0.0, "")
        self._scene_enter_ts: str = ""
        self._unpacked: bool = False
        self._first_shot: bool = False
        self.map_slug: str = (args.map or "convenience_store").strip().lower()
        if self.map_slug not in MAP_CONFIGS:
            raise ValueError(f"Unknown map {self.map_slug!r}; valid: {sorted(MAP_CONFIGS)}")
        self.map_cfg: Dict[str, Any] = MAP_CONFIGS[self.map_slug]
        self.target_build_index: int = int(self.map_cfg["build_index"])
        self.match_minutes: float = (
            float(args.match_minutes) if (args.match_minutes is not None and args.match_minutes > 0)
            else float(self.map_cfg["default_match_minutes"])
        )
        # Configured profile until st_install reads the actual `wm size` /
        # `wm density` back from the device and overwrites these.
        self.screen_w, self.screen_h = SCREEN_W, SCREEN_H
        self.screen_density = SCREEN_DENSITY

    @property
    def sx(self) -> float:
        return self.screen_w / BASE_W

    @property
    def sy(self) -> float:
        return self.screen_h / BASE_H

    def _overlay_xy(self, key: str) -> Optional[Tuple[int, int]]:
        """Exact IMGUI overlay coordinates from dcmod_main.cpp (min/max capped, non-linear).

        Run10 (2688x1216): pipe_plus5 -> (684,987), bomb_plus1 -> (582,1116),
        matching the panel button centres in 12-utility-selector.png; at
        960x540 both collapse to the XY baseline (489,423) / (416,487).
        Linear scaling from 960 missed both buttons in run10.
        """
        if key not in ("import_zip", "pipe_plus5", "bomb_plus1"):
            return None
        sw, sh = float(self.screen_w), float(self.screen_h)
        margin = max(16.0, sh * 0.025)
        if key == "import_zip":
            imp_w = max(210.0, sw * 0.21)
            imp_h = max(54.0, sh * 0.085)
            stats_left = sw - 152.0 * (sh / 540.0)
            imp_x = stats_left - imp_w - margin
            return int(round(imp_x + imp_w * 0.5)), int(round(margin + imp_h * 0.5))
        confirm_left = sw - 226.0 * (sh / 540.0)
        panel_w = min(sw * 0.62, 820.0, confirm_left - margin * 2.0)
        panel_h = max(175.0, sh * 0.28)
        px = margin
        py = sh - panel_h - margin
        header_h = max(34.0, panel_h * 0.22)
        row_h = (panel_h - header_h - 20.0) * 0.5
        inner_pad = 16.0
        name_w = panel_w * 0.22
        ctrl_start = px + inner_pad + name_w
        ctrl_w = panel_w - inner_pad * 2.0 - name_w
        gap = 8.0
        cell_w = (ctrl_w - gap * 5.0) / 6.0
        if key == "pipe_plus5":
            ry = py + header_h + 6.0
            cx = ctrl_start + 4 * (cell_w + gap)
            return int(round(cx + cell_w * 0.5)), int(round(ry + row_h * 0.5))
        if key == "bomb_plus1":
            ry = py + header_h + 6.0 + (row_h + 6.0)
            cx = ctrl_start + 3 * (cell_w + gap)
            return int(round(cx + cell_w * 0.5)), int(round(ry + row_h * 0.5))
        return None

    def xy(self, key: str) -> Tuple[int, int]:
        """Map a coordinate key to actual display pixels.

        Order: exact IMGUI overlay formula (import_zip/pipe_plus5/
        bomb_plus1, from actual W/H) -> absolute 2688x1216 reference
        scaled by (W/2688, H/1216) (utility_confirm/convenience_store/
        map_blue_block/companion_dropdown/map_settings_below) ->
        linear 960x540 baseline scaling.
        """
        ov = self._overlay_xy(key)
        if ov is not None:
            return (
                min(max(ov[0], 0), self.screen_w - 1),
                min(max(ov[1], 0), self.screen_h - 1),
            )
        if key in ABS_XY:
            ax, ay = ABS_XY[key]
            x = min(max(int(round(ax * self.screen_w / REF_W)), 0), self.screen_w - 1)
            y = min(max(int(round(ay * self.screen_h / REF_H)), 0), self.screen_h - 1)
            return x, y
        bx, by = XY[key]
        x = min(max(int(round(bx * self.sx)), 0), self.screen_w - 1)
        y = min(max(int(round(by * self.sy)), 0), self.screen_h - 1)
        return x, y

    def refresh_screen_metrics(self) -> Dict[str, Any]:
        """Read actual `wm size` / `wm density` (Override wins over Physical).

        Falls back to the configured DC_SCREEN_* profile when a query fails
        or is unparsable, so scaling never silently reverts to 960x540.
        """
        size_out = self.shell("wm size", timeout=20.0)["stdout"].strip()
        dens_out = self.shell("wm density", timeout=20.0)["stdout"].strip()
        sizes = re.findall(r"(?:Override|Physical) size:\s*(\d+)x(\d+)", size_out)
        if not sizes:
            sizes = re.findall(r"(\d+)x(\d+)", size_out)
        if sizes:  # last match: Override is printed after Physical
            w, h = int(sizes[-1][0]), int(sizes[-1][1])
            if w > 0 and h > 0:
                self.screen_w, self.screen_h = w, h
        dens = re.findall(r"(?:Override|Physical) density:\s*(\d+)", dens_out)
        if not dens:
            dens = re.findall(r"(\d+)", dens_out)
        if dens and int(dens[-1]) > 0:
            self.screen_density = int(dens[-1])
        self.log(f"wm size: {size_out!r} wm density: {dens_out!r} -> "
                 f"{self.screen_w}x{self.screen_h}@{self.screen_density} "
                 f"sx={self.sx:.4f} sy={self.sy:.4f} (baseline {BASE_W}x{BASE_H})")
        return {"wm_size": size_out, "wm_density": dens_out,
                "screen": f"{self.screen_w}x{self.screen_h}",
                "density": self.screen_density,
                "scale": {"sx": round(self.sx, 4), "sy": round(self.sy, 4)}}

    # ------------------------------------------------------------------ util
    def log(self, msg: str) -> None:
        print(f"[ci_e2e +{time.time() - self.t0:7.1f}s] {msg}", flush=True)

    def run(self, cmd: Sequence[str], timeout: float = 60.0) -> Dict[str, Any]:
        """Run a command, never raise; return rc/stdout/stderr dict."""
        try:
            cp = subprocess.run(
                list(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=timeout, text=True, errors="replace",
            )
            return {"rc": cp.returncode, "stdout": cp.stdout or "", "stderr": cp.stderr or "", "cmd": list(cmd)}
        except subprocess.TimeoutExpired as exc:
            return {"rc": -1, "stdout": (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
                    "stderr": f"timeout after {timeout}s", "cmd": list(cmd)}
        except Exception as exc:  # missing binary etc.
            return {"rc": -2, "stdout": "", "stderr": str(exc), "cmd": list(cmd)}

    def adb_cmd(self, *args: str) -> List[str]:
        cmd = [self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd + list(args)

    def adb(self, *args: str, timeout: float = 60.0) -> Dict[str, Any]:
        return self.run(self.adb_cmd(*args), timeout=timeout)

    def shell(self, shell_cmd: str, timeout: float = 30.0) -> Dict[str, Any]:
        return self.adb("shell", shell_cmd, timeout=timeout)

    def helper_cmd(self, *args: str, timeout: float = 90.0) -> Dict[str, Any]:
        cmd = [sys.executable, str(self.helper), "--adb", self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += list(args)
        res = self.run(cmd, timeout=timeout)
        parsed: Any = None
        text = res["stdout"].strip()
        start = text.find("{")
        if start >= 0:
            try:
                parsed = json.loads(text[start:])
            except json.JSONDecodeError:
                parsed = None
        res["json"] = parsed
        return res

    def dismiss_anr(self) -> None:
        """Best-effort ANR 'Wait' tap via helper; failures are ignored."""
        try:
            res = self.helper_cmd("dismiss-anr", timeout=45.0)
            j = res.get("json") or {}
            if j.get("dismissed"):
                self.log(f"dismiss-anr: tapped Wait at {j.get('tapped_xy')}")
        except Exception as exc:
            self.log(f"dismiss-anr ignored error: {exc}")

    def shot(self, slug: str) -> Dict[str, Any]:
        """Numbered screenshot into shots/ via helper (non-black validated)."""
        self.shot_no += 1
        name = f"{self.shot_no:02d}-{slug}.png"
        path = self.shots_dir / name
        res = self.helper_cmd("screencap", str(path), timeout=60.0)
        info = res.get("json") or {}
        entry = {
            "file": f"shots/{name}",
            "bytes": path.stat().st_size if path.is_file() else 0,
            "ok": bool(info.get("ok")),
            "non_black_ratio": info.get("non_black_ratio"),
            "width": info.get("width"),
            "height": info.get("height"),
        }
        if not entry["ok"]:
            # Helper still writes the PNG file; keep it as evidence as-is.
            self.log(f"shot {name}: helper ok=False bytes={entry['bytes']} (kept as evidence)")
        else:
            self.log(f"shot {name}: {entry['bytes']} bytes non_black={entry['non_black_ratio']}")
        self.shots.append(entry)
        return entry

    def tap(self, key: str, wait: float = 1.0) -> None:
        self.dismiss_anr()
        x, y = self.xy(key)
        src = (f"abs{ABS_XY[key]}@{REF_W}x{REF_H}" if key in ABS_XY
               else "overlay-formula" if self._overlay_xy(key) is not None
               else f"base {XY[key]}")
        self.log(f"tap {key} ({x},{y}) [{src} @ {self.screen_w}x{self.screen_h}]")
        self.adb("shell", "input", "tap", str(x), str(y), timeout=20.0)
        if wait > 0:
            time.sleep(wait)

    def hold_drag(self, x1, y1, x2, y2, hold=4.0, steps=6, down_settle=4.0):
        """Touch down on joystick center, settle >=1 frame so OnPointerDown
        captures the pointer even at 0.25 FPS, drag to deflected target, HOLD,
        then release UP. Prevents single-frame touch coalescing outside the
        JoystickBackground circle (which caused 0 movement in Office run1).
        Coordinates are absolute 2688x1216 reference, scaled here.
        """
        sx = self.screen_w / REF_W; sy = self.screen_h / REF_H
        pts = [(int((x1 + (x2 - x1) * i / steps) * sx),
                int((y1 + (y2 - y1) * i / steps) * sy)) for i in range(steps + 1)]
        cmds = [f"input motionevent DOWN {pts[0][0]} {pts[0][1]}", f"sleep {down_settle}"]
        cmds += [f"input motionevent MOVE {x} {y}; sleep 0.2" for x, y in pts[1:]]
        cmds.append(f"sleep {hold}")
        cmds.append(f"input motionevent UP {pts[-1][0]} {pts[-1][1]}")
        self.log(f"hold_drag {pts[0]}->{pts[-1]} down_settle={down_settle}s hold={hold}s")
        self.shell("; ".join(cmds), timeout=down_settle + hold + 45.0)

    def _image_mean_diff(self, rel_a: str, rel_b: str) -> float:
        """Mean absolute RGB pixel diff between two shots (0..255), -1 on error."""
        try:
            from PIL import Image
            pa = self.out_dir / rel_a
            pb = self.out_dir / rel_b
            ia = Image.open(pa).convert("RGB").resize((336, 152))
            ib = Image.open(pb).convert("RGB").resize((336, 152))
            ba = ia.tobytes()
            bb = ib.tobytes()
            return sum(abs(x - y) for x, y in zip(ba, bb)) / float(len(ba))
        except Exception as exc:
            self.log(f"_image_mean_diff error: {exc}")
            return -1.0

    def hold_tap(self, key: str, hold: float = 4.5) -> None:
        """Press DOWN, hold across >=1 Unity frame (0.31 FPS -> ~3.2s/frame), then UP."""
        x, y = self.xy(key)
        self.log(f"hold_tap {key} ({x},{y}) {hold:.1f}s")
        self.shell(f"input motionevent DOWN {x} {y}; sleep {hold}; "
                   f"input motionevent UP {x} {y}", timeout=hold + 30.0)

    def hold_until_marker(self, key: str, marker: str, max_hold: float = 65.0,
                          min_hold: float = 5.0, poll_interval: float = 2.5) -> bool:
        """Keep touch DOWN until DcMod logcat emits marker after baseline, then release UP.

        ONLY use for IsPressed()-style holds (e.g. BagButton), never for rising-edge
        WasPressedThisFrame() inputs (use hold_tap retry loop for those).
        """
        x, y = self.xy(key)
        baseline_ts = self._last_marker_ts(self.dcmod_logcat(), marker)
        self.log(f"hold_until_marker {key} ({x},{y}) waiting for {marker!r} "
                 f"(min={min_hold:.1f}s max={max_hold:.1f}s)")
        t_start = time.time()
        found = False
        self.shell(f"input motionevent DOWN {x} {y}", timeout=15.0)
        try:
            while time.time() - t_start < max_hold:
                time.sleep(poll_interval)
                elapsed = time.time() - t_start
                if elapsed < min_hold:
                    continue
                cur = self.dcmod_logcat()
                if self._last_marker_ts(cur, marker) > baseline_ts:
                    found = True
                    self.log(f"hold_until_marker {key}: hit {marker!r} at +{elapsed:.1f}s")
                    break
        finally:
            self.shell(f"input motionevent UP {x} {y}", timeout=15.0)
        return found

    def wait_for_marker(self, marker: str, baseline_ts: str, timeout: float = 45.0,
                        poll_interval: float = 3.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            cur = self.dcmod_logcat()
            if self._last_marker_ts(cur, marker) > baseline_ts:
                return True
            time.sleep(poll_interval)
        return self._last_marker_ts(self.dcmod_logcat(), marker) > baseline_ts

    def dcmod_logcat(self) -> str:
        """Tag-filtered DcMod logcat (tiny: ~60 lines across a 40-min run, never truncates)."""
        res = self.adb("logcat", "-d", "-v", "threadtime", "-s", "DcMod:I", "*:S", timeout=30.0)
        return res["stdout"]

    def unity_dcmod_logcat(self, tail_lines: int = 4000) -> str:
        """Tag-filtered DcMod + Unity logcat (immune to non-Unity system/audio spam)."""
        res = self.adb("logcat", "-d", "-v", "threadtime", "-t", str(tail_lines),
                       "-s", "DcMod:I", "Unity:I", "*:S", timeout=30.0)
        return res["stdout"]

    def swipe(self, a: str, b: str, duration_ms: int, wait: float = 0.5) -> None:
        x1, y1 = self.xy(a)
        x2, y2 = self.xy(b)
        self.log(f"swipe {a}({x1},{y1}) -> {b}({x2},{y2}) {duration_ms}ms")
        self.adb("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2),
                 str(duration_ms), timeout=duration_ms / 1000.0 + 20.0)
        if wait > 0:
            time.sleep(wait)

    def pid(self) -> Optional[int]:
        res = self.shell(f"pidof {PKG}", timeout=15.0)
        m = re.search(r"\d+", res["stdout"])
        value = int(m.group(0)) if (res["rc"] == 0 and m) else None
        if value is not None:
            self.game_pids.add(value)
        return value

    def logcat(self, max_age: float = 2.0, tail_lines: int = 8000) -> str:
        ts, cached = self._logcat_cache
        if cached and time.time() - ts < max_age:
            return cached
        res = self.adb("logcat", "-d", "-v", "threadtime", "-t", str(tail_lines), timeout=60.0)
        text = res["stdout"]
        self._logcat_cache = (time.time(), text)
        return text

    def _last_marker_ts(self, text: str, needle: str) -> str:
        """Latest logcat timestamp of a line containing needle ('' if none).

        Timestamp comparison (not line counting) so verdicts survive
        logcat tail truncation when a marker logs every frame.
        """
        best = ""
        for line in text.splitlines():
            if needle in line:
                m = LOG_TS_RE.match(line)
                if m and m.group(1) > best:
                    best = m.group(1)
        return best

    def _scene_events(self, text: str) -> List[Tuple[str, str]]:
        events = []
        for line in text.splitlines():
            m = SCENE_MARKER_RE.search(line)
            if m:
                ts = LOG_TS_RE.match(line)
                events.append((ts.group(1) if ts else "", m.group(1)))
        return events

    def count_game_crashes(self, text: str) -> Tuple[int, List[str]]:
        """Crash lines attributable to the game only (REVIEW §4.5).

        A line counts when it is a FATAL EXCEPTION / fatal signal /
        tombstone crash request (or an ANR of the game package) AND it
        belongs to the game: the threadtime pid field is a known game
        pid, or the line references a game pid ("pid: N" tombstone
        header, "received crash request for pid N"), or it names the
        game package. Other apps' ANRs/tombstones (run10: gms +
        wallpaper, counted as 2 while the game pid lived) never count.
        """
        lines: List[str] = []
        for line in text.splitlines():
            tomb = TOMBSTONE_CRASH_RE.search(line)
            if tomb:
                if int(tomb.group(1)) in self.game_pids:
                    lines.append(line.strip())
                continue
            if f"ANR in {PKG}" in line:
                lines.append(line.strip())
                continue
            if not CRASH_SIGNAL_RE.search(line):
                continue
            m = LOG_PID_RE.match(line)
            line_pid = int(m.group(1)) if m else None
            ref_pids = {int(p) for p in LOG_REF_PID_RE.findall(line)}
            if (line_pid in self.game_pids or ref_pids & self.game_pids
                    or PKG in line):
                lines.append(line.strip())
        return len(lines), lines

    def dump_logs(self, tag: str) -> Dict[str, Any]:
        """Filtered logs via helper; crash_count recomputed game-pid-only.

        The helper counts every crash-looking line on the device, so its
        raw count is kept as helper_crash_count_raw for transparency but
        never used as the verdict crash_count.
        """
        out = self.logs_dir / f"{tag}-filtered.log"
        res = self.helper_cmd("logs", "--tail", "0", "--out", str(out), "--json", timeout=90.0)
        j = res.get("json") or {}
        # Refresh pid once so a just-died game's pid is in the known set.
        # Count from the helper's filtered file (it keeps every
        # FATAL/SIG*/tombstone/ANR/package line) so the verdict is
        # reproducible from the uploaded evidence alone.
        self.pid()
        try:
            filtered_text = out.read_text(encoding="utf-8", errors="replace")
        except Exception:
            filtered_text = self.logcat(max_age=0, tail_lines=20000)
        crash_count, crash_lines = self.count_game_crashes(filtered_text)
        return {"file": f"logs/{out.name}", "crash_count": crash_count,
                "crash_lines": crash_lines,
                "game_pids": sorted(self.game_pids),
                "helper_crash_count_raw": j.get("crash_count"),
                "dcmod_count": j.get("dcmod_count"), "total_filtered": j.get("total_filtered")}

    # -------------------------------------------------------------- stages
    def stage(self, name: str, fn) -> Dict[str, Any]:
        """Run one stage; record pass/fail/unknown, never propagate."""
        started = time.time()
        self.log(f"=== stage {name} ===")
        try:
            result = fn() or {}
        except Exception as exc:
            result = {"status": "fail", "detail": f"exception: {exc!r}"}
            self.errors.append(f"{name}: {exc!r}")
        result.setdefault("status", "unknown")
        result["duration_sec"] = round(time.time() - started, 1)
        self.stages[name] = result
        self.log(f"=== stage {name}: {result['status']} ({result.get('detail', '')}) ===")
        return result

    # ------------------------------------------------------------ pipeline
    def st_install(self) -> Dict[str, Any]:
        apk = self.args.apk
        if not apk or not Path(apk).is_file():
            return {"status": "fail", "detail": f"APK not found: {apk!r} (pass --apk <path>)"}
        self.adb("wait-for-device", timeout=180.0)
        boot = self.shell("getprop sys.boot_completed", timeout=20.0)
        # CLS-AL00 landscape profile (env-overridable): 2688x1216 @ 440 dpi
        # matches the Mate 70's ~440 ppi, so Android dialogs
        # (ImmersiveModeConfirmation, DocumentsUI) lay out at phone scale.
        # Pre-confirm immersive mode so API 35 does not steal focus with
        # "Viewing full screen".
        self.shell(f"wm size {SCREEN_W}x{SCREEN_H}", timeout=20.0)
        self.shell(f"wm density {SCREEN_DENSITY}", timeout=20.0)
        self.shell("settings put secure immersive_mode_confirmations confirmed", timeout=20.0)
        self.shell("settings put global window_animation_scale 0", timeout=20.0)
        self.shell("settings put global transition_animation_scale 0", timeout=20.0)
        self.shell("settings put global animator_duration_scale 0", timeout=20.0)
        self.shell("settings put secure anr_show_background 0", timeout=20.0)
        # Expand logd ring buffer so a 30+ min match (~18-20 MB spam) never evicts
        # early import_dc_rpg7 / weapon / qty log markers before final dump.
        self.adb("logcat", "-G", "32M", timeout=20.0)
        self.log(f"boot_completed={boot['stdout'].strip()!r}")
        metrics = self.refresh_screen_metrics()
        res = self.adb("install", "-r", "-g", str(apk), timeout=600.0)
        ok = res["rc"] == 0 and "Success" in res["stdout"]
        return {"status": "pass" if ok else "fail",
                "detail": (res["stdout"] + res["stderr"]).strip()[-500:],
                "apk": str(apk), "apk_bytes": Path(apk).stat().st_size, **metrics}

    def st_push_zip(self) -> Dict[str, Any]:
        zip_path = self.args.zip
        if not zip_path or not Path(zip_path).is_file():
            return {"status": "fail", "detail": f"dc-rpg7 zip not found: {zip_path!r} (pass --zip <path>)"}
        name = Path(zip_path).name
        dest = f"/sdcard/Download/{name}"
        self.shell("mkdir -p /sdcard/Download", timeout=20.0)
        res = self.adb("push", str(zip_path), dest, timeout=300.0)
        ls = self.shell(f"ls -l {dest}", timeout=20.0)["stdout"].strip()
        local_size = Path(zip_path).stat().st_size
        remote_ok = str(local_size) in ls
        # Make DocumentsUI/MediaStore notice the file before SAF picking.
        self.shell("content call --uri content://media --method scan_volume --arg external_primary", timeout=60.0)
        self.shell("am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE "
                   f"-d file://{dest}", timeout=30.0)
        ok = res["rc"] == 0 and remote_ok
        return {"status": "pass" if ok else "fail", "detail": ls or res["stderr"].strip()[-300:],
                "zip": str(zip_path), "zip_bytes": local_size, "remote": dest}

    def st_launch_main_menu(self) -> Dict[str, Any]:
        self.shell(f"am force-stop {PKG}", timeout=20.0)
        self.adb("logcat", "-c", timeout=20.0)
        self._logcat_cache = (0.0, "")
        res = self.shell(f"am start -n {COMPONENT}", timeout=30.0)
        self.log(f"am start rc={res['rc']}: {(res['stdout'] + res['stderr']).strip()[-300:]}")
        if res["rc"] != 0 or "Error" in (res["stdout"] + res["stderr"]):
            fb = self.shell(f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1", timeout=30.0)
            self.log(f"monkey fallback rc={fb['rc']}")
        # Poll: logcat marker every ~2s, screenshot every 10s, pid liveness.
        deadline = time.time() + self.args.menu_timeout
        sizes: List[int] = []
        marker = False
        last_shot = 0.0
        shot_ok = False
        while time.time() < deadline:
            if MAIN_MENU_MARKER in self.logcat():
                marker = True
                break
            if time.time() - last_shot >= 10.0:
                self.dismiss_anr()
                entry = self.shot("main-menu-wait")
                sizes.append(entry["bytes"])
                shot_ok = shot_ok or entry["ok"]
                last_shot = time.time()
            time.sleep(2.0)
        self.dismiss_anr()
        # Fallback if an immersive confirmation cling still appeared: tap Got it/OK via UI tree
        self.helper_cmd("tap-text", "^(Got it|OK|知道了)$", "--regex", "--wait-sec", "2", timeout=20.0)
        time.sleep(2.0)
        entry = self.shot("main-menu")
        sizes.append(entry["bytes"])
        shot_ok = shot_ok or entry["ok"]
        pid = self.pid()
        self.dump_logs("main-menu")
        size_changed = len(set(s for s in sizes if s > 0)) > 1
        if marker and pid and shot_ok:
            status = "pass"
        elif pid and shot_ok:
            status = "unknown"  # alive + rendering, but no overlay marker in logcat
        else:
            status = "fail"
        return {"status": status,
                "detail": f"marker={marker} pid={pid} shot_ok={shot_ok} size_changed={size_changed}",
                "pid": pid, "shot_sizes": sizes}

    def st_import(self) -> Dict[str, Any]:
        self.tap("import_zip", wait=3.0)  # plan 5-15s TCG -> ~1/3 on KVM
        self.dismiss_anr()
        self.shot("import-tapped")
        log = self.logcat(max_age=0)
        tapped = "User tapped top-right [导入模组 (ZIP)] button" in log
        saf_launch = "SAF ACTION_OPEN_DOCUMENT launching" in log
        if not tapped:
            self.log("import tap marker missing; retrying tap once")
            self.tap("import_zip", wait=3.0)
            self.dismiss_anr()
            log = self.logcat(max_age=0)
            tapped = "User tapped top-right [导入模组 (ZIP)] button" in log
            saf_launch = "SAF ACTION_OPEN_DOCUMENT launching" in log
        # SAF pick via helper (its own numbered shots land in shots/).
        self.shot_no += 1
        prefix = f"{self.shot_no:02d}-saf"
        res = self.helper_cmd(
            "pick-saf", "dc-rpg7",
            "--shot-dir", str(self.shots_dir), "--shot-prefix", prefix,
            "--wait-sec", "15", "--settle-sec", "1", timeout=240.0)
        j = res.get("json") or {}
        self.log(f"pick-saf ok={j.get('ok')} matched={j.get('matched_text')!r} "
                 f"picker_closed={j.get('picker_closed')} steps={j.get('steps')}")
        # Poll for the four import log lines (plan 10-30s TCG -> poll <=30s).
        deadline = time.time() + 30.0
        found: Dict[str, bool] = {}
        while time.time() < deadline:
            log = self.logcat(max_age=0, tail_lines=20000)
            found = {m: (m in log) for m in IMPORT_LOG_MARKERS}
            if all(found.values()):
                break
            self.dismiss_anr()
            time.sleep(3.0)
        self.shot("after-import")
        logs_info = self.dump_logs("import")
        err = "Error processing selected ZIP" in self.logcat(max_age=0)
        all_found = all(found.values()) and not err
        return {"status": "pass" if (all_found and j.get("ok")) else "fail",
                "detail": f"tap_marker={tapped} saf_launch={saf_launch} pick_ok={j.get('ok')} "
                          f"markers={sum(found.values())}/4 zip_error={err}",
                "markers": found, "pick_saf": {k: j.get(k) for k in
                                               ("ok", "matched_text", "picker_closed", "steps", "error")},
                "logs": logs_info}

    def st_weapon(self) -> Dict[str, Any]:
        self.tap("play", wait=3.0)
        self.dismiss_anr()
        base = self.shot("weapon-selector")
        # run15: custom_weapons tap missed (button right edge), list never
        # switched and RPG-7 was never equipped. Verify the screen changed
        # (shot byte size) and retry nearby points on the same button.
        custom_ok = False
        for i, (cx, cy) in enumerate([(696, 1149), (696, 1115), (650, 1165)]):
            x = int(cx * self.screen_w / REF_W); y = int(cy * self.screen_h / REF_H)
            self.log(f"custom_weapons tap {i+1} ({x},{y})")
            self.adb("shell", "input", "tap", str(x), str(y), timeout=15.0)
            time.sleep(3.0)
            self.dismiss_anr()
            entry = self.shot("custom-weapons")
            if entry["bytes"] and abs(entry["bytes"] - base["bytes"]) > 2000:
                custom_ok = True
                break
        self.log(f"custom_weapons switched={custom_ok}")
        # Single custom item is vertically centred in the left list;
        # try centre first, then upper/lower candidates, stopping when
        # the screen changes (equip highlight / preview).
        prev = entry["bytes"]
        for i, (cx, cy) in enumerate([(285, 574), (285, 300), (285, 850)]):
            x = int(cx * self.screen_w / REF_W); y = int(cy * self.screen_h / REF_H)
            self.log(f"rpg7_item tap {i+1} ({x},{y})")
            self.adb("shell", "input", "tap", str(x), str(y), timeout=15.0)
            time.sleep(2.0)
            entry = self.shot("rpg7-equipped")
            if entry["bytes"] and abs(entry["bytes"] - prev) > 2000:
                break
            prev = entry["bytes"]
        self.tap("weapon_confirm", wait=3.0)
        self.dismiss_anr()
        entry = self.shot("utility-selector")
        panel = UTILITY_PANEL_MARKER in self.logcat(max_age=0)
        pid = self.pid()
        # RPG-7 row itself is only visually verifiable (no OCR): unknown unless
        # the utility panel marker proves we advanced past weapon confirm.
        status = "pass" if (panel and pid) else ("unknown" if pid and entry["ok"] else "fail")
        return {"status": status,
                "detail": f"utility_panel_marker={panel} pid={pid}; RPG-7 row/equip judged from shots",
                "pid": pid}

    def _utility_qty_latest(self) -> Optional[Tuple[int, int]]:
        """Latest (雷管, 炸药包) from the quantity-update log, or None."""
        matches = UTILITY_QTY_RE.findall(self.logcat(max_age=0, tail_lines=20000))
        if not matches:
            return None
        pipe, bomb = matches[-1]
        return int(pipe), int(bomb)

    def _tap_until_qty(self, key: str, field: int, target: int,
                       attempts_log: List[str]) -> bool:
        """Tap one quantity button until the log shows the target value.

        Closed loop (REVIEW §4.1): after each tap poll the log for up
        to 5s (0.5s interval) parsing the latest quantities; if the
        target is not reached (tap swallowed at low IMGUI fps, etc.)
        re-tap the same button, at most 3 taps for this increment.
        Overshoot fails at once -- there is no known decrement path.
        """
        label = "雷管" if field == 0 else "炸药包"
        for attempt in range(1, 4):
            current = self._utility_qty_latest()
            if current is not None and current[field] == target:
                attempts_log.append(f"{key}:already {label}={target}")
                return True
            if current is not None and current[field] > target:
                attempts_log.append(f"{key}:overshoot {label}={current[field]}>{target}")
                return False
            self.tap(key, wait=0.3)
            deadline = time.time() + 5.0
            while time.time() < deadline:
                current = self._utility_qty_latest()
                if current is not None and current[field] >= target:
                    attempts_log.append(
                        f"{key}:tap{attempt}->{label}={current[field]} "
                        f"(雷管={current[0]},炸药包={current[1]})")
                    return current[field] == target
                time.sleep(0.5)
            attempts_log.append(f"{key}:tap{attempt} no {label}={target} in 5s "
                                f"(latest={current})")
        return False

    def st_utility_qty(self) -> Dict[str, Any]:
        # Target sequence (REVIEW §4.1): 雷管 1-(+5)->6, 炸药包 1-(+1)->2-(+1)->3.
        # Any increment that cannot be confirmed in the log within
        # 3 taps fails the stage and stops the round (gate in run_all):
        # do not tap confirm, do not enter the map with wrong quantities.
        attempts: List[str] = []
        baseline = self._utility_qty_latest()
        self.log(f"utility_qty baseline={baseline} (panel default 雷管=1,炸药包=1)")
        steps = (("pipe_plus5", 0, 6), ("bomb_plus1", 1, 2), ("bomb_plus1", 1, 3))
        for key, field, target in steps:
            if not self._tap_until_qty(key, field, target, attempts):
                entry = self.shot("utility-qty-failed")
                logs_info = self.dump_logs("utility-qty-fail")
                return {"status": "fail",
                        "detail": f"qty closed-loop failed at {key} target={target} "
                                  f"latest={self._utility_qty_latest()} "
                                  f"attempts={attempts}; round stopped, confirm not tapped",
                        "pid": self.pid(), "attempts": attempts,
                        "qty_latest": self._utility_qty_latest(),
                        "logs": logs_info, "shot_bytes": entry["bytes"]}
        self.shot("utility-qty")
        latest = self._utility_qty_latest()
        qty_ok = latest == (6, 3) and UTILITY_QTY_MARKER in self.logcat(max_age=0)
        if not qty_ok:
            self.shot("utility-qty-failed")
            return {"status": "fail",
                    "detail": f"qty final latest={latest} != (6,3) attempts={attempts}; "
                              f"round stopped, confirm not tapped",
                    "pid": self.pid(), "attempts": attempts, "qty_latest": latest}
        self.tap("utility_confirm", wait=3.0)  # ABS (2156,1016)@2688
        self.dismiss_anr()
        entry = self.shot("map-selector")
        pid = self.pid()
        status = "pass" if (pid and entry["ok"]) else "fail"
        return {"status": status,
                "detail": f"qty_log_雷管6_炸药包3={qty_ok} latest={latest} pid={pid} "
                          f"attempts={attempts}; panel x6/x3 judged from utility-qty shot",
                "pid": pid, "attempts": attempts, "qty_latest": latest}

    def _wait_scene(self, timeout: float, sizes: List[int], slug: str) -> bool:
        """Poll DcMod logcat for latest scene buildIndex==target; shot every ~10s."""
        target = str(self.target_build_index)
        deadline = time.time() + timeout
        last_shot = time.time()
        while time.time() < deadline:
            events = self._scene_events(self.dcmod_logcat())
            if events and events[-1][1] == target:
                self._scene_enter_ts = events[-1][0]
                return True
            if time.time() - last_shot >= 10.0:
                self.dismiss_anr()
                sizes.append(self.shot(slug)["bytes"])
                last_shot = time.time()
            time.sleep(1.5)
        events = self._scene_events(self.dcmod_logcat())
        if events and events[-1][1] == target:
            self._scene_enter_ts = events[-1][0]
            return True
        return False

    def st_map_hud(self) -> Dict[str, Any]:
        # Select the target map tile on the 2x3 MapSelector grid, wait 4s so the
        # right-side Chinese preview panel & 确认 button render at low FPS, then
        # tap map_confirm_abs (1995,985) and poll for Active scene buildIndex==target.
        sizes: List[int] = []
        attempts: List[str] = []
        before = self.shot("map-probe-start")["bytes"]
        tile_key = f"map_{self.map_slug}"
        load_timeout = float(self.map_cfg["load_timeout"])
        stage_timeout = float(self.map_cfg["stage_timeout"])
        entered = False
        for attempt in range(1, 4):
            self.log(f"map_hud attempt {attempt}: selecting {self.map_slug} "
                     f"({self.map_cfg['zh']} / buildIndex={self.target_build_index}) "
                     f"at {self.xy(tile_key)}")
            self.tap(tile_key, wait=4.0)
            self.dismiss_anr()
            self.shot(f"map-selected-{attempt}")
            self.log(f"map_hud attempt {attempt}: tapping confirm at {self.xy('map_confirm_abs')}, "
                     f"poll buildIndex={self.target_build_index} up to {load_timeout:.0f}s")
            self.tap("map_confirm_abs", wait=2.0)
            self.shot(f"map-confirm-{attempt}")
            entered = self._wait_scene(load_timeout, sizes, "loading")
            attempts.append(f"try{attempt}:{tile_key}{self.xy(tile_key)}+confirm->scene{self.target_build_index}={entered}")
            if entered:
                break
        if not entered:
            entry = self.shot("map-probes-failed")
            logs_info = self.dump_logs("map-fail")
            return {"status": "fail",
                    "detail": f"failed entering {self.map_slug} (buildIndex={self.target_build_index}) "
                              f"attempts={attempts}; round stopped, gameplay/match not entered",
                    "pid": self.pid(), "loading_shot_sizes": sizes,
                    "attempts": attempts, "logs": logs_info,
                    "shot_bytes": entry["bytes"]}
        # Wait for BOTH Canvas/Loading fade-out (3.0 game-sec) AND RPG-7's 39-frame
        # async staging coroutine before taking hud-start or sending any HUD input!
        rpg7_ready = False
        stage_deadline = time.time() + stage_timeout
        last_stage_shot = time.time()
        self.log(f"map_hud: scene buildIndex={self.target_build_index} active; "
                 f"waiting up to {stage_timeout:.0f}s for RPG-7 staging & Loading fade-out...")
        while time.time() < stage_deadline:
            cur_log = self.unity_dcmod_logcat(tail_lines=4000)
            if any(m in cur_log for m in RPG7_EQUIPPED_MARKERS):
                rpg7_ready = True
                self.log("map_hud: RPG-7 equipped & scene ready!")
                break
            if time.time() - last_stage_shot >= 30.0:
                self.dismiss_anr()
                self.shot("loading-hud-wait")
                last_stage_shot = time.time()
            if self.pid() is None:
                break
            time.sleep(3.0)
        time.sleep(6.0)  # >=1 rendered frame settle after staging completes
        self.dismiss_anr()
        entry = self.shot("hud-start")
        pid = self.pid()
        self.dump_logs("hud")
        size_changed = entry["bytes"] != before and entry["bytes"] > 0
        status = "pass" if (pid and entry["ok"] and size_changed and rpg7_ready) else "fail"
        return {"status": status,
                "detail": f"map={self.map_slug} buildIndex={self.target_build_index} "
                          f"entered={entered} rpg7_ready={rpg7_ready} pid={pid} "
                          f"hud_bytes={entry['bytes']} map_bytes={before} "
                          f"size_changed={size_changed} attempts={attempts}; "
                          f"HUD coords/slots x6/x3 judged visually from hud-start shot",
                "pid": pid, "rpg7_ready": rpg7_ready,
                "build_index": self.target_build_index,
                "loading_shot_sizes": sizes, "attempts": attempts}

    def _fire_until_first_shot(self, attempts: int = 6) -> bool:
        """Fire rising-edge single shots until GameEventManager.TriggerFirstShot logs.

        Weapon.HandleShootingInput checks WasPressedThisFrame() (rising edge only)
        and ignores input during EquipRoutine (1.0s game-time ~= 10-25s wall-clock).
        Using discrete hold_tap pulses guarantees a fresh rising edge once canShoot==1.
        """
        hold_s = float(self.map_cfg["hold_sec"])
        for i in range(1, attempts + 1):
            if FIRST_SHOT_MARKER in self.dcmod_logcat():
                return True
            base_ts = self._last_marker_ts(self.dcmod_logcat(), FIRST_SHOT_MARKER)
            self.log(f"fire_first_shot attempt {i}/{attempts} (hold={hold_s:.1f}s)")
            self.hold_tap("fire", hold=hold_s)
            if self.wait_for_marker(FIRST_SHOT_MARKER, base_ts, timeout=12.0, poll_interval=2.0):
                return True
            if i in (2, 4):
                self.hold_tap("gun1", hold=hold_s)
                time.sleep(16.0)  # allow EquipRoutine (1.0 game-sec)
        return FIRST_SHOT_MARKER in self.dcmod_logcat()

    def st_gameplay_opening(self) -> Dict[str, Any]:
        hold_s = float(self.map_cfg["hold_sec"])
        reload_wait = float(self.map_cfg["reload_wait"])

        # 1. Unpack bag (2.5 game-sec = 8 held frames -> ~26-80s depending on scene FPS).
        # Hold continuously until WeaponManager.UnpackBag logs completion.
        unpacked = self.hold_until_marker(
            "bag_hold", BAG_UNPACKED_MARKER, max_hold=110.0, min_hold=6.0, poll_interval=2.5)
        if not unpacked:
            self.log("bag unpack marker not seen on attempt 1; retrying with 120s max hold")
            unpacked = self.hold_until_marker(
                "bag_hold", BAG_UNPACKED_MARKER, max_hold=120.0, min_hold=6.0, poll_interval=2.5)
        self._unpacked = unpacked
        # Wait for EquipRoutine (equipTime=1.0 game-sec) before pressing Fire.
        time.sleep(16.0)
        self.dismiss_anr()
        self.shot("unpack")

        # 2. Fire RPG-7 immediately via rising-edge hold_tap pulses -> starts SWAT countdown!
        first_shot = self._fire_until_first_shot(attempts=6)
        self._first_shot = first_shot
        time.sleep(6.0)
        self.shot("fire-rpg7-1")

        # Reload RPG-7 (reloadSeconds=3.4 game-sec) and fire 2nd rocket, then wait for
        # ShootingSequence to finish so canSwitch unlocks for utility slots.
        self.hold_tap("reload", hold=hold_s)
        time.sleep(reload_wait)
        self.hold_tap("fire", hold=hold_s)
        time.sleep(6.0)
        self.shot("fire-rpg7-2")
        time.sleep(18.0)  # allow ShootingSequence to finish -> unlocks slot switch

        # 3. Pipe bomb: select slot 3 (雷管 x6), press fire, wait for remaining=5.
        pipe_threw = False
        for attempt in range(1, 5):
            base_ts = self._last_marker_ts(self.dcmod_logcat(), PIPE_THREW_MARKER)
            self.hold_tap("pipe_slot", hold=hold_s)
            time.sleep(5.0)
            self.hold_tap("fire", hold=hold_s)
            if self.wait_for_marker(PIPE_THREW_MARKER, base_ts, timeout=70.0, poll_interval=3.0):
                pipe_threw = True
                self.log(f"pipe bomb throw confirmed (雷管 6->5) on attempt {attempt}")
                break
            self.log(f"pipe bomb throw marker not yet seen (attempt {attempt})")
        time.sleep(6.0)  # let MobileUIUpdater render 雷管 x5 on HUD
        self.shot("pipe-bomb-thrown")

        # 4. Bomb bag: select slot 4 (炸药包 x3), press fire, wait for remaining=2.
        bomb_threw = False
        for attempt in range(1, 5):
            base_ts = self._last_marker_ts(self.dcmod_logcat(), BOMB_THREW_MARKER)
            self.hold_tap("bomb_slot", hold=hold_s)
            time.sleep(5.0)
            self.hold_tap("fire", hold=hold_s)
            if self.wait_for_marker(BOMB_THREW_MARKER, base_ts, timeout=70.0, poll_interval=3.0):
                bomb_threw = True
                self.log(f"bomb bag throw confirmed (炸药包 3->2) on attempt {attempt}")
                break
            self.log(f"bomb bag throw marker not yet seen (attempt {attempt})")
        time.sleep(6.0)  # let MobileUIUpdater render 炸药包 x2 on HUD
        before_move_entry = self.shot("bomb-bag-thrown")

        # 5. Switch back to RPG-7 (gun1) and execute map-specific movement route
        # into unobstructed open ground / LOS of SWAT squad!
        self.hold_tap("gun1", hold=hold_s)
        time.sleep(5.0)
        before_move_entry = self.shot("before-move")
        move_entry = before_move_entry
        for mv_slug, (x1, y1, x2, y2), mv_hold in self.map_cfg["opening_moves"]:
            self.log(f"map {self.map_slug} move {mv_slug}: ({x1},{y1})->({x2},{y2}) hold={mv_hold}s")
            self.hold_drag(x1, y1, x2, y2, hold=mv_hold)
            time.sleep(4.0)
            move_entry = self.shot(mv_slug)
        move_mean_diff = self._image_mean_diff(before_move_entry["file"], move_entry["file"])
        self.log(f"movement pixel mean_diff={move_mean_diff:.3f}")
        if move_mean_diff >= 0 and move_mean_diff < 3.0:
            # Retry once with longer settle + direct in-circle touch (radius 95px)
            mv_slug, (x1, y1, x2, y2), mv_hold = self.map_cfg["opening_moves"][0]
            dx, dy = x2 - x1, y2 - y1
            mag = max(1.0, (dx * dx + dy * dy) ** 0.5)
            ix, iy = int(x1 + dx / mag * 95), int(y1 + dy / mag * 95)
            self.log(f"movement diff low ({move_mean_diff:.3f}); retrying direct in-circle drag ({ix},{iy})->({x2},{y2})")
            self.hold_drag(ix, iy, x2, y2, hold=max(22.0, mv_hold), down_settle=5.0)
            time.sleep(4.0)
            move_entry = self.shot("moved-retry")
            move_mean_diff = self._image_mean_diff(before_move_entry["file"], move_entry["file"])
            self.log(f"movement retry pixel mean_diff={move_mean_diff:.3f}")
        move_changed = (
            (move_mean_diff >= 3.0) if move_mean_diff >= 0
            else (move_entry["bytes"] > 0 and before_move_entry["bytes"] > 0
                  and move_entry["bytes"] != before_move_entry["bytes"])
        )
        pid = self.pid()
        opening_ok = bool(pid and move_entry["ok"] and unpacked and first_shot
                          and pipe_threw and bomb_threw and move_changed)
        return {"status": "pass" if opening_ok else ("unknown" if (pid and move_entry["ok"]) else "fail"),
                "detail": f"map={self.map_slug} pid={pid} unpacked={unpacked} first_shot={first_shot} "
                          f"pipe_threw_6to5={pipe_threw} bomb_threw_3to2={bomb_threw} "
                          f"move_shot_changed={move_changed} move_mean_diff={move_mean_diff:.2f}",
                "pid": pid, "unpacked": unpacked, "first_shot": first_shot,
                "pipe_threw": pipe_threw, "bomb_threw": bomb_threw,
                "move_shot_changed": move_changed, "move_mean_diff": round(move_mean_diff, 3)}

    def _scene_left_match(self, baseline_ts: str) -> Optional[str]:
        target = str(self.target_build_index)
        text = self.dcmod_logcat()
        if self._last_marker_ts(text, AFTERMATH_MARKER) > baseline_ts:
            return "aftermath"
        for ts, idx in self._scene_events(text):
            if ts > baseline_ts and idx != target:
                return idx
        return None

    def st_match_loop(self) -> Dict[str, Any]:
        # Real natural combat playthrough to SWAT kill -> PlayerHealth.Die -> AfterMath.
        # SWAT activates (timeUntilPoliceSiren + 40) game-seconds after TriggerFirstShot.
        max_sec = max(1.0, self.match_minutes * 60.0)
        events = self._scene_events(self.dcmod_logcat())
        baseline = self._scene_enter_ts or (events[-1][0] if events else "")
        deadline = time.time() + max_sec
        rounds = 0
        left_to: Optional[str] = None
        round_secs: List[float] = []
        dmg_hits = 0
        round1_move = self.map_cfg.get("round1_move")
        while time.time() < deadline:
            rounds += 1
            round_t0 = time.time()
            cur_log = self.dcmod_logcat()
            dmg_hits = cur_log.count(TAKE_DAMAGE_MARKER)
            if BAG_UNPACKED_MARKER in cur_log:
                self._unpacked = True
            if FIRST_SHOT_MARKER in cur_log:
                self._first_shot = True

            if not self._unpacked and rounds <= 2:
                self.log("match_loop: bag still not unpacked; holding bag_hold")
                self._unpacked = self.hold_until_marker(
                    "bag_hold", BAG_UNPACKED_MARKER, max_hold=110.0, min_hold=6.0)
                time.sleep(16.0)
            if not self._first_shot and rounds <= 3:
                self.log("match_loop: first shot not logged yet; firing RPG-7")
                self._first_shot = self._fire_until_first_shot(attempts=4)

            if dmg_hits > 0:
                # SWAT is actively engaging and damaging the player!
                # Stand still so hits land cleanly until PlayerHealth.Die -> AfterMath.
                self.log(f"match round {rounds}: SWAT combat active (TakeDamage hits={dmg_hits}); "
                         "standing ground until natural death")
                for _ in range(5):
                    left_to = self._scene_left_match(baseline)
                    if left_to is not None or time.time() >= deadline:
                        break
                    time.sleep(3.0)
                self.dismiss_anr()
                self.shot(f"match-swat-{rounds:02d}")
            else:
                if rounds == 1 and round1_move:
                    x1, y1, x2, y2, mh = round1_move
                    self.log(f"match round 1: executing final approach move hold={mh}s")
                    self.hold_drag(x1, y1, x2, y2, hold=mh)
                # Poll in short slices so AfterMath / TakeDamage is detected promptly.
                wait_end = min(deadline, time.time() + 20.0)
                while time.time() < wait_end:
                    left_to = self._scene_left_match(baseline)
                    if left_to is not None:
                        break
                    if self.dcmod_logcat().count(TAKE_DAMAGE_MARKER) > 0:
                        break
                    time.sleep(3.0)
                self.dismiss_anr()
                if rounds <= 3 or rounds % 5 == 0 or left_to is not None:
                    self.shot(f"match-{rounds:02d}")

            if left_to is None:
                left_to = self._scene_left_match(baseline)
            round_secs.append(round(time.time() - round_t0, 1))
            self.log(f"match round {rounds}: {round_secs[-1]}s dmg_hits={dmg_hits} left_to={left_to}")
            if left_to is not None:
                self.log(f"scene left match -> {left_to} (aftermath reached!)")
                break
            if self.pid() is None:
                self.log("pid gone during match loop")
                break
        pid = self.pid()
        cur_log = self.dcmod_logcat()
        dmg_hits = cur_log.count(TAKE_DAMAGE_MARKER)
        player_death = "AfterMath screen shown (cause=player_death)" in cur_log
        aftermath = left_to == "aftermath"
        if aftermath:
            status = "pass"
            detail = (f"natural end: AfterMath marker after {rounds} rounds "
                      f"(player_death={player_death}, take_damage_hits={dmg_hits})")
        elif left_to is not None:
            status = "unknown"
            detail = (f"scene left match -> buildIndex={left_to} after {rounds} rounds "
                      f"but no AfterMath marker; judged from aftermath shot")
        elif pid is None:
            status, detail = "fail", f"process died during match after {rounds} rounds"
        else:
            status = "fail"
            detail = (f"timeout: no AfterMath/scene-exit within "
                      f"{self.match_minutes:.0f}min ({rounds} rounds, dmg_hits={dmg_hits}); "
                      f"no surrender fallback used")
        return {"status": status, "detail": detail, "rounds": rounds,
                "left_to_build_index": left_to, "aftermath_marker": aftermath,
                "player_death": player_death, "take_damage_hits": dmg_hits,
                "round_secs": round_secs, "pid": pid}

    def st_aftermath_back(self) -> Dict[str, Any]:
        match = self.stages.get("match_loop", {})
        aftermath_shown = bool(match.get("aftermath_marker")) or \
            AFTERMATH_MARKER in self.dcmod_logcat()
        # Never fake a pass via surrender. Only allow diagnostic surrender if
        # explicitly enabled via DC_ALLOW_SURRENDER_DIAG=1 (default off).
        if (not aftermath_shown and match.get("left_to_build_index") is None
                and self.pid() is not None
                and os.environ.get("DC_ALLOW_SURRENDER_DIAG") == "1"):
            self.fallback_used = True
            before_ts = self._last_marker_ts(self.dcmod_logcat(), AFTERMATH_MARKER)
            self.hold_tap("gun1", hold=4.5)
            self.hold_tap("surrender", hold=4.5)
            self.wait_for_marker(AFTERMATH_MARKER, before_ts, timeout=30.0, poll_interval=2.0)
            aftermath_shown = self._last_marker_ts(self.dcmod_logcat(), AFTERMATH_MARKER) > before_ts

        # Let Canvas/AfterMath render completely (>=2 frames at 0.31 FPS) before shot.
        time.sleep(6.0)
        self.dismiss_anr()
        self.shot("aftermath")
        if not aftermath_shown:
            return {"status": "fail",
                    "detail": f"aftermath_marker=False pid={self.pid()} fallback_used={self.fallback_used}",
                    "pid": self.pid(), "fallback_used": self.fallback_used, "aftermath_shown": False}

        cur_log = self.dcmod_logcat()
        marker_before = self._last_marker_ts(cur_log, MAIN_MENU_MARKER)
        scene0_before = self._last_marker_ts(cur_log, "Active scene changed -> buildIndex=0")
        back_call_before = self._last_marker_ts(cur_log, BACK_TO_MENU_MARKER)

        # Tap BackToMenu dead-center (2063, 1106) @ 2688x1216. Try quick tap first
        # (Unity UI Button.OnPointerClick), then hold_tap fallback if not triggered.
        self.tap("back_to_menu", wait=4.0)
        self.dismiss_anr()
        deadline = time.time() + 120.0
        back = False
        retried_hold = False
        while time.time() < deadline:
            cur_log = self.dcmod_logcat()
            if (self._last_marker_ts(cur_log, MAIN_MENU_MARKER) > marker_before
                    or self._last_marker_ts(cur_log, "Active scene changed -> buildIndex=0") > scene0_before):
                back = True
                break
            if (not retried_hold and time.time() > deadline - 95.0
                    and self._last_marker_ts(cur_log, BACK_TO_MENU_MARKER) <= back_call_before):
                retried_hold = True
                self.log("back_to_menu not yet triggered; retrying with hold_tap(6.0s)")
                self.hold_tap("back_to_menu", hold=6.0)
            time.sleep(3.0)
        time.sleep(6.0)
        entry = self.shot("back-to-menu")
        pid = self.pid()
        if self.fallback_used:
            status = "fail"
        elif back and aftermath_shown and pid:
            status = "pass"
        elif pid and entry["ok"]:
            status = "unknown"
        else:
            status = "fail"
        return {"status": status,
                "detail": f"aftermath_marker={aftermath_shown} main_menu_marker_reappeared={back} "
                          f"pid={pid} fallback_used={self.fallback_used}",
                "pid": pid, "fallback_used": self.fallback_used,
                "aftermath_shown": aftermath_shown, "back_to_menu": back}

    # ----------------------------------------------------------------- run
    def _skip_stage(self, name: str, reason: str) -> None:
        """Record a gate-skipped stage (REVIEW §4.5) without running it."""
        self.stages[name] = {"status": "skipped", "detail": reason,
                             "duration_sec": 0.0}
        self.log(f"=== stage {name}: skipped ({reason}) ===")

    def run_all(self) -> Dict[str, Any]:
        self.stage("install", self.st_install)
        self.stage("push_zip", self.st_push_zip)
        self.stage("launch_main_menu", self.st_launch_main_menu)
        self.stage("import_dc_rpg7", self.st_import)
        self.stage("weapon_select_rpg7", self.st_weapon)
        utility = self.stage("utility_qty", self.st_utility_qty)
        if utility.get("status") == "fail":
            # Gate: wrong quantities -> stop the round, no map/match.
            for name in ("map_hud", "gameplay_opening", "match_loop",
                         "aftermath_back_to_menu"):
                self._skip_stage(name, "gate: utility_qty failed, round stopped")
            return self.finish()
        map_hud = self.stage("map_hud", self.st_map_hud)
        if map_hud.get("status") == "fail":
            # Gate: never entered the match -> no gameplay/match idling
            # on the map selector (run10 burned 12 min there).
            for name in ("gameplay_opening", "match_loop",
                         "aftermath_back_to_menu"):
                self._skip_stage(name, "gate: map_hud failed, round stopped")
            return self.finish()
        self.stage("gameplay_opening", self.st_gameplay_opening)
        self.stage("match_loop", self.st_match_loop)
        self.stage("aftermath_back_to_menu", self.st_aftermath_back)
        return self.finish()

    def finish(self) -> Dict[str, Any]:
        # Full logcat + filtered logs for artifact evidence, whatever happened.
        full = self.adb("logcat", "-d", "-v", "threadtime", timeout=120.0)
        full_path = self.logs_dir / "logcat-full.txt"
        try:
            full_path.write_text(full["stdout"], encoding="utf-8", errors="replace")
        except Exception as exc:
            self.errors.append(f"logcat-full write: {exc!r}")
        filtered = self.dump_logs("final")
        self.shot("final")
        key = ["install", "push_zip", "launch_main_menu", "import_dc_rpg7",
               "utility_qty", "map_hud", "gameplay_opening", "match_loop",
               "aftermath_back_to_menu"]
        key_status = {k: self.stages.get(k, {}).get("status", "missing") for k in key}
        if (all(v == "pass" for v in key_status.values())
                and not filtered.get("crash_count") and not self.fallback_used):
            overall = "pass"
        elif any(v in ("fail", "skipped") for v in key_status.values()) \
                or self.fallback_used:
            overall = "fail"
        else:
            overall = "unknown"
        result = {
            "schema_version": 2,
            "map": {
                "slug": self.map_slug,
                "zh": self.map_cfg["zh"],
                "en": self.map_cfg["en"],
                "scene": self.map_cfg["scene"],
                "build_index": self.target_build_index,
                "swat_game_sec": self.map_cfg["swat_game_sec"],
                "match_minutes_limit": self.match_minutes,
            },
            "started_at": datetime.fromtimestamp(self.t0, timezone.utc).astimezone().isoformat(timespec="seconds"),
            "finished_at": now_iso(),
            "duration_sec": round(time.time() - self.t0, 1),
            "package": PKG,
            "activity": ACTIVITY,
            "component": COMPONENT,
            "environment": {
                "model": "CLS-AL00",
                "device_name": "Huawei Mate 70",
                "resolution": f"{self.screen_w}x{self.screen_h}",
                "density": self.screen_density,
                "os_note": "HarmonyOS 4.3 (emulator API35 google_apis x86_64 ndk_translation)",
                "ram_gb": 12,
            },
            "screen": f"{self.screen_w}x{self.screen_h}",
            "apk": self.args.apk,
            "zip": self.args.zip,
            "serial": self.serial,
            "overall": overall,
            "key_stages": key_status,
            "fallback_used": self.fallback_used,
            "game_pids": sorted(self.game_pids),
            "crash_count": filtered.get("crash_count"),
            "stages": self.stages,
            "shots": self.shots,
            "logs": {"full": "logs/logcat-full.txt", "filtered": filtered},
            "errors": self.errors,
            "note": "unknown = only visually judgeable from shots (no OCR in CI); "
                    "script always exits 0 for artifact collection",
        }
        out = self.out_dir / "result.json"
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        self.log(f"result.json written: overall={overall} key={key_status} "
                 f"crash_count={filtered.get('crash_count')} shots={len(self.shots)}")
        return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="DeadCheck CI E2E (always exits 0)")
    p.add_argument("--apk", default=os.environ.get("DEADCHECK_APK"),
                   help="Path to DeadCheck mod APK to install")
    p.add_argument("--zip", default=os.environ.get("DC_RPG7_ZIP"),
                   help="Path to dc-rpg7 mod zip pushed to /sdcard/Download/")
    p.add_argument("--out-dir", default=os.environ.get("CI_E2E_OUT", "ci-e2e-out"),
                   help="Artifact dir containing shots/, logs/, result.json")
    p.add_argument("--serial", default=None, help="adb serial (default: ANDROID_SERIAL / only device)")
    p.add_argument("--adb", default=None, help="adb binary path")
    p.add_argument("--helper", default=None, help="dc_test_helper.py path (default: sibling)")
    p.add_argument("--map", default=os.environ.get("DC_MAP", "convenience_store"),
                   choices=sorted(MAP_CONFIGS.keys()),
                   help="Playable map slug to run end-to-end")
    p.add_argument("--menu-timeout", type=float, default=360.0,
                   help="Seconds to wait for Chinese main menu marker")
    p.add_argument("--match-minutes", type=float, default=0.0,
                   help="Max match-loop minutes before timeout fail (0 = per-map default)")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args, unknown = build_parser().parse_known_args(argv)
    e2e: Optional[E2E] = None
    try:
        e2e = E2E(args)
        if unknown:
            e2e.errors.append(f"unknown args ignored: {unknown}")
        e2e.log(f"map={e2e.map_slug} ({e2e.map_cfg['zh']} buildIndex={e2e.target_build_index} "
                f"match_limit={e2e.match_minutes:.0f}m) apk={args.apk} zip={args.zip} "
                f"out={e2e.out_dir} serial={e2e.serial}")
        e2e.run_all()
    except Exception as exc:  # last-resort evidence, still exit 0
        print(f"[ci_e2e] fatal (recorded, exit 0): {exc!r}", flush=True)
        try:
            if e2e is not None:
                e2e.errors.append(f"fatal: {exc!r}")
                e2e.finish()
            else:
                out_dir = Path(args.out_dir)
                (out_dir / "shots").mkdir(parents=True, exist_ok=True)
                (out_dir / "logs").mkdir(parents=True, exist_ok=True)
                (out_dir / "result.json").write_text(json.dumps(
                    {"overall": "fail", "fatal": repr(exc), "stages": {},
                     "environment": {
                         "model": "CLS-AL00",
                         "device_name": "Huawei Mate 70",
                         "resolution": f"{SCREEN_W}x{SCREEN_H}",
                         "density": SCREEN_DENSITY,
                         "os_note": "HarmonyOS 4.3 (emulator API35 google_apis x86_64 ndk_translation)",
                         "ram_gb": 12,
                     }},
                    ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc2:
            print(f"[ci_e2e] could not write result.json: {exc2!r}", flush=True)
    return 0  # ALWAYS 0: let CI artifact upload collect shots/logs/result.json


if __name__ == "__main__":
    raise SystemExit(main())
