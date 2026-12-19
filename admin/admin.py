#!/usr/bin/env python3
"""
OClock Admin CLI — يشتغل بـ Termux (stdlib فقط، بدون pip).

الاستخدام:
  python3 admin.py set <server_url> <admin_token>   # حفظ الاتصال أول مرة
  python3 admin.py devices                          # قائمة الأجهزة
  python3 admin.py notify <id|اسم> <نص الإشعار>      # إرسال إشعار
  python3 admin.py ban <id|اسم> [السبب]             # حظر جهاز
  python3 admin.py unban <id|اسم>                   # فك الحظر
  python3 admin.py logs <id|اسم> [العدد]            # سجل النشاط
  python3 admin.py crashes <id|اسم> [العدد]         # تقارير الأخطاء
  python3 admin.py forget <id|اسم>                  # حذف جهاز وسجله

مثال سريع:
  python3 admin.py set http://192.168.1.5:8787 abc123...
  python3 admin.py devices
  python3 admin.py notify سامسونج "أوقف الاستخدام المخالف"
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".oclock_admin.json")


def load_cfg():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def api(cfg, path, data=None, method=None):
    url = cfg["server"].rstrip("/") + path
    body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, method=method or ("POST" if body else "GET"))
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Admin-Token", cfg.get("token", ""))
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read().decode("utf-8"))
            raise SystemExit("❌ خطأ %s: %s" % (e.code, j.get("error", "")))
        except Exception:
            raise SystemExit("❌ خطأ HTTP %s" % e.code)
    except Exception as e:
        raise SystemExit("❌ ما وصل للسيرفر (%s) — تأكد من الرابط والسيرفر شغال" % e)


def fmt_ago(ts):
    if not ts:
        return "—"
    s = int(time.time()) - ts
    if s < 60:
        return "الآن"
    if s < 3600:
        return "%d دقيقة" % (s // 60)
    if s < 86400:
        return "%d ساعة" % (s // 3600)
    return "%d يوم" % (s // 86400)


def resolve(cfg, term):
    """id أو prefix أو جزء من الاسم -> device_id"""
    j = api(cfg, "/api/admin/devices")
    devs = j.get("devices", [])
    exact = [d for d in devs if d["device_id"] == term]
    if exact:
        return exact[0]["device_id"]
    matches = [d for d in devs
               if d["device_id"].startswith(term)
               or term.lower() in (d.get("name") or "").lower()]
    if len(matches) == 1:
        return matches[0]["device_id"]
    if not matches:
        raise SystemExit("❌ ما لقيت جهاز بالمعرف: %s\nجرّب: python3 admin.py devices" % term)
    lines = "\n".join("  - %s (%s)" % (d["device_id"], d.get("name") or "?") for d in matches)
    raise SystemExit("❌ الاسم غامض، حدّد واحد:\n" + lines)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return

    cmd = sys.argv[1]
    cfg = load_cfg()

    if cmd == "set":
        if len(sys.argv) < 4:
            raise SystemExit("الاستخدام: python3 admin.py set <server_url> <admin_token>")
        cfg = {"server": sys.argv[2], "token": sys.argv[3]}
        save_cfg(cfg)
        j = api(cfg, "/api/admin/devices")
        print("✅ تم الاتصال بالسيرفر (%s جهاز مسجّل)" % len(j.get("devices", [])))
        return

    if not cfg.get("server") or not cfg.get("token"):
        raise SystemExit("⚠ أول شي اربط بالسيرفر:\n  python3 admin.py set http://IP:8787 <admin_token>\n"
                         "(التوكن يطلع بكونسول السيرفر وقت التشغيل)")

    if cmd == "devices":
        j = api(cfg, "/api/admin/devices")
        devs = j.get("devices", [])
        if not devs:
            print("ما موجود أجهزة بعد — شغّل التطبيق المعدّل وبيسجّل لحاله")
            return
        print("الأجهزة (%d):\n" % len(devs))
        for d in devs:
            state = "⛔ محظور" if d.get("banned") else "✅ نشط"
            print("  الاسم   : %s" % (d.get("name") or "؟"))
            print("  المعرّف : %s" % d["device_id"])
            print("  IP      : %s   آخر ظهور: %s" % (d.get("ip") or "—", fmt_ago(d.get("last_seen"))))
            print("  النظام  : %s   الإصدار: %s" % (d.get("os") or "—", d.get("app_version") or "—"))
            print("  الحالة  : %s%s" % (state,
                  ("  (" + d.get("ban_reason", "") + ")") if d.get("banned") and d.get("ban_reason") else ""))
            print()

    elif cmd == "notify":
        if len(sys.argv) < 4:
            raise SystemExit("الاستخدام: python3 admin.py notify <id|اسم> <نص الإشعار>")
        dev = resolve(cfg, sys.argv[2])
        msg = " ".join(sys.argv[3:])
        j = api(cfg, "/api/admin/notify", {"device_id": dev, "title": "OClock", "message": msg})
        print("🔔 انرسل الإشعار للجهاز %s (يوصل خلال ≤10 ثواني)" % j.get("sent_to", [dev])[0])

    elif cmd == "ban":
        if len(sys.argv) < 3:
            raise SystemExit("الاستخدام: python3 admin.py ban <id|اسم> [السبب]")
        dev = resolve(cfg, sys.argv[2])
        reason = " ".join(sys.argv[3:]) if len(sys.argv) > 3 else ""
        api(cfg, "/api/admin/ban", {"device_id": dev, "reason": reason})
        print("⛔ تم حظر الجهاز %s — بيقفل مع أول فحص من السيرفر" % dev)

    elif cmd == "unban":
        if len(sys.argv) < 3:
            raise SystemExit("الاستخدام: python3 admin.py unban <id|اسم>")
        dev = resolve(cfg, sys.argv[2])
        api(cfg, "/api/admin/unban", {"device_id": dev})
        print("✅ تم فك الحظر عن %s" % dev)

    elif cmd in ("logs", "crashes"):
        if len(sys.argv) < 3:
            raise SystemExit("الاستخدام: python3 admin.py %s <id|اسم> [العدد]" % cmd)
        dev = resolve(cfg, sys.argv[2])
        limit = int(sys.argv[3]) if len(sys.argv) > 3 else (50 if cmd == "crashes" else 100)
        path = "/api/admin/%s?device_id=%s&limit=%d" % (cmd, dev, limit)
        j = api(cfg, path)
        events = j.get("events", [])
        if not events:
            print("ما فيه %s" % ("أخطاء 🎉" if cmd == "crashes" else "سجلات"))
            return
        print("%s للجهاز %s (%d):\n" % ("الأخطاء" if cmd == "crashes" else "السجل", dev, len(events)))
        for e in reversed(events):
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["ts"]))
            if cmd == "crashes":
                try:
                    data = json.loads(e.get("data") or "{}")
                except Exception:
                    data = {}
                print("[%s] %s" % (when, data.get("message") or e.get("data")))
                stack = (data.get("stack") or "").strip()
                if stack:
                    print(stack[:1500])
                    print("-" * 60)
            else:
                print("[%s] %-22s %s  (%s)" % (when, e.get("type", ""), e.get("data") or "", e.get("ip") or ""))

    elif cmd == "forget":
        if len(sys.argv) < 3:
            raise SystemExit("الاستخدام: python3 admin.py forget <id|اسم>")
        dev = resolve(cfg, sys.argv[2])
        if input("متأكد من حذف %s وكل سجله؟ (yes/لا): " % dev).strip().lower() != "yes":
            print("ألغيت")
            return
        api(cfg, "/api/admin/forget", {"device_id": dev})
        print("🗑 تم الحذف")

    else:
        print(__doc__)


if __name__ == "__main__":
    main()
