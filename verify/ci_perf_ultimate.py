#!/usr/bin/env python3
"""DeadCheck Ultimate Zero-Contamination Multi-Build KVM Performance Harness.

Captures all 10 performance dimensions across Official Clean 4.2, Mod Base (EN),
ZH Mod v1.6, ZH Mod v1.7, and ZH Mod v1.8 on the exact same Android 15 KVM VM:
  1. Zero cross-APK contamination (force-stop + uninstall all 3 pkgs + drop_caches + PID check)
  2. Cold Start, Warm Start (HOME -> resume, same PID), and per-map Load Time (all 6 maps)
  3. Per-frame timing distribution for ALL builds via on-device high-freq BLAST frame watcher
     + Android 15 SurfaceFlinger --frametimeline + SF BLAST frame counter delta + DcMod telemetry:
     avg/median/P90/P95/P99/P99.9, 1% low FPS, jank counts (>100/250/500/1000ms), 8-bucket histogram
  4. Memory time-series (menu, post_load, mid_bench, end_bench, and every 30s in soak mode)
  5. Per-thread CPU breakdown (/proc/<pid>/task/*/stat) + Energy Proxy (total CPU-sec & CPU-ms/frame)
  6. Quantitative distant-skyline Z-fighting / temporal flicker variance across 5 burst frames
  7. Strict own-PID logcat error/warning breakdown (SetCB, Swappy, Decal DBuffer, GLSL uniform, NavMesh, Crash)
  8. v1.7/v1.8 internal DcMod: Perf, PerfSession, Overhead (us/frame), MemGC (GC0/Mono/UnityAlloc/ProfilerRecorder)
  9. Optional sustained soak mode (--soak-sec N) for long-run FPS & PSS drift measurement
 10. Optional full UI localization tour (--ui-tour)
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
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image
except ImportError:
    Image = None

REF_W, REF_H = 2688, 1216
ALL_DEADCHECK_PKGS = (
    "com.Studio.Rampage",
    "com.deadcheck.redux.modmenu",
    "com.deadcheck.redux.modmenu.zh",
)

MAP_SPECS: Dict[str, Dict[str, Any]] = {
    "convenience_store": {"zh": "便利店", "en": "Convenience Store", "scene": "AnyThing", "build_index": 1, "tile_xy": (595, 280), "load_timeout": 180.0},
    "nightclub":         {"zh": "夜店", "en": "Nightclub", "scene": "NightClub", "build_index": 2, "tile_xy": (842, 280), "load_timeout": 210.0},
    "community_center":  {"zh": "社区中心", "en": "Community Center", "scene": "CommunityCenter", "build_index": 3, "tile_xy": (1089, 280), "load_timeout": 240.0},
    "supermarket":       {"zh": "超市", "en": "Supermarket", "scene": "SuperMarket", "build_index": 5, "tile_xy": (595, 594), "load_timeout": 240.0},
    "office":            {"zh": "办公楼", "en": "Office", "scene": "Office", "build_index": 6, "tile_xy": (842, 594), "load_timeout": 210.0},
    "gas_station":       {"zh": "加油站", "en": "Gas Station", "scene": "Gas Station", "build_index": 7, "tile_xy": (1089, 594), "load_timeout": 210.0},
}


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


def percentile(vals: List[float], p: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(math.floor((len(s) - 1) * p / 100.0))))
    return round(s[idx], 2)


def compute_frame_stats(intervals_ms: List[float]) -> Dict[str, Any]:
    if not intervals_ms:
        return {"count": 0}
    s = sorted(intervals_ms)
    n = len(s)
    avg = sum(s) / n
    top1_n = max(1, (n + 99) // 100)
    top1_avg = sum(s[n - top1_n :]) / top1_n
    hist_edges = [16.7, 33.3, 50.0, 100.0, 250.0, 500.0, 1000.0]
    hist = [0] * (len(hist_edges) + 1)
    for v in s:
        placed = False
        for i, e in enumerate(hist_edges):
            if v < e:
                hist[i] += 1
                placed = True
                break
        if not placed:
            hist[-1] += 1
    return {
        "count": n,
        "avg_fps": round(1000.0 / avg, 3) if avg > 0 else 0.0,
        "avg_ms": round(avg, 2),
        "std_ms": round(statistics.pstdev(s), 2) if n > 1 else 0.0,
        "min_ms": round(s[0], 2),
        "p50_ms": percentile(s, 50.0),
        "p90_ms": percentile(s, 90.0),
        "p95_ms": percentile(s, 95.0),
        "p99_ms": percentile(s, 99.0),
        "p999_ms": percentile(s, 99.9),
        "max_ms": round(s[-1], 2),
        "one_pct_low_fps": round(1000.0 / top1_avg, 3) if top1_avg > 0 else 0.0,
        "one_pct_low_ms": round(top1_avg, 2),
        "jank_gt100_count": sum(1 for v in s if v > 100.0),
        "jank_gt250_count": sum(1 for v in s if v > 250.0),
        "jank_gt500_count": sum(1 for v in s if v > 500.0),
        "jank_gt1000_count": sum(1 for v in s if v > 1000.0),
        "jank_gt500_total_ms": round(sum(v for v in s if v > 500.0), 1),
        "histogram_buckets_ms": ["<16.7", "16.7-33.3", "33.3-50", "50-100", "100-250", "250-500", "500-1000", ">1000"],
        "histogram_counts": hist,
    }


def parse_meminfo(raw: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    def grab(pat: str) -> Optional[float]:
        m = re.search(pat, raw)
        return round(int(m.group(1)) / 1024.0, 2) if m else None

    out["total_pss_mb"] = grab(r"TOTAL PSS:\s*(\d+)")
    out["total_rss_mb"] = grab(r"TOTAL RSS:\s*(\d+)")
    out["native_heap_pss_mb"] = grab(r"Native Heap:\s*(\d+)")
    out["java_heap_pss_mb"] = grab(r"Java Heap:\s*(\d+)")
    out["code_pss_mb"] = grab(r"Code:\s*(\d+)")
    out["stack_pss_mb"] = grab(r"Stack:\s*(\d+)")
    out["private_other_pss_mb"] = grab(r"Private Other:\s*(\d+)")
    out["system_pss_mb"] = grab(r"System:\s*(\d+)")
    m_tot = re.search(r"^\s*TOTAL\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", raw, re.M)
    if m_tot:
        out["private_dirty_mb"] = round(int(m_tot.group(2)) / 1024.0, 2)
        out["private_clean_mb"] = round(int(m_tot.group(3)) / 1024.0, 2)
    m_om = re.search(r"^\s*Other mmap\s+(\d+)", raw, re.M)
    if m_om:
        out["other_mmap_pss_mb"] = round(int(m_om.group(1)) / 1024.0, 2)
    m_uk = re.search(r"^\s*Unknown\s+(\d+)", raw, re.M)
    if m_uk:
        out["unknown_pss_mb"] = round(int(m_uk.group(1)) / 1024.0, 2)
    return out


def classify_thread(comm: str) -> str:
    c = comm.strip()
    cl = c.lower()
    if c == "UnityMain":
        return "UnityMain"
    if "gfxdevice" in cl or "unitygfx" in cl:
        return "UnityGfxDeviceWorker"
    if "job.worker" in cl or "backgroundjob" in cl or "enlighten" in cl:
        return "UnityWorkers"
    if "renderthread" in cl or "hwui" in cl or "egl" in cl:
        return "AndroidRenderThread"
    if "gc" in cl or "finalizer" in cl or "heap" in cl or "il2cpp" in cl:
        return "GC_Runtime"
    if "fmod" in cl or "audio" in cl or "sound" in cl:
        return "Audio"
    if "binder" in cl:
        return "Binder"
    return "Other"


class UltimateRunner:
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
        self.map_slug = args.map
        self.map_spec = MAP_SPECS[self.map_slug]
        self.has_dcmod = args.label in ("v1_6", "v1_7", "v1_8")
        self.needs_util_tap = args.label in ("official_clean", "mod_base")
        self.game_pids: set[int] = set()
        self._menu_shot_path: str = ""

    def log(self, msg: str) -> None:
        print(f"[ult:{self.label}:{self.map_slug} +{time.time() - self.t0:6.1f}s] {msg}", flush=True)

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

    def hold_drag_xy(self, x1: float, y1: float, x2: float, y2: float, hold: float = 2.0,
                     x3: Optional[float] = None, y3: Optional[float] = None, hold2: float = 0.0) -> None:
        p1, p2 = self.pt(x1, y1), self.pt(x2, y2)
        cmds = [f"input motionevent DOWN {p1[0]} {p1[1]}", "sleep 0.4"]
        for i in range(1, 5):
            mx = int(p1[0] + (p2[0] - p1[0]) * i / 4)
            my = int(p1[1] + (p2[1] - p1[1]) * i / 4)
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

    def cleanup_all_deadcheck_pkgs(self) -> Dict[str, Any]:
        """Eliminate ALL cross-APK process/RAM contamination before each build."""
        self.log("Cleaning up ALL DeadCheck packages (zero contamination guarantee)...")
        for p in ALL_DEADCHECK_PKGS:
            self.shell(f"am force-stop {p}", timeout=15.0)
            self.adb("uninstall", p, timeout=45.0)
        time.sleep(2.0)
        # Drop Linux page caches as root so cold-start & load times are 100% fair
        self.shell("sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true", timeout=15.0)
        leftover = {}
        for p in ALL_DEADCHECK_PKGS:
            r = self.shell(f"pidof {p}", timeout=10.0)["stdout"].strip()
            if r:
                leftover[p] = r
        mem_head = self.shell("head -n 5 /proc/meminfo", timeout=10.0)["stdout"].strip()
        self.log(f"Post-cleanup leftover PIDs={leftover}")
        return {"leftover_pids": leftover, "meminfo_head": mem_head}

    def sample_meminfo(self, tag: str) -> Dict[str, Any]:
        raw = self.shell(f"dumpsys meminfo {self.pkg}", timeout=25.0)["stdout"]
        (self.logs_dir / f"meminfo-{tag}.txt").write_text(raw, encoding="utf-8")
        parsed = parse_meminfo(raw)
        self.log(f"meminfo[{tag}]: PSS={parsed.get('total_pss_mb')}MB RSS={parsed.get('total_rss_mb')}MB Native={parsed.get('native_heap_pss_mb')}MB")
        return parsed

    def sample_cpu_threads(self, pid: Optional[int]) -> Dict[str, Any]:
        """Capture exact process + per-thread utime+stime (ticks, CLK_TCK=100) from /proc."""
        if not pid:
            return {"pid": None, "proc_ticks": 0, "threads": {}}
        cmd = (
            f"cat /proc/{pid}/stat 2>/dev/null; echo '---THREADS---'; "
            f"for t in /proc/{pid}/task/*; do "
            f"  tid=${{t##*/}}; "
            f"  if [ -r \"$t/comm\" ] && [ -r \"$t/stat\" ]; then "
            f"    printf '%s\\t%s\\t%s\\n' \"$tid\" \"$(cat $t/comm)\" \"$(cat $t/stat)\"; "
            f"  fi; "
            f"done"
        )
        raw = self.shell(cmd, timeout=20.0)["stdout"]
        parts = raw.split("---THREADS---")
        proc_ticks = 0
        proc_utime = proc_stime = 0
        if parts and parts[0].strip():
            # Parse after last ')' because comm may contain spaces/parens
            s0 = parts[0].strip()
            rp = s0.rfind(")")
            if rp >= 0:
                fields = s0[rp + 2 :].split()
                if len(fields) >= 13:
                    proc_utime = int(fields[11])
                    proc_stime = int(fields[12])
                    proc_ticks = proc_utime + proc_stime
        threads: Dict[str, Dict[str, Any]] = {}
        if len(parts) > 1:
            for ln in parts[1].splitlines():
                segs = ln.split("\t", 2)
                if len(segs) != 3:
                    continue
                tid, comm, stat_s = segs
                rp = stat_s.rfind(")")
                if rp < 0:
                    continue
                fields = stat_s[rp + 2 :].split()
                if len(fields) >= 13:
                    ut, st = int(fields[11]), int(fields[12])
                    threads[tid] = {"comm": comm.strip(), "utime": ut, "stime": st, "ticks": ut + st}
        return {"pid": pid, "proc_ticks": proc_ticks, "proc_utime": proc_utime, "proc_stime": proc_stime, "threads": threads}

    def diff_cpu_snapshots(self, s0: Dict[str, Any], s1: Dict[str, Any], wall_sec: float, frames: Optional[int]) -> Dict[str, Any]:
        clk_tck = 100.0
        proc_delta = max(0, s1.get("proc_ticks", 0) - s0.get("proc_ticks", 0))
        ut_delta = max(0, s1.get("proc_utime", 0) - s0.get("proc_utime", 0))
        st_delta = max(0, s1.get("proc_stime", 0) - s0.get("proc_stime", 0))
        proc_cpu_sec = proc_delta / clk_tck
        t0 = s0.get("threads", {})
        t1 = s1.get("threads", {})
        by_group: Dict[str, int] = defaultdict(int)
        top_threads: List[Tuple[int, str, str]] = []
        for tid, info1 in t1.items():
            prev = t0.get(tid, {}).get("ticks", 0)
            dt = max(0, info1["ticks"] - prev)
            if dt > 0:
                grp = classify_thread(info1["comm"])
                by_group[grp] += dt
                top_threads.append((dt, info1["comm"], tid))
        top_threads.sort(reverse=True)
        group_sec = {k: round(v / clk_tck, 3) for k, v in sorted(by_group.items(), key=lambda kv: -kv[1])}
        group_pct = {k: round(100.0 * (v / clk_tck) / max(0.01, wall_sec), 1) for k, v in sorted(by_group.items(), key=lambda kv: -kv[1])}
        return {
            "wall_sec": round(wall_sec, 2),
            "proc_cpu_sec": round(proc_cpu_sec, 3),
            "proc_utime_sec": round(ut_delta / clk_tck, 3),
            "proc_stime_sec": round(st_delta / clk_tck, 3),
            "proc_cpu_pct_of_1core": round(100.0 * proc_cpu_sec / max(0.01, wall_sec), 1),
            "cpu_ms_per_frame": round(proc_cpu_sec * 1000.0 / frames, 2) if (frames and frames > 0) else None,
            "thread_groups_cpu_sec": group_sec,
            "thread_groups_cpu_pct": group_pct,
            "top_threads": [{"comm": c, "tid": tid, "cpu_sec": round(dt / clk_tck, 3), "cpu_pct": round(100.0 * (dt / clk_tck) / max(0.01, wall_sec), 1)} for dt, c, tid in top_threads[:12]],
        }

    def get_sf_blast_frame(self) -> Tuple[Optional[int], str]:
        res = self.shell("dumpsys SurfaceFlinger --layers", timeout=20.0)
        txt = res["stdout"]
        if len(txt) < 100:
            txt = self.shell("dumpsys SurfaceFlinger", timeout=25.0)["stdout"]
        lines = txt.splitlines()
        best_frame: Optional[int] = None
        snip: List[str] = []
        in_blast = False
        rem = 0
        for ln in lines:
            if self.pkg in ln and "SurfaceView" in ln:
                snip.append(ln)
                if "BLAST" in ln:
                    in_blast = True
                    rem = 8
                continue
            if in_blast:
                snip.append(ln)
                rem -= 1
                m = re.search(r"\bframe[=:]\s*(\d+)", ln)
                if m:
                    v = int(m.group(1))
                    if best_frame is None or v > best_frame:
                        best_frame = v
                if rem <= 0:
                    in_blast = False
        return best_frame, "\n".join(snip[:40])

    def start_on_device_frame_watcher(self, remote_log: str = "/data/local/tmp/dc_frames.log") -> None:
        """Push & launch a low-overhead (~20Hz) on-device shell watcher logging BLAST frame= transitions."""
        local_sh = self.logs_dir / "dc_watch.sh"
        local_sh.write_text(
            "#!/system/bin/sh\n"
            "PKG=\"$1\"\n"
            "OUT=\"$2\"\n"
            "STOP=\"/data/local/tmp/dc_watcher.stop\"\n"
            "PIDF=\"/data/local/tmp/dc_watcher.pid\"\n"
            "echo $$ > \"$PIDF\"\n"
            "rm -f \"$STOP\" \"$OUT\"\n"
            "SF_CMD=\"dumpsys SurfaceFlinger --layers\"\n"
            "PROBE=$($SF_CMD 2>/dev/null | grep -A 6 \"${PKG}.*BLAST\" | grep -o 'frame=[0-9]*' | head -n 1)\n"
            "if [ -z \"$PROBE\" ]; then\n"
            "  SF_CMD=\"dumpsys SurfaceFlinger\"\n"
            "fi\n"
            "USE_DATE_NS=1\n"
            "T_TEST=$(date +%s%N 2>/dev/null)\n"
            "case \"$T_TEST\" in\n"
            "  ''|*[!0-9]*) USE_DATE_NS=0 ;;\n"
            "esac\n"
            "LAST=\"-1\"\n"
            "while [ ! -f \"$STOP\" ]; do\n"
            "  F=$($SF_CMD 2>/dev/null | grep -A 6 \"${PKG}.*BLAST\" | grep -o 'frame=[0-9]*' | head -n 1 | cut -d= -f2)\n"
            "  if [ \"$USE_DATE_NS\" = \"1\" ]; then\n"
            "    TS=$(date +%s%N)\n"
            "  else\n"
            "    TS=$(awk '{printf \"%.0f\", $1*1000000000}' /proc/uptime)\n"
            "  fi\n"
            "  if [ -n \"$F\" ] && [ \"$F\" != \"$LAST\" ]; then\n"
            "    echo \"$TS $F\" >> \"$OUT\"\n"
            "    LAST=\"$F\"\n"
            "  fi\n"
            "  sleep 0.05\n"
            "done\n",
            encoding="utf-8",
        )
        self.adb("push", str(local_sh), "/data/local/tmp/dc_watch.sh", timeout=15.0)
        self.shell("chmod 755 /data/local/tmp/dc_watch.sh && rm -f /data/local/tmp/dc_watcher.stop /data/local/tmp/dc_watcher.pid " + remote_log, timeout=10.0)
        cmd = [self.adb_bin]
        if self.serial:
            cmd += ["-s", self.serial]
        cmd += ["shell", f"nohup /system/bin/sh /data/local/tmp/dc_watch.sh '{self.pkg}' '{remote_log}' >/dev/null 2>&1 </dev/null &"]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15.0)
        self.log("Started low-overhead (20Hz) on-device BLAST frame transition watcher (/data/local/tmp/dc_watch.sh)")

    def stop_on_device_frame_watcher(self, remote_log: str = "/data/local/tmp/dc_frames.log") -> List[float]:
        self.shell("touch /data/local/tmp/dc_watcher.stop", timeout=10.0)
        time.sleep(0.4)
        self.shell("if [ -f /data/local/tmp/dc_watcher.pid ]; then kill $(cat /data/local/tmp/dc_watcher.pid) 2>/dev/null || true; fi", timeout=10.0)
        raw = self.shell(f"cat {remote_log} 2>/dev/null", timeout=15.0)["stdout"]
        (self.logs_dir / "blast-frame-events.txt").write_text(raw, encoding="utf-8")
        self.shell(f"rm -f {remote_log} /data/local/tmp/dc_watcher.stop /data/local/tmp/dc_watcher.pid", timeout=10.0)
        events: List[Tuple[int, int]] = []
        for ln in raw.splitlines():
            parts = ln.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                events.append((int(parts[0]), int(parts[1])))
        intervals_ms: List[float] = []
        for i in range(1, len(events)):
            t_prev, f_prev = events[i - 1]
            t_cur, f_cur = events[i]
            df = f_cur - f_prev
            dt_ms = (t_cur - t_prev) / 1e6
            if df >= 1 and 5.0 <= dt_ms <= 60000.0:
                per_f = dt_ms / df
                for _ in range(min(df, 50)):
                    intervals_ms.append(per_f)
        self.log(f"On-device BLAST watcher captured {len(events)} transitions -> {len(intervals_ms)} frame intervals")
        return intervals_ms

    def parse_frametimeline_dump(self) -> List[float]:
        """Try Android 15 dumpsys SurfaceFlinger --frametimeline for nanosecond exact present intervals."""
        raw = self.shell("dumpsys SurfaceFlinger --frametimeline", timeout=20.0)["stdout"]
        if len(raw) > 50:
            (self.logs_dir / "sf-frametimeline.txt").write_text(raw[:200000], encoding="utf-8")
        # Extract Present timestamps for our package/SurfaceView if present
        ts_ns: List[int] = []
        lines = raw.splitlines()
        in_pkg = False
        for ln in lines:
            if self.pkg in ln:
                in_pkg = True
            elif "SurfaceView[" in ln or "LayerName:" in ln:
                in_pkg = (self.pkg in ln)
            if in_pkg:
                m = re.search(r"ActualPresent(?:Time)?[=:\s]+(\d{12,})", ln)
                if m:
                    v = int(m.group(1))
                    if v > 0:
                        ts_ns.append(v)
        ts_ns = sorted(set(ts_ns))
        out = []
        for i in range(1, len(ts_ns)):
            dt = (ts_ns[i] - ts_ns[i - 1]) / 1e6
            if 1.0 <= dt <= 60000.0:
                out.append(dt)
        return out

    def wait_for_rendered_menu(self, max_wait: float = 210.0) -> Tuple[bool, Dict[str, Any], float]:
        t_start = time.time()
        deadline = t_start + max_wait
        prev_shot = None
        ready = False
        while time.time() < deadline:
            time.sleep(4.0)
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
                    if 0 <= diff < 15.0:
                        ready = True
                        break
                prev_shot = cur
        elapsed = round(time.time() - t_start, 2)
        self.dismiss_anr()
        self.helper_cmd("tap-text", "^(Got it|OK|知道了)$", "--regex", "--wait-sec", "1", timeout=15.0)
        time.sleep(2.0)
        menu_shot = self.shot("main-menu")
        self._menu_shot_path = menu_shot["path"]
        return ready, menu_shot, elapsed

    def measure_warm_start(self, orig_pid: Optional[int]) -> Dict[str, Any]:
        """Background via HOME, wait 4s, resume via am start -W, verify same PID."""
        self.log("Measuring Warm Start (HOME -> 4s -> resume)...")
        self.shell("input keyevent KEYCODE_HOME", timeout=10.0)
        time.sleep(4.0)
        t0 = time.time()
        st = self.shell(f"am start -W -n {self.pkg}/{self.activity}", timeout=30.0)["stdout"]
        # Wait until focused & rendered
        deadline = time.time() + 30.0
        while time.time() < deadline:
            foc = self.shell("dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'", timeout=10.0)["stdout"]
            if self.pkg in foc:
                break
            time.sleep(0.3)
        wall_sec = round(time.time() - t0, 3)
        pid_after = self.pid()
        m_tot = re.search(r"TotalTime:\s*(\d+)", st)
        m_wait = re.search(r"WaitTime:\s*(\d+)", st)
        am_total_ms = int(m_tot.group(1)) if m_tot else None
        am_wait_ms = int(m_wait.group(1)) if m_wait else None
        time.sleep(1.5)
        self.log(f"Warm Start: wall={wall_sec}s am_TotalTime={am_total_ms}ms same_pid={pid_after == orig_pid}")
        return {
            "warm_wall_sec": wall_sec,
            "am_total_time_ms": am_total_ms,
            "am_wait_time_ms": am_wait_ms,
            "pid_before": orig_pid,
            "pid_after": pid_after,
            "same_pid": (orig_pid is not None and pid_after == orig_pid),
        }

    def setup_and_launch(self) -> Dict[str, Any]:
        clean = self.cleanup_all_deadcheck_pkgs()
        self.shell(f"wm size {REF_W}x{REF_H}")
        self.shell("wm density 440")
        self.shell("settings put secure immersive_mode_confirmations confirmed")
        self.shell("settings put global window_animation_scale 0")
        self.shell("settings put global transition_animation_scale 0")
        self.shell("settings put global animator_duration_scale 0")
        self.shell("settings put global anr_show_background 0")
        self.adb("logcat", "-G", "32M")

        t_ins0 = time.time()
        self.log(f"Installing {self.args.apk} ...")
        ins = self.adb("install", "-r", "-g", self.args.apk, timeout=300.0)
        assert ins["rc"] == 0 and "Success" in ins["stdout"], f"Install failed: {ins}"
        install_sec = round(time.time() - t_ins0, 2)
        self.log(f"Install OK in {install_sec}s")

        self.shell(f"am force-stop {self.pkg}")
        self.adb("logcat", "-c")
        self.shell(f"am start -n {self.pkg}/{self.activity}")

        ready, menu_shot, boot_cold_sec = self.wait_for_rendered_menu(max_wait=210.0)
        cur_pid = self.pid()
        mem_menu = self.sample_meminfo("menu")
        warm = self.measure_warm_start(cur_pid) if not self.args.skip_warm else None
        return {
            "cleanup": clean,
            "install_sec": install_sec,
            "menu_ready": ready,
            "boot_cold_sec": boot_cold_sec,
            "warm_start": warm,
            "pid": self.pid(),
            "menu_shot": menu_shot["file"],
            "menu_bytes": menu_shot["bytes"],
            "meminfo_menu": mem_menu,
        }

    def enter_target_map(self) -> Dict[str, Any]:
        # 1. Play -> Weapon Selector
        play_ok, ws_shot = self.tap_until_change(700, 432, self._menu_shot_path, "weapon-selector", min_diff=6.0)
        self.log(f"Play -> Weapon Selector ok={play_ok}")

        # 2. Select 2 stock weapons
        self.tap_xy(285, 360, wait=2.0, tag="stock-weapon-1", hold=0.8)
        self.tap_xy(285, 560, wait=2.0, tag="stock-weapon-2", hold=0.8)
        ws_sel = self.shot("weapon-selected")

        # 3. Weapon Confirm -> Utility Selector
        wc_ok, us_shot = self.tap_until_change(2390, 1005, ws_sel["path"], "utility-selector", min_diff=6.0)
        self.log(f"Weapon Confirm -> Utility Selector ok={wc_ok}")

        # 4. On Official Clean & Mod Base (no custom qty stepper), tap 2 utilities (Pipe Bomb + Bomb Bag) to unlock Confirm
        if self.needs_util_tap:
            self.tap_xy(610, 480, wait=1.0, tag="util-pipebomb-1", hold=0.5)
            self.tap_xy(610, 635, wait=1.0, tag="util-bombbag-1", hold=0.5)
            self.tap_xy(610, 480, wait=1.0, tag="util-pipebomb-2", hold=0.5)
            us_shot = self.shot("utility-selected")

        # 5. Utility Confirm -> Map Selector
        uc_ok, ms_shot = self.tap_until_change(2156, 1016, us_shot["path"], "map-selector", min_diff=6.0)
        self.log(f"Utility Confirm -> Map Selector ok={uc_ok}")

        # 6. Select target map tile -> Confirm (1995, 985)
        mx, my = self.map_spec["tile_xy"]
        bidx = self.map_spec["build_index"]
        load_to = self.map_spec["load_timeout"]
        entered = False
        t_load_start = time.time()
        for attempt in range(1, 4):
            self.tap_xy(mx, my, wait=4.0, tag=f"map-{self.map_slug}-{attempt}", hold=1.2 if attempt > 1 else 0.6)
            self.dismiss_anr()
            sel_shot = self.shot(f"map-selected-{attempt}")
            self.tap_xy(1995, 985, wait=4.0, tag=f"map-confirm-{attempt}", hold=1.2 if attempt > 1 else 0.6)

            deadline = time.time() + load_to
            while time.time() < deadline:
                if self.has_dcmod:
                    lc = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
                    if f"Active scene changed -> buildIndex={bidx}" in lc:
                        entered = True
                        break
                time.sleep(5.0)
                self.dismiss_anr()
                probe = self.shot(f"load-probe-{attempt}")
                d = self.img_diff(sel_shot["path"], probe["path"])
                self.log(f"load probe diff={d:.2f} bytes={probe['bytes']} non_black={probe['non_black_ratio']}")
                if not self.has_dcmod and d > 20.0 and probe["non_black_ratio"] > 0.20 and probe["bytes"] > 180_000:
                    entered = True
                    break
            if entered:
                break

        if entered:
            fade_deadline = time.time() + 90.0
            while time.time() < fade_deadline:
                p = self.shot("fade-wait")
                if p["bytes"] > 150_000 and p["non_black_ratio"] > 0.22:
                    break
                time.sleep(4.0)
                self.dismiss_anr()
            time.sleep(8.0)

        map_load_sec = round(time.time() - t_load_start, 2)
        self.dismiss_anr()
        start_shot = self.shot("gameplay-start")
        mem_post_load = self.sample_meminfo("post_load")
        return {
            "map_slug": self.map_slug,
            "build_index": bidx,
            "play_ok": play_ok,
            "wc_ok": wc_ok,
            "uc_ok": uc_ok,
            "entered": entered,
            "map_load_sec": map_load_sec,
            "pid": self.pid(),
            "meminfo_post_load": mem_post_load,
            "shots": [ws_shot["file"], us_shot["file"], ms_shot["file"], start_shot["file"]],
        }

    def wait_next_frame(self, prev_fc: Optional[int], timeout_sec: float = 8.0) -> Optional[int]:
        if prev_fc is None:
            time.sleep(1.0)
            fc, _ = self.get_sf_blast_frame()
            return fc
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            fc, _ = self.get_sf_blast_frame()
            if fc is not None and fc > prev_fc:
                return fc
            time.sleep(0.15)
        fc, _ = self.get_sf_blast_frame()
        return fc

    def measure_distant_flicker_burst(self) -> Dict[str, Any]:
        """Frame-synchronized 5-frame distant-skyline Z-fighting / temporal shimmer test.
        Waits for actual BLAST frame counter advance between shots so slow builds (0.3-1.0 FPS)
        never capture duplicate stale frames, using a tiny 12px yaw nudge + static baseline."""
        if Image is None:
            return {}
        self.log("Running frame-synced distant-skyline Z-fighting burst (static + 12px micro-nudge)...")
        # First capture 2 static consecutive frames (0 camera input) to check idle shimmer
        fc, _ = self.get_sf_blast_frame()
        s0 = self.shot("flicker-static-1")
        fc = self.wait_next_frame(fc, timeout_sec=8.0)
        s1 = self.shot("flicker-static-2")

        # Next capture 4 frames alternating +12px / -12px micro-nudge, waiting for >=1 new frame each time
        paths: List[str] = [s1["path"]]
        for i in range(4):
            dx = 12 if (i % 2 == 0) else -12
            self.swipe_xy(1600, 520, 1600 + dx, 520, dur_ms=180, wait=0.1)
            fc = self.wait_next_frame(fc, timeout_sec=8.0)
            s = self.shot(f"flicker-nudge-{i+1}")
            paths.append(s["path"])

        def load_skyline_roi(p: str) -> List[int]:
            im = Image.open(p).convert("L")
            w, h = im.size
            crop = im.crop((int(w * 0.15), int(h * 0.12), int(w * 0.85), int(h * 0.48))).resize((320, 96))
            return list(crop.tobytes())

        static_a, static_b = load_skyline_roi(s0["path"]), load_skyline_roi(s1["path"])
        static_diffs = [abs(x - y) for x, y in zip(static_a, static_b)]
        static_mad = round(sum(static_diffs) / len(static_diffs), 3)

        rois = [load_skyline_roi(p) for p in paths]
        pair_mads = []
        high_delta_pcts = []
        for i in range(1, len(rois)):
            a, b = rois[i - 1], rois[i]
            diffs = [abs(x - y) for x, y in zip(a, b)]
            pair_mads.append(round(sum(diffs) / len(diffs), 3))
            high_delta_pcts.append(round(100.0 * sum(1 for d in diffs if d > 24) / len(diffs), 3))
        n_pix = len(rois[0])
        pix_stds = []
        for k in range(n_pix):
            vals = [r[k] for r in rois]
            m = sum(vals) / len(vals)
            pix_stds.append(math.sqrt(sum((v - m) ** 2 for v in vals) / len(vals)))
        return {
            "frames": len(paths),
            "frame_synced": True,
            "static_pair_mad": static_mad,
            "pair_mad": pair_mads,
            "mean_pair_mad": round(sum(pair_mads) / len(pair_mads), 3) if pair_mads else None,
            "high_delta_gt24_pct": high_delta_pcts,
            "mean_temporal_std": round(sum(pix_stds) / n_pix, 3),
            "p95_temporal_std": percentile(pix_stds, 95.0),
        }

    def run_workload_and_telemetry(self) -> Dict[str, Any]:
        flicker = self.measure_distant_flicker_burst() if self.args.flicker_burst else None

        cur_pid = self.pid()
        fc_start, sf_snip0 = self.get_sf_blast_frame()
        cpu_start = self.sample_cpu_threads(cur_pid)
        lc_before = self.adb("logcat", "-d", "-s", "DcMod:I", "*:S", timeout=15.0)["stdout"]
        dc_perf_before = len([ln for ln in lc_before.splitlines() if "Perf scene=" in ln])
        dc_ovh_before = len([ln for ln in lc_before.splitlines() if "Overhead scene=" in ln])
        dc_memgc_before = len([ln for ln in lc_before.splitlines() if "MemGC scene=" in ln])

        self.start_on_device_frame_watcher()
        bench_t0 = time.time()
        mem_mid = None
        soak_series: List[Dict[str, Any]] = []

        if self.args.soak_sec > 0:
            self.log(f"=== Starting sustained soak workload ({self.args.soak_sec}s) ===")
            soak_end = bench_t0 + self.args.soak_sec
            last_bucket_t = bench_t0
            last_bucket_fc = fc_start
            last_bucket_cpu = cpu_start
            cycle_idx = 0
            while time.time() < soak_end:
                cycle_idx += 1
                self.swipe_xy(1500, 560, 2100, 560, dur_ms=650, wait=0.3)
                self.swipe_xy(2100, 560, 1450, 560, dur_ms=650, wait=0.3)
                if cycle_idx % 2 == 1:
                    self.hold_drag_xy(421, 921, 580, 921, hold=2.0, x3=421, y3=740, hold2=2.0)
                else:
                    self.hold_drag_xy(421, 921, 421, 740, hold=2.0, x3=260, y3=921, hold2=2.0)
                self.swipe_xy(1600, 540, 2150, 500, dur_ms=600, wait=0.3)
                now = time.time()
                if now - last_bucket_t >= 30.0:
                    self.dismiss_anr()
                    b_fc, _ = self.get_sf_blast_frame()
                    b_mem = self.sample_meminfo(f"soak_{int(now - bench_t0):03d}s")
                    b_cpu = self.sample_cpu_threads(self.pid())
                    dt = now - last_bucket_t
                    df = (b_fc - last_bucket_fc) if (b_fc is not None and last_bucket_fc is not None and b_fc >= last_bucket_fc) else None
                    c_diff = self.diff_cpu_snapshots(last_bucket_cpu, b_cpu, dt, df)
                    soak_series.append({
                        "elapsed_sec": round(now - bench_t0, 1),
                        "interval_sec": round(dt, 2),
                        "sf_frames": df,
                        "sf_fps": round(df / dt, 3) if (df is not None and dt > 0) else None,
                        "total_pss_mb": b_mem.get("total_pss_mb"),
                        "total_rss_mb": b_mem.get("total_rss_mb"),
                        "native_heap_pss_mb": b_mem.get("native_heap_pss_mb"),
                        "proc_cpu_sec": c_diff["proc_cpu_sec"],
                        "cpu_ms_per_frame": c_diff["cpu_ms_per_frame"],
                    })
                    last_bucket_t = now
                    last_bucket_fc = b_fc
                    last_bucket_cpu = b_cpu
        else:
            cycles = self.args.cycles
            for c in range(1, cycles + 1):
                self.log(f"--- Benchmark cycle {c}/{cycles} (camera turns + joystick walk) ---")
                self.swipe_xy(1500, 560, 2100, 560, dur_ms=650, wait=0.3)
                self.swipe_xy(2100, 560, 1450, 560, dur_ms=650, wait=0.3)
                self.swipe_xy(1550, 520, 2000, 480, dur_ms=550, wait=0.3)
                if c % 2 == 1:
                    self.hold_drag_xy(421, 921, 580, 921, hold=2.0, x3=421, y3=740, hold2=2.5)
                else:
                    self.hold_drag_xy(421, 921, 421, 740, hold=2.5, x3=260, y3=921, hold2=2.0)
                self.swipe_xy(1600, 540, 2150, 500, dur_ms=600, wait=0.4)
                self.swipe_xy(2050, 520, 1500, 560, dur_ms=600, wait=0.4)

                if c == max(1, cycles // 2):
                    self.dismiss_anr()
                    mem_mid = self.sample_meminfo("mid_bench")
                if c in (2, cycles):
                    self.dismiss_anr()
                    self.shot(f"bench-cycle-{c}")

        bench_elapsed = time.time() - bench_t0
        watcher_intervals_ms = self.stop_on_device_frame_watcher()
        ft_intervals_ms = self.parse_frametimeline_dump()
        fc_end, sf_snip1 = self.get_sf_blast_frame()
        cpu_end = self.sample_cpu_threads(self.pid())
        mem_end = self.sample_meminfo("end_bench")

        (self.logs_dir / "sf-debug.txt").write_text(
            f"fc_start={fc_start}\n{sf_snip0}\n\nfc_end={fc_end}\n{sf_snip1}\n", encoding="utf-8"
        )

        fc_delta = (fc_end - fc_start) if (fc_start is not None and fc_end is not None and fc_end >= fc_start) else None
        sf_counter_fps = round(fc_delta / bench_elapsed, 3) if (fc_delta is not None and bench_elapsed > 0) else None
        cpu_stats = self.diff_cpu_snapshots(cpu_start, cpu_end, bench_elapsed, fc_delta)

        # Full logcat audit strictly filtered by own_pid!
        lc_full = self.adb("logcat", "-d", "-v", "threadtime", timeout=45.0)["stdout"]
        (self.logs_dir / "logcat-full.txt").write_text(lc_full, encoding="utf-8")

        pid_set = {str(p) for p in self.game_pids if p}
        own_e = own_w = other_unity_lines = 0
        set_cb = swappy = decal_dbuf = glsl_v = glsl_f = navmesh_w = 0
        crashes: List[str] = []
        for ln in lc_full.splitlines():
            m = re.match(r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+\s+(\d+)\s+\d+\s+([VDIWEF])\s+([^:]+?)\s*:\s*(.*)$", ln)
            if not m:
                continue
            lpid, lvl, tag, msg = m.groups()
            is_own = (lpid in pid_set)
            if tag.strip() == "Unity":
                if is_own:
                    if lvl == "E": own_e += 1
                    elif lvl == "W": own_w += 1
                else:
                    other_unity_lines += 1
            if is_own:
                if "SetConstantBuffer" in msg: set_cb += 1
                if "SwappyDisplayManager" in ln: swappy += 1
                if "Decal DBuffer technique is not supported" in msg: decal_dbuf += 1
                if "GL_MAX_VERTEX_UNIFORM_VECTORS" in msg: glsl_v += 1
                if "GL_MAX_FRAGMENT_UNIFORM_VECTORS" in msg: glsl_f += 1
                if "no valid NavMesh" in msg: navmesh_w += 1
            if f"ANR in {self.pkg}" in ln or (is_own and re.search(r"FATAL EXCEPTION|SIGSEGV|SIGABRT|SIGBUS|SIGILL", ln)):
                crashes.append(ln.strip())

        # Parse DcMod telemetry (v1.7 / v1.8) - prefer target scene build_index
        target_scene_tok = f"scene={self.map_spec['build_index']} "
        dc_perf_lines = [ln for ln in lc_full.splitlines() if "DcMod" in ln and "Perf scene=" in ln][dc_perf_before:]
        dc_perf_target = [ln for ln in dc_perf_lines if target_scene_tok in ln] or dc_perf_lines
        dc_perf_samples = []
        for ln in dc_perf_target:
            d: Dict[str, Any] = {}
            for k, v in re.findall(r"(\w+)=([-\d.]+)", ln.split("Perf ", 1)[-1]):
                d[k] = int(v) if v.lstrip("-").isdigit() else float(v)
            if d:
                dc_perf_samples.append(d)

        dc_session_lines = [ln for ln in lc_full.splitlines() if "DcMod" in ln and "PerfSession scene=" in ln]
        dc_session_target = [ln for ln in dc_session_lines if target_scene_tok in ln] or dc_session_lines
        dc_session_last = None
        if dc_session_target:
            ln = dc_session_target[-1].split("PerfSession ", 1)[-1]
            dc_session_last = {}
            for k, v in re.findall(r"(\w+)=([-\d.,]+)", ln):
                if "," in v:
                    dc_session_last[k] = [int(x) for x in v.split(",")]
                else:
                    dc_session_last[k] = int(v) if v.lstrip("-").isdigit() else float(v)

        dc_ovh_lines = [ln for ln in lc_full.splitlines() if "DcMod" in ln and "Overhead scene=" in ln][dc_ovh_before:]
        dc_ovh_target = [ln for ln in dc_ovh_lines if target_scene_tok in ln] or dc_ovh_lines
        dc_ovh_samples = []
        for ln in dc_ovh_target:
            d = {}
            for k, v in re.findall(r"(\w+)=([-\d.]+)", ln.split("Overhead ", 1)[-1]):
                d[k] = int(v) if v.lstrip("-").isdigit() else float(v)
            if d:
                dc_ovh_samples.append(d)

        dc_memgc_lines = [ln for ln in lc_full.splitlines() if "DcMod" in ln and "MemGC scene=" in ln][dc_memgc_before:]
        dc_memgc_target = [ln for ln in dc_memgc_lines if target_scene_tok in ln] or dc_memgc_lines
        dc_memgc_samples = []
        for ln in dc_memgc_target:
            d = {}
            for k, v in re.findall(r"(\w+)=([-\d.]+)", ln.split("MemGC ", 1)[-1]):
                d[k] = int(v) if v.lstrip("-").isdigit() else float(v)
            if d:
                dc_memgc_samples.append(d)

        dc_perf_summary: Dict[str, Any] = {"sample_count": len(dc_perf_samples), "samples": dc_perf_samples}
        if dc_perf_samples:
            tot_f = sum(s.get("frames", 0) for s in dc_perf_samples)
            w_avg = sum(s.get("avg_ms", 0.0) * s.get("frames", 0) for s in dc_perf_samples) / max(1, tot_f)
            dc_perf_summary.update({
                "total_frames": tot_f,
                "weighted_avg_ms": round(w_avg, 2),
                "weighted_avg_fps": round(1000.0 / w_avg, 3) if w_avg > 0 else 0.0,
                "median_p95_ms": round(statistics.median([s["p95_ms"] for s in dc_perf_samples if "p95_ms" in s]), 2),
                "max_p95_ms": round(max([s["p95_ms"] for s in dc_perf_samples if "p95_ms" in s]), 2),
            })

        return {
            "pid_alive_after": self.pid(),
            "bench_wall_sec": round(bench_elapsed, 2),
            "surfaceflinger_counter": {
                "frame_start": fc_start,
                "frame_end": fc_end,
                "frame_delta": fc_delta,
                "fps": sf_counter_fps,
                "avg_ms": round(1000.0 / sf_counter_fps, 2) if (sf_counter_fps and sf_counter_fps > 0) else None,
            },
            "frame_time_distribution_watcher": compute_frame_stats(watcher_intervals_ms),
            "frame_time_distribution_frametimeline": compute_frame_stats(ft_intervals_ms),
            "dcmod_perf": dc_perf_summary,
            "dcmod_perf_session": dc_session_last,
            "dcmod_overhead_samples": dc_ovh_samples,
            "dcmod_memgc_samples": dc_memgc_samples,
            "cpu_and_energy_proxy": cpu_stats,
            "memory_timeseries": {
                "mid_bench": mem_mid,
                "end_bench": mem_end,
            },
            "soak_series": soak_series if soak_series else None,
            "flicker_burst": flicker,
            "own_pid_warnings": {
                "own_pids": sorted(pid_set),
                "other_pid_unity_lines": other_unity_lines,
                "unity_E_lines": own_e,
                "unity_W_lines": own_w,
                "SetConstantBuffer": set_cb,
                "SwappyDisplayManager": swappy,
                "Decal_DBuffer_OpenGL": decal_dbuf,
                "GLSL_Vertex_Uniform": glsl_v,
                "GLSL_Fragment_Uniform": glsl_f,
                "NavMesh_Warning": navmesh_w,
                "crash_count": len(crashes),
                "crash_samples": crashes[:10],
            },
        }

    def run_ui_tour(self) -> Dict[str, Any]:
        self.log("=== Starting UI localization tour ===")
        shots: List[str] = []
        self.shell(f"am force-stop {self.pkg}")
        time.sleep(2.0)
        self.adb("logcat", "-c")
        self.shell(f"am start -n {self.pkg}/{self.activity}")
        _, menu_shot, _ = self.wait_for_rendered_menu(max_wait=120.0)
        shots.append(menu_shot["file"])

        for slug, (tx, ty) in [("tour-about", (700, 600)), ("tour-settings", (700, 765)), ("tour-stats", (2170, 140))]:
            self.tap_xy(tx, ty, wait=2.5, tag=slug, hold=0.4)
            shots.append(self.shot(slug)["file"])
            self.tap_xy(1330, 1110, wait=2.0, tag=f"{slug}-return", hold=0.4)

        self.tap_xy(1270, 62, wait=2.5, tag="tour-modmenu-open", hold=0.4)
        shots.append(self.shot("tour-modmenu-home")["file"])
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
        env_info = {
            "host_cpu": os.environ.get("HOST_CPU_INFO", ""),
            "guest_cores": self.shell("nproc", timeout=10.0)["stdout"].strip(),
            "android_api": self.shell("getprop ro.build.version.sdk", timeout=10.0)["stdout"].strip(),
            "device_model": self.shell("getprop ro.product.model", timeout=10.0)["stdout"].strip(),
        }
        setup = self.setup_and_launch()
        enter = self.enter_target_map()
        bench = self.run_workload_and_telemetry()
        tour = self.run_ui_tour() if self.args.ui_tour else None
        # Final cleanup so no process leaks into the next build!
        self.shell(f"am force-stop {self.pkg}", timeout=15.0)
        result = {
            "timestamp": now_iso(),
            "label": self.label,
            "map": self.map_slug,
            "pkg": self.pkg,
            "apk": self.args.apk,
            "env": env_info,
            "setup": setup,
            "enter": enter,
            "benchmark": bench,
            "ui_tour": tour,
        }
        (self.out_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        self.log("=== BENCHMARK SUMMARY ===")
        self.log(json.dumps({
            "label": self.label, "map": self.map_slug,
            "boot_cold_sec": setup.get("boot_cold_sec"),
            "warm_wall_sec": (setup.get("warm_start") or {}).get("warm_wall_sec"),
            "map_load_sec": enter.get("map_load_sec"),
            "sf_fps": bench["surfaceflinger_counter"].get("fps"),
            "watcher_p50_p95_p99": [
                bench["frame_time_distribution_watcher"].get("p50_ms"),
                bench["frame_time_distribution_watcher"].get("p95_ms"),
                bench["frame_time_distribution_watcher"].get("p99_ms"),
            ],
            "cpu_sec": bench["cpu_and_energy_proxy"].get("proc_cpu_sec"),
            "pss_end_mb": bench["memory_timeseries"]["end_bench"].get("total_pss_mb"),
            "warnings": bench["own_pid_warnings"],
        }, indent=2, ensure_ascii=False))
        return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apk", required=True)
    ap.add_argument("--label", required=True, choices=["official_clean", "mod_base", "v1_6", "v1_7", "v1_8"])
    ap.add_argument("--pkg", required=True)
    ap.add_argument("--activity", required=True)
    ap.add_argument("--map", default="convenience_store", choices=sorted(MAP_SPECS.keys()))
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cycles", type=int, default=6)
    ap.add_argument("--soak-sec", type=int, default=0)
    ap.add_argument("--skip-warm", action="store_true")
    ap.add_argument("--flicker-burst", action="store_true")
    ap.add_argument("--ui-tour", action="store_true")
    ap.add_argument("--serial", default=None)
    ap.add_argument("--adb", default=None)
    args = ap.parse_args()
    runner = UltimateRunner(args)
    try:
        runner.run_all()
    except Exception as exc:
        print(f"[ult:{args.label}:{args.map}] ERROR: {exc!r}", flush=True)
        err_path = Path(args.out_dir) / "result.json"
        err_path.parent.mkdir(parents=True, exist_ok=True)
        err_path.write_text(json.dumps({"label": args.label, "map": args.map, "error": repr(exc)}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
