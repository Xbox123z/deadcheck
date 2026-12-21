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
convenience_store / map_confirm / map_settings_below use absolute
2688x1216 reference points scaled by (W/2688, H/1216). Sibling
dc_test_helper.py subcommands
(dismiss-anr / screencap / pick-saf / logs). No OCR is available in CI, so
stage verdicts rely on logcat markers, pid liveness, screenshot validity
(helper non-black check) and screenshot byte-size changes. Stages that can
only be judged visually are reported as "unknown" with screenshot evidence,
never as a fabricated pass.

Contract: ALWAYS exits 0 so the CI artifact upload (shots/, logs/,
result.json) runs even when a stage fails. Every stage failure is recorded
in result.json and execution continues to the next stage for evidence.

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

# Baseline 960x540 coordinates; NEVER tap these raw -- go through E2E.xy().
XY = {
    "import_zip": (687, 43),
    "play": (238, 192),
    "custom_weapons": (305, 509),
    "rpg7_item": (125, 255),
    "weapon_confirm": (831, 447),
    "pipe_plus5": (489, 423),      # 雷管 +5 : 1 -> 6 (xy: overlay formula)
    "bomb_plus1": (416, 487),      # 炸药包 +1 x2 : 1 -> 3 (xy: overlay formula)
    "utility_confirm": (845, 451),
    "convenience_store": (147, 125),  # 960 ref only; xy: ABS_XY (605,275)@2688
    "map_confirm": (770, 436),        # xy: ABS_XY (2156,982)@2688 (same scaled)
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
    "menu": (886, 54),
    "surrender": (203, 70),
    "back_to_menu": (767, 469),
}

