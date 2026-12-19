#!/usr/bin/env bash
# =============================================================
#  OClock Admin APK builder
#  Compiles the admin client -> dex -> smali, injects it into
#  the decoded APK, rebuilds, zipaligns and signs (v1+v2+v3).
#
#  Usage:
#    SERVER_URL=http://YOUR_IP:8787 APP_KEY=xxxx ./build.sh
#
#  Defaults:
#    SERVER_URL=http://127.0.0.1:8787
#    APP_KEY  = read from server/panel.db if present, else "change-me"
# =============================================================
set -euo pipefail
cd "$(dirname "$0")"

SERVER_URL="${SERVER_URL:-http://127.0.0.1:8787}"
DECODED="apktool_decoded"
BUILD="build"
APKSIG_JAR="tools/jadx-pkg/resources/jadx-1.1.0/lib/apksig-3.5.2.jar"
DX_JAR="tools/jadx-pkg/resources/jadx-1.1.0/lib/dx-1.16.jar"
BAKSMALI_JAR="tools/jadx-pkg/resources/jadx-1.1.0/lib/baksmali-2.3.4.jar"
LIBDIR="tools/jadx-pkg/resources/jadx-1.1.0/lib"
BAKSMALI_CP="$BAKSMALI_JAR:$LIBDIR/dexlib2-2.3.4.jar:$LIBDIR/util-2.3.4.jar:$LIBDIR/jcommander-1.78.jar:$LIBDIR/guava-28.1-jre.jar"
APKTOOL="tools/apktool-pkg/bin/apktool_2.4.1.jar"
ANDROID_JAR="tools/android.jar"
TOOLS_JAR="tools/tj/package/tools.jar"

# ---------- APP_KEY: prefer the one in the server db ----------
if [ -z "${APP_KEY:-}" ]; then
  if [ -f server/panel.db ]; then
    APP_KEY="$(python3 - <<'EOF'
import sqlite3, os
try:
    c = sqlite3.connect("server/panel.db")
    row = c.execute("SELECT value FROM config WHERE key='app_key'").fetchone()
    print(row[0] if row else "")
except Exception:
    print("")
EOF
)"
  fi
  APP_KEY="${APP_KEY:-change-me-key}"
fi

