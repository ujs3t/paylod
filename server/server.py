#!/usr/bin/env python3
"""
OClock Admin Server
===================
Zero-dependency (Python 3.8+ stdlib only) admin server for the OClock APK.

Run:   python3 server.py
Env:   HOST (default 0.0.0.0), PORT (default 8787), DB (default panel.db)

Device API (used by the injected APK client):
  POST /api/register   {app_key, device_id, name, ...}
  POST /api/poll       {device_id, token}        -> pending commands + ban state
  POST /api/events     {device_id, token, events:[{type,ts,data}]}
  POST /api/crash      {device_id, token, message, stack}

Admin API (header X-Admin-Token):
  GET  /api/admin/devices
  POST /api/admin/notify   {device_id|"*", title, message}
  POST /api/admin/ban      {device_id, reason}
  POST /api/admin/unban    {device_id}
  GET  /api/admin/logs?device_id=&limit=
  GET  /api/admin/crashes?device_id=&limit=

GET /  -> web dashboard (Arabic)
"""

import json
import os
import secrets
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8787"))
DB_PATH = os.environ.get("DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel.db"))
DASHBOARD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")

_lock = threading.Lock()


# ----------------------------------------------------------------------
# Database
# ----------------------------------------------------------------------
def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS config(
        key TEXT PRIMARY KEY, value TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS devices(
        device_id TEXT PRIMARY KEY,
        name TEXT, manufacturer TEXT, model TEXT, os TEXT, sdk INTEGER,
        app_version TEXT, ip TEXT, token TEXT,
        banned INTEGER DEFAULT 0, ban_reason TEXT DEFAULT '',
        created INTEGER, last_seen INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id TEXT, type TEXT, data TEXT, ip TEXT, ts INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS commands(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        device_id TEXT, type TEXT, payload TEXT,
        created INTEGER, delivered INTEGER DEFAULT 0)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_events_dev ON events(device_id, id DESC)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_cmd_dev ON commands(device_id, delivered)")
    conn.commit()

    cfg = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM config")}
    changed = False
    if "admin_token" not in cfg:
        cfg["admin_token"] = secrets.token_urlsafe(18)
        c.execute("INSERT INTO config(key,value) VALUES(?,?)", ("admin_token", cfg["admin_token"]))
        changed = True
    if "app_key" not in cfg:
        cfg["app_key"] = secrets.token_urlsafe(18)
        c.execute("INSERT INTO config(key,value) VALUES(?,?)", ("app_key", cfg["app_key"]))
        changed = True
    if changed:
        conn.commit()
    conn.close()
    return cfg


CONFIG = init_db()


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def jout(handler, code, obj):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def read_json(handler):
    try:
        n = int(handler.headers.get("Content-Length", "0"))
    except ValueError:
        n = 0
    if n <= 0 or n > 1_000_000:
        return {}
    raw = handler.rfile.read(n)
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return {}


def device_auth(body):
    """Validate device credentials. Returns device_id or None."""
    dev = body.get("device_id", "")
    tok = body.get("token", "")
    if not dev or not tok:
        return None
    conn = db()
    row = conn.execute(
        "SELECT device_id FROM devices WHERE device_id=? AND token=?",
        (dev, tok)).fetchone()
    conn.close()
    return dev if row else None


def touch_device(dev, ip):
    conn = db()
    conn.execute("UPDATE devices SET last_seen=?, ip=? WHERE device_id=?",
                 (int(time.time()), ip, dev))
    conn.commit()
    conn.close()


def admin_auth(handler):
    tok = handler.headers.get("X-Admin-Token", "")
    return bool(tok) and secrets.compare_digest(tok, CONFIG["admin_token"])


def find_device(dev_or_prefix):
    """Exact id, unique prefix, or unique name-substring match."""
    conn = db()
    row = conn.execute("SELECT device_id, name FROM devices WHERE device_id=?",
                       (dev_or_prefix,)).fetchone()
    if row:
        conn.close()
        return row["device_id"]
    rows = conn.execute("SELECT device_id, name FROM devices").fetchall()
    conn.close()
    matches = [r["device_id"] for r in rows
               if r["device_id"].startswith(dev_or_prefix)
               or (r["name"] and dev_or_prefix.lower() in r["name"].lower())]
    if len(matches) == 1:
        return matches[0]
    return None  # none or ambiguous


# ----------------------------------------------------------------------
# HTTP handler
# ----------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "OClockAdmin/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("[http] %s - %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()

    # ---------------- static ----------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/":
            try:
                with open(DASHBOARD_PATH, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except FileNotFoundError:
                jout(self, 500, {"error": "dashboard.html not found"})
            return

        if path == "/api/admin/devices":
            if not admin_auth(self):
                return jout(self, 401, {"error": "bad admin token"})
            conn = db()
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM devices ORDER BY last_seen DESC")]
            # attach recent activity summary
            for r in rows:
                ev = conn.execute(
                    "SELECT type, ts FROM events WHERE device_id=? ORDER BY id DESC LIMIT 5",
                    (r["device_id"],)).fetchall()
                r["recent"] = [dict(e) for e in ev]
                r["banned"] = bool(r["banned"])
            conn.close()
            return jout(self, 200, {"ok": 1, "devices": rows})

        if path in ("/api/admin/logs", "/api/admin/crashes"):
            if not admin_auth(self):
                return jout(self, 401, {"error": "bad admin token"})
            q = parse_qs(parsed.query)
            dev = (q.get("device_id", [""])[0] or "").strip()
            try:
                limit = min(int(q.get("limit", ["100"])[0]), 1000)
            except ValueError:
                limit = 100
            conn = db()
            if path.endswith("crashes"):
                sql = "SELECT * FROM events WHERE type='crash'"
                args = []
                if dev:
                    sql += " AND device_id=?"
                    args.append(dev)
                sql += " ORDER BY id DESC LIMIT ?"
                args.append(limit)
            else:
                sql = "SELECT * FROM events WHERE 1=1"
                args = []
                if dev:
                    sql += " AND device_id=?"
                    args.append(dev)
                sql += " ORDER BY id DESC LIMIT ?"
                args.append(limit)
            rows = [dict(r) for r in conn.execute(sql, args)]
            conn.close()
            return jout(self, 200, {"ok": 1, "events": rows})

        jout(self, 404, {"error": "not found"})

    # ---------------- device + admin POST ----------------
    def do_POST(self):
        path = urlparse(self.path).path
        body = read_json(self)
        ip = self.client_address[0]
        now = int(time.time())

        # ---------------- device endpoints ----------------
        if path == "/api/register":
            if body.get("app_key") != CONFIG["app_key"]:
                return jout(self, 403, {"error": "bad app key"})
            dev = body.get("device_id", "")
            if not dev:
                return jout(self, 400, {"error": "device_id required"})
            conn = db()
            row = conn.execute("SELECT token, banned, ban_reason FROM devices WHERE device_id=?",
                               (dev,)).fetchone()
            if row:
                token = row["token"]
                conn.execute(
                    """UPDATE devices SET name=?, manufacturer=?, model=?, os=?, sdk=?,
                       app_version=?, ip=?, last_seen=? WHERE device_id=?""",
                    (body.get("name", ""), body.get("manufacturer", ""),
                     body.get("model", ""), body.get("os", ""),
                     body.get("sdk", 0), body.get("app_version", ""),
                     ip, now, dev))
            else:
                token = secrets.token_urlsafe(24)
                conn.execute(
                    """INSERT INTO devices(device_id,name,manufacturer,model,os,sdk,
                       app_version,ip,token,banned,ban_reason,created,last_seen)
                       VALUES(?,?,?,?,?,?,?,?,?,0,'',?,?)""",
                    (dev, body.get("name", ""), body.get("manufacturer", ""),
                     body.get("model", ""), body.get("os", ""),
                     body.get("sdk", 0), body.get("app_version", ""),
                     ip, token, now, now))
                conn.execute(
                    "INSERT INTO events(device_id,type,data,ip,ts) VALUES(?,?,?,?,?)",
                    (dev, "registered", body.get("name", ""), ip, now))
            conn.commit()
            conn.close()
            return jout(self, 200, {"ok": 1, "token": token,
                                   "banned": 0, "reason": ""})

        if path == "/api/poll":
            dev = device_auth(body)
            if not dev:
                return jout(self, 401, {"error": "bad device credentials"})
            touch_device(dev, ip)
            conn = db()
            drow = conn.execute("SELECT banned, ban_reason FROM devices WHERE device_id=?",
                                (dev,)).fetchone()
            cmds = [dict(r) for r in conn.execute(
                "SELECT id, type, payload FROM commands WHERE device_id=? AND delivered=0 "
                "ORDER BY id LIMIT 20", (dev,))]
            if cmds:
                conn.execute(
                    "UPDATE commands SET delivered=1 WHERE device_id=? AND delivered=0",
                    (dev,))
            conn.commit()
            conn.close()
            out_cmds = []
            for c in cmds:
                try:
                    p = json.loads(c["payload"] or "{}")
                except Exception:
                    p = {}
                p["type"] = c["type"]
                out_cmds.append(p)
            return jout(self, 200, {
                "ok": 1,
                "banned": 1 if drow and drow["banned"] else 0,
                "reason": (drow["ban_reason"] or "") if drow else "",
                "commands": out_cmds,
            })

        if path == "/api/events":
            dev = device_auth(body)
            if not dev:
                return jout(self, 401, {"error": "bad device credentials"})
            touch_device(dev, ip)
            events = body.get("events", [])
            if not isinstance(events, list):
                events = []
            conn = db()
            for e in events[:100]:
                if not isinstance(e, dict):
                    continue
                conn.execute(
                    "INSERT INTO events(device_id,type,data,ip,ts) VALUES(?,?,?,?,?)",
                    (dev, str(e.get("type", "?"))[:120],
                     str(e.get("data", ""))[:2000], ip,
                     int(e.get("ts") or now)))
            conn.commit()
            conn.close()
            return jout(self, 200, {"ok": 1})

        if path == "/api/crash":
            dev = device_auth(body)
            if not dev:
                return jout(self, 401, {"error": "bad device credentials"})
            touch_device(dev, ip)
            conn = db()
            payload = json.dumps({
                "message": str(body.get("message", ""))[:500],
                "stack": str(body.get("stack", ""))[:8000],
                "thread": str(body.get("thread", ""))[:100],
            }, ensure_ascii=False)
            conn.execute(
                "INSERT INTO events(device_id,type,data,ip,ts) VALUES(?,?,?,?,?)",
                (dev, "crash", payload, ip, now))
            conn.commit()
            conn.close()
            return jout(self, 200, {"ok": 1})

        # ---------------- admin endpoints ----------------
        if path.startswith("/api/admin/"):
            if not admin_auth(self):
                return jout(self, 401, {"error": "bad admin token"})

            if path == "/api/admin/notify":
                dev = body.get("device_id", "")
                title = str(body.get("title", "OClock"))[:80]
                message = str(body.get("message", ""))[:500]
                if not message:
                    return jout(self, 400, {"error": "message required"})
                payload = json.dumps({"title": title, "message": message},
                                     ensure_ascii=False)
                conn = db()
                if dev == "*":
                    ids = [r["device_id"] for r in conn.execute("SELECT device_id FROM devices")]
                else:
                    target = find_device(dev) if dev else None
                    if not target:
                        conn.close()
                        return jout(self, 404, {"error": "device not found (or ambiguous)"})
                    ids = [target]
                for i in ids:
                    conn.execute(
                        "INSERT INTO commands(device_id,type,payload,created) "
                        "VALUES(?,?,?,?)", (i, "notify", payload, now))
                conn.commit()
                conn.close()
                return jout(self, 200, {"ok": 1, "sent_to": ids})

            if path == "/api/admin/ban":
                dev = body.get("device_id", "")
                reason = str(body.get("reason", ""))[:200]
                target = find_device(dev) if dev else None
                if not target:
                    return jout(self, 404, {"error": "device not found (or ambiguous)"})
                conn = db()
                conn.execute("UPDATE devices SET banned=1, ban_reason=? WHERE device_id=?",
                             (reason, target))
                conn.execute(
                    "INSERT INTO commands(device_id,type,payload,created) VALUES(?,?,?,?)",
                    (target, "ban", json.dumps({"reason": reason}), now))
                conn.execute(
                    "INSERT INTO events(device_id,type,data,ip,ts) VALUES(?,?,?,?,?)",
                    (target, "admin_ban", reason, "-", now))
                conn.commit()
                conn.close()
                return jout(self, 200, {"ok": 1, "device_id": target})

            if path == "/api/admin/unban":
                dev = body.get("device_id", "")
                target = find_device(dev) if dev else None
                if not target:
                    return jout(self, 404, {"error": "device not found (or ambiguous)"})
                conn = db()
                conn.execute("UPDATE devices SET banned=0, ban_reason='' WHERE device_id=?",
                             (target,))
                conn.execute(
                    "INSERT INTO commands(device_id,type,payload,created) VALUES(?,?,?,?)",
                    (target, "unban", "{}", now))
                conn.execute(
                    "INSERT INTO events(device_id,type,data,ip,ts) VALUES(?,?,?,?,?)",
                    (target, "admin_unban", "", "-", now))
                conn.commit()
                conn.close()
                return jout(self, 200, {"ok": 1, "device_id": target})

            if path == "/api/admin/forget":
                dev = body.get("device_id", "")
                target = find_device(dev) if dev else None
                if not target:
                    return jout(self, 404, {"error": "device not found (or ambiguous)"})
                conn = db()
                conn.execute("DELETE FROM devices WHERE device_id=?", (target,))
                conn.execute("DELETE FROM events WHERE device_id=?", (target,))
                conn.execute("DELETE FROM commands WHERE device_id=?", (target,))
                conn.commit()
                conn.close()
                return jout(self, 200, {"ok": 1})

        jout(self, 404, {"error": "not found"})


# ----------------------------------------------------------------------
def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("=" * 58)
    print("  OClock Admin Server")
    print("  URL        : http://%s:%d" % (HOST, PORT))
    print("  Admin token: %s" % CONFIG["admin_token"])
    print("  App key    : %s  (baked into the APK at build time)" % CONFIG["app_key"])
    print("  Database   : %s" % DB_PATH)
    print("  Ctrl+C to stop")
    print("=" * 58)
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[+] stopped")


if __name__ == "__main__":
    main()
