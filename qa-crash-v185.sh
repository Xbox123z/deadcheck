#!/bin/bash
set -u
PKG=com.liuhuiqi.deadcheck
OUT=qa-out4
mkdir -p $OUT/shots $OUT/logs
exec > >(tee $OUT/logs/qa4-console.txt) 2>&1
echo "=== QA4 v1.8.5 start $(date -u +%FT%TZ) ==="
adb wait-for-device
for i in $(seq 1 60); do B=$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r'); [ "$B" = "1" ] && break; sleep 5; done
adb root || true; adb wait-for-device; sleep 3
adb shell wm size 2688x1216; adb shell wm density 440
adb shell settings put secure user_setup_complete 1 || true
adb shell settings put global device_provisioned 1 || true
adb shell settings put secure immersive_mode_confirmations confirmed || true
adb shell pm disable-user --user 0 com.google.android.setupwizard 2>/dev/null || true
adb shell input keyevent 3 || true; sleep 2

watch_pkg() { # $1 tag $2 seconds
  local TAG=$1 WATCH=$2
  echo "--- [$TAG] launch $(date -u +%FT%TZ) ---"
  adb logcat -c || true
  adb shell am force-stop $PKG || true; sleep 2
  ACT=$(adb shell cmd package resolve-activity --brief $PKG 2>/dev/null | tail -1 | tr -d '\r')
  echo "[$TAG] activity=$ACT"
  T0=$(date +%s)
  adb shell am start -n "$ACT"
  local T=0
  while [ $T -lt $WATCH ]; do
    sleep 5; T=$((T+5))
    PID=$(adb shell pidof $PKG 2>/dev/null | tr -d '\r')
    echo "[$TAG] t=${T}s pid='${PID}'"
    if [ $((T % 15)) -eq 0 ] || [ $T -eq 5 ]; then
      adb exec-out screencap -p > $OUT/shots/${TAG}-${T}s.png 2>/dev/null || true
      ls -l $OUT/shots/${TAG}-${T}s.png || true
    fi
    if [ -z "$PID" ] && [ $T -ge 15 ]; then echo "[$TAG] GONE t=${T}s"; break; fi
  done
  PID=$(adb shell pidof $PKG 2>/dev/null | tr -d '\r')
  adb logcat -d -b all > $OUT/logs/logcat-${TAG}.txt 2>/dev/null || true
  echo "[$TAG] --- DcMod tail ---"
  grep -E 'DcMod|berberis: Undefined|Fatal signal|FATAL EXCEPTION' $OUT/logs/logcat-${TAG}.txt | tail -30 || true
  adb shell dumpsys activity exit-info $PKG > $OUT/logs/exitinfo-${TAG}.txt 2>/dev/null || true
  head -20 $OUT/logs/exitinfo-${TAG}.txt || true
  adb shell 'ls /data/tombstones/ 2>/dev/null' | tr -d '\r' | while read f; do
    [ -n "$f" ] && adb pull /data/tombstones/$f $OUT/logs/tombstone-${TAG}-$f 2>/dev/null || true
  done
  if [ -n "$PID" ]; then echo "RESULT $TAG ALIVE pid=$PID"; else echo "RESULT $TAG DEAD"; fi
}

echo "===== H: fresh install v1.8.5 ====="
adb uninstall $PKG || true
adb install -g v185.apk
adb shell dumpsys package $PKG | grep -E 'versionCode|versionName' | head -4
watch_pkg H-v185-fresh 90

echo "===== I: v1.8.3 run then overlay v1.8.5 ====="
adb uninstall $PKG || true
adb install -g v183.apk
watch_pkg I1-v183-first 45
adb shell am force-stop $PKG || true; sleep 2
adb install -r -g v185.apk
adb shell dumpsys package $PKG | grep -E 'versionCode|versionName|firstInstall|lastUpdate' | head -6
watch_pkg I2-v185-overlay 90
echo "=== QA4 done $(date -u +%FT%TZ) ==="
ls -R $OUT