# ---------- locate a java runtime ----------
find_java() {
  if [ -n "${JAVA_HOME:-}" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    echo "$JAVA_HOME/bin"; return
  fi
  if command -v java >/dev/null 2>&1; then
    dirname "$(command -v java)"; return
  fi
  # jdk4py (python package) fallback
  local venv_py=""
  [ -x .venv/bin/python ] && venv_py=".venv/bin/python"
  [ -z "$venv_py" ] && venv_py="python3"
  local jh
  jh="$("$venv_py" -c 'from jdk4py import JAVA_HOME; print(JAVA_HOME)' 2>/dev/null || true)"
  if [ -n "$jh" ] && [ -x "$jh/bin/java" ]; then
    echo "$jh/bin"; return
  fi
  echo ""
}
JBIN="$(find_java)"
if [ -z "$JBIN" ]; then
  echo "❌ ما لقيت java — ثبّت JRE/JDK (Termux: pkg install openjdk-17)" >&2
  exit 1
fi
JAVA="$JBIN/java"
echo "[1/9] java: $("$JAVA" -version 2>&1 | head -1)"

if [ ! -d "$DECODED" ]; then
  echo "❌ $DECODED مو موجود — شغّل أولاً: java -jar $APKTOOL d -f -o $DECODED app.apk" >&2
  exit 1
fi
mkdir -p "$BUILD"

# ---------- 1) generate config'd source ----------
rm -rf "$BUILD/src" "$BUILD/classes"
mkdir -p "$BUILD/src/com/oclock/liquidglass/admin" "$BUILD/classes"
sed -e "s|@SERVER_URL@|${SERVER_URL}|g" \
    -e "s|@APP_KEY@|${APP_KEY}|g" \
    client/src/com/oclock/liquidglass/admin/AdminClient.java \
    > "$BUILD/src/com/oclock/liquidglass/admin/AdminClient.java"
echo "[2/9] المصدر جاهز (SERVER_URL=$SERVER_URL)"

# ---------- 2) compile (javac from tools.jar, android.jar as bootclasspath) ----------
"$JAVA" -cp "$TOOLS_JAR" com.sun.tools.javac.Main \
  -source 8 -target 8 -encoding UTF-8 \
  -bootclasspath "$ANDROID_JAR" \
  -d "$BUILD/classes" \
  "$BUILD/src/com/oclock/liquidglass/admin/AdminClient.java"
echo "[3/9] ترجمة Java -> class ✅"

# ---------- 3) dex ----------
rm -f "$BUILD/admin.dex"
"$JAVA" -cp "$DX_JAR" com.android.dx.command.Main \
  --dex --output="$BUILD/admin.dex" "$BUILD/classes"
echo "[4/9] class -> dex ✅ ($(stat -c%s "$BUILD/admin.dex" 2>/dev/null || stat -f%z "$BUILD/admin.dex") bytes)"

# ---------- 4) dex -> smali ----------
rm -rf "$BUILD/smali_admin"
mkdir -p "$BUILD/smali_admin"
"$JAVA" -cp "$BAKSMALI_CP" org.jf.baksmali.Main \
  disassemble "$BUILD/admin.dex" -o "$BUILD/smali_admin" 2>/dev/null \
  || "$JAVA" -cp "$BAKSMALI_CP" org.jf.baksmali.Main \
       d "$BUILD/admin.dex" -o "$BUILD/smali_admin"
echo "[5/9] dex -> smali ✅ ($(find "$BUILD/smali_admin" -name '*.smali' | wc -l) ملف)"

# ---------- 5) place smali_classes4 ----------
rm -rf "$DECODED/smali_classes4"
cp -r "$BUILD/smali_admin" "$DECODED/smali_classes4"
echo "[6/9] حقن smali_classes4 ✅"

# ---------- 6) hook MainActivity + SystemOverlayService ----------
python3 tools/inject_hook.py "$DECODED"
echo "[7/9] حقن الاستدعاء في onCreate ✅"

# ---------- 7) assemble modified dexes + repack original APK ----------
# (avoids apktool's old aapt which doesn't know new Android attributes;
#  resources/manifest stay byte-identical from the original APK)
SMALI_TOOLS="$BUILD/tools"
mkdir -p "$SMALI_TOOLS"
if [ ! -f "$SMALI_TOOLS/AssembleSmali.class" ] || [ tools/AssembleSmali.java -nt "$SMALI_TOOLS/AssembleSmali.class" ]; then
  "$JAVA" -cp "$TOOLS_JAR" com.sun.tools.javac.Main \
    -source 8 -target 8 -encoding UTF-8 \
    -bootclasspath "$ANDROID_JAR" -cp "$APKTOOL" \
    -d "$SMALI_TOOLS" tools/AssembleSmali.java
fi

"$JAVA" -cp "$SMALI_TOOLS:$APKTOOL" AssembleSmali \
  "$DECODED/smali_classes3" "$BUILD/classes3.dex" 26
"$JAVA" -cp "$SMALI_TOOLS:$APKTOOL" AssembleSmali \
  "$DECODED/smali_classes4" "$BUILD/classes4.dex" 26

rm -f "$BUILD/app.unsigned.apk"
python3 tools/repack.py app.apk "$BUILD/app.unsigned.apk" \
  classes3.dex="$BUILD/classes3.dex" \
  classes4.dex="$BUILD/classes4.dex"
echo "[8/9] بناء dex + إعادة تغليف APK ✅ ($(stat -c%s "$BUILD/app.unsigned.apk" 2>/dev/null || stat -f%z "$BUILD/app.unsigned.apk") bytes)"

# ---------- 8) zipalign ----------
python3 tools/zipalign.py "$BUILD/app.unsigned.apk" "$BUILD/app.aligned.apk"

# ---------- 9) sign (v1+v2+v3) ----------
KS="$BUILD/keystore.jks"
if [ ! -f "$KS" ]; then
  if [ -x "$JBIN/keytool" ]; then
    "$JBIN/keytool" -genkeypair -keystore "$KS" -alias oclock \
      -keyalg RSA -keysize 2048 -validity 10000 \
      -storepass oclock123 -keypass oclock123 \
      -dname "CN=OClock Admin, OU=Admin, O=OClock, C=IQ" >/dev/null 2>&1
    echo "       (تم إنشاء مفتاح توقيع جديد: $KS)"
  else
    echo "❌ ما فيه keytool لتوقيع الـ APK" >&2
    exit 1
  fi
fi

# compile the signer once
if [ ! -f "$BUILD/tools/SignApk.class" ] || [ tools/SignApk.java -nt "$BUILD/tools/SignApk.class" ]; then
  mkdir -p "$BUILD/tools"
  "$JAVA" -cp "$TOOLS_JAR" com.sun.tools.javac.Main \
    -source 8 -target 8 -encoding UTF-8 \
    -bootclasspath "$ANDROID_JAR" -cp "$APKSIG_JAR" \
    -d "$BUILD/tools" tools/SignApk.java
fi

OUT="build/OClock_Admin.apk"
rm -f "$OUT"
"$JAVA" -cp "$BUILD/tools:$APKSIG_JAR" SignApk \
  sign "$BUILD/app.aligned.apk" "$OUT" "$KS" oclock123 oclock oclock123
"$JAVA" -cp "$BUILD/tools:$APKSIG_JAR" SignApk verify "$OUT"

echo ""
echo "✅ تم! الملف الجاهز: $OUT"
echo "   احذف النسخة القديمة من جهازك ثم ثبّت هذا الملف."
echo "   (التغيير بالتوقيع = لازم حذف القديمة أول)"
