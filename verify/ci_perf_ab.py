#!/usr/bin/env python3
"""Same-environment Mate 70 KVM A/B Performance Benchmark & Localization Audit.

Benchmarks Official Clean 4.2 vs ZH Mod v1.6 vs ZH Mod v1.7 on the EXACT same
Android 15 KVM emulator instance (2688x1216@440dpi, swiftshader_indirect):
  1. Clean uninstall + install + launch, measures exact boot_to_menu_sec until
     Main Menu actually renders (non-black PNG > 200 KB, not splash).
  2. Closed-loop navigation (with hold_tap fallback so even 0.25 FPS v1.6 never
     drops taps): Play -> Stock Weapon -> Utility -> Convenience Store (level1).
  3. Waits for gameplay load & Loading fade-out to complete; measures map_load_sec.
  4. Runs N identical camera-turn swipe + joystick-walk cycles simulating real-device
     Mate 70 camera-pan + movement workload.
  5. Collects ALL 4 ground-truth frame timing sources across all builds:
     - SurfaceFlinger --latency "<clean_layer_name>" (exact 3D Unity present timestamps!)
     - SurfaceFlinger layer frameNumber / currFrame counter delta (exact GPU frames!)
     - dumpsys gfxinfo <pkg> framestats
     - DcMod: Perf monotonic frame telemetry (v1.7)
     Plus meminfo, SetConstantBuffer / Swappy / Shader error / crash counts, and screenshots.
  6. For v1.7 (--ui-tour), cleanly relaunches and screenshots Main Menu, About, Settings,
     Stats, and Mod Menu (Home, Performance, Player, Weapon, Custom Mods, Community Mods).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image
except ImportError:
    Image = None

REF_W, REF_H = 2688, 1216


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_adb(explicit: Optional[str]) -> str:
    if explicit:
        return explicit
    for var in ("ADB",):
        v = os.environ.get(var, "")
        if v and os.path.isfile(v):
            return v
    for var in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        root = os.environ.get(var, "")
        cand = os.path.join(root, "platform-tools", "adb") if root else ""
        if cand and os.path.isfile(cand):
            return cand
    return shutil.which("adb") or "adb"


def pct(vals: List[float], p: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(math.ceil(len(s) * p / 100.0)) - 1))
    return round(s[idx], 2)


class PerfRunner:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.adb_bin = resolve_adb(args.adb)
        self.serial = args.serial or os.environ.get("ANDROID_SERIAL") or None
        self.helper = Path(__file__).resolve().parent / "dc_test_helper.py"
        self.out_dir = Path(args.out_dir).resolve()
        self.shots_dir = self.out_dir / "shots"
        self.logs_dir = self.out_dir / "logs"
        self.shots_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.t0 = time.time()
        self.shot_no = 0
        self.screen_w, self.screen_h = REF_W, REF_H
        self.pkg = args.pkg
        self.activity = args.activity
        self.label = args.label
        self.has_dcmod = (args.label != "official_clean")
        self.game_pids: set[int] = set()
        self._menu_shot_path: str = ""

    def log(self, msg: str) -> None:
        print(f"[perf:{self.label} +{time.time() - self.t0:6.1f}s] {msg}", flush=True)

    def run(self, cmd: Sequence[str], timeout: float = 60.0) -> Dict[str, Any]:
        try:
            cp = subprocess.run(
                list(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=timeout, text=True, errors="replace",
            )
            return {"rc": cp.returncode, "stdout": cp.stdout or "", "stderr": cp.stderr or ""}
        except subprocess.TimeoutExpired:
            return {"rc": -1, "stdout": "", "stderr": f"timeout {timeout}s"}
        except Exception as exc:
            return {"rc": -2, "stdout": "", "stderr": str(exc)}

    def adb(self, *args: str, timeout: float = 60.0) -> Dict[str, Any]:
        cmd = [self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += list(args)
        return self.run(cmd, timeout=timeout)

    def shell(self, s: str, timeout: float = 30.0) -> Dict[str, Any]:
        return self.adb("shell", s, timeout=timeout)

    def helper_cmd(self, *args: str, timeout: float = 60.0) -> Dict[str, Any]:
        cmd = [sys.executable, str(self.helper), "--adb", self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += list(args)
        res = self.run(cmd, timeout=timeout)
        txt = res["stdout"].strip()
        idx = txt.find("{")
        res["json"] = None
        if idx >= 0:
            try:
                res["json"] = json.loads(txt[idx:])
            except Exception:
                pass
        return res

    def dismiss_anr(self) -> None:
        try:
            res = self.helper_cmd("dismiss-anr", timeout=25.0)
            j = res.get("json") or {}
            if j.get("dismissed"):
                self.log(f"dismissed ANR at {j.get('tapped_xy')}")
        except Exception:
            pass

    def pt(self, x: float, y: float) -> Tuple[int, int]:
        return (
            min(max(int(round(x * self.screen_w / REF_W)), 0), self.screen_w - 1),
            min(max(int(round(y * self.screen_h / REF_H)), 0), self.screen_h - 1),
        )

    def tap_xy(self, x: float, y: float, wait: float = 1.5, tag: str = "", hold: float = 0.0) -> None:
        px, py = self.pt(x, y)
        if hold > 0.0:
            self.log(f"hold_tap {tag or 'xy'} ({px},{py}) {hold:.1f}s")
            self.shell(f"input motionevent DOWN {px} {py}; sleep {hold:.2f}; input motionevent UP {px} {py}",
                       timeout=hold + 25.0)
        else:
            self.log(f"tap {tag or 'xy'} ({px},{py})")
            self.adb("shell", "input", "tap", str(px), str(py), timeout=15.0)
        if wait > 0:
            time.sleep(wait)

    def swipe_xy(self, x1: float, y1: float, x2: float, y2: float, dur_ms: int = 500, wait: float = 0.2) -> None:
        p1, p2 = self.pt(x1, y1), self.pt(x2, y2)
        self.adb("shell", "input", "swipe", str(p1[0]), str(p1[1]), str(p2[0]), str(p2[1]), str(dur_ms),
                 timeout=dur_ms / 1000.0 + 15.0)
        if wait > 0:
            time.sleep(wait)

    def hold_drag_xy(self, x1: float, y1: float, x2: float, y2: float, hold: float = 2.5,
                     x3: Optional[float] = None, y3: Optional[float] = None, hold2: float = 0.0) -> None:
        p1 = self.pt(x1, y1)
        p2 = self.pt(x2, y2)
        cmds = [f"input motionevent DOWN {p1[0]} {p1[1]}", "sleep 0.5"]
        steps = 4
        for i in range(1, steps + 1):
            mx = int(p1[0] + (p2[0] - p1[0]) * i / steps)
            my = int(p1[1] + (p2[1] - p1[1]) * i / steps)
            cmds.append(f"input motionevent MOVE {mx} {my}; sleep 0.1")
        cmds.append(f"sleep {hold:.2f}")
        last = p2
        if x3 is not None and y3 is not None and hold2 > 0:
            p3 = self.pt(x3, y3)
            for i in range(1, 4):
                mx = int(p2[0] + (p3[0] - p2[0]) * i / 3)
                my = int(p2[1] + (p3[1] - p2[1]) * i / 3)
                cmds.append(f"input motionevent MOVE {mx} {my}; sleep 0.1")
            cmds.append(f"sleep {hold2:.2f}")
            last = p3
        cmds.append(f"input motionevent UP {last[0]} {last[1]}")
        self.shell("; ".join(cmds), timeout=hold + hold2 + 30.0)

    def shot(self, slug: str) -> Dict[str, Any]:
        self.shot_no += 1
        name = f"{self.shot_no:02d}-{slug}.png"
        path = self.shots_dir / name
        res = self.helper_cmd("screencap", str(path), timeout=45.0)
        j = res.get("json") or {}
        sz = path.stat().st_size if path.is_file() else 0
        self.log(f"shot {name}: {sz}B non_black={j.get('non_black_ratio')}")
        return {
            "file": f"shots/{name}",
            "path": str(path),
            "bytes": sz,
            "ok": bool(j.get("ok")),
            "non_black_ratio": j.get("non_black_ratio", 0.0) or 0.0,
        }

    def img_diff(self, pa: str, pb: str) -> float:
        if Image is None:
            return -1.0
        try:
            ia = Image.open(pa).convert("RGB").resize((336, 152))
            ib = Image.open(pb).convert("RGB").resize((336, 152))
            ba, bb = ia.tobytes(), ib.tobytes()
            return sum(abs(a - b) for a, b in zip(ba, bb)) / float(len(ba))
        except Exception:
            return -1.0

    def tap_until_change(self, x: float, y: float, prev_path: str, slug: str,
                         min_diff: float = 5.0, max_attempts: int = 4) -> Tuple[bool, Dict[str, Any]]:
        """Closed-loop tap with increasing hold duration so even 0.25 FPS builds never drop clicks."""
        holds = [0.0, 0.8, 2.5, 4.0]
        cur = None
        for i in range(max_attempts):
            h = holds[min(i, len(holds) - 1)]
            self.tap_xy(x, y, wait=3.5 if i == 0 else 5.0, tag=f"{slug}-try{i+1}", hold=h)
            self.dismiss_anr()
            cur = self.shot(f"{slug}" if i == 0 else f"{slug}-retry{i}")
            d = self.img_diff(prev_path, cur["path"])
            self.log(f"{slug} try{i+1} diff={d:.2f} bytes={cur['bytes']}")
            if d >= min_diff:
                return True, cur
        return False, cur or self.shot(f"{slug}-final")

    def pid(self) -> Optional[int]:
        res = self.shell(f"pidof {self.pkg}", timeout=10.0)
        m = re.search(r"\d+", res["stdout"])
        if res["rc"] == 0 and m:
            p = int(m.group(0))
            self.game_pids.add(p)
            return p
        return None

    def find_sf_layers(self) -> List[str]:
        """Return candidate SurfaceFlinger layer names (stripped of Android 15 RequestedLayerState wrapper)."""
        res = self.shell("dumpsys SurfaceFlinger --list", timeout=15.0)
        out: List[str] = []
        for raw in res["stdout"].splitlines():
            ln = raw.strip()
            if not ln or self.pkg not in ln:
                continue
            # Android 15 format: "RequestedLayerState{SurfaceView[pkg/act](BLAST)#141 parentId=140}"
            m = re.match(r"RequestedLayerState\{(.+?)\s+parentId=\d+\}", ln)
            clean = m.group(1).strip() if m else ln
            if clean not in out:
                out.append(clean)
        # Prioritize SurfaceView(BLAST), then SurfaceView, then others
        out.sort(key=lambda s: (0 if ("SurfaceView" in s and "BLAST" in s) else (1 if "SurfaceView" in s else 2)))
        return out

    def sample_sf_latency(self, layer: str) -> Tuple[Optional[int], List[Tuple[int, int, int]], str]:
        res = self.adb("shell", "dumpsys", "SurfaceFlinger", "--latency", layer, timeout=15.0)
        raw = res["stdout"]
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            return None, [], raw
        refresh_ns = None
        try:
            refresh_ns = int(lines[0])
        except ValueError:
            pass
        rows: List[Tuple[int, int, int]] = []
        for ln in lines[1:]:
            parts = ln.split()
            if len(parts) == 3:
                try:
                    a, b, c = int(parts[0]), int(parts[1]), int(parts[2])
                    if b > 0 and b < 9223372036854775807:
                        rows.append((a, b, c))
                except ValueError:
                    pass
        return refresh_ns, rows, raw

    def get_sf_layer_frame_counter(self, layer_hint: str) -> Tuple[Optional[int], str]:
        """Extract exact frameNumber / currFrame counter for our SurfaceView from dumpsys SurfaceFlinger."""
        res = self.shell("dumpsys SurfaceFlinger --layers", timeout=20.0)
        txt = res["stdout"]
        if len(txt) < 100:
            res = self.shell("dumpsys SurfaceFlinger", timeout=25.0)
            txt = res["stdout"]
        # Android 15 BLAST layer format:
        #   Layer [251] SurfaceView[pkg/act](BLAST)#251
        #     visible reason= buffer=34888019345412 frame=275 color{...}
        lines = txt.splitlines()
        snippet_lines: List[str] = []
        best_frame: Optional[int] = None
        in_blast = False
        block_remain = 0
        for ln in lines:
            if self.pkg in ln and "SurfaceView" in ln:
                snippet_lines.append(ln)
                if "BLAST" in ln:
                    in_blast = True
                    block_remain = 8
                continue
            if in_blast:
                snippet_lines.append(ln)
                block_remain -= 1
                for pat in (r"\bframe[=:]\s*(\d+)", r"frameNumber[=:]\s*(\d+)", r"currFrame[=:]\s*(\d+)"):
                    m = re.search(pat, ln)
                    if m:
                        v = int(m.group(1))
                        if best_frame is None or v > best_frame:
                            best_frame = v
                if block_remain <= 0:
                    in_blast = False
        return best_frame, "\n".join(snippet_lines[:80])

    def parse_gfxinfo(self, raw: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        patterns = {
            "total_frames": r"Total frames rendered:\s*(\d+)",
            "janky_frames": r"Janky frames:\s*(\d+)\s*\(([\d.]+)%\)",
            "p50_ms": r"50th percentile:\s*(\d+)ms",
            "p90_ms": r"90th percentile:\s*(\d+)ms",
            "p95_ms": r"95th percentile:\s*(\d+)ms",
            "p99_ms": r"99th percentile:\s*(\d+)ms",
        }
        for k, pat in patterns.items():
            m = re.search(pat, raw)
            if m:
                if k == "janky_frames":
                    out["janky_frames"] = int(m.group(1))
                    out["janky_pct"] = float(m.group(2))
                else:
                    out[k] = int(m.group(1))
        return out

    def wait_for_rendered_menu(self, max_wait: float = 210.0) -> Tuple[bool, Dict[str, Any], float]:
        """Wait until Main Menu is actually rendered (PNG > 200 KB & non-black > 0.15)."""
        t_start = time.time()
        deadline = t_start + max_wait
        prev_shot = None
        ready = False
        while time.time() < deadline:
            time.sleep(5.0)
            self.dismiss_anr()
            cur = self.shot("menu-poll")
            marker_ok = True
            if self.has_dcmod:
                lc = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
                marker_ok = ("Drawing top-right [导入模组 (ZIP)] button" in lc)
            visual_ok = (cur["bytes"] > 200_000 and cur["non_black_ratio"] > 0.15)
            self.log(f"menu wait: marker_ok={marker_ok} visual_ok={visual_ok} bytes={cur['bytes']}")
            if marker_ok and visual_ok:
                if prev_shot is not None:
                    diff = self.img_diff(prev_shot["path"], cur["path"])
                    self.log(f"menu settle diff={diff:.2f}")
                    if diff >= 0 and diff < 15.0:
                        ready = True
                        break
                prev_shot = cur
        elapsed = round(time.time() - t_start, 2)
        self.dismiss_anr()
        self.helper_cmd("tap-text", "^(Got it|OK|知道了)$", "--regex", "--wait-sec", "1", timeout=15.0)
        time.sleep(2.5)
        menu_shot = self.shot("main-menu")
        self._menu_shot_path = menu_shot["path"]
        return ready, menu_shot, elapsed

    def setup_and_launch(self) -> Dict[str, Any]:
        self.shell(f"wm size {REF_W}x{REF_H}")
        self.shell("wm density 440")
        self.shell("settings put secure immersive_mode_confirmations confirmed")
        self.shell("settings put global window_animation_scale 0")
        self.shell("settings put global transition_animation_scale 0")
        self.shell("settings put global animator_duration_scale 0")
        self.shell("settings put global anr_show_background 0")
        self.adb("logcat", "-G", "32M")

        self.adb("uninstall", self.pkg, timeout=60.0)
        time.sleep(2.0)
        self.log(f"Installing {self.args.apk} ...")
        ins = self.adb("install", "-r", "-g", self.args.apk, timeout=300.0)
        assert ins["rc"] == 0 and "Success" in ins["stdout"], f"Install failed: {ins}"
        self.log("Install OK")

        self.shell(f"am force-stop {self.pkg}")
        self.adb("logcat", "-c")
        self.shell(f"am start -n {self.pkg}/{self.activity}")

        ready, menu_shot, boot_sec = self.wait_for_rendered_menu(max_wait=210.0)
        return {
            "menu_ready": ready,
            "boot_to_menu_sec": boot_sec,
            "pid": self.pid(),
            "menu_shot": menu_shot["file"],
            "menu_bytes": menu_shot["bytes"],
        }

    def enter_convenience_store(self) -> Dict[str, Any]:
        # 1. Tap Play (700, 432) -> verify Weapon Selector opened!
        play_ok, ws_shot = self.tap_until_change(700, 432, self._menu_shot_path, "weapon-selector", min_diff=6.0)
        self.log(f"Play -> Weapon Selector ok={play_ok}")

        # 2. Select 2 stock weapons from left list (hold 0.8s so even slow v1.6 sees it)
        self.tap_xy(285, 360, wait=2.0, tag="stock-weapon-1", hold=0.8)
        self.tap_xy(285, 560, wait=2.0, tag="stock-weapon-2", hold=0.8)
        ws_sel = self.shot("weapon-selected")

        # 3. Tap Weapon Confirm (2390, 1005) -> verify Utility Selector opened!
        wc_ok, us_shot = self.tap_until_change(2390, 1005, ws_sel["path"], "utility-selector", min_diff=6.0)
        self.log(f"Weapon Confirm -> Utility Selector ok={wc_ok}")

        # 4. On Official Clean, select 2 utilities to unlock ConfirmButton
        if self.label == "official_clean":
            self.tap_xy(620, 320, wait=1.0, tag="util-1a", hold=0.5)
            self.tap_xy(620, 520, wait=1.0, tag="util-2a", hold=0.5)
            self.tap_xy(720, 320, wait=1.0, tag="util-1b", hold=0.5)
            self.tap_xy(720, 520, wait=1.0, tag="util-2b", hold=0.5)
            us_shot = self.shot("utility-selected-official")

        # 5. Tap Utility Confirm (2156, 1016) -> verify Map Selector opened!
        uc_ok, ms_shot = self.tap_until_change(2156, 1016, us_shot["path"], "map-selector", min_diff=6.0)
        self.log(f"Utility Confirm -> Map Selector ok={uc_ok}")

        # 6. Select Convenience Store (595, 280) -> Confirm (1995, 985) -> wait up to 150s for gameplay!
        entered = False
        t_load_start = time.time()
        for attempt in range(1, 4):
            self.tap_xy(595, 280, wait=4.0, tag=f"map-convenience-{attempt}", hold=1.2 if attempt > 1 else 0.6)
            self.dismiss_anr()
            sel_shot = self.shot(f"map-selected-{attempt}")
            self.tap_xy(1995, 985, wait=4.0, tag=f"map-confirm-{attempt}", hold=1.2 if attempt > 1 else 0.6)

            deadline = time.time() + 150.0
            while time.time() < deadline:
                if self.has_dcmod:
                    lc = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
                    if "Active scene changed -> buildIndex=1" in lc:
                        entered = True
                        break
                time.sleep(6.0)
                self.dismiss_anr()
                probe = self.shot(f"load-probe-{attempt}")
                d = self.img_diff(sel_shot["path"], probe["path"])
                self.log(f"load probe diff={d:.2f} bytes={probe['bytes']} non_black={probe['non_black_ratio']}")
                if not self.has_dcmod and d > 22.0 and probe["non_black_ratio"] > 0.25 and probe["bytes"] > 200_000:
                    entered = True
                    break
            if entered:
                break

        # Wait until Loading screen (black/small PNG) fades out into actual 3D gameplay!
        if entered:
            fade_deadline = time.time() + 90.0
            while time.time() < fade_deadline:
                p = self.shot("fade-wait")
                if p["bytes"] > 150_000 and p["non_black_ratio"] > 0.25:
                    break
                time.sleep(5.0)
                self.dismiss_anr()
            time.sleep(10.0)  # Extra settle so 3.0 game-sec fade completes

        map_load_sec = round(time.time() - t_load_start, 2)
        self.dismiss_anr()
        start_shot = self.shot("gameplay-start")
        return {
            "play_ok": play_ok,
            "wc_ok": wc_ok,
            "uc_ok": uc_ok,
            "entered": entered,
            "map_load_sec": map_load_sec,
            "pid": self.pid(),
            "shots": [ws_shot["file"], us_shot["file"], ms_shot["file"], start_shot["file"]],
        }

    def run_benchmark_workload(self) -> Dict[str, Any]:
        layers = self.find_sf_layers()
        sf_layer = layers[0] if layers else None
        self.log(f"SurfaceFlinger candidate layers: {layers}")

        # Pick active layer that actually responds to --latency
        active_layer = sf_layer
        sf_debug_lines = [f"Candidate layers: {layers}"]
        for cand in layers:
            rns, rows, raw = self.sample_sf_latency(cand)
            sf_debug_lines.append(f"PROBE {cand!r}: refresh_ns={rns} rows={len(rows)} raw_head={raw[:160]!r}")
            if rns is not None or rows:
                active_layer = cand
                break

        # Clear SF latency buffer & gfxinfo, record initial frameNumber counter
        self.shell(f"dumpsys gfxinfo {self.pkg} reset")
        if active_layer:
            self.adb("shell", "dumpsys", "SurfaceFlinger", "--latency-clear", active_layer, timeout=15.0)
        fc_start, fc_snip_start = self.get_sf_layer_frame_counter(active_layer or "")
        sf_debug_lines.append(f"frameCounter_start={fc_start}\n{fc_snip_start[:1200]}")

        lc_before = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
        dc_perf_before = len([ln for ln in lc_before.splitlines() if "Perf scene=" in ln])

        bench_t0 = time.time()
        all_sf_rows: Dict[int, Tuple[int, int, int]] = {}
        refresh_ns: Optional[int] = None

        cycles = self.args.cycles
        for c in range(1, cycles + 1):
            self.log(f"--- Benchmark cycle {c}/{cycles} (camera turns + joystick walk) ---")
            # 1. Camera look right & left (Martin's exact "转视角卡成PPT" workload!)
            self.swipe_xy(1500, 560, 2100, 560, dur_ms=650, wait=0.3)
            self.swipe_xy(2100, 560, 1450, 560, dur_ms=650, wait=0.3)
            self.swipe_xy(1550, 520, 2000, 480, dur_ms=550, wait=0.3)

            # 2. Walk forward + strafe right/left on joystick ("走路卡顿 + 远方建筑闪烁")
            if c % 2 == 1:
                self.hold_drag_xy(421, 921, 580, 921, hold=2.0, x3=421, y3=740, hold2=2.5)
            else:
                self.hold_drag_xy(421, 921, 421, 740, hold=2.5, x3=260, y3=921, hold2=2.0)

            # 3. Pan camera again after moving
            self.swipe_xy(1600, 540, 2150, 500, dur_ms=600, wait=0.4)
            self.swipe_xy(2050, 520, 1500, 560, dur_ms=600, wait=0.4)

            # 4. Sample SurfaceFlinger --latency every cycle so 127-frame ring buffer never wraps!
            if active_layer:
                rns, rows, raw = self.sample_sf_latency(active_layer)
                if rns:
                    refresh_ns = rns
                for r in rows:
                    all_sf_rows[r[1]] = r
                if c == 1:
                    sf_debug_lines.append(f"CYCLE1 {active_layer!r}: refresh_ns={rns} rows={len(rows)} sample={rows[:3]}")

            if c in (2, 4, cycles):
                self.dismiss_anr()
                self.shot(f"bench-cycle-{c}")

        bench_elapsed = time.time() - bench_t0
        if active_layer:
            rns, rows, _ = self.sample_sf_latency(active_layer)
            if rns:
                refresh_ns = rns
            for r in rows:
                all_sf_rows[r[1]] = r
        fc_end, fc_snip_end = self.get_sf_layer_frame_counter(active_layer or "")
        sf_debug_lines.append(f"frameCounter_end={fc_end}\n{fc_snip_end[:1200]}")
        (self.logs_dir / "sf-debug.txt").write_text("\n\n".join(sf_debug_lines), encoding="utf-8")

        # Compute SurfaceFlinger 3D Unity frame intervals
        sorted_ts = sorted(all_sf_rows.keys())
        sf_intervals_ms: List[float] = []
        for i in range(1, len(sorted_ts)):
            dt_ms = (sorted_ts[i] - sorted_ts[i - 1]) / 1e6
            if 1.0 <= dt_ms <= 30000.0:
                sf_intervals_ms.append(dt_ms)

        fc_delta = (fc_end - fc_start) if (fc_start is not None and fc_end is not None and fc_end >= fc_start) else None
        sf_stats: Dict[str, Any] = {
            "layer": active_layer,
            "refresh_ns": refresh_ns,
            "unique_frames": len(sorted_ts),
            "interval_count": len(sf_intervals_ms),
            "bench_wall_sec": round(bench_elapsed, 2),
            "frame_counter_start": fc_start,
            "frame_counter_end": fc_end,
            "frame_counter_delta": fc_delta,
            "frame_counter_fps": round(fc_delta / bench_elapsed, 2) if (fc_delta is not None and bench_elapsed > 0) else None,
        }
        if sf_intervals_ms:
            avg_ms = sum(sf_intervals_ms) / len(sf_intervals_ms)
            sf_span_sec = (sorted_ts[-1] - sorted_ts[0]) / 1e9 if len(sorted_ts) > 1 else bench_elapsed
            sf_stats.update({
                "span_sec": round(sf_span_sec, 2),
                "avg_fps": round(1000.0 / avg_ms, 2) if avg_ms > 0 else 0.0,
                "span_fps": round((len(sorted_ts) - 1) / sf_span_sec, 2) if sf_span_sec > 0 else 0.0,
                "avg_ms": round(avg_ms, 2),
                "min_ms": round(min(sf_intervals_ms), 2),
                "p50_ms": pct(sf_intervals_ms, 50),
                "p90_ms": pct(sf_intervals_ms, 90),
                "p95_ms": pct(sf_intervals_ms, 95),
                "p99_ms": pct(sf_intervals_ms, 99),
                "max_ms": round(max(sf_intervals_ms), 2),
                "gt_100ms_count": sum(1 for v in sf_intervals_ms if v > 100.0),
                "gt_500ms_count": sum(1 for v in sf_intervals_ms if v > 500.0),
                "gt_1000ms_count": sum(1 for v in sf_intervals_ms if v > 1000.0),
            })

        gfx_raw = self.shell(f"dumpsys gfxinfo {self.pkg} framestats", timeout=25.0)["stdout"]
        (self.logs_dir / "gfxinfo-framestats.txt").write_text(gfx_raw, encoding="utf-8")
        gfx_stats = self.parse_gfxinfo(gfx_raw)

        mem_raw = self.shell(f"dumpsys meminfo {self.pkg}", timeout=25.0)["stdout"]
        (self.logs_dir / "meminfo.txt").write_text(mem_raw, encoding="utf-8")
        pss_kb = None
        m_pss = re.search(r"TOTAL PSS:\s*(\d+)", mem_raw)
        if m_pss:
            pss_kb = int(m_pss.group(1))

        lc_full = self.adb("logcat", "-d", "-v", "threadtime", timeout=45.0)["stdout"]
        (self.logs_dir / "logcat-full.txt").write_text(lc_full, encoding="utf-8")

        set_cb_cnt = lc_full.count("SetConstantBuffer")
        swappy_err_cnt = lc_full.count("SwappyDisplayManager")
        shader_err_lines = [
            ln.strip() for ln in lc_full.splitlines()
            if re.search(r"Shader error|InternalErrorShader|Unsupported shader|failed to compile", ln, re.I)
        ]

        dc_perf_lines = [ln.strip() for ln in lc_full.splitlines() if "DcMod" in ln and "Perf scene=" in ln]
        dc_perf_samples = []
        for ln in dc_perf_lines[dc_perf_before:]:
            m = re.search(r"scene=(\d+)\s+fps=([\d.]+)\s+avg_ms=([\d.]+)\s+p95_ms=([\d.]+)\s+frames=(\d+)", ln)
            if m:
                dc_perf_samples.append({
                    "scene": int(m.group(1)),
                    "fps": float(m.group(2)),
                    "avg_ms": float(m.group(3)),
                    "p95_ms": float(m.group(4)),
                    "frames": int(m.group(5)),
                })

        self.pid()
        crash_lines = []
        for ln in lc_full.splitlines():
            if f"ANR in {self.pkg}" in ln:
                crash_lines.append(ln.strip())
            elif re.search(r"FATAL EXCEPTION|SIGSEGV|SIGABRT|SIGBUS|SIGILL", ln):
                if self.pkg in ln or any(f" {p} " in ln or f"pid: {p}" in ln for p in self.game_pids):
                    crash_lines.append(ln.strip())

        dc_perf_summary: Dict[str, Any] = {"sample_count": len(dc_perf_samples), "samples": dc_perf_samples}
        if dc_perf_samples:
            tot_frames = sum(s["frames"] for s in dc_perf_samples)
            weighted_avg_ms = sum(s["avg_ms"] * s["frames"] for s in dc_perf_samples) / max(1, tot_frames)
            dc_perf_summary.update({
                "total_frames": tot_frames,
                "weighted_avg_ms": round(weighted_avg_ms, 2),
                "weighted_avg_fps": round(1000.0 / weighted_avg_ms, 2) if weighted_avg_ms > 0 else 0.0,
                "max_p95_ms": round(max(s["p95_ms"] for s in dc_perf_samples), 2),
                "median_p95_ms": round(statistics.median(s["p95_ms"] for s in dc_perf_samples), 2),
            })

        return {
            "pid_alive_after": self.pid(),
            "surfaceflinger": sf_stats,
            "gfxinfo": gfx_stats,
            "dcmod_perf": dc_perf_summary,
            "total_pss_mb": round(pss_kb / 1024.0, 1) if pss_kb else None,
            "warnings": {
                "SetConstantBuffer_count": set_cb_cnt,
                "SwappyDisplayManager_count": swappy_err_cnt,
                "shader_error_count": len(shader_err_lines),
                "shader_error_samples": shader_err_lines[:10],
                "crash_count": len(crash_lines),
                "crash_samples": crash_lines[:10],
            },
        }

    def run_ui_localization_tour(self) -> Dict[str, Any]:
        """Clean relaunch UI tour to audit Chinese localization across every panel."""
        self.log("=== Starting post-benchmark UI localization tour ===")
        shots: List[str] = []
        self.shell(f"am force-stop {self.pkg}")
        time.sleep(2.0)
        self.adb("logcat", "-c")
        self.shell(f"am start -n {self.pkg}/{self.activity}")
        _, menu_shot, _ = self.wait_for_rendered_menu(max_wait=120.0)
        shots.append(menu_shot["file"])

        # 1. About (700, 600) -> Return (1330, 1110) (measured from v1.7 main-menu shot!)
        self.tap_xy(700, 600, wait=2.5, tag="tour-about", hold=0.4)
        shots.append(self.shot("tour-about")["file"])
        self.tap_xy(1330, 1110, wait=2.0, tag="tour-about-return", hold=0.4)

        # 2. Settings (700, 765) -> Return (1330, 1110)
        self.tap_xy(700, 765, wait=2.5, tag="tour-settings", hold=0.4)
        shots.append(self.shot("tour-settings")["file"])
        self.tap_xy(1330, 1110, wait=2.0, tag="tour-settings-return", hold=0.4)

        # 3. Stats (2170, 140) -> Return (1330, 1110)
        self.tap_xy(2170, 140, wait=2.5, tag="tour-stats", hold=0.4)
        shots.append(self.shot("tour-stats")["file"])
        self.tap_xy(1330, 1110, wait=2.0, tag="tour-stats-return", hold=0.4)

        # 4. Open Mod Menu pill (1270, 62) -> capture Home, Performance, Player, Weapon, Custom Mods, Community Mods!
        self.tap_xy(1270, 62, wait=2.5, tag="tour-modmenu-open", hold=0.4)
        shots.append(self.shot("tour-modmenu-home")["file"])

        # Sidebar buttons measured from 18-tour-modmenu-tab2.png @2688x1216:
        for slug, (sx, sy) in [
            ("tour-modmenu-perf", (590, 325)),
            ("tour-modmenu-player", (590, 445)),
            ("tour-modmenu-weapon", (590, 525)),
            ("tour-modmenu-visual", (590, 720)),
            ("tour-modmenu-settings", (590, 965)),
            ("tour-modmenu-custom", (1230, 82)),
            ("tour-modmenu-community", (1550, 82)),
        ]:
            self.tap_xy(sx, sy, wait=2.0, tag=slug, hold=0.3)
            shots.append(self.shot(slug)["file"])

        return {"shots": shots}

    def run_all(self) -> Dict[str, Any]:
        setup = self.setup_and_launch()
        enter = self.enter_convenience_store()
        bench = self.run_benchmark_workload()
        tour = self.run_ui_localization_tour() if self.args.ui_tour else None
        result = {
            "timestamp": now_iso(),
            "label": self.label,
            "pkg": self.pkg,
            "apk": self.args.apk,
            "setup": setup,
            "enter": enter,
            "benchmark": bench,
            "ui_tour": tour,
        }
        (self.out_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        self.log("=== BENCHMARK SUMMARY ===")
        self.log(json.dumps({
            "label": self.label,
            "boot_to_menu_sec": setup.get("boot_to_menu_sec"),
            "entered": enter["entered"],
            "map_load_sec": enter.get("map_load_sec"),
            "sf": bench["surfaceflinger"],
            "dcmod_perf": {k: v for k, v in bench["dcmod_perf"].items() if k != "samples"},
            "warnings": bench["warnings"],
        }, indent=2, ensure_ascii=False))
        return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apk", required=True)
    ap.add_argument("--label", required=True, choices=["official_clean", "v1_6", "v1_7"])
    ap.add_argument("--pkg", required=True)
    ap.add_argument("--activity", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cycles", type=int, default=6)
    ap.add_argument("--ui-tour", action="store_true")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--adb", default=None)
    args = ap.parse_args()
    runner = PerfRunner(args)
    try:
        runner.run_all()
    except Exception as exc:
        print(f"[perf:{args.label}] ERROR: {exc!r}", flush=True)
        err_path = Path(args.out_dir) / "result.json"
        err_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.write_text(json.dumps({"label": args.label, "error": repr(exc)}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
