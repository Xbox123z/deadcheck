#!/bin/bash
set +e
PKG=com.liuhuiqi.deadcheck
run_case() {
  NAME=$1
  adb logcat -c
  adb shell monkey -p $PKG -c android.intent.category.LAUNCHER 1
  for t in 15 30 45 60; do
    sleep 15
    if adb shell pidof $PKG >/dev/null; then echo "$NAME ALIVE t=$t"; else echo "$NAME DEAD t=$t"; break; fi
  done
  adb exec-out screencap -p > $NAME.png
  adb logcat -d > $NAME-logcat.txt
  echo "$NAME restore-complete count:"; grep -c 'restore complete' $NAME-logcat.txt
  grep -E 'FATAL|SIGILL|berberis.*Undefined' $NAME-logcat.txt | head -5
  adb shell am force-stop $PKG
}
adb install -r v186.apk
run_case fresh-v186
adb uninstall $PKG
adb install -r v183.apk
adb install -r v186.apk
run_case overlay-v186
exit 0
