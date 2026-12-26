#!/bin/bash
set -u
OUT=qa-out2
mkdir -p $OUT/shots $OUT/logs
exec > >(tee $OUT/logs/qa2-console.txt) 2>&1
echo "=== QA2 start $(date -u +%FT%TZ) ==="
adb wait-for-device
for i in $(seq 1 60); do B=$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r'); [ "$B" = "1" ] && break; sleep 5; done
adb root || true; adb wait-for-device; sleep 3
adb shell settings put secure user_setup_complete 1 || true
adb shell settings put global device_provisioned 1 || true
adb shell pm disable-user --user 0 com.google.android.setupwizard 2>/dev/null || true
adb shell input keyevent 3 || true; sleep 2

watch_pkg() { # $1 tag $2 pkg $3 seconds
  local TAG=$1 PKG=$2 WATCH=$3
  echo "--- [$TAG] pkg=$PKG launch $(date -u +%FT%TZ) ---"
  adb shell am force-stop $PKG || true; sleep 2
  ACT=$(adb shell cmd package resolve-activity --brief $PKG 2>/dev/null | tail -1 | tr -d '\r')
  echo "[$TAG] activity=$ACT"
  adb shell am start -n "$ACT"
  local T=0
  while [ $T -lt $WATCH ]; do
    sleep 5; T=$((T+5))
    PID=$(adb shell pidof $PKG 2>/dev/null | tr -d '\r')
    echo "[$TAG] t=${T}s pid='${PID}'"
    adb exec-out screencap -p > $OUT/shots/${TAG}-${T}s.png 2>/dev/null || true
    ls -l $OUT/shots/${TAG}-${T}s.png || true
    if [ -z "$PID" ] && [ $T -ge 15 ]; then echo "[$TAG] GONE t=${T}s"; break; fi
  done
  PID=$(adb shell pidof $PKG 2>/dev/null | tr -d '\r')
  adb logcat -d -b all > $OUT/logs/logcat-${TAG}.txt 2>/dev/null || true
  grep -E 'berberis: Undefined|Fatal signal|FATAL EXCEPTION|restore complete|GfxSafe|IntroSkip' $OUT/logs/logcat-${TAG}.txt | tail -15 || true
  if [ -n "$PID" ]; then echo "RESULT $TAG ALIVE pid=$PID"; else echo "RESULT $TAG DEAD"; fi
}

echo "===== D: fresh v1.8.4, Mate70 size, early shots ====="
adb shell wm size 2688x1216; adb shell wm density 440
adb uninstall com.liuhuiqi.deadcheck || true
adb install -g v184.apk
watch_pkg D-v184-earlyshots com.liuhuiqi.deadcheck 60

echo "===== E: fresh v1.8.4, DEFAULT display size ====="
adb shell wm size reset; adb shell wm density reset
adb uninstall com.liuhuiqi.deadcheck || true
adb install -g v184.apk
watch_pkg E-v184-defaultsize com.liuhuiqi.deadcheck 60

echo "===== F: fresh v1.8.2-compat (pre-persistence) ====="
adb shell wm size 2688x1216; adb shell wm density 440
adb install -g v182.apk
adb shell pm list packages | grep -iE 'dead|liuhuiqi' || true
FPKG=$(adb shell pm list packages | tr -d '\r' | sed 's/package://' | grep -iE 'deadcheck' | head -1)
echo "F pkg candidate: $FPKG"
watch_pkg F-v182 "$FPKG" 60
echo "=== QA2 done $(date -u +%FT%TZ) ==="
ls -R $OUT
