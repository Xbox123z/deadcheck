#!/bin/bash
set -u
PKG=com.liuhuiqi.deadcheck
OUT=qa-v187-out
mkdir -p "$OUT/shots" "$OUT/logs"
exec > >(tee "$OUT/logs/qa-console.txt") 2>&1

echo "=== DeadCheck v1.8.7 KVM QA start $(date -u +%FT%TZ) ==="
adb wait-for-device
for i in $(seq 1 60); do
  B=$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')
  [ "$B" = "1" ] && break
  sleep 5
done
adb root || true
adb wait-for-device
sleep 3
adb shell wm size 2688x1216 || true
adb shell wm density 440 || true
adb shell settings put secure user_setup_complete 1 || true
adb shell settings put global device_provisioned 1 || true
adb shell pm disable-user --user 0 com.google.android.setupwizard 2>/dev/null || true
adb shell input keyevent 3 || true
sleep 2
echo "SDK=$(adb shell getprop ro.build.version.sdk | tr -d '\r') ABI=$(adb shell getprop ro.product.cpu.abilist | tr -d '\r')"

run_scenario() {
  local NAME=$1
  local WATCH=$2
  echo ""
  echo "==================== SCENARIO: $NAME (watch ${WATCH}s) ===================="
  adb logcat -c || true
  adb shell am force-stop "$PKG" || true
  sleep 2
  ACT=$(adb shell cmd package resolve-activity --brief "$PKG" 2>/dev/null | tail -1 | tr -d '\r')
  echo "[$NAME] resolved activity: $ACT"
  adb shell am start -n "$ACT" || adb shell monkey -p "$PKG" -c android.intent.category.LAUNCHER 1

  local T=0
  local SURVIVED_60=0
  while [ $T -lt "$WATCH" ]; do
    sleep 15
    T=$((T + 15))
    PID=$(adb shell pidof "$PKG" 2>/dev/null | tr -d '\r')
    FOCUS=$(adb shell dumpsys window windows 2>/dev/null | grep -m1 mCurrentFocus | tr -d '\r')
    if [ -n "$PID" ]; then
      echo "[$NAME] ALIVE t=${T}s pid=$PID focus=$FOCUS"
      if [ $T -ge 60 ]; then SURVIVED_60=1; fi
    else
      echo "[$NAME] DEAD t=${T}s focus=$FOCUS"
      break
    fi
    if [ $T -eq 45 ] || [ $T -eq 60 ] || [ $T -eq "$WATCH" ]; then
      adb exec-out screencap -p > "$OUT/shots/${NAME}-${T}s.png" 2>/dev/null || true
      ls -l "$OUT/shots/${NAME}-${T}s.png" || true
    fi
    # At t=60s (after taking clean 60s screenshot), tap "Got it" fullscreen dialog area & Mod menu area to verify UI interaction causes 0 SIGILL
    if [ $T -eq 60 ]; then
      adb shell input tap 1344 820 || true
      sleep 1
    fi
  done

  FINAL_PID=$(adb shell pidof "$PKG" 2>/dev/null | tr -d '\r')
  adb exec-out screencap -p > "$OUT/shots/${NAME}-final.png" 2>/dev/null || true
  adb logcat -d -b all > "$OUT/logs/${NAME}-logcat.txt" 2>/dev/null || adb logcat -d > "$OUT/logs/${NAME}-logcat.txt"
  adb shell dumpsys activity exit-info "$PKG" > "$OUT/logs/${NAME}-exitinfo.txt" 2>/dev/null || true

  echo "[$NAME] logcat lines: $(wc -l < "$OUT/logs/${NAME}-logcat.txt")"
  echo "[$NAME] --- DcMod key assertions ---"
  grep -E '\[Hook\] Summary|\[Hook\] FAIL|\[GfxSafe\]|\[Buttons\]|\[Presets\]|\[Persist\]|initialized!' "$OUT/logs/${NAME}-logcat.txt" | head -80 || true
  echo "[$NAME] restore complete count: $(grep -c 'restore complete' "$OUT/logs/${NAME}-logcat.txt" || true)"
  echo "[$NAME] crash/fatal count: $(grep -cE 'FATAL EXCEPTION|Fatal signal|SIGILL|SIGSEGV|SIGABRT|berberis.*Undefined' "$OUT/logs/${NAME}-logcat.txt" || true)"
  grep -nE 'FATAL EXCEPTION|Fatal signal|SIGILL|SIGSEGV|SIGABRT|berberis.*Undefined' "$OUT/logs/${NAME}-logcat.txt" | head -20 || true
  if [ "$SURVIVED_60" = "1" ] && [ -n "$FINAL_PID" ]; then
    echo "RESULT $NAME PASS_ALIVE_GE60S final_pid=$FINAL_PID"
  else
    echo "RESULT $NAME FAIL_DEAD final_pid='$FINAL_PID'"
  fi
  adb shell am force-stop "$PKG" || true
  sleep 2
}

# ==============================================================================
# SCENARIO 1: Fresh install v1.8.7
# ==============================================================================
echo "===== Installing fresh v1.8.7 ====="
adb uninstall "$PKG" || true
adb install -g v187.apk
adb shell dumpsys package "$PKG" | grep -E 'versionCode|versionName|firstInstall|lastUpdate' | head -6
run_scenario fresh-v187 75

