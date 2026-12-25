#!/usr/bin/env bash
set -euo pipefail

# Args: <order_csv> <map_slug> <cycles> <soak_sec> <flicker_flag> <tour_build>
ORDER_CSV="${1:-official_clean,mod_base,v1_6,v1_7,v1_8}"
MAP_SLUG="${2:-convenience_store}"
CYCLES="${3:-6}"
SOAK_SEC="${4:-0}"
FLICKER="${5:-1}"
TOUR_BUILD="${6:-v1_8}"

adb wait-for-device
adb shell wm size 2688x1216
adb shell wm density 440
adb root || true
adb wait-for-device
sleep 2
adb shell setprop ro.product.model CLS-AL00 || true
adb shell setprop ro.product.brand HUAWEI || true
adb shell setprop ro.product.manufacturer HUAWEI || true
adb shell settings put global anr_show_background 0
adb shell settings put global policy_control immersive.full=*
adb shell settings put secure immersive_mode_confirmations confirmed
adb shell pm disable-user --user 0 com.google.android.apps.nexuslauncher || true
pip install -q pillow

mkdir -p ult-out
cp sha256-inputs.txt ult-out/
export HOST_CPU_INFO="$(lscpu | grep -E 'Model name|CPU\(s\):|BogoMIPS' | tr '\n' '; ' || true)"
echo "Host CPU: ${HOST_CPU_INFO}"
echo "Plan: builds=${ORDER_CSV} map=${MAP_SLUG} cycles=${CYCLES} soak=${SOAK_SEC}s flicker=${FLICKER} tour=${TOUR_BUILD}"

IFS=',' read -ra BUILDS <<< "${ORDER_CSV}"
for B in "${BUILDS[@]}"; do
  case "${B}" in
    official_clean)
      APK="official.apk"; PKG="com.Studio.Rampage"; ACT="com.unity3d.player.UnityPlayerGameActivity" ;;
    mod_base)
      APK="modbase.apk"; PKG="com.deadcheck.redux.modmenu"; ACT="com.unity3d.player.UnityPlayerGameActivity" ;;
    v1_6)
      APK="v16.apk"; PKG="com.deadcheck.redux.modmenu.zh"; ACT="com.deadcheck.mod.DcMainActivity" ;;
    v1_7)
      APK="v17.apk"; PKG="com.deadcheck.redux.modmenu.zh"; ACT="com.deadcheck.mod.DcMainActivity" ;;
    v1_8)
      APK="v18.apk"; PKG="com.deadcheck.redux.modmenu.zh"; ACT="com.deadcheck.mod.DcMainActivity" ;;
    *)
      echo "Unknown build: ${B}"; exit 1 ;;
  esac

  EXTRA_ARGS=()
  if [[ "${FLICKER}" == "1" ]]; then
    EXTRA_ARGS+=(--flicker-burst)
  fi
  if [[ "${B}" == "${TOUR_BUILD}" ]]; then
    EXTRA_ARGS+=(--ui-tour)
  fi
  if [[ "${SOAK_SEC}" -gt 0 || "${MAP_SLUG}" != "convenience_store" ]]; then
    EXTRA_ARGS+=(--skip-warm)
  fi

  echo "================ RUNNING ${B} on ${MAP_SLUG} ================"
  python3 verify/ci_perf_ultimate.py \
    --apk "${APK}" --label "${B}" --pkg "${PKG}" --activity "${ACT}" \
    --map "${MAP_SLUG}" --cycles "${CYCLES}" --soak-sec "${SOAK_SEC}" \
    --out-dir "ult-out/${B}" "${EXTRA_ARGS[@]}"
done

python3 - "${ORDER_CSV}" <<'PY'
import json, pathlib, sys
order = sys.argv[1].split(",")
out = {"order": order, "results": {}}
for name in order:
    p = pathlib.Path("ult-out") / name / "result.json"
    if p.is_file():
        out["results"][name] = json.loads(p.read_text(encoding="utf-8"))
pathlib.Path("ult-out/ultimate_summary.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

print("\n================= ULTIMATE BENCHMARK TABLE =================")
print(f"{'Build':15s} | {'Cold(s)':7s} | {'Warm(s)':7s} | {'Load(s)':7s} | {'SF_FPS':6s} | {'P50ms':6s} | {'P95ms':6s} | {'P99ms':6s} | {'1%Low':6s} | {'CPU(s)':6s} | {'PSS_MB':6s} | {'SetCB':5s} | {'OtherP':6s}")
print("-" * 124)
for name in order:
    d = out["results"].get(name, {})
    s = d.get("setup", {})
    e = d.get("enter", {})
    b = d.get("benchmark", {})
    sf = b.get("surfaceflinger_counter", {})
    wt = b.get("frame_time_distribution_watcher", {})
    cp = b.get("cpu_and_energy_proxy", {})
    mm = b.get("memory_timeseries", {}).get("end_bench", {})
    w = b.get("own_pid_warnings", {})
    warm = (s.get("warm_start") or {}).get("warm_wall_sec")
    print(f"{name:15s} | {str(s.get('boot_cold_sec')):7s} | {str(warm):7s} | {str(e.get('map_load_sec')):7s} | "
          f"{str(sf.get('fps')):6s} | {str(wt.get('p50_ms')):6s} | {str(wt.get('p95_ms')):6s} | {str(wt.get('p99_ms')):6s} | "
          f"{str(wt.get('one_pct_low_fps')):6s} | {str(cp.get('proc_cpu_sec')):6s} | {str(mm.get('total_pss_mb')):6s} | "
          f"{str(w.get('SetConstantBuffer')):5s} | {str(w.get('other_pid_unity_lines')):6s}")
PY
