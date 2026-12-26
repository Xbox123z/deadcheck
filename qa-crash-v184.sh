#!/bin/bash
# DeadCheck v1.8.4 crash QA: scenarios A/B/C in one emulator session.
set -u
PKG=com.liuhuiqi.deadcheck
OUT=qa-out
mkdir -p $OUT/shots $OUT/logs
exec > >(tee $OUT/logs/qa-console.txt) 2>&1
echo "=== QA start $(date -u +%FT%TZ) ==="
adb wait-for-device
for i in $(seq 1 60); do
  B=$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')
  echo "boot_completed=$B try=$i"
  [ "$B" = "1" ] && break
  sleep 5
done
adb root || true
adb wait-for-device; sleep 3
adb shell wm size 2688x1216 || true
adb shell wm density 440 || true
adb shell settings put secure user_setup_complete 1 || true
adb shell settings put global device_provisioned 1 || true
adb shell pm disable-user --user 0 com.google.android.setupwizard 2>/dev/null || true
adb shell input keyevent 3 || true   # HOME
sleep 2
adb shell getprop ro.build.version.sdk
adb shell getprop ro.product.cpu.abilist
adb shell dumpsys SurfaceFlinger 2>/dev/null | grep -iE 'GLES|OpenGL|vendor|renderer' | head -5 || true

launch_and_watch() {
  # $1=scenario tag  $2=watch seconds
  local TAG=$1 WATCH=$2
  echo "--- [$TAG] launch $(date -u +%FT%TZ) ---"
  adb logcat -c || true
  adb shell am force-stop $PKG || true
  sleep 2
  ACT=$(adb shell cmd package resolve-activity --brief $PKG 2>/dev/null | tail -1 | tr -d '\r')
  echo "[$TAG] resolved activity: $ACT"
  adb shell am start -n "$ACT" || adb shell monkey -p $PKG -c android.intent.category.LAUNCHER 1
  local T=0 ALIVE=0
  while [ $T -lt $WATCH ]; do
    sleep 10; T=$((T+10))
    PID=$(adb shell pidof $PKG 2>/dev/null | tr -d '\r')
    FOCUS=$(adb shell dumpsys window windows 2>/dev/null | grep -m1 mCurrentFocus | tr -d '\r')
    echo "[$TAG] t=${T}s pid='${PID}' focus: $FOCUS"
    if [ -n "$PID" ]; then ALIVE=1; else ALIVE=0; fi
    if [ $T -eq 30 ] || [ $T -eq 60 ] || [ $T -eq $WATCH ]; then
      adb exec-out screencap -p > $OUT/shots/${TAG}-${T}s.png 2>/dev/null || true
      ls -l $OUT/shots/${TAG}-${T}s.png || true
    fi
    if [ -z "$PID" ] && [ $T -ge 20 ]; then
      echo "[$TAG] PROCESS GONE at t=${T}s"
      break
    fi
  done
  PID=$(adb shell pidof $PKG 2>/dev/null | tr -d '\r')
  echo "[$TAG] final pid='${PID}' alive=$ALIVE"
  adb logcat -d -b all > $OUT/logs/logcat-${TAG}.txt 2>/dev/null || adb logcat -d > $OUT/logs/logcat-${TAG}.txt
  echo "[$TAG] logcat lines: $(wc -l < $OUT/logs/logcat-${TAG}.txt)"
  echo "[$TAG] --- crash grep ---"
  grep -nE 'FATAL EXCEPTION|Fatal signal|SIGSEGV|SIGABRT|tombstone|AndroidRuntime|libdcmod|DcMod|GfxSafe|Persist|Presets|Unity.*(Exception|Error|crash)|Process .* has died|am_crash|am_proc_died' $OUT/logs/logcat-${TAG}.txt | head -120 || echo "[$TAG] no crash markers"
  adb shell dumpsys activity exit-info $PKG > $OUT/logs/exitinfo-${TAG}.txt 2>/dev/null || true
  head -40 $OUT/logs/exitinfo-${TAG}.txt || true
  adb shell ls -la /data/tombstones/ 2>/dev/null || true
  adb shell 'ls /data/tombstones/ 2>/dev/null' | tr -d '\r' | while read f; do
    [ -n "$f" ] && adb pull /data/tombstones/$f $OUT/logs/tombstone-${TAG}-$f 2>/dev/null || true
  done
  if [ -n "$PID" ]; then echo "RESULT $TAG ALIVE pid=$PID"; else echo "RESULT $TAG DEAD"; fi
}

echo "===== Scenario A: fresh install v1.8.4 ====="
adb uninstall $PKG || true
adb install -g v184.apk
adb shell dumpsys package $PKG | grep -E 'versionCode|versionName|firstInstall|lastUpdate' | head -6
launch_and_watch A-fresh-v184 90

echo "===== Scenario B: v1.8.3 run, then overlay v1.8.4 ====="
adb uninstall $PKG || true
adb install -g v183.apk
launch_and_watch B1-v183-first 60
adb shell am force-stop $PKG || true; sleep 2
echo "--- overlay install v1.8.4 (keep data) ---"
adb install -r -g v184.apk
adb shell dumpsys package $PKG | grep -E 'versionCode|versionName|firstInstall|lastUpdate' | head -6
adb shell "ls -la /data/data/$PKG/files/ 2>/dev/null; cat /data/data/$PKG/files/dcmod_options_v1.txt 2>/dev/null | head -60" || true
launch_and_watch B2-overlay-v184 90

echo "===== Scenario C: seed dangerous gfx options, launch v1.8.4 ====="
adb shell am force-stop $PKG || true; sleep 2
cat > /tmp/dcmod_options_v1.txt <<'EOF'
# DeadCheck dcmod options v1 (auto-saved; edit with care)
opt.aa=2
opt.hdr=1
opt.scale=1
opt.shadows=120
opt.filtering=2
dcmod.brightIntensity=2.5
dcmod.brightInMenu=1
dcmod.sniperMag=5
EOF
adb push /tmp/dcmod_options_v1.txt /data/local/tmp/dcmod_options_v1.txt
UIDV=$(adb shell stat -c %u /data/data/$PKG 2>/dev/null | tr -d '\r')
echo "app uid=$UIDV"
adb shell "mkdir -p /data/data/$PKG/files && cp /data/local/tmp/dcmod_options_v1.txt /data/data/$PKG/files/dcmod_options_v1.txt && chown $UIDV:$UIDV /data/data/$PKG/files/dcmod_options_v1.txt && chmod 600 /data/data/$PKG/files/dcmod_options_v1.txt && ls -la /data/data/$PKG/files/ && cat /data/data/$PKG/files/dcmod_options_v1.txt"
# also list shared_prefs (Unity PlayerPrefs) for the record
adb shell "ls -la /data/data/$PKG/shared_prefs/ 2>/dev/null" || true
launch_and_watch C-seeded-dangerous 90
echo "--- options file after C (clamp rewrite?) ---"
adb shell "cat /data/data/$PKG/files/dcmod_options_v1.txt 2>/dev/null" || true

echo "=== QA done $(date -u +%FT%TZ) ==="
ls -R $OUT
