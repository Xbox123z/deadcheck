#!/usr/bin/env bash
set -euo pipefail

CYCLES="${1:-6}"

adb shell wm size 2688x1216
adb shell wm density 440
adb root || true
adb shell setprop ro.product.model CLS-AL00 || true
adb shell setprop ro.product.brand HUAWEI || true
adb shell setprop ro.product.manufacturer HUAWEI || true
adb shell settings put global anr_show_background 0
adb shell settings put global policy_control immersive.full=*
adb shell settings put secure immersive_mode_confirmations confirmed
adb shell pm disable-user --user 0 com.google.android.apps.nexuslauncher || true
pip install -q pillow
mkdir -p ab-out
cp sha256-inputs.txt ab-out/

echo "================ 1/3: Official Clean 4.2 ================"
python3 verify/ci_perf_ab.py \
  --apk official.apk --label official_clean \
  --pkg com.Studio.Rampage \
  --activity com.unity3d.player.UnityPlayerGameActivity \
  --cycles "${CYCLES}" \
  --out-dir ab-out/official_clean

echo "================ 2/3: Chinese Mod v1.6 ================"
python3 verify/ci_perf_ab.py \
  --apk v16.apk --label v1_6 \
  --pkg com.deadcheck.redux.modmenu.zh \
  --activity com.deadcheck.mod.DcMainActivity \
  --cycles "${CYCLES}" \
  --out-dir ab-out/v1_6

echo "================ 3/3: Chinese Mod v1.7 ================"
python3 verify/ci_perf_ab.py \
  --apk v17.apk --label v1_7 \
  --pkg com.deadcheck.redux.modmenu.zh \
  --activity com.deadcheck.mod.DcMainActivity \
  --cycles "${CYCLES}" \
  --ui-tour \
  --out-dir ab-out/v1_7

python3 - <<'PY'
import json, pathlib
out = {}
for name in ("official_clean", "v1_6", "v1_7"):
    p = pathlib.Path("ab-out") / name / "result.json"
    if p.is_file():
        out[name] = json.loads(p.read_text(encoding="utf-8"))
pathlib.Path("ab-out/ab_summary.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
print("\n================= A/B COMPARISON TABLE =================")
print(f"{'Build':16s} | {'Entered':7s} | {'SF Frames':9s} | {'SF AvgFPS':9s} | {'SF AvgMs':8s} | {'SF p50':7s} | {'SF p95':7s} | {'SF >500ms':9s} | {'SetCB':6s} | {'Swappy':6s} | {'Crash':5s}")
print("-" * 125)
for name in ("official_clean", "v1_6", "v1_7"):
    d = out.get(name, {})
    b = d.get("benchmark", {})
    sf = b.get("surfaceflinger", {})
    w = b.get("warnings", {})
    ent = str(d.get("enter", {}).get("entered"))
    print(f"{name:16s} | {ent:7s} | {str(sf.get('unique_frames')):9s} | {str(sf.get('avg_fps')):9s} | {str(sf.get('avg_ms')):8s} | {str(sf.get('p50_ms')):7s} | {str(sf.get('p95_ms')):7s} | {str(sf.get('gt_500ms_count')):9s} | {str(w.get('SetConstantBuffer_count')):6s} | {str(w.get('SwappyDisplayManager_count')):6s} | {str(w.get('crash_count')):5s}")
PY
