#!/usr/bin/env python3
"""
泳鲨计时台 PRO · 轻量授权服务（纯 Python 3 标准库 + SQLite，零第三方依赖）
- 提供静态计时台页面（自动注入激活门控标记）与管理后台
- 公开接口：/api/activate, /api/verify
- 管理接口：/api/admin/login, /api/admin/licenses 及启停/解绑/延期
"""

import hashlib
from email.utils import formatdate
from typing import Optional
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("SWIM_TIMER_DB", str(BASE_DIR / "licenses.db")))
HOST = os.environ.get("SWIM_TIMER_HOST", "127.0.0.1")
PORT = int(os.environ.get("SWIM_TIMER_PORT", "8790"))
ADMIN_PASSWORD = os.environ.get("SWIM_TIMER_ADMIN_PASS", "yongsha2026")
TOKEN_SECRET = os.environ.get("SWIM_TIMER_SECRET", "").encode("utf-8") or hashlib.sha256(
    (ADMIN_PASSWORD + ":swim-timer-pro-secret").encode("utf-8")
).digest()
PUBLIC_URL = os.environ.get("SWIM_TIMER_PUBLIC_URL", "https://ruyusports.cn/swim-timer/")

# 易读防混淆字符表（不含 0/O/1/I/L）
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS licenses (
                code TEXT PRIMARY KEY,
                label TEXT NOT NULL DEFAULT '',
                plan_type TEXT NOT NULL DEFAULT 'annual',
                max_devices INTEGER NOT NULL DEFAULT 2,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                expires_at TEXT,
                notes TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL REFERENCES licenses(code) ON DELETE CASCADE,
                device_id TEXT NOT NULL,
                device_name TEXT NOT NULL DEFAULT '',
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                UNIQUE(code, device_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS synced_data (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL REFERENCES licenses(code) ON DELETE CASCADE,
                device_id TEXT NOT NULL,
                device_name TEXT NOT NULL DEFAULT '',
                current_plan_json TEXT NOT NULL DEFAULT '[]',
                saved_plans_json TEXT NOT NULL DEFAULT '[]',
                records_json TEXT NOT NULL DEFAULT '[]',
                plan_count INTEGER NOT NULL DEFAULT 0,
                record_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(code, device_id)
            )
            """
        )
        conn.commit()


def normalize_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", (raw or "").upper())
    if cleaned.startswith("YS") and len(cleaned) == 10:
        return f"YS-{cleaned[2:6]}-{cleaned[6:10]}"
    return (raw or "").strip().upper()


def generate_code() -> str:
    part1 = "".join(secrets.choice(ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(ALPHABET) for _ in range(4))
    return f"YS-{part1}-{part2}"


def sign_admin_token() -> str:
    exp = int(time.time()) + 7 * 86400
    payload = f"admin:{exp}"
    sig = hmac.new(TOKEN_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_admin_token(token: str) -> bool:
    if not token or "." not in token:
        return False
    exp_s, sig = token.split(".", 1)
    if not exp_s.isdigit():
        return False
    if int(exp_s) < int(time.time()):
        return False
    expected = hmac.new(TOKEN_SECRET, f"admin:{exp_s}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def is_expired(expires_at) -> bool:
    if not expires_at:
        return False
    try:
        dt = datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return utc_now() > dt
    except Exception:
        return False


def license_row_to_dict(conn, row):
    code, label, plan_type, max_devices, active, created_at, expires_at, notes = row
    devs = conn.execute(
        "SELECT device_id, device_name, first_seen, last_seen FROM devices WHERE code=? ORDER BY last_seen DESC",
        (code,),
    ).fetchall()
    expired = is_expired(expires_at)
    status = "revoked" if not active else ("expired" if expired else "active")
    return {
        "code": code,
        "label": label,
        "plan_type": plan_type,
        "max_devices": max_devices,
        "active": bool(active),
        "status": status,
        "created_at": created_at,
        "expires_at": expires_at,
        "notes": notes,
        "bound_count": len(devs),
        "devices": [
            {"device_id": d[0], "device_name": d[1], "first_seen": d[2], "last_seen": d[3]}
            for d in devs
        ],
    }


def strip_prefix(path: str) -> str:
    if path == "/swim-timer":
        return "/"
    if path.startswith("/swim-timer/"):
        return path[len("/swim-timer"):]
    return path


class Handler(BaseHTTPRequestHandler):
    server_version = "SwimTimerPro/1.0"

    def log_message(self, fmt, *args):
        # Compact access log
        print(f"[{iso_now()}] {self.address_string()} {fmt % args}", flush=True)

    def send_json(self, status: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status: int, html: str, last_modified: Optional[str] = None):
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        if last_modified:
            self.send_header("Last-Modified", last_modified)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self, max_bytes: int = 65536) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > max_bytes:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def require_admin(self) -> bool:
        # Workbench already enforces single-device invite-code login; no second password inside.
        return True

    def do_HEAD(self):
        parsed = urlparse(self.path)
        path = strip_prefix(parsed.path)
        if path in ("/", "/index.html", "/v3", "/v3/", "/v3.html"):
            fname = "v3.html" if path.startswith("/v3") else "index.html"
            page = BASE_DIR / fname
            if not page.exists():
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Last-Modified", formatdate(page.stat().st_mtime, usegmt=True))
            self.end_headers()
            return
        if path in ("/admin", "/admin/", "/admin.html", "/api/health"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = strip_prefix(parsed.path)

        if path == "/voice-pack.js":
            vp = BASE_DIR / "voice-pack.js"
            if not vp.exists():
                self.send_json(404, {"error": "voice-pack.js not found"})
                return
            body = vp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)
            return

        if path in ("/", "/index.html", "/v3", "/v3/", "/v3.html"):
            fname = "v3.html" if path.startswith("/v3") else "index.html"
            idx = BASE_DIR / fname
            if not idx.exists():
                self.send_json(404, {"error": fname + " not found"})
                return
            html = idx.read_text(encoding="utf-8")
            self.send_html(200, html, formatdate(idx.stat().st_mtime, usegmt=True))
            return

        if path in ("/admin", "/admin/", "/admin.html"):
            adm = BASE_DIR / "admin.html"
            if not adm.exists():
                self.send_json(404, {"error": "admin.html not found"})
                return
            html = adm.read_text(encoding="utf-8").replace("__PUBLIC_URL__", PUBLIC_URL)
            self.send_html(200, html)
            return

        if path == "/api/health":
            self.send_json(200, {"ok": True, "service": "swim-timer-pro", "time": iso_now()})
            return

        if path == "/api/admin/licenses":
            if not self.require_admin():
                return
            with sqlite3.connect(DB_PATH) as conn:
                rows = conn.execute(
                    "SELECT code, label, plan_type, max_devices, active, created_at, expires_at, notes "
                    "FROM licenses ORDER BY created_at DESC"
                ).fetchall()
                items = [license_row_to_dict(conn, r) for r in rows]
            self.send_json(200, {"ok": True, "public_url": PUBLIC_URL, "items": items})
            return

        if path == "/api/admin/plans":
            if not self.require_admin():
                return
            with sqlite3.connect(DB_PATH) as conn:
                rows = conn.execute(
                    """
                    SELECT s.code, COALESCE(l.label, ''), s.device_id, s.device_name,
                           s.current_plan_json, s.saved_plans_json, s.records_json,
                           s.plan_count, s.record_count, s.updated_at
                    FROM synced_data s
                    LEFT JOIN licenses l ON l.code = s.code
                    ORDER BY s.updated_at DESC
                    """
                ).fetchall()
            out = []
            for r in rows:
                try:
                    cur_plan = json.loads(r[4] or "[]")
                except Exception:
                    cur_plan = []
                try:
                    saved_plans = json.loads(r[5] or "[]")
                except Exception:
                    saved_plans = []
                try:
                    records = json.loads(r[6] or "[]")
                except Exception:
                    records = []
                out.append(
                    {
                        "code": r[0],
                        "label": r[1] or "未命名客户",
                        "device_id": r[2],
                        "device_name": r[3] or "未知设备",
                        "current_plan": cur_plan,
                        "saved_plans": saved_plans,
                        "records": records[:30],
                        "plan_count": r[7],
                        "record_count": r[8],
                        "updated_at": r[9],
                    }
                )
            self.send_json(200, {"ok": True, "items": out})
            return

        self.send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = strip_prefix(parsed.path)
        body = self.read_json(max_bytes=2 * 1024 * 1024 if path == "/api/sync" else 65536)

        # ---------- Public: Auto-Sync Plans & Records ----------
        if path == "/api/sync":
            code = normalize_code(body.get("code", ""))
            device_id = str(body.get("device_id", "")).strip()[:80]
            device_name = str(body.get("device_name", "")).strip()[:80]
            if not code or not device_id:
                self.send_json(400, {"ok": False, "error": "missing code or device_id"})
                return
            now_s = iso_now()
            with sqlite3.connect(DB_PATH) as conn:
                row = conn.execute(
                    "SELECT active, expires_at FROM licenses WHERE code=?", (code,)
                ).fetchone()
                if not row or not row[0] or is_expired(row[1]):
                    self.send_json(403, {"ok": False, "error": "license_invalid"})
                    return
                dev = conn.execute(
                    "SELECT id FROM devices WHERE code=? AND device_id=?", (code, device_id)
                ).fetchone()
                if not dev:
                    self.send_json(403, {"ok": False, "error": "device_not_bound"})
                    return
                cur_plan = body.get("current_plan")
                if not isinstance(cur_plan, list):
                    cur_plan = []
                saved_plans = body.get("saved_plans")
                if not isinstance(saved_plans, list):
                    saved_plans = []
                records = body.get("records")
                if not isinstance(records, list):
                    records = []
                conn.execute("UPDATE devices SET last_seen=? WHERE id=?", (now_s, dev[0]))
                conn.execute(
                    """
                    INSERT INTO synced_data
                        (code, device_id, device_name, current_plan_json, saved_plans_json, records_json, plan_count, record_count, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(code, device_id) DO UPDATE SET
                        device_name=excluded.device_name,
                        current_plan_json=excluded.current_plan_json,
                        saved_plans_json=excluded.saved_plans_json,
                        records_json=excluded.records_json,
                        plan_count=excluded.plan_count,
                        record_count=excluded.record_count,
                        updated_at=excluded.updated_at
                    """,
                    (
                        code,
                        device_id,
                        device_name or "未知设备",
                        json.dumps(cur_plan, ensure_ascii=False),
                        json.dumps(saved_plans, ensure_ascii=False),
                        json.dumps(records[:50], ensure_ascii=False),
                        len(saved_plans),
                        len(records),
                        now_s,
                    ),
                )
                conn.commit()
            self.send_json(200, {"ok": True, "synced_at": now_s})
            return

        # ---------- Public: Activate ----------
        if path == "/api/activate":
            code = normalize_code(body.get("code", ""))
            device_id = str(body.get("device_id", "")).strip()[:80]
            device_name = str(body.get("device_name", "")).strip()[:80]
            if not code or not device_id:
                self.send_json(400, {"valid": False, "reason": "bad_request", "message": "请输入完整的激活码"})
                return

            now_s = iso_now()
            with sqlite3.connect(DB_PATH) as conn:
                row = conn.execute(
                    "SELECT code, label, plan_type, max_devices, active, created_at, expires_at, notes "
                    "FROM licenses WHERE code=?",
                    (code,),
                ).fetchone()
                if not row:
                    self.send_json(200, {"valid": False, "reason": "not_found", "message": "激活码无效，请检查是否输错"})
                    return
                _, label, plan_type, max_devices, active, _, expires_at, _ = row
                if not active:
                    self.send_json(200, {"valid": False, "reason": "revoked", "message": "该激活码已被停用，请联系客服处理"})
                    return
                if is_expired(expires_at):
                    self.send_json(200, {"valid": False, "reason": "expired", "message": "该激活码已到期，请联系续费"})
                    return

                existing = conn.execute(
                    "SELECT id FROM devices WHERE code=? AND device_id=?", (code, device_id)
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE devices SET last_seen=?, device_name=COALESCE(NULLIF(?,''), device_name) WHERE id=?",
                        (now_s, device_name, existing[0]),
                    )
                else:
                    cnt = conn.execute("SELECT COUNT(*) FROM devices WHERE code=?", (code,)).fetchone()[0]
                    if cnt >= max_devices:
                        self.send_json(
                            200,
                            {
                                "valid": False,
                                "reason": "device_limit",
                                "message": f"该激活码已绑满 {cnt}/{max_devices} 台设备，换新机请联系客服一键解绑",
                            },
                        )
                        return
                    conn.execute(
                        "INSERT INTO devices (code, device_id, device_name, first_seen, last_seen) VALUES (?,?,?,?,?)",
                        (code, device_id, device_name or "未知设备", now_s, now_s),
                    )
                conn.commit()
                bound_count = conn.execute("SELECT COUNT(*) FROM devices WHERE code=?", (code,)).fetchone()[0]

            self.send_json(
                200,
                {
                    "valid": True,
                    "code": code,
                    "label": label or "授权用户",
                    "plan_type": plan_type,
                    "expires_at": expires_at,
                    "max_devices": max_devices,
                    "bound_devices": bound_count,
                    "verified_at": now_s,
                },
            )
            return

        # ---------- Public: Silent Verify ----------
        if path == "/api/verify":
            code = normalize_code(body.get("code", ""))
            device_id = str(body.get("device_id", "")).strip()[:80]
            if not code or not device_id:
                self.send_json(200, {"valid": False, "reason": "missing", "message": "未激活"})
                return
            now_s = iso_now()
            with sqlite3.connect(DB_PATH) as conn:
                row = conn.execute(
                    "SELECT code, label, plan_type, max_devices, active, expires_at FROM licenses WHERE code=?",
                    (code,),
                ).fetchone()
                if not row:
                    self.send_json(200, {"valid": False, "reason": "not_found", "message": "激活码不存在"})
                    return
                _, label, plan_type, max_devices, active, expires_at = row
                if not active:
                    self.send_json(200, {"valid": False, "reason": "revoked", "message": "该激活码已被停用"})
                    return
                if is_expired(expires_at):
                    self.send_json(200, {"valid": False, "reason": "expired", "message": "该激活码已到期，请联系续费"})
                    return
                dev = conn.execute(
                    "SELECT id FROM devices WHERE code=? AND device_id=?", (code, device_id)
                ).fetchone()
                if not dev:
                    self.send_json(200, {"valid": False, "reason": "device_removed", "message": "当前设备已被解绑，请重新输入激活码"})
                    return
                conn.execute("UPDATE devices SET last_seen=? WHERE id=?", (now_s, dev[0]))
                conn.commit()
                bound_count = conn.execute("SELECT COUNT(*) FROM devices WHERE code=?", (code,)).fetchone()[0]

            self.send_json(
                200,
                {
                    "valid": True,
                    "code": code,
                    "label": label or "授权用户",
                    "plan_type": plan_type,
                    "expires_at": expires_at,
                    "max_devices": max_devices,
                    "bound_devices": bound_count,
                    "verified_at": now_s,
                },
            )
            return

        # ---------- Admin: Login ----------
        if path == "/api/admin/login":
            pw = str(body.get("password", ""))
            if not hmac.compare_digest(pw, ADMIN_PASSWORD):
                self.send_json(401, {"ok": False, "error": "管理密码不对"})
                return
            self.send_json(200, {"ok": True, "token": sign_admin_token()})
            return

        # ---------- Admin: Create License ----------
        if path == "/api/admin/licenses":
            if not self.require_admin():
                return
            label = str(body.get("label", "")).strip()[:60]
            plan_type = str(body.get("plan_type", "annual")).strip()
            if plan_type not in ("trial", "annual", "lifetime", "custom"):
                plan_type = "annual"
            try:
                days = int(body.get("days", 365))
            except Exception:
                days = 365
            try:
                max_devices = max(1, min(100, int(body.get("max_devices", 2))))
            except Exception:
                max_devices = 2
            notes = str(body.get("notes", "")).strip()[:200]
            now_dt = utc_now()
            expires_at = None if (plan_type == "lifetime" or days <= 0) else (
                now_dt + timedelta(days=days)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")

            with sqlite3.connect(DB_PATH) as conn:
                code = generate_code()
                for _ in range(10):
                    if not conn.execute("SELECT 1 FROM licenses WHERE code=?", (code,)).fetchone():
                        break
                    code = generate_code()
                conn.execute(
                    "INSERT INTO licenses (code, label, plan_type, max_devices, active, created_at, expires_at, notes) "
                    "VALUES (?,?,?,?,1,?,?,?)",
                    (code, label, plan_type, max_devices, iso_now(), expires_at, notes),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT code, label, plan_type, max_devices, active, created_at, expires_at, notes "
                    "FROM licenses WHERE code=?",
                    (code,),
                ).fetchone()
                item = license_row_to_dict(conn, row)
            self.send_json(200, {"ok": True, "item": item})
            return

        # ---------- Admin: Actions on specific code ----------
        m = re.match(r"^/api/admin/licenses/([A-Za-z0-9-]+)/(toggle|unbind|extend)$", path)
        if m:
            if not self.require_admin():
                return
            code, action = normalize_code(m.group(1)), m.group(2)
            with sqlite3.connect(DB_PATH) as conn:
                row = conn.execute(
                    "SELECT code, label, plan_type, max_devices, active, created_at, expires_at, notes "
                    "FROM licenses WHERE code=?",
                    (code,),
                ).fetchone()
                if not row:
                    self.send_json(404, {"ok": False, "error": "找不到这个激活码"})
                    return
                if action == "toggle":
                    new_active = 0 if row[4] else 1
                    conn.execute("UPDATE licenses SET active=? WHERE code=?", (new_active, code))
                elif action == "unbind":
                    conn.execute("DELETE FROM devices WHERE code=?", (code,))
                elif action == "extend":
                    days = int(body.get("days", 365))
                    if days <= 0:
                        conn.execute("UPDATE licenses SET plan_type='lifetime', expires_at=NULL WHERE code=?", (code,))
                    else:
                        base_dt = utc_now()
                        if row[6]:
                            try:
                                cur_exp = datetime.strptime(row[6], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                                if cur_exp > base_dt:
                                    base_dt = cur_exp
                            except Exception:
                                pass
                        new_exp = (base_dt + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
                        conn.execute("UPDATE licenses SET expires_at=? WHERE code=?", (new_exp, code))
                conn.commit()
                row2 = conn.execute(
                    "SELECT code, label, plan_type, max_devices, active, created_at, expires_at, notes "
                    "FROM licenses WHERE code=?",
                    (code,),
                ).fetchone()
                item = license_row_to_dict(conn, row2)
            self.send_json(200, {"ok": True, "item": item})
            return

        self.send_json(404, {"ok": False, "error": "Not found"})


def main():
    init_db()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"SwimTimerPro license server listening on http://{HOST}:{PORT} (DB: {DB_PATH})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