# ==============================================================================
# SCENARIO 2: True overlay upgrade v1.8.3 + legacy dangerous gfx & presets/buttons -> v1.8.7
# ==============================================================================
echo ""
echo "===== Installing v1.8.3 first for true overlay upgrade ====="
adb uninstall "$PKG" || true
adb install -g v183.apk
adb shell dumpsys package "$PKG" | grep -E 'versionCode|versionName|firstInstall|lastUpdate' | head -6

echo "--- Probing v1.8.3 boot in emulator (expected to crash on Berberis TBZ; recording honestly) ---"
adb logcat -c || true
ACT183=$(adb shell cmd package resolve-activity --brief "$PKG" 2>/dev/null | tail -1 | tr -d '\r')
adb shell am start -n "$ACT183" || true
sleep 20
PID183=$(adb shell pidof "$PKG" 2>/dev/null | tr -d '\r')
echo "[v183-pre-probe] t=20s pid='$PID183'"
adb logcat -d -b all > "$OUT/logs/v183-pre-probe-logcat.txt" 2>/dev/null || true
grep -E 'restore complete|Fatal signal|SIGILL|berberis.*Undefined' "$OUT/logs/v183-pre-probe-logcat.txt" | head -10 || true
adb shell am force-stop "$PKG" || true
sleep 2

echo "--- Injecting realistic v1.8.3 legacy data (opt.aa=4, opt.hdr=1, custom buttons, legacy preset) ---"
UIDV=$(adb shell stat -c %u "/data/data/$PKG" 2>/dev/null | tr -d '\r')
echo "App UID=$UIDV"
cat > /tmp/legacy_options_v1.txt <<'EOF'
# DeadCheck dcmod options v1 (v1.8.3 legacy seeded dangerous gfx + buttons + gameplay)
opt.aa=4
opt.hdr=1
opt.scale=1
opt.shadows=120
opt.filtering=2
dcmod.utilQty0=5
dcmod.utilQty1=3
dcmod.compQty0=2
dcmod.compQty1=1
dcmod.sniperMag=6
dcmod.btn.FireButton.scale=1.3500
dcmod.btn.FireButton.x=700.00
dcmod.btn.FireButton.y=-170.00
feature.PlayerHealthSettings.maxHealth.enabled=1
feature.PlayerHealthSettings.maxHealth.value=250
EOF

cat > /tmp/legacy_preset_index.txt <<'EOF'
# DCMOD_PRESETS_INDEX v2
seeded=1
active=__default__
next_seq=2
preset=p_legacy1	%E6%97%A7%E7%89%88%E8%87%AA%E5%AE%9A%E4%B9%89	1766700000	5
# END
EOF

cat > /tmp/legacy_preset_item.opt <<'EOF'
# DCMOD_PRESET_OPT v2
opt.aa=2
opt.hdr=1
dcmod.utilQty0=5
dcmod.btn.FireButton.scale=1.3500
feature.PlayerHealthSettings.maxHealth.enabled=1
# END
EOF

adb push /tmp/legacy_options_v1.txt /data/local/tmp/legacy_options_v1.txt
adb push /tmp/legacy_preset_index.txt /data/local/tmp/legacy_preset_index.txt
adb push /tmp/legacy_preset_item.opt /data/local/tmp/legacy_preset_item.opt
adb shell "mkdir -p /data/data/$PKG/files/dcmod_presets_v2/items && \
  cp /data/local/tmp/legacy_options_v1.txt /data/data/$PKG/files/dcmod_options_v1.txt && \
  cp /data/local/tmp/legacy_preset_index.txt /data/data/$PKG/files/dcmod_presets_v2/index.txt && \
  cp /data/local/tmp/legacy_preset_item.opt /data/data/$PKG/files/dcmod_presets_v2/items/p_legacy1.opt && \
  chown -R $UIDV:$UIDV /data/data/$PKG/files && \
  chmod 600 /data/data/$PKG/files/dcmod_options_v1.txt /data/data/$PKG/files/dcmod_presets_v2/index.txt /data/data/$PKG/files/dcmod_presets_v2/items/p_legacy1.opt && \
  ls -la /data/data/$PKG/files/ /data/data/$PKG/files/dcmod_presets_v2/ /data/data/$PKG/files/dcmod_presets_v2/items/"

echo "===== Overlay installing v1.8.7 over v1.8.3 (preserving app data) ====="
adb install -r -g v187.apk
adb shell dumpsys package "$PKG" | grep -E 'versionCode|versionName|firstInstall|lastUpdate' | head -6
echo "--- Confirming legacy data still present before v1.8.7 launch ---"
adb shell "cat /data/data/$PKG/files/dcmod_options_v1.txt" || true

run_scenario overlay-v187 75

echo "--- Checking dcmod_options_v1.txt AFTER v1.8.7 overlay launch (clamped opt.aa=1 / opt.hdr=0 persisted) ---"
adb shell "grep -E '^(opt\.|dcmod\.)' /data/data/$PKG/files/dcmod_options_v1.txt" > "$OUT/logs/overlay-v187-options-after.txt" 2>/dev/null || true
cat "$OUT/logs/overlay-v187-options-after.txt" || true

echo ""
echo "=== DeadCheck v1.8.7 KVM QA complete $(date -u +%FT%TZ) ==="
ls -laR "$OUT"
exit 0
