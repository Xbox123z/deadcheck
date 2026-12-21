#!/usr/bin/env python3
"""DeadCheck Chinese Mod (com.deadcheck.redux.modmenu.zh) E2E Test Automation Helper.

Provides both importable Python functions and CLI subcommands for driving real
end-to-end verification on an Android emulator via adb + uiautomator XML:
  - dismiss-anr      : Detect and tap "Wait" on Android ANR dialogs
  - screencap        : Capture PNG via adb exec-out and validate non-black ratio
  - overlay-coords   : Exact pixel rects/centers for IMGUI overlays + native UI
  - pick-saf         : Navigate Android DocumentsUI (SAF) to Downloads & pick ZIP
  - tap-text         : Dump uiautomator XML and tap node matching regex
  - logs             : Extract filtered DcMod + Unity + crash/exception logcat

No edits to game source or APK build scripts; safe for use in CI / E2E runners.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from PIL import Image  # type: ignore
except ImportError:  # pragma: no cover - Pillow is installed in workspace
    Image = None

# ---------------------------------------------------------------------------
# ADB discovery & command helpers
# ---------------------------------------------------------------------------

CANDIDATE_ADB_PATHS = (
    os.environ.get("ADB", ""),
    os.path.join(os.environ.get("ANDROID_SDK_ROOT", ""), "platform-tools", "adb")
    if os.environ.get("ANDROID_SDK_ROOT")
    else "",
    os.path.join(os.environ.get("ANDROID_HOME", ""), "platform-tools", "adb")
    if os.environ.get("ANDROID_HOME")
    else "",
    "/home/hatch/workspace/android-quark-emulator/run/sdk/platform-tools/adb",
    "/home/hatch/workspace/harborlight-build/android-sdk/platform-tools/adb",
)

PKG_NAME = "com.deadcheck.redux.modmenu.zh"
DOCS_PACKAGES = (
    "com.google.android.documentsui",
    "com.android.documentsui",
)


def resolve_adb(explicit_adb: Optional[str] = None) -> str:
    """Resolve the adb executable path."""
    if explicit_adb:
        return explicit_adb
    for cand in CANDIDATE_ADB_PATHS:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    found = shutil.which("adb")
    if found:
        return found
    raise FileNotFoundError(
        "adb executable not found. Pass --adb or set $ADB / $ANDROID_SDK_ROOT."
    )


def build_adb_cmd(
    args: Sequence[str],
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
) -> List[str]:
    cmd = [resolve_adb(adb_bin)]
    dev = serial or os.environ.get("ANDROID_SERIAL")
    if dev:
        cmd.extend(["-s", dev])
    cmd.extend(args)
    return cmd


def run_adb(
    args: Sequence[str],
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    timeout: float = 30.0,
    text: bool = True,
    check: bool = False,
) -> subprocess.CompletedProcess:
    cmd = build_adb_cmd(args, adb_bin=adb_bin, serial=serial)
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        text=text,
        check=check,
    )


def adb_shell(
    shell_cmd: str,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    timeout: float = 30.0,
) -> Tuple[int, str, str]:
    cp = run_adb(
        ["shell", shell_cmd],
        adb_bin=adb_bin,
        serial=serial,
        timeout=timeout,
        text=True,
    )
    return cp.returncode, cp.stdout, cp.stderr


def adb_tap(
    x: float,
    y: float,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    timeout: float = 15.0,
) -> Tuple[int, int]:
    ix, iy = int(round(x)), int(round(y))
    run_adb(
        ["shell", "input", "tap", str(ix), str(iy)],
        adb_bin=adb_bin,
        serial=serial,
        timeout=timeout,
        text=True,
        check=True,
    )
    return ix, iy


def adb_swipe(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    duration_ms: int = 300,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    timeout: float = 20.0,
) -> None:
    run_adb(
        [
            "shell",
            "input",
            "swipe",
            str(int(round(x1))),
            str(int(round(y1))),
            str(int(round(x2))),
            str(int(round(y2))),
            str(int(duration_ms)),
        ],
        adb_bin=adb_bin,
        serial=serial,
        timeout=max(timeout, duration_ms / 1000.0 + 10.0),
        text=True,
        check=True,
    )


def adb_hold(
    x: float,
    y: float,
    duration_ms: int = 3200,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
) -> None:
    """Press-and-hold at (x, y) using zero-delta input swipe (e.g. BagButton unpack)."""
    adb_swipe(x, y, x, y, duration_ms=duration_ms, adb_bin=adb_bin, serial=serial)


def get_screen_size(
    *, adb_bin: Optional[str] = None, serial: Optional[str] = None
) -> Tuple[int, int]:
    """Return current display (width, height) accounting for landscape orientation."""
    rc, out, _ = adb_shell("dumpsys window displays", adb_bin=adb_bin, serial=serial)
    if rc == 0:
        m = re.search(r"cur=(\d+)x(\d+)", out)
        if m:
            return int(m.group(1)), int(m.group(2))
    rc, out, _ = adb_shell("wm size", adb_bin=adb_bin, serial=serial)
    if rc == 0:
        matches = re.findall(r"(\d+)x(\d+)", out)
        if matches:
            w, h = int(matches[-1][0]), int(matches[-1][1])
            return w, h
    # Last resort: configured CLS-AL00 landscape profile (same env contract
    # as ci_e2e.py), never the old 960x540 baseline.
    def _env_int(name: str, default: int) -> int:
        try:
            value = int(os.environ.get(name, "") or default)
        except ValueError:
            return default
        return value if value > 0 else default

    return _env_int("DC_SCREEN_W", 2688), _env_int("DC_SCREEN_H", 1216)


def get_resumed_activity(
    *, adb_bin: Optional[str] = None, serial: Optional[str] = None
) -> str:
    """Return top resumed activity string from dumpsys activity."""
    rc, out, _ = adb_shell(
        "dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity'",
        adb_bin=adb_bin,
        serial=serial,
        timeout=15.0,
    )
    return out.strip() if rc == 0 else ""


# ---------------------------------------------------------------------------
# UIAutomator XML dumping & querying
# ---------------------------------------------------------------------------

BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


@dataclass
class UiNode:
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    package: str
    clickable: bool
    enabled: bool
    focused: bool
    selected: bool
    bounds: Tuple[int, int, int, int]

    @property
    def center(self) -> Tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def width(self) -> int:
        return max(0, self.bounds[2] - self.bounds[0])

    @property
    def height(self) -> int:
        return max(0, self.bounds[3] - self.bounds[1])

    @property
    def area(self) -> int:
        return self.width * self.height

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["bounds"] = list(self.bounds)
        d["center"] = list(self.center)
        return d


def parse_bounds(bounds_str: str) -> Optional[Tuple[int, int, int, int]]:
    m = BOUNDS_RE.search(bounds_str or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))


def dump_ui_xml(
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    retries: int = 3,
    retry_delay: float = 1.0,
    timeout: float = 25.0,
) -> str:
    """Dump current Android UI hierarchy XML via uiautomator with retries."""
    remote_paths = ("/data/local/tmp/dc_uidump.xml", "/sdcard/window_dump.xml")
    last_err = ""
    for attempt in range(max(1, retries)):
        for rpath in remote_paths:
            for extra in ([], ["--compressed"]):
                dump_cmd = ["shell", "uiautomator", "dump", *extra, rpath]
                try:
                    cp = run_adb(
                        dump_cmd,
                        adb_bin=adb_bin,
                        serial=serial,
                        timeout=timeout,
                        text=True,
                    )
                except subprocess.TimeoutExpired:
                    last_err = f"uiautomator dump timed out ({rpath})"
                    continue
                combined = (cp.stdout + "\n" + cp.stderr).strip()
                if "dumped to:" in combined.lower() or cp.returncode == 0:
                    cat_cp = run_adb(
                        ["exec-out", "cat", rpath],
                        adb_bin=adb_bin,
                        serial=serial,
                        timeout=15.0,
                        text=False,
                    )
                    xml_text = cat_cp.stdout.decode("utf-8", errors="replace")
                    start_idx = xml_text.find("<?xml")
                    if start_idx < 0:
                        start_idx = xml_text.find("<hierarchy")
                    if start_idx >= 0 and "<node" in xml_text:
                        return xml_text[start_idx:]
                last_err = combined or f"exit={cp.returncode}"
        if attempt + 1 < retries:
            time.sleep(retry_delay)
    raise RuntimeError(f"Failed to dump uiautomator XML after {retries} attempts: {last_err}")


def parse_ui_nodes(xml_text: str) -> List[UiNode]:
    """Parse uiautomator XML into flat list of UiNode entries."""
    root = ET.fromstring(xml_text)
    nodes: List[UiNode] = []
    for elem in root.iter("node"):
        b = parse_bounds(elem.attrib.get("bounds", ""))
        if b is None:
            continue
        nodes.append(
            UiNode(
                text=elem.attrib.get("text", ""),
                content_desc=elem.attrib.get("content-desc", ""),
                resource_id=elem.attrib.get("resource-id", ""),
                class_name=elem.attrib.get("class", ""),
                package=elem.attrib.get("package", ""),
                clickable=elem.attrib.get("clickable", "false").lower() == "true",
                enabled=elem.attrib.get("enabled", "true").lower() == "true",
                focused=elem.attrib.get("focused", "false").lower() == "true",
                selected=elem.attrib.get("selected", "false").lower() == "true",
                bounds=b,
            )
        )
    return nodes


def find_nodes(
    nodes: Sequence[UiNode],
    *,
    text_regex: Optional[str] = None,
    desc_regex: Optional[str] = None,
    any_label_regex: Optional[str] = None,
    res_id_regex: Optional[str] = None,
    class_regex: Optional[str] = None,
    pkg_regex: Optional[str] = None,
    clickable_only: bool = False,
    ignore_case: bool = True,
    min_area: int = 4,
) -> List[UiNode]:
    flags = re.IGNORECASE if ignore_case else 0
    rx_text = re.compile(text_regex, flags) if text_regex else None
    rx_desc = re.compile(desc_regex, flags) if desc_regex else None
    rx_any = re.compile(any_label_regex, flags) if any_label_regex else None
    rx_rid = re.compile(res_id_regex, flags) if res_id_regex else None
    rx_cls = re.compile(class_regex, flags) if class_regex else None
    rx_pkg = re.compile(pkg_regex, flags) if pkg_regex else None

    out: List[UiNode] = []
    for n in nodes:
        if n.area < min_area:
            continue
        if clickable_only and not n.clickable:
            continue
        if rx_text and not rx_text.search(n.text):
            continue
        if rx_desc and not rx_desc.search(n.content_desc):
            continue
        if rx_any and not (rx_any.search(n.text) or rx_any.search(n.content_desc)):
            continue
        if rx_rid and not rx_rid.search(n.resource_id):
            continue
        if rx_cls and not rx_cls.search(n.class_name):
            continue
        if rx_pkg and not rx_pkg.search(n.package):
            continue
        out.append(n)
    return out


def _anr_wait_node(nodes: Sequence[UiNode]) -> Optional[UiNode]:
    """Locate the ANR 'Wait' button in an already-dumped hierarchy, if any."""
    # 1. Exact Android AOSP/Google ANR Wait button resource-id
    wait_nodes = find_nodes(nodes, res_id_regex=r"^android:id/aerr_wait$")
    # 2. Fallback: ANR alert context + "Wait" / "等待" button inside package="android"
    if not wait_nodes:
        anr_banner = find_nodes(
            nodes,
            any_label_regex=r"(isn't responding|not responding|无响应)",
            pkg_regex=r"^android$",
        )
        if anr_banner:
            wait_nodes = find_nodes(
                nodes,
                text_regex=r"^\s*(Wait|等待)\s*$",
                pkg_regex=r"^android$",
            )
    return wait_nodes[0] if wait_nodes else None


# ---------------------------------------------------------------------------
# Subcommand 1: dismiss-anr
# ---------------------------------------------------------------------------

def dismiss_anr(
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Dump uiautomator XML, locate an ANR 'Wait' button, and tap it if present."""
    try:
        xml_text = dump_ui_xml(adb_bin=adb_bin, serial=serial, retries=2)
    except Exception as exc:
        return {"dismissed": False, "anr_detected": False, "error": str(exc)}

    nodes = parse_ui_nodes(xml_text)
    wait_node = _anr_wait_node(nodes)
    wait_nodes = [wait_node] if wait_node is not None else []

    if not wait_nodes:
        return {"dismissed": False, "anr_detected": False, "tapped_xy": None}

    target = wait_nodes[0]
    cx, cy = target.center
    if not dry_run:
        adb_tap(cx, cy, adb_bin=adb_bin, serial=serial)
    return {
        "dismissed": not dry_run,
        "anr_detected": True,
        "dry_run": dry_run,
        "tapped_xy": [cx, cy],
        "node": target.to_dict(),
    }