# Absolute reference points measured on run10 screenshots at 2688x1216
# (CLS-AL00). xy() scales them by (W/2688, H/1216), so 960x540 stays
# proportional: convenience_store -> (216,122), map_confirm -> (770,436),
# map_settings_below -> (539,436). Linear 960-baseline scaling put
# convenience_store at (412,281)@2688 -- left of the actual tile centre
# (605,275) -- and there is no visible confirm button at (2156,982)
# (settings panel sits right-of-centre, ~x1274-1744, bottom ~y900), so
# st_map_hud probes map_confirm and below-settings only as fallbacks.
REF_W, REF_H = 2688, 1216
ABS_XY = {
    "convenience_store": (605, 275),
    "map_confirm": (2156, 982),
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
        self._logcat_cache: Tuple[float, str] = (0.0, "")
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
        scaled by (W/2688, H/1216) (convenience_store/map_confirm/
        map_settings_below) -> linear 960x540 baseline scaling.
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
        x, y = self.xy(key)
        src = (f"abs{ABS_XY[key]}@{REF_W}x{REF_H}" if key in ABS_XY
               else f"base {XY[key]}")
        self.log(f"tap {key} ({x},{y}) [{src} @ {self.screen_w}x{self.screen_h}]")
        self.adb("shell", "input", "tap", str(x), str(y), timeout=20.0)
        if wait > 0:
            time.sleep(wait)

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
        return int(m.group(0)) if (res["rc"] == 0 and m) else None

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

    def dump_logs(self, tag: str) -> Dict[str, Any]:
        """Filtered logs via helper + return crash_count."""
        out = self.logs_dir / f"{tag}-filtered.log"
        res = self.helper_cmd("logs", "--tail", "0", "--out", str(out), "--json", timeout=90.0)
        j = res.get("json") or {}
        return {"file": f"logs/{out.name}", "crash_count": j.get("crash_count"),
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
        self.shot("weapon-selector")
        self.tap("custom_weapons", wait=3.0)  # plan 5-10s -> ~1/3
        self.shot("custom-weapons")
        self.tap("rpg7_item", wait=2.0)
        self.shot("rpg7-equipped")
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

    def st_utility_qty(self) -> Dict[str, Any]:
        self.tap("pipe_plus5", wait=1.0)          # 雷管 1+5=6
        self.tap("bomb_plus1", wait=1.0)          # 炸药包 1+1=2
        self.tap("bomb_plus1", wait=1.0)          # 炸药包 2+1=3
        self.shot("utility-qty")
        qty_ok = UTILITY_QTY_MARKER in self.logcat(max_age=0)
        self.tap("utility_confirm", wait=3.0)
        self.dismiss_anr()
        entry = self.shot("map-selector")
        pid = self.pid()
        status = "pass" if qty_ok else ("unknown" if pid and entry["ok"] else "fail")
        return {"status": status,
                "detail": f"qty_log_雷管6_炸药包3={qty_ok} pid={pid}", "pid": pid}

    def _wait_scene1(self, timeout: float, sizes: List[int], slug: str) -> bool:
        """Poll logcat for latest scene buildIndex==1; shot every ~10s."""
        deadline = time.time() + timeout
        last_shot = time.time()
        while time.time() < deadline:
            scenes = SCENE_MARKER_RE.findall(self.logcat())
            if scenes and scenes[-1] == "1":
                return True
            if time.time() - last_shot >= 10.0:
                self.dismiss_anr()
                sizes.append(self.shot(slug)["bytes"])
                last_shot = time.time()
            time.sleep(1.5)
        scenes = SCENE_MARKER_RE.findall(self.logcat(max_age=0))
        return bool(scenes and scenes[-1] == "1")

    def st_map_hud(self) -> Dict[str, Any]:
        # Run10: linear convenience_store (412,281)@2688 missed the tile
        # (actual centre ~(605,275)) and map_confirm (2156,982) has no
        # visible button -- settings panel is right-of-centre with no
        # confirm under it. So: tap the tile (ABS_XY), screenshot, poll
        # scene; only if still not scene1, re-tap the tile (select-then-
        # confirm), then probe the old right-bottom point and below the
        # settings panel, polling scene after each. First hit wins;
        # later probes are skipped once scene1 is seen.
        sizes: List[int] = []
        attempts: List[str] = []
        self.tap("convenience_store", wait=1.5)
        attempts.append(f"convenience_store{self.xy('convenience_store')}")
        self.shot("map-selected")
        before = self.shots[-1]["bytes"] if self.shots else 0
        scene1 = self._wait_scene1(6.0, sizes, "loading")
        # (key, shot slug, poll seconds) fallbacks, in order.
        for key, slug, poll in (
            ("convenience_store", "map-selected-2", 20.0),
            ("map_confirm", "map-confirm-probe", 20.0),
            ("map_settings_below", "map-settings-below-probe", 25.0),
        ):
            if scene1:
                break
            self.log(f"map_hud: no scene1 yet; probing {key} {self.xy(key)}")
            self.tap(key, wait=1.5)
            attempts.append(f"{key}{self.xy(key)}")
            self.shot(slug)
            scene1 = self._wait_scene1(poll, sizes, "loading")
        time.sleep(3.0)  # let HUD settle after scene switch
        self.dismiss_anr()
        entry = self.shot("hud-start")
        pid = self.pid()
        self.dump_logs("hud")
        status = "pass" if (scene1 and pid and entry["ok"]) else \
            ("unknown" if pid and entry["ok"] else "fail")
        return {"status": status,
                "detail": f"scene_buildIndex1={scene1} pid={pid} hud_bytes={entry['bytes']} "
                          f"pre_load_bytes={before} size_changed={entry['bytes'] != before} "
                          f"attempts={attempts}",
                "pid": pid, "loading_shot_sizes": sizes, "attempts": attempts}

    def st_gameplay_opening(self) -> Dict[str, Any]:
        # Unpack: long-press bag 3.5s (unpack ~2.5s), then settle.
        x, y = self.xy("bag_hold")
        self.log(f"hold bag ({x},{y}) 3500ms")
        self.adb("shell", "input", "swipe", str(x), str(y), str(x), str(y), "3500",
                 timeout=30.0)
        time.sleep(3.0)
        self.dismiss_anr()
        self.shot("unpack")
        # Move forward, fire RPG-7, reload (3.4s), fire again.
        self.swipe("joystick", "joystick_fwd", 3000)
        self.swipe("aim_from", "aim_to", 400)
        self.tap("fire", wait=2.0)
        self.shot("fire-rpg7-1")
        self.tap("reload", wait=4.0)
        self.tap("fire", wait=2.0)
        self.shot("fire-rpg7-2")
        # Pipe bomb: select slot, throw with fire.
        self.tap("pipe_slot", wait=1.5)
        self.tap("fire", wait=2.0)
        self.shot("pipe-bomb-thrown")
        # Bomb bag: select slot, throw/place with fire.
        self.tap("bomb_slot", wait=1.5)
        self.tap("fire", wait=2.0)
        entry = self.shot("bomb-bag-thrown")
        # Switch back to gun1 (RPG-7) so match loop fires weapon & surrender works
        self.tap("gun1", wait=1.5)
        pid = self.pid()
        # Explosion / count decrement are visual-only without OCR.
        return {"status": "unknown" if (pid and entry["ok"]) else "fail",
                "detail": f"pid={pid}; unpack/fire/reload/throws judged from shots",
                "pid": pid}

    def _scene_left_match(self, baseline_ts: str) -> Optional[str]:
        text = self.logcat()
        if self._last_marker_ts(text, AFTERMATH_MARKER) > baseline_ts:
            return "aftermath"
        for ts, idx in self._scene_events(text):
            if ts > baseline_ts and idx != "1":
                return idx
        return None

    def st_match_loop(self) -> Dict[str, Any]:
        max_sec = max(1.0, self.args.match_minutes * 60.0)
        events = self._scene_events(self.logcat(max_age=0))
        baseline = events[-1][0] if events else ""
        deadline = time.time() + max_sec
        rounds = 0
        left_to: Optional[str] = None
        while time.time() < deadline:
            rounds += 1
            self.swipe("joystick", "joystick_fwd", 3000)
            self.swipe("aim_from", "aim_to", 400)
            self.tap("fire", wait=1.5)
            if rounds % 3 == 0:
                self.tap("reload", wait=3.5)
            self.dismiss_anr()
            self.shot(f"match-{rounds:02d}")
            left_to = self._scene_left_match(baseline)
            if left_to is not None:
                self.log(f"scene left match -> buildIndex={left_to} (aftermath candidate)")
                break
            if self.pid() is None:
                self.log("pid gone during match loop")
                break
            # Pace rounds to ~30s between screenshots.
            remaining = deadline - time.time()
            if remaining > 0:
                time.sleep(min(22.0, remaining))
        pid = self.pid()
        if left_to is not None:
            status = "pass"
            detail = f"natural end: scene -> buildIndex={left_to} after {rounds} rounds"
        elif pid is None:
            status, detail = "fail", f"process died during match after {rounds} rounds"
        else:
            status = "unknown"
            detail = f"no scene-exit log within {self.args.match_minutes}min ({rounds} rounds); fallback next"
        return {"status": status, "detail": detail, "rounds": rounds,
                "left_to_build_index": left_to, "pid": pid}

    def st_aftermath_back(self) -> Dict[str, Any]:
        match = self.stages.get("match_loop", {})
        aftermath_shown = (match.get("status") == "pass")
        if not aftermath_shown and self.pid() is not None:
            # Plan fallback after timeout: ensure gun1 held, tap HUD surrender directly
            # (surrender is on mobile_hud, NOT inside pause menu), wait for 2s AfterMath delay.
            self.fallback_used = True
            before_ts = self._last_marker_ts(self.logcat(max_age=0), AFTERMATH_MARKER)
            self.tap("gun1", wait=1.0)
            self.tap("surrender", wait=6.0)
            self.dismiss_anr()
            deadline_am = time.time() + 15.0
            while time.time() < deadline_am:
                if self._last_marker_ts(self.logcat(max_age=0), AFTERMATH_MARKER) > before_ts:
                    aftermath_shown = True
                    break
                time.sleep(1.5)
        time.sleep(2.0)
        self.shot("aftermath")
        marker_before = self._last_marker_ts(self.logcat(max_age=0), MAIN_MENU_MARKER)
        scene0_before = self._last_marker_ts(self.logcat(max_age=0), "Active scene changed -> buildIndex=0")
        self.tap("back_to_menu", wait=4.0)
        self.dismiss_anr()
        deadline = time.time() + 30.0
        back = False
        while time.time() < deadline:
            cur_log = self.logcat(max_age=0)
            if (self._last_marker_ts(cur_log, MAIN_MENU_MARKER) > marker_before
                    or self._last_marker_ts(cur_log, "Active scene changed -> buildIndex=0") > scene0_before):
                back = True
                break
            time.sleep(2.0)
        entry = self.shot("back-to-menu")
        pid = self.pid()
        status = "pass" if (back and pid) else ("unknown" if pid and entry["ok"] else "fail")
        return {"status": status,
                "detail": f"aftermath_marker={aftermath_shown} main_menu_marker_reappeared={back} pid={pid} fallback_used={self.fallback_used}",
                "pid": pid, "fallback_used": self.fallback_used, "aftermath_shown": aftermath_shown}

    # ----------------------------------------------------------------- run
    def run_all(self) -> Dict[str, Any]:
        self.stage("install", self.st_install)
        self.stage("push_zip", self.st_push_zip)
        self.stage("launch_main_menu", self.st_launch_main_menu)
        self.stage("import_dc_rpg7", self.st_import)
        self.stage("weapon_select_rpg7", self.st_weapon)
        self.stage("utility_qty", self.st_utility_qty)
        self.stage("map_hud", self.st_map_hud)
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
               "utility_qty", "map_hud", "aftermath_back_to_menu"]
        key_status = {k: self.stages.get(k, {}).get("status", "missing") for k in key}
        if all(v == "pass" for v in key_status.values()) and not filtered.get("crash_count"):
            overall = "pass"
        elif any(v == "fail" for v in key_status.values()):
            overall = "fail"
        else:
            overall = "unknown"
        result = {
            "schema_version": 1,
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
    p.add_argument("--menu-timeout", type=float, default=360.0,
                   help="Seconds to wait for Chinese main menu marker")
    p.add_argument("--match-minutes", type=float, default=12.0,
                   help="Max match-loop minutes before surrender fallback")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args, unknown = build_parser().parse_known_args(argv)
    e2e: Optional[E2E] = None
    try:
        e2e = E2E(args)
        if unknown:
            e2e.errors.append(f"unknown args ignored: {unknown}")
        e2e.log(f"apk={args.apk} zip={args.zip} out={e2e.out_dir} serial={e2e.serial}")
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
