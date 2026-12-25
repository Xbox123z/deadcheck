#!/usr/bin/env python3
"""Same-environment Mate 70 KVM A/B Performance Benchmark & Localization Audit.

Benchmarks Official Clean 4.2 vs ZH Mod v1.6 vs ZH Mod v1.7 on the EXACT same
Android emulator instance (2688x1216@440dpi, swiftshader_indirect):
  1. Installs APK cleanly, launches main menu, captures main-menu shot.
  2. Navigates Play -> Weapon Selector -> Utility Selector -> Map Selector
     -> Convenience Store (level1) using identical stock loadout across all builds.
  3. Waits for gameplay load & Loading fade-out to complete.
  4. Runs 6 identical camera-turn swipe + joystick-walk cycles (~80s total),
     directly simulating real-device Mate 70 camera-pan + movement workload.
  5. Collects ALL 3 ground-truth frame timing sources:
     - SurfaceFlinger --latency on the game's SurfaceView layer (exact 3D Unity frame intervals!)
     - dumpsys gfxinfo <pkg> framestats
     - DcMod: Perf monotonic frame telemetry (when present, e.g. v1.7)
     Plus meminfo, logcat warning/error counts (SetConstantBuffer, Swappy, Shader errors, crashes),
     and mid-benchmark screenshots to inspect distant buildings & HUD rendering.
  6. For v1.7 (when --ui-tour is passed), performs a post-benchmark clean relaunch
     UI tour capturing Main Menu, Mod Menu (multiple tabs), Settings, About, Stats,
     Weapon Selector, Utility Selector, and Map Selector to audit Chinese localization.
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

    def log(self, msg: str) -> None:
        print(f"[perf:{self.label} +{time.time() - self.t0:6.1f}s] {msg}", flush=True)

    def run(self, cmd: Sequence[str], timeout: float = 60.0) -> Dict[str, Any]:
        try:
            cp = subprocess.run(
                list(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=timeout, text=True, errors="replace",
            )
            return {"rc": cp.returncode, "stdout": cp.stdout or "", "stderr": cp.stderr or ""}
        except subprocess.TimeoutExpired as exc:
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

    def tap_xy(self, x: float, y: float, wait: float = 1.5, tag: str = "") -> None:
        px, py = self.pt(x, y)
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
            "non_black_ratio": j.get("non_black_ratio", 0.0),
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

    def pid(self) -> Optional[int]:
        res = self.shell(f"pidof {self.pkg}", timeout=10.0)
        m = re.search(r"\d+", res["stdout"])
        if res["rc"] == 0 and m:
            p = int(m.group(0))
            self.game_pids.add(p)
            return p
        return None

    def find_sf_layer(self) -> Optional[str]:
        res = self.shell("dumpsys SurfaceFlinger --list", timeout=15.0)
        lines = [ln.strip() for ln in res["stdout"].splitlines() if ln.strip()]
        # Prefer SurfaceView BLAST or SurfaceView containing pkg
        cands = [ln for ln in lines if self.pkg in ln and "SurfaceView" in ln]
        for pref in ("BLAST", "#0", "SurfaceView"):
            for c in cands:
                if pref in c:
                    return c
        if cands:
            return cands[0]
        # Fallback: any layer containing pkg
        pkg_lines = [ln for ln in lines if self.pkg in ln]
        return pkg_lines[-1] if pkg_lines else None

    def sample_sf_latency(self, layer: Optional[str]) -> Tuple[Optional[int], List[Tuple[int, int, int]]]:
        if not layer:
            return None, []
        res = self.adb("shell", "dumpsys", "SurfaceFlinger", "--latency", layer, timeout=15.0)
        lines = [ln.strip() for ln in res["stdout"].splitlines() if ln.strip()]
        if not lines:
            return None, []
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
                    # Valid completed frame: actualPresentTime > 0 and < INT64_MAX
                    if b > 0 and b < 9223372036854775807:
                        rows.append((a, b, c))
                except ValueError:
                    pass
        return refresh_ns, rows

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
        # Also parse PROFILEDATA csv rows if present
        prof_ms: List[float] = []
        in_prof = False
        for ln in raw.splitlines():
            if ln.startswith("PROFILEDATA"):
                in_prof = True
                continue
            if in_prof:
                if ln.startswith("---PROFILEDATA---"):
                    if prof_ms:
                        break
                    continue
                cols = ln.strip().split(",")
                if len(cols) >= 14 and cols[0].isdigit():
                    try:
                        intended = int(cols[1])
                        completed = int(cols[13])
                        if completed > intended and (completed - intended) < 60_000_000_000:
                            prof_ms.append((completed - intended) / 1e6)
                    except ValueError:
                        pass
        out["profiledata_count"] = len(prof_ms)
        if prof_ms:
            out["profiledata_avg_ms"] = round(sum(prof_ms) / len(prof_ms), 2)
            out["profiledata_p95_ms"] = pct(prof_ms, 95)
        return out

    def setup_and_launch(self) -> Dict[str, Any]:
        self.shell(f"wm size {REF_W}x{REF_H}")
        self.shell("wm density 440")
        self.shell("settings put secure immersive_mode_confirmations confirmed")
        self.shell("settings put global window_animation_scale 0")
        self.shell("settings put global transition_animation_scale 0")
        self.shell("settings put global animator_duration_scale 0")
        self.shell("settings put global anr_show_background 0")
        self.adb("logcat", "-G", "32M")

        # Clean uninstall previous install so every build starts with identical state
        self.adb("uninstall", self.pkg, timeout=60.0)
        time.sleep(2.0)
        self.log(f"Installing {self.args.apk} ...")
        ins = self.adb("install", "-r", "-g", self.args.apk, timeout=300.0)
        assert ins["rc"] == 0 and "Success" in ins["stdout"], f"Install failed: {ins}"
        self.log("Install OK")

        self.shell(f"am force-stop {self.pkg}")
        self.adb("logcat", "-c")
        self.shell(f"am start -n {self.pkg}/{self.activity}")

        # Wait for Main Menu
        deadline = time.time() + 120.0
        prev_shot = None
        menu_ready = False
        while time.time() < deadline:
            if self.has_dcmod:
                lc = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=20.0)["stdout"]
                if "Drawing top-right [导入模组 (ZIP)] button" in lc:
                    menu_ready = True
                    break
            else:
                time.sleep(6.0)
                self.dismiss_anr()
                cur = self.shot("menu-poll")
                if cur["ok"] and (cur["non_black_ratio"] or 0.0) > 0.10:
                    if prev_shot is not None:
                        diff = self.img_diff(prev_shot["path"], cur["path"])
                        self.log(f"official menu poll diff={diff:.2f}")
                        if diff >= 0 and diff < 12.0:
                            menu_ready = True
                            break
                    prev_shot = cur
                continue
            time.sleep(2.5)
        self.dismiss_anr()
        self.helper_cmd("tap-text", "^(Got it|OK|知道了)$", "--regex", "--wait-sec", "1", timeout=15.0)
        time.sleep(3.0)
        menu_shot = self.shot("main-menu")
        return {"menu_ready": menu_ready, "pid": self.pid(), "menu_shot": menu_shot["file"]}

    def enter_convenience_store(self) -> Dict[str, Any]:
        # 1. Tap Play (666, 432)
        self.tap_xy(666, 432, wait=4.0, tag="play")
        self.dismiss_anr()
        ws_shot = self.shot("weapon-selector")

        # 2. Select 2 stock weapons from left scroll list (works identically on Official/v1.6/v1.7)
        self.tap_xy(285, 360, wait=1.5, tag="stock-weapon-1")
        self.tap_xy(285, 560, wait=1.5, tag="stock-weapon-2")
        self.shot("weapon-selected")
        self.tap_xy(2390, 1005, wait=4.0, tag="weapon-confirm")
        self.dismiss_anr()
        us_shot = self.shot("utility-selector")

        # 3. Utility selector: select 2 utilities so ConfirmButton unlocks on Official Clean too!
        # Canvas/Utility Selector/Scroll is centered at x~613, content x~613..730; tap 2 utility rows.
        if self.label == "official_clean":
            # Tap Pipe Bomb & Bomb Bag (try both center-left and center-right of scroll items)
            self.tap_xy(620, 320, wait=1.2, tag="util-item-1a")
            self.tap_xy(620, 520, wait=1.2, tag="util-item-2a")
            self.tap_xy(720, 320, wait=1.2, tag="util-item-1b")
            self.tap_xy(720, 520, wait=1.2, tag="util-item-2b")
            self.shot("utility-selected-official")

        # Tap Utility Confirm (2156, 1016)
        self.tap_xy(2156, 1016, wait=4.0, tag="utility-confirm")
        self.dismiss_anr()
        ms_shot = self.shot("map-selector")

        # Check if Utility Selector didn't advance on Official Clean (fallback tap coordinates)
        if self.label == "official_clean":
            diff_um = self.img_diff(us_shot["path"], ms_shot["path"])
            self.log(f"official util->map diff={diff_um:.2f}")
            if diff_um >= 0 and diff_um < 5.0:
                self.log("Official Utility Selector still open; trying alternate scroll positions")
                for ux, uy in [(320, 340), (320, 520), (500, 360), (500, 540), (620, 420), (620, 620)]:
                    self.tap_xy(ux, uy, wait=0.8, tag="util-retry")
                self.tap_xy(2156, 1016, wait=4.0, tag="utility-confirm-retry")
                ms_shot = self.shot("map-selector-retry")

        # 4. Select Convenience Store (595, 280) -> wait 3s -> Confirm (1995, 985)
        entered = False
        for attempt in range(1, 4):
            self.tap_xy(595, 280, wait=3.5, tag=f"map-convenience-{attempt}")
            self.dismiss_anr()
            sel_shot = self.shot(f"map-selected-{attempt}")
            self.tap_xy(1995, 985, wait=3.0, tag=f"map-confirm-{attempt}")

            # Wait up to 90s for scene 1 to enter & finish Loading fade-out
            deadline = time.time() + 90.0
            while time.time() < deadline:
                if self.has_dcmod:
                    lc = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
                    if "Active scene changed -> buildIndex=1" in lc:
                        entered = True
                        break
                else:
                    time.sleep(6.0)
                    self.dismiss_anr()
                    probe = self.shot(f"load-probe-{attempt}")
                    d = self.img_diff(sel_shot["path"], probe["path"])
                    self.log(f"official load probe diff={d:.2f} non_black={probe['non_black_ratio']}")
                    if d > 22.0 and (probe["non_black_ratio"] or 0.0) > 0.25:
                        entered = True
                        break
                    continue
                time.sleep(2.5)
            if entered:
                break

        # Settle time after entering scene 1 so Loading overlay (3.0 game-sec) completely fades out
        self.log(f"Map entered={entered}; settling 25s for Loading fade-out...")
        time.sleep(25.0)
        self.dismiss_anr()
        start_shot = self.shot("gameplay-start")
        return {
            "entered": entered,
            "pid": self.pid(),
            "shots": [ws_shot["file"], us_shot["file"], ms_shot["file"], start_shot["file"]],
        }

    def run_benchmark_workload(self) -> Dict[str, Any]:
        sf_layer = self.find_sf_layer()
        self.log(f"SurfaceFlinger layer: {sf_layer!r}")

        # Reset gfxinfo & clear SF latency ring buffer
        self.shell(f"dumpsys gfxinfo {self.pkg} reset")
        if sf_layer:
            self.adb("shell", "dumpsys", "SurfaceFlinger", "--latency-clear", sf_layer, timeout=15.0)

        bench_t0 = time.time()
        all_sf_rows: Dict[int, Tuple[int, int, int]] = {}
        refresh_ns: Optional[int] = None

        # Mark logcat before workload
        lc_before = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
        dc_perf_before = len([ln for ln in lc_before.splitlines() if "Perf scene=" in ln])

        cycles = self.args.cycles
        for c in range(1, cycles + 1):
            self.log(f"--- Benchmark cycle {c}/{cycles} (camera turns + joystick walk) ---")
            # 1. Camera look right & left (tests Martin's exact "转视角卡成PPT" workload!)
            self.swipe_xy(1500, 560, 2100, 560, dur_ms=650, wait=0.3)
            self.swipe_xy(2100, 560, 1450, 560, dur_ms=650, wait=0.3)
            self.swipe_xy(1550, 520, 2000, 480, dur_ms=550, wait=0.3)

            # 2. Walk forward + strafe right/left on joystick (tests "走路卡顿 + 远方建筑闪烁")
            if c % 2 == 1:
                self.hold_drag_xy(421, 921, 580, 921, hold=2.0, x3=421, y3=740, hold2=2.5)
            else:
                self.hold_drag_xy(421, 921, 421, 740, hold=2.5, x3=260, y3=921, hold2=2.0)

            # 3. Pan camera again after moving
            self.swipe_xy(1600, 540, 2150, 500, dur_ms=600, wait=0.4)
            self.swipe_xy(2050, 520, 1500, 560, dur_ms=600, wait=0.4)

            # 4. Sample SurfaceFlinger --latency every cycle so 127-frame ring buffer never wraps!
            rns, rows = self.sample_sf_latency(sf_layer)
            if rns:
                refresh_ns = rns
            for r in rows:
                all_sf_rows[r[1]] = r

            if c in (2, 4, cycles):
                self.dismiss_anr()
                self.shot(f"bench-cycle-{c}")

        bench_elapsed = time.time() - bench_t0
        # Final SF sample
        rns, rows = self.sample_sf_latency(sf_layer)
        if rns:
            refresh_ns = rns
        for r in rows:
            all_sf_rows[r[1]] = r

        # Compute SurfaceFlinger 3D Unity frame intervals!
        sorted_ts = sorted(all_sf_rows.keys())
        sf_intervals_ms: List[float] = []
        for i in range(1, len(sorted_ts)):
            dt_ms = (sorted_ts[i] - sorted_ts[i - 1]) / 1e6
            if 1.0 <= dt_ms <= 30000.0:
                sf_intervals_ms.append(dt_ms)

        sf_stats: Dict[str, Any] = {
            "layer": sf_layer,
            "refresh_ns": refresh_ns,
            "unique_frames": len(sorted_ts),
            "interval_count": len(sf_intervals_ms),
            "bench_wall_sec": round(bench_elapsed, 2),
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

        # Capture gfxinfo framestats
        gfx_raw = self.shell(f"dumpsys gfxinfo {self.pkg} framestats", timeout=25.0)["stdout"]
        (self.logs_dir / "gfxinfo-framestats.txt").write_text(gfx_raw, encoding="utf-8")
        gfx_stats = self.parse_gfxinfo(gfx_raw)

        # Capture meminfo & top
        mem_raw = self.shell(f"dumpsys meminfo {self.pkg}", timeout=25.0)["stdout"]
        (self.logs_dir / "meminfo.txt").write_text(mem_raw, encoding="utf-8")
        pss_kb = None
        m_pss = re.search(r"TOTAL PSS:\s*(\d+)", mem_raw)
        if m_pss:
            pss_kb = int(m_pss.group(1))

        # Capture full logcat & audit warnings/errors/DcMod Perf
        lc_full = self.adb("logcat", "-d", "-v", "threadtime", timeout=45.0)["stdout"]
        (self.logs_dir / "logcat-full.txt").write_text(lc_full, encoding="utf-8")

        set_cb_cnt = lc_full.count("SetConstantBuffer")
        swappy_err_cnt = lc_full.count("SwappyDisplayManager")
        shader_err_lines = [
            ln.strip() for ln in lc_full.splitlines()
            if re.search(r"Shader error|InternalErrorShader|Unsupported shader|failed to compile", ln, re.I)
        ]

        # Parse DcMod: Perf lines (v1.7)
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

        # Count game crashes attributable to our pid / pkg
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
        """Post-benchmark clean relaunch to screenshot all UI panels for Chinese localization audit."""
        self.log("=== Starting post-benchmark UI localization tour ===")
        shots: List[str] = []
        self.shell(f"am force-stop {self.pkg}")
        time.sleep(2.0)
        self.shell(f"am start -n {self.pkg}/{self.activity}")
        time.sleep(16.0)
        self.dismiss_anr()
        shots.append(self.shot("tour-main-menu")["file"])

        # 1. Open About (666, 504) -> capture -> Return (1330, 1092)
        self.tap_xy(666, 504, wait=2.5, tag="tour-about")
        shots.append(self.shot("tour-about")["file"])
        self.tap_xy(1330, 1092, wait=2.0, tag="tour-about-return")

        # 2. Open Settings (666, 576) -> capture -> Return (1330, 1145)
        self.tap_xy(666, 576, wait=2.5, tag="tour-settings")
        shots.append(self.shot("tour-settings")["file"])
        self.tap_xy(1330, 1145, wait=2.0, tag="tour-settings-return")

        # 3. Open Stats (2400, 70) -> capture -> Return (1330, 1092)
        self.tap_xy(2400, 70, wait=2.5, tag="tour-stats")
        shots.append(self.shot("tour-stats")["file"])
        self.tap_xy(1330, 1092, wait=2.0, tag="tour-stats-return")

        # 4. Open Mod Menu pill (top center ~1344, 52) -> capture main tab + scroll/tabs
        self.tap_xy(1344, 52, wait=2.5, tag="tour-modmenu-open")
        shots.append(self.shot("tour-modmenu-tab1")["file"])
        # Try clicking second/third tabs along top of Mod Menu window
        for idx, tx in enumerate([920, 1180, 1440, 1700], start=2):
            self.tap_xy(tx, 190, wait=1.8, tag=f"tour-modmenu-tab{idx}")
            shots.append(self.shot(f"tour-modmenu-tab{idx}")["file"])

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
            "entered": enter["entered"],
            "sf": bench["surfaceflinger"],
            "gfxinfo": bench["gfxinfo"],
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