# ---------------------------------------------------------------------------
# Subcommand 2: screencap
# ---------------------------------------------------------------------------

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def validate_png_file(
    path: str | Path,
    *,
    black_threshold: int = 10,
    min_non_black: float = 0.005,
) -> Dict[str, Any]:
    """Validate PNG signature, dimensions, decodeability, and non-black pixel ratio."""
    p = Path(path)
    if not p.is_file():
        return {"path": str(p), "valid_png": False, "ok": False, "error": "file missing"}

    raw = p.read_bytes()
    size_bytes = len(raw)
    if size_bytes < 33 or raw[:8] != PNG_MAGIC or raw[12:16] != b"IHDR":
        return {
            "path": str(p),
            "bytes": size_bytes,
            "valid_png": False,
            "ok": False,
            "error": "invalid PNG header/IHDR",
        }

    width, height = struct.unpack(">II", raw[16:24])
    res: Dict[str, Any] = {
        "path": str(p),
        "bytes": size_bytes,
        "width": width,
        "height": height,
        "valid_png": width > 0 and height > 0,
        "non_black_ratio": None,
        "mean_luma": None,
        "ok": width > 0 and height > 0,
    }

    if Image is not None:
        try:
            with Image.open(p) as im:
                rgb = im.convert("RGB")
                rgb.load()
                w, h = rgb.size
                res["width"] = w
                res["height"] = h
                # Downsample gently for fast stats if huge; keep exact on <=1280x720
                if w * h > 1_000_000:
                    sample = rgb.resize((w // 2, h // 2))
                else:
                    sample = rgb
                pixels = list(sample.getdata())
                total = len(pixels)
                non_black = 0
                luma_sum = 0.0
                for r, g, b in pixels:
                    if r > black_threshold or g > black_threshold or b > black_threshold:
                        non_black += 1
                    luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
                ratio = (non_black / total) if total else 0.0
                mean_luma = (luma_sum / total) if total else 0.0
                res["non_black_ratio"] = round(ratio, 5)
                res["mean_luma"] = round(mean_luma, 2)
                res["ok"] = bool(res["valid_png"] and ratio >= min_non_black)
        except Exception as exc:
            res["valid_png"] = False
            res["ok"] = False
            res["error"] = f"PIL decode error: {exc}"
    return res


def screencap(
    out_path: str | Path,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    min_non_black: float = 0.005,
    retries: int = 2,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """Capture PNG via `adb exec-out screencap -p` and validate header & non-black ratio."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    last_info: Dict[str, Any] = {"path": str(out), "valid_png": False, "ok": False}
    for attempt in range(max(1, retries)):
        cp = run_adb(
            ["exec-out", "screencap", "-p"],
            adb_bin=adb_bin,
            serial=serial,
            timeout=timeout,
            text=False,
        )
        data = cp.stdout or b""
        # Guard against rare stray CRLF / prefix bytes before PNG signature
        sig_idx = data.find(PNG_MAGIC)
        if sig_idx > 0:
            data = data[sig_idx:]
        if data:
            out.write_bytes(data)
            info = validate_png_file(out, min_non_black=min_non_black)
            info["attempt"] = attempt + 1
            last_info = info
            if info.get("ok"):
                return info
        else:
            last_info = {
                "path": str(out),
                "bytes": 0,
                "valid_png": False,
                "ok": False,
                "attempt": attempt + 1,
                "error": (cp.stderr or b"").decode("utf-8", errors="replace").strip()
                or "empty screencap output",
            }
        if attempt + 1 < retries:
            time.sleep(0.8)
    return last_info


# ---------------------------------------------------------------------------
# Subcommand 3: overlay-coords (exact math matching src/native/dcmod_main.cpp)
# ---------------------------------------------------------------------------

def _rect_entry(x: float, y: float, w: float, h: float) -> Dict[str, Any]:
    x0, y0, x1, y1 = x, y, x + w, y + h
    cx, cy = x + w * 0.5, y + h * 0.5
    return {
        "rect": [round(x, 2), round(y, 2), round(w, 2), round(h, 2)],
        "bounds": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
        "center": [int(round(cx)), int(round(cy))],
        "center_exact": [round(cx, 2), round(cy, 2)],
    }


def _box_overlap(
    a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]
) -> Optional[Tuple[float, float, float, float]]:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 > ix0 and iy1 > iy0:
        return (ix0, iy0, ix1, iy1)
    return None


def compute_overlay_coords(sw: int, sh: int) -> Dict[str, Any]:
    """Compute exact IMGUI overlay coordinates from dcmod_main.cpp draw_dcmod_overlay()
    plus native DeadCheck Unity UI tap points (scaled for 16:9 CanvasScaler 1920x1080)
    and layout collision warnings.
    """
    fsw, fsh = float(sw), float(sh)

    # 1. [导入模组 (ZIP)] button (dcmod_main.cpp lines 1136-1139)
    imp_w = max(210.0, fsw * 0.21)
    imp_h = max(54.0, fsh * 0.085)
    margin = max(16.0, fsh * 0.025)
    stats_left = fsw - 152.0 * (fsh / 540.0)
    imp_x = stats_left - imp_w - margin
    imp_y = margin
    import_zip = _rect_entry(imp_x, imp_y, imp_w, imp_h)

    # 2. [道具数量自定义（雷管 / 炸药包）] panel (dcmod_main.cpp lines 1159-1189)
    confirm_left = fsw - 226.0 * (fsh / 540.0)
    panel_w = min(fsw * 0.62, 820.0, confirm_left - margin * 2.0)
    panel_h = max(175.0, fsh * 0.28)
    px = margin
    py = fsh - panel_h - margin
    panel_entry = _rect_entry(px, py, panel_w, panel_h)

    header_h = max(34.0, panel_h * 0.22)
    row_h = (panel_h - header_h - 20.0) * 0.5
    inner_pad = 16.0
    name_w = panel_w * 0.22
    ctrl_start = px + inner_pad + name_w
    ctrl_w = panel_w - inner_pad * 2.0 - name_w
    gap = 8.0
    cell_w = (ctrl_w - gap * 5.0) / 6.0

    # Native UtilitySelector ConfirmButton (level0 CanvasScaler 1920x1080, matchH=1.0)
    # In 960x540: (734, 411) - (956, 491) -> normalized (0.7646..0.9958, 0.7611..0.9093)
    sx, sy = fsw / 960.0, fsh / 540.0
    util_confirm_box = (734.0 * sx, 411.0 * sy, 956.0 * sx, 491.0 * sy)
    main_stats_box = (808.0 * sx, 22.0 * sy, 886.0 * sx, 99.0 * sy)

    cols = [
        (0, "-5"),
        (1, "-1"),
        (2, "qty_label"),
        (3, "+1"),
        (4, "+5"),
        (5, "zero"),
    ]
    rows: Dict[str, Dict[str, Any]] = {}
    collisions: List[Dict[str, Any]] = []

    imp_box = (imp_x, imp_y, imp_x + imp_w, imp_y + imp_h)
    ov_stats = _box_overlap(imp_box, main_stats_box)
    if ov_stats:
        collisions.append(
            {
                "severity": "low",
                "overlay": "import_zip",
                "native": "MainMenu.StatsButton",
                "overlap_bounds": [round(v, 1) for v in ov_stats],
                "note": "Top-right [导入模组 (ZIP)] partially overlaps MainMenu Stats button; WeaponSelector/UtilitySelector/MapSelector are unaffected.",
            }
        )

    pan_box = (px, py, px + panel_w, py + panel_h)
    ov_conf = _box_overlap(pan_box, util_confirm_box)
    if ov_conf:
        collisions.append(
            {
                "severity": "high",
                "overlay": "utility_panel",
                "native": "UtilitySelector.ConfirmButton",
                "overlap_bounds": [round(v, 1) for v in ov_conf],
                "note": "Custom Utility Panel overlaps left portion of native ConfirmButton! Use native_ui.utility_selector.confirm_safe_tap to tap exposed right edge of ConfirmButton.",
            }
        )

    for i, (rkey, rlabel) in enumerate((("pipe_bomb", "雷管"), ("bomb_bag", "炸药包"))):
        ry = py + header_h + 6.0 + i * (row_h + 6.0)
        row_dict: Dict[str, Any] = {"label": rlabel}
        for cidx, cname in cols:
            cx = ctrl_start + cidx * (cell_w + gap)
            entry = _rect_entry(cx, ry, cell_w, row_h)
            if cname != "qty_label":
                btn_box = (cx, ry, cx + cell_w, ry + row_h)
                ov = _box_overlap(btn_box, util_confirm_box)
                if ov:
                    # Check if a safe non-overlapping left portion exists
                    safe_right = min(cx + cell_w - 2.0, util_confirm_box[0] - 4.0)
                    if safe_right > cx + 8.0:
                        safe_x = int(round((cx + safe_right) * 0.5))
                        safe_y = int(round(ry + row_h * 0.5))
                        entry["safe_tap"] = [safe_x, safe_y]
                        severity = "medium"
                        note = (
                            f"{rkey}.{cname} right edge overlaps native ConfirmButton "
                            f"(x>={util_confirm_box[0]:.0f}); tap safe_tap={[safe_x, safe_y]}."
                        )
                    else:
                        entry["safe_tap"] = None
                        severity = "critical"
                        note = (
                            f"{rkey}.{cname} sits directly over native ConfirmButton! "
                            f"Tapping it also triggers UGUI OnConfirmUtilities simultaneously."
                        )
                    entry["collision_warning"] = note
                    collisions.append(
                        {
                            "severity": severity,
                            "overlay": f"utility_panel.{rkey}.{cname}",
                            "native": "UtilitySelector.ConfirmButton",
                            "overlap_bounds": [round(v, 1) for v in ov],
                            "note": note,
                        }
                    )
                else:
                    entry["safe_tap"] = entry["center"]
            row_dict[cname] = entry
        rows[rkey] = row_dict

    # Safe tap point on unobstructed right portion of UtilitySelector ConfirmButton
    safe_conf_x0 = max(util_confirm_box[0] + 6.0, pan_box[2] + 6.0)
    safe_conf_x1 = util_confirm_box[2] - 6.0
    if safe_conf_x1 > safe_conf_x0:
        util_confirm_safe = [
            int(round((safe_conf_x0 + safe_conf_x1) * 0.5)),
            int(round((util_confirm_box[1] + util_confirm_box[3]) * 0.5)),
        ]
    else:
        util_confirm_safe = [
            int(round((util_confirm_box[0] + util_confirm_box[2]) * 0.5)),
            int(round((util_confirm_box[1] + util_confirm_box[3]) * 0.5)),
        ]

    def pt(x960: float, y540: float) -> List[int]:
        return [int(round(x960 * sx)), int(round(y540 * sy))]

    native_ui = {
        "main_menu": {
            "play": pt(238, 192),
            "about": pt(238, 269),
            "settings": pt(237, 345),
            "exit": pt(237, 421),
            "stats": pt(847, 61),
        },
        "weapon_selector": {
            "categories": {
                "assault_rifles": pt(305, 31),
                "smgs": pt(305, 99),
                "shotguns": pt(305, 167),
                "rifle": pt(305, 236),
                "pistols": pt(305, 304),
                "revolvers": pt(305, 372),
                "lmg": pt(305, 440),
                "custom_weapons": pt(305, 509),
            },
            "list_items": [
                pt(125, 53),
                pt(125, 122),
                pt(125, 192),
                pt(125, 261),
                pt(125, 330),
            ],
            "confirm": pt(831, 447),
        },
        "utility_selector": {
            "list_items": {
                "pipe_bomb": pt(154, 45),
                "bomb_bag": pt(154, 114),
            },
            "confirm_native_center": pt(845, 451),
            "confirm_safe_tap": util_confirm_safe,
        },
        "map_selector": {
            "maps": {
                "convenience_store": pt(147, 125),  # AnyThing (buildIndex=1, smallest!)
                "nightclub": pt(257, 125),          # NightClub (buildIndex=2)
                "community_center": pt(367, 125),   # CommunityCenter (buildIndex=3, 163MB)
                "supermarket": pt(147, 264),        # SuperMarket (buildIndex=5)
                "office": pt(257, 264),             # Office (buildIndex=6)
                "gas_station": pt(367, 264),        # Gas Station (buildIndex=7)
            },
            "confirm": pt(770, 436),
        },
        "mobile_hud": {
            "joystick": pt(112, 394),
            "joystick_forward_end": pt(112, 324),
            "touch_aim_center": pt(660, 220),
            "fire": pt(866, 386),
            "aim": pt(810, 294),
            "reload": pt(751, 362),
            "bag_hold": pt(886, 291),               # Hold >= 3000ms (2.5s unpack)
            "run": pt(735, 448),
            "menu": pt(886, 54),
            "gun1": pt(387, 440),
            "gun2": pt(537, 440),
            "utility3_pipe_bomb": pt(387, 492),
            "utility4_bomb_bag": pt(537, 492),
            "suicide": pt(78, 70),
            "surrender": pt(203, 70),
        },
        "aftermath": {
            "back_to_menu": pt(767, 469),
        },
        "pause_menu": {
            "resume": pt(500, 329),
            "back_to_menu": pt(500, 386),
        },
    }

    return {
        "screen": {"width": sw, "height": sh},
        "import_zip": import_zip,
        "utility_panel": {
            "box": panel_entry,
            "rows": rows,
        },
        "collisions": collisions,
        "native_ui": native_ui,
    }


# ---------------------------------------------------------------------------
# Subcommand 4: tap-text
# ---------------------------------------------------------------------------

def tap_text(
    pattern: str,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    index: int = 0,
    res_id_regex: Optional[str] = None,
    case_sensitive: bool = False,
    clickable_only: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Dump uiautomator XML, match nodes by text/content-desc regex, and tap target."""
    xml_text = dump_ui_xml(adb_bin=adb_bin, serial=serial)
    nodes = parse_ui_nodes(xml_text)
    matches = find_nodes(
        nodes,
        any_label_regex=pattern,
        res_id_regex=res_id_regex,
        clickable_only=clickable_only,
        ignore_case=not case_sensitive,
    )
    if not matches or index >= len(matches):
        return {
            "ok": False,
            "pattern": pattern,
            "match_count": len(matches),
            "tapped_xy": None,
        }
    target = matches[index]
    cx, cy = target.center
    if not dry_run:
        adb_tap(cx, cy, adb_bin=adb_bin, serial=serial)
    return {
        "ok": True,
        "pattern": pattern,
        "match_count": len(matches),
        "dry_run": dry_run,
        "tapped_xy": [cx, cy],
        "node": target.to_dict(),
    }


# ---------------------------------------------------------------------------
# Subcommand 5: pick-saf (Android DocumentsUI navigation via uiautomator XML)
# ---------------------------------------------------------------------------
# API 35 / 960x540 landscape evidence (ci-evidence-run7, shots/10-saf_*.png):
#   * SAF opens on "Recent"; a ZIP pushed to /sdcard/Download/ is NOT indexed
#     into Recent, so it never appears there.
#   * The roots drawer ("Open from") covers the left ~82% of the width and
#     its rows are ~150px tall, so only "Recent" is visible at first;
#     "Downloads" and the device root (sdk_gphone64_x86_64) are below the
#     fold and must be revealed by scrolling *inside the drawer*.
#   * Large blind swipes overshoot "Downloads"; small (~1 row) upward swipes
#     with a uiautomator check after each one are required.
#   * Entering the device root shows breadcrumb + media chips first; the
#     "Download" folder is below the fold and needs main-list scrolling too.

DOWNLOADS_ROOT_RE = r"^\s*(Downloads|下载内容|下载)\s*$"
DOWNLOAD_SINGULAR_RE = r"^\s*Download\s*$"
DRAWER_BTN_DESC_RE = r"(Show roots|Open navigation drawer|显示根目录|打开抽屉|导航抽屉)"
DRAWER_OPEN_RE = r"^\s*(Open from|打开来源|打开自)\s*$"
INTERNAL_ROOT_RE = r"(sdk_gphone|Android SDK|Internal storage|内部存储|emulator)"
DOWNLOAD_DIR_RE = r"^\s*(Download|Downloads|下载)\s*$"
SAF_CONFIRM_RE = r"^\s*(SELECT|OPEN|OK|选择|打开|确定)\s*$"


def _is_documents_ui_active(nodes: Sequence[UiNode]) -> bool:
    for n in nodes:
        if n.package in DOCS_PACKAGES or "documentsui" in n.package.lower():
            return True
    return False


def _on_screen(node: UiNode, sw: int, sh: int) -> bool:
    """True if the node's centre is tappable on screen (not merely in the XML).

    uiautomator lists off-screen / below-the-fold rows too; tapping their
    nominal centre would hit whatever is actually drawn there.
    """
    cx, cy = node.center
    return (
        node.width >= 8
        and node.height >= 8
        and 0 <= cx < sw
        and 0 <= cy < sh
        and node.bounds[1] < sh - 4
        and node.bounds[3] > 4
    )


def _find_visible_label(
    nodes: Sequence[UiNode],
    label_regex: str,
    sw: int,
    sh: int,
    *,
    max_center_x: Optional[float] = None,
    min_top_y: Optional[float] = None,
) -> Optional[UiNode]:
    """First on-screen DocumentsUI node whose text/content-desc matches.

    `max_center_x` restricts to the roots drawer (the main UI behind the
    drawer scrim is still present in the XML and must not be tapped);
    `min_top_y` excludes toolbar titles that merely name the current folder.
    """
    cands = find_nodes(nodes, any_label_regex=label_regex, pkg_regex=r"documentsui")
    if not cands:
        cands = find_nodes(nodes, any_label_regex=label_regex)
    cands = [n for n in cands if "EditText" not in n.class_name and _on_screen(n, sw, sh)]
    if max_center_x is not None:
        cands = [n for n in cands if n.center[0] < max_center_x]
    if min_top_y is not None:
        cands = [n for n in cands if n.bounds[1] >= min_top_y]
    if not cands:
        return None
    # Prefer android:id/title row labels, then topmost, then leftmost.
    cands.sort(
        key=lambda n: (
            0 if n.resource_id.endswith(":id/title") else 1,
            n.bounds[1],
            n.bounds[0],
        )
    )
    return cands[0]


def _drawer_right_edge(nodes: Sequence[UiNode], sw: int, sh: int) -> int:
    """Estimate the roots drawer's right edge from wide left-anchored rows."""
    right = 0
    for n in nodes:
        if "documentsui" not in n.package.lower():
            continue
        if n.bounds[0] < sw * 0.25 and n.width > sw * 0.30 and n.bounds[2] <= sw:
            right = max(right, n.bounds[2])
    if sw * 0.30 < right < sw * 0.92:
        return right
    # Evidence at 960x540: drawer ends ~793px (0.83 * width).
    return int(sw * 0.82)


def _is_drawer_open(nodes: Sequence[UiNode], sw: int, sh: int) -> bool:
    if _find_visible_label(nodes, DRAWER_OPEN_RE, sw, sh) is not None:
        return True
    # Fallback: a "Recent" row well below the toolbar with no hamburger
    # button means the drawer list itself is showing.
    recent = _find_visible_label(nodes, r"^\s*Recent\s*$", sw, sh, min_top_y=sh * 0.30)
    return recent is not None and _find_drawer_button(nodes, sw, sh) is None


def _visible_signature(nodes: Sequence[UiNode]) -> Tuple[Tuple[str, Tuple[int, int, int, int]], ...]:
    """Signature of visible DocumentsUI labels; unchanged => scroll hit the end."""
    return tuple(
        sorted(
            (n.text or n.content_desc, n.bounds)
            for n in nodes
            if "documentsui" in n.package.lower() and (n.text or n.content_desc)
        )
    )


def _find_drawer_button(nodes: Sequence[UiNode], sw: int, sh: int) -> Optional[UiNode]:
    # 1. Standard content-desc ("Show roots" / "Open navigation drawer" / Chinese)
    cands = find_nodes(nodes, desc_regex=DRAWER_BTN_DESC_RE, clickable_only=True)
    if cands:
        return cands[0]
    cands = find_nodes(nodes, desc_regex=DRAWER_BTN_DESC_RE)
    if cands:
        return cands[0]
    # 2. Top-left ImageButton inside DocumentsUI toolbar
    img_btns = find_nodes(
        nodes,
        class_regex=r"ImageButton$",
        pkg_regex=r"documentsui",
        clickable_only=True,
    )
    top_left = [
        n for n in img_btns if n.bounds[0] < sw * 0.18 and n.bounds[1] < sh * 0.22
    ]
    if top_left:
        top_left.sort(key=lambda n: (n.bounds[0], n.bounds[1]))
        return top_left[0]
    return None


def _find_zip_node(
    nodes: Sequence[UiNode],
    zip_substr: str,
    sw: Optional[int] = None,
    sh: Optional[int] = None,
) -> Optional[UiNode]:
    escaped = re.escape(zip_substr)
    # Prefer DocumentsUI title / file row nodes over search box text
    cands = find_nodes(nodes, any_label_regex=escaped, pkg_regex=r"documentsui")
    if not cands:
        cands = find_nodes(nodes, any_label_regex=escaped)
    # Exclude EditText search input fields
    cands = [n for n in cands if "EditText" not in n.class_name]
    if sw is not None and sh is not None:
        cands = [n for n in cands if _on_screen(n, sw, sh)]
    if not cands:
        return None
    # Prefer android:id/title nodes
    titles = [n for n in cands if n.resource_id.endswith(":id/title") or n.resource_id == "android:id/title"]
    return titles[0] if titles else cands[0]


def pick_saf(
    zip_substr: str,
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    shot_dir: Optional[str | Path] = None,
    shot_prefix: str = "saf_picker",
    wait_picker_sec: float = 12.0,
    max_scrolls: int = 3,
    settle_sec: float = 1.2,
    drawer_scrolls: Optional[int] = None,
    list_scrolls: Optional[int] = None,
) -> Dict[str, Any]:
    """Navigate Android DocumentsUI (SAF) to Downloads and tap matching ZIP file.

    Route (API 35, 960x540): Recent does not index /sdcard/Download/, so open
    the roots drawer, swipe up *inside the drawer* in ~1-row steps checking
    uiautomator after each swipe, and tap the first of Downloads / Download /
    device root (sdk_gphone...) that appears. From the device root, scroll
    the main list to the Download folder and tap it. Finally scroll the
    folder list until the ZIP row is on screen and tap it. A screenshot is
    captured at every stage and after every scroll round when `shot_dir`
    is provided.

    `max_scrolls` is kept for CLI compatibility as the per-phase floor;
    the drawer and root-list phases run at least 6 rounds and the folder
    phase at least 4 unless `drawer_scrolls` / `list_scrolls` override them.
    """
    steps: List[str] = []
    shots: Dict[str, Any] = {}
    sdir = Path(shot_dir) if shot_dir else None
    drawer_rounds = drawer_scrolls if drawer_scrolls is not None else max(6, max_scrolls)
    root_rounds = list_scrolls if list_scrolls is not None else max(6, max_scrolls)
    folder_rounds = list_scrolls if list_scrolls is not None else max(4, max_scrolls)

    def take_shot(tag: str) -> None:
        if sdir is None:
            return
        fname = sdir / f"{shot_prefix}_{tag}.png"
        shots[tag] = screencap(fname, adb_bin=adb_bin, serial=serial)

    # Step 0: Wait for DocumentsUI to become active
    deadline = time.time() + wait_picker_sec
    nodes: List[UiNode] = []
    while time.time() < deadline:
        anr = dismiss_anr(adb_bin=adb_bin, serial=serial)
        if anr.get("dismissed"):
            steps.append(f"dismissed_anr@{anr['tapped_xy']}")
            time.sleep(0.8)
        try:
            xml_text = dump_ui_xml(adb_bin=adb_bin, serial=serial, retries=2)
            nodes = parse_ui_nodes(xml_text)
        except Exception as exc:
            steps.append(f"dump_retry:{exc}")
            time.sleep(1.0)
            continue
        if _is_documents_ui_active(nodes):
            steps.append("documentsui_active")
            break
        time.sleep(1.0)

    if not nodes or not _is_documents_ui_active(nodes):
        take_shot("01_error_not_in_picker")
        return {
            "ok": False,
            "error": "DocumentsUI did not become active within timeout",
            "resumed_activity": get_resumed_activity(adb_bin=adb_bin, serial=serial),
            "steps": steps,
            "screenshots": shots,
        }

    take_shot("01_open")
    sw, sh = get_screen_size(adb_bin=adb_bin, serial=serial)

    def refresh_nodes() -> List[UiNode]:
        # One dump per refresh; ANR "Wait" is checked in the same hierarchy
        # instead of a second dismiss_anr() dump (halves TCG round-trips).
        time.sleep(settle_sec)
        fresh = parse_ui_nodes(dump_ui_xml(adb_bin=adb_bin, serial=serial, retries=3))
        wait_node = _anr_wait_node(fresh)
        if wait_node is not None:
            cx, cy = wait_node.center
            adb_tap(cx, cy, adb_bin=adb_bin, serial=serial)
            steps.append(f"dismissed_anr@({cx},{cy})")
            time.sleep(0.6)
            fresh = parse_ui_nodes(dump_ui_xml(adb_bin=adb_bin, serial=serial, retries=3))
        return fresh

    def tap_node(node: UiNode, label: str) -> List[UiNode]:
        cx, cy = node.center
        adb_tap(cx, cy, adb_bin=adb_bin, serial=serial)
        steps.append(f"{label} '{node.text or node.content_desc}'@({cx},{cy})")
        return refresh_nodes()

    def scroll_up(x: float, label: str, y_from: float = 0.70, y_to: float = 0.35) -> List[UiNode]:
        # ~1-row upward swipe; long/fast flings overshoot Downloads entirely.
        adb_swipe(
            x, sh * y_from, x, sh * y_to, duration_ms=700,
            adb_bin=adb_bin, serial=serial,
        )
        steps.append(
            f"{label}@x={int(round(x))},y={int(round(sh * y_from))}->{int(round(sh * y_to))}"
        )
        return refresh_nodes()

    # Step 1: ZIP already on screen (e.g. picker reopened inside Download)?
    target = _find_zip_node(nodes, zip_substr, sw, sh)
    entered: Optional[str] = None  # downloads_root | download_dir | internal_root

    # Step 2: Open the roots drawer and scroll inside it, checking each round
    # for Downloads / Download / device-root (sdk_gphone...) in that priority.
    if target is None:
        if _is_drawer_open(nodes, sw, sh):
            steps.append("drawer_already_open")
        else:
            drawer_btn = _find_drawer_button(nodes, sw, sh)
            if drawer_btn is not None:
                cx, cy = drawer_btn.center
                adb_tap(cx, cy, adb_bin=adb_bin, serial=serial)
                steps.append(f"tap_drawer@({cx},{cy})")
                nodes = refresh_nodes()
            else:
                steps.append("drawer_button_not_found")
        take_shot("02_drawer")

        prev_sig: Optional[Tuple] = None
        for rnd in range(drawer_rounds + 1):
            drawer_right = _drawer_right_edge(nodes, sw, sh)
            # Only nodes inside the drawer count; the dimmed main UI behind
            # the scrim is still in the XML on the right-hand side.
            chosen: Optional[Tuple[str, UiNode]] = None
            for kind, regex in (
                ("downloads_root", DOWNLOADS_ROOT_RE),
                ("download_dir", DOWNLOAD_SINGULAR_RE),
                ("internal_root", INTERNAL_ROOT_RE),
            ):
                node = _find_visible_label(
                    nodes, regex, sw, sh, max_center_x=drawer_right
                )
                if node is not None:
                    chosen = (kind, node)
                    break
            if chosen is not None:
                entered, node = chosen
                nodes = tap_node(node, f"tap_{entered}")
                take_shot("03_after_root_tap")
                break
            if rnd >= drawer_rounds:
                steps.append(f"drawer_scroll_exhausted_after_{rnd}")
                break
            sig = _visible_signature(nodes)
            if sig == prev_sig:
                steps.append(f"drawer_scroll_no_change_round_{rnd + 1}")
                break
            prev_sig = sig
            nodes = scroll_up(drawer_right / 2.0, f"drawer_scroll_up_{rnd + 1}")
            take_shot(f"02_drawer_scroll{rnd + 1}")
            target = _find_zip_node(nodes, zip_substr, sw, sh)
            if target is not None:
                break

    # Step 3: From the device root, scroll the main list (breadcrumb + media
    # chips occupy the first screen) until the Download folder is visible.
    if target is None and entered == "internal_root":
        prev_sig = None
        for rnd in range(root_rounds + 1):
            target = _find_zip_node(nodes, zip_substr, sw, sh)
            if target is not None:
                break
            dl_dir = _find_visible_label(
                nodes, DOWNLOAD_DIR_RE, sw, sh, min_top_y=sh * 0.22
            )
            if dl_dir is not None:
                nodes = tap_node(dl_dir, "tap_Download_dir")
                entered = "download_dir"
                take_shot("04_download_dir")
                break
            if rnd >= root_rounds:
                steps.append(f"root_scroll_exhausted_after_{rnd}")
                break
            sig = _visible_signature(nodes)
            if sig == prev_sig:
                steps.append(f"root_scroll_no_change_round_{rnd + 1}")
                break
            prev_sig = sig
            nodes = scroll_up(sw * 0.55, f"root_scroll_up_{rnd + 1}", y_to=0.44)
            take_shot(f"03_root_scroll{rnd + 1}")

    # Step 4: Scroll inside Downloads root / Download folder to the ZIP row.
    if target is None and entered in ("downloads_root", "download_dir"):
        prev_sig = None
        for rnd in range(folder_rounds + 1):
            target = _find_zip_node(nodes, zip_substr, sw, sh)
            if target is not None:
                break
            if rnd >= folder_rounds:
                steps.append(f"folder_scroll_exhausted_after_{rnd}")
                break
            sig = _visible_signature(nodes)
            if sig == prev_sig:
                steps.append(f"folder_scroll_no_change_round_{rnd + 1}")
                break
            prev_sig = sig
            nodes = scroll_up(sw * 0.55, f"folder_scroll_up_{rnd + 1}", y_to=0.44)
            take_shot(f"04_folder_scroll{rnd + 1}")

    if target is None:
        take_shot("08_not_found")
        visible_texts = sorted(
            {n.text for n in nodes if n.text and "documentsui" in n.package.lower()}
        )
        return {
            "ok": False,
            "error": f"Could not locate '{zip_substr}' in DocumentsUI",
            "entered": entered,
            "visible_texts": visible_texts[:40],
            "steps": steps,
            "screenshots": shots,
        }

    # Step 5: Screenshot with file clearly visible, then tap it!
    take_shot("05_file_visible")
    tx, ty = target.center
    adb_tap(tx, ty, adb_bin=adb_bin, serial=serial)
    steps.append(f"tap_zip '{target.text or target.content_desc}'@({tx},{ty})")
    time.sleep(settle_sec)
    take_shot("06_after_tap")

    # Step 6: If DocumentsUI stayed open (e.g. selection confirmation button), tap SELECT/OPEN
    still_in_picker = False
    try:
        post_nodes = parse_ui_nodes(dump_ui_xml(adb_bin=adb_bin, serial=serial, retries=1))
        if _is_documents_ui_active(post_nodes):
            still_in_picker = True
            confirm_btns = find_nodes(
                post_nodes,
                text_regex=SAF_CONFIRM_RE,
                pkg_regex=r"documentsui",
                clickable_only=True,
            )
            if confirm_btns:
                cx, cy = confirm_btns[0].center
                adb_tap(cx, cy, adb_bin=adb_bin, serial=serial)
                steps.append(f"tap_confirm '{confirm_btns[0].text}'@({cx},{cy})")
                time.sleep(settle_sec)
                take_shot("07_after_confirm")
                post_nodes2 = parse_ui_nodes(
                    dump_ui_xml(adb_bin=adb_bin, serial=serial, retries=1)
                )
                still_in_picker = _is_documents_ui_active(post_nodes2)
    except Exception:
        # Once Unity resumes foreground, uiautomator may report idle error -> means picker closed!
        still_in_picker = False

    return {
        "ok": not still_in_picker,
        "zip_substr": zip_substr,
        "matched_text": target.text or target.content_desc,
        "tapped_xy": [tx, ty],
        "picker_closed": not still_in_picker,
        "entered": entered,
        "node": target.to_dict(),
        "steps": steps,
        "screenshots": shots,
    }



# ---------------------------------------------------------------------------
# Subcommand 6: logs (DcMod + Unity + crash/exception filter)
# ---------------------------------------------------------------------------

LOG_INCLUDE_RE = re.compile(
    r"(\bDcMod\b|\bUnity\b|DcContentPickerActivity|DcModBridge|DeadCheck|"
    r"AndroidRuntime|FATAL EXCEPTION|SIGSEGV|SIGABRT|SIGBUS|SIGILL|TOMBSTONE|"
    r"backtrace:|ANR in|Build fingerprint|Abort message|NullReferenceException|"
    r"MissingMethodException|Il2CppException|com\.deadcheck)",
    re.IGNORECASE,
)

LOG_CRASH_RE = re.compile(
    r"(FATAL EXCEPTION|SIGSEGV|SIGABRT|SIGBUS|SIGILL|Abort message|"
    r"ANR in|Il2CppException|NullReferenceException|Unhandled exception)",
    re.IGNORECASE,
)


def extract_logs(
    *,
    adb_bin: Optional[str] = None,
    serial: Optional[str] = None,
    tail: int = 300,
    clear: bool = False,
    out_file: Optional[str | Path] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """Pull filtered DcMod + Unity + crash/exception lines from logcat."""
    if clear:
        run_adb(["logcat", "-c"], adb_bin=adb_bin, serial=serial, timeout=10.0)
        return {"cleared": True, "lines": [], "crash_lines": []}

    cp = run_adb(
        ["logcat", "-d", "-v", "threadtime"],
        adb_bin=adb_bin,
        serial=serial,
        timeout=timeout,
        text=False,
    )
    raw_text = (cp.stdout or b"").decode("utf-8", errors="replace")
    filtered = [ln for ln in raw_text.splitlines() if LOG_INCLUDE_RE.search(ln)]
    if tail > 0 and len(filtered) > tail:
        filtered = filtered[-tail:]

    crashes = [ln for ln in filtered if LOG_CRASH_RE.search(ln)]
    dcmod_lines = [ln for ln in filtered if "DcMod" in ln]

    if out_file:
        out_p = Path(out_file)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text("\n".join(filtered) + ("\n" if filtered else ""), encoding="utf-8")

    return {
        "total_filtered": len(filtered),
        "dcmod_count": len(dcmod_lines),
        "crash_count": len(crashes),
        "out_file": str(out_file) if out_file else None,
        "crash_lines": crashes,
        "lines": filtered,
    }


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dc_test_helper.py",
        description="DeadCheck Chinese Mod E2E Emulator Test Automation Helper",
    )
    p.add_argument("--adb", default=None, help="Explicit path to adb binary")
    p.add_argument("-s", "--serial", default=None, help="ADB device serial (e.g. emulator-5554)")

    sub = p.add_subparsers(dest="cmd", required=True)

    # dismiss-anr
    p_anr = sub.add_parser("dismiss-anr", help="Find and tap 'Wait' on Android ANR dialog")
    p_anr.add_argument("--dry-run", action="store_true", help="Detect only without tapping")

    # screencap
    p_cap = sub.add_parser("screencap", help="Capture PNG via adb exec-out and validate")
    p_cap.add_argument("out_png", help="Destination PNG file path")
    p_cap.add_argument("--min-non-black", type=float, default=0.005, help="Minimum non-black pixel ratio")
    p_cap.add_argument("--retries", type=int, default=2, help="Capture retry attempts")

    # overlay-coords
    p_ov = sub.add_parser("overlay-coords", help="Print JSON of exact overlay & native UI pixel coords")
    p_ov.add_argument("sw", type=int, help="Screen width in pixels (e.g. 960 or 1280)")
    p_ov.add_argument("sh", type=int, help="Screen height in pixels (e.g. 540 or 720)")

    # pick-saf
    p_saf = sub.add_parser("pick-saf", help="Navigate Android DocumentsUI to Downloads and tap ZIP")
    p_saf.add_argument("zip_substr", help="Substring of ZIP filename to select (e.g. dc-rpg7)")
    p_saf.add_argument("--shot-dir", default=None, help="Directory to save picker screenshots")
    p_saf.add_argument("--shot-prefix", default="saf_picker", help="Filename prefix for picker screenshots")
    p_saf.add_argument("--wait-sec", type=float, default=12.0, help="Seconds to wait for DocumentsUI")
    p_saf.add_argument("--max-scrolls", type=int, default=3, help="Per-phase scroll floor (drawer/root run >=6, folder >=4)")
    p_saf.add_argument("--drawer-scrolls", type=int, default=None, help="Max upward scrolls inside the roots drawer (default max(6, --max-scrolls))")
    p_saf.add_argument("--list-scrolls", type=int, default=None, help="Max scrolls in device-root / Download folder lists (default max(6/4, --max-scrolls))")
    p_saf.add_argument("--settle-sec", type=float, default=1.2, help="Wait between UI taps")

    # tap-text
    p_tap = sub.add_parser("tap-text", help="Dump uiautomator XML and tap node matching regex")
    p_tap.add_argument("regex", help="Regex matched against text or content-desc")
    p_tap.add_argument("--index", type=int, default=0, help="Match index to tap (default 0)")
    p_tap.add_argument("--res-id", default=None, help="Optional resource-id regex filter")
    p_tap.add_argument("--case-sensitive", action="store_true", help="Use case-sensitive matching")
    p_tap.add_argument("--clickable-only", action="store_true", help="Restrict to clickable=true nodes")
    p_tap.add_argument("--dry-run", action="store_true", help="Locate node without tapping")

    # logs
    p_log = sub.add_parser("logs", help="Extract filtered DcMod + Unity + crash/exception logs")
    p_log.add_argument("--tail", type=int, default=300, help="Max filtered lines to keep (0=all)")
    p_log.add_argument("--clear", action="store_true", help="Clear logcat buffer instead of dumping")
    p_log.add_argument("--out", default=None, help="Optional file path to save filtered logs")
    p_log.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.cmd == "overlay-coords":
        res = compute_overlay_coords(args.sw, args.sh)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "dismiss-anr":
        res = dismiss_anr(adb_bin=args.adb, serial=args.serial, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "screencap":
        res = screencap(
            args.out_png,
            adb_bin=args.adb,
            serial=args.serial,
            min_non_black=args.min_non_black,
            retries=args.retries,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.cmd == "pick-saf":
        res = pick_saf(
            args.zip_substr,
            adb_bin=args.adb,
            serial=args.serial,
            shot_dir=args.shot_dir,
            shot_prefix=args.shot_prefix,
            wait_picker_sec=args.wait_sec,
            max_scrolls=args.max_scrolls,
            settle_sec=args.settle_sec,
            drawer_scrolls=args.drawer_scrolls,
            list_scrolls=args.list_scrolls,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.cmd == "tap-text":
        res = tap_text(
            args.regex,
            adb_bin=args.adb,
            serial=args.serial,
            index=args.index,
            res_id_regex=args.res_id,
            case_sensitive=args.case_sensitive,
            clickable_only=args.clickable_only,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.cmd == "logs":
        res = extract_logs(
            adb_bin=args.adb,
            serial=args.serial,
            tail=args.tail,
            clear=args.clear,
            out_file=args.out,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.clear:
            print("logcat cleared.")
        else:
            for ln in res["lines"]:
                print(ln)
            if res["crash_count"] > 0:
                print(
                    f"\n[dc_test_helper] WARNING: {res['crash_count']} crash/exception lines detected!",
                    file=sys.stderr,
                )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
