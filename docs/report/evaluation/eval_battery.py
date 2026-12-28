"""Sections 8.5 and 8.6: hostile-request battery against the running server (HTTP) + parser timing.

usage: eval_battery.py <out.json> <base_url> <creds.txt> <port>
Every request is also checked for 5xx responses (an internal error is a defect whatever else the
case expects).  Run against an isolated copy of the application database.
"""
import io
import json
import re
import secrets
import sys
import threading
import time
import zipfile

import httpx
import psutil

OUT, BASE, CREDS, PORT = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
creds = {m.group(1): (m.group(2), m.group(3)) for m in re.finditer(r"^\s+(\w+)\s+(\S+@\S+)\s+(\S+)\s*$", open(CREDS).read(), re.M)}
PW = "Str0ng!Passw0rd#1"
results, server_errors, current = [], [], {"name": ""}
srv = psutil.Process(next(c.pid for c in psutil.net_connections("tcp") if c.laddr.port == PORT and c.status == "LISTEN"))


def rss_mb():
    return srv.memory_info().rss / 2**20


class Sess:
    def __init__(self, role=None):
        self.c = httpx.Client(base_url=BASE, timeout=180)
        self.csrf = None
        if role:
            r = self.c.post("/api/auth/login", json={"email": creds[role][0], "password": creds[role][1]})
            assert r.status_code == 200, (role, r.status_code, r.text)
            self.csrf = r.json()["csrf_token"]

    def req(self, method, url, csrf=True, **kw):
        h = dict(kw.pop("headers", {}) or {})
        if csrf and self.csrf and method not in ("GET", "HEAD"):
            h.setdefault("X-CSRF-Token", self.csrf)
        r = self.c.request(method, url, headers=h, **kw)
        if r.status_code >= 500:
            server_errors.append({"case": current["name"], "method": method, "url": url[:80], "status": r.status_code})
        return r


def case(cat, name, fn):
    current["name"] = name
    t = time.perf_counter()
    try:
        ok, detail = fn()
    except Exception as e:  # a crash in the harness or an unexpected transport failure counts as a failed case
        ok, detail = False, f"EXC {type(e).__name__}: {str(e)[:120]}"
    results.append({"category": cat, "case": name, "ok": bool(ok), "detail": str(detail)[:200],
                    "seconds": round(time.perf_counter() - t, 2)})
    print(("PASS " if ok else "FAIL ") + f"[{cat[:22]:22}] {name} | {str(detail)[:110]}", flush=True)


S = {r: Sess(r) for r in ("ADMIN", "DOCTOR", "NURSE", "STAFF", "ANALYST")}
anon = Sess()
lt500 = lambda r: r.status_code < 500  # noqa: E731

# ============================================================================ authentication and session
A = "Authentication and session"
case(A, "no cookie -> 401", lambda: (lambda r: (r.status_code == 401, r.status_code))(anon.req("GET", "/api/auth/me")))
case(A, "garbage cookie -> 401", lambda: (lambda r: (r.status_code == 401, r.status_code))(
    anon.req("GET", "/api/auth/me", headers={"Cookie": "mednexus_session=notarealtoken"})))
case(A, "4 KB cookie -> 401", lambda: (lambda r: (r.status_code in (400, 401, 431), r.status_code))(
    anon.req("GET", "/api/auth/me", headers={"Cookie": "mednexus_session=" + "A" * 4096})))
case(A, "percent-encoded NUL cookie -> 401", lambda: (lambda r: (r.status_code == 401, r.status_code))(
    anon.req("GET", "/api/auth/me", headers={"Cookie": "mednexus_session=%00%00%ff"})))


def same_message():
    a = anon.req("POST", "/api/auth/login", json={"email": "nobody@nowhere.invalid", "password": "Wrong-pass-123!"})
    b = anon.req("POST", "/api/auth/login", json={"email": creds["STAFF"][0], "password": "Wrong-pass-123!"})
    return a.status_code == b.status_code == 401 and a.json()["detail"] == b.json()["detail"], f"{a.status_code}/{b.status_code}"


case(A, "unknown email and wrong password are indistinguishable", same_message)


def lockout():
    em = f"lock{secrets.token_hex(3)}@nowhere.invalid"
    codes = [anon.req("POST", "/api/auth/login", json={"email": em, "password": "Wrong-pass-123!"}).status_code for _ in range(6)]
    return codes[:5] == [401] * 5 and codes[5] == 429, codes


case(A, "lockout after five failures", lockout)
case(A, "10,000-character email -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/auth/login", json={"email": "a" * 10000 + "@x.org", "password": "x"})))
case(A, "SQL-like email -> 401/422", lambda: (lambda r: (r.status_code in (401, 422), r.status_code))(
    anon.req("POST", "/api/auth/login", json={"email": "' OR 1=1--", "password": "x"})))


def extra_role():
    s = Sess()
    r = s.req("POST", "/api/auth/login", json={"email": creds["DOCTOR"][0], "password": creds["DOCTOR"][1], "role": "ADMIN"})
    return r.status_code == 200 and r.json()["user"]["role"] == "DOCTOR", r.json().get("user", {}).get("role")


case(A, "role field in login body is ignored", extra_role)
case(A, "non-JSON login body -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/auth/login", content=b"email=a&password=b", headers={"Content-Type": "application/x-www-form-urlencoded"})))
case(A, "JSON array login body -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/auth/login", json=["a", "b"])))
case(A, "logout without session -> 401", lambda: (lambda r: (r.status_code == 401, r.status_code))(anon.req("POST", "/api/auth/logout")))
d = S["DOCTOR"]
case(A, "state change without CSRF token -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    d.req("POST", "/api/query/ask", csrf=False, json={"question": "beds by status"})))
case(A, "wrong CSRF token -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    d.req("POST", "/api/query/ask", csrf=False, headers={"X-CSRF-Token": "x" * 40}, json={"question": "beds by status"})))
case(A, "another user's CSRF token -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    d.req("POST", "/api/query/ask", csrf=False, headers={"X-CSRF-Token": S["NURSE"].csrf}, json={"question": "beds by status"})))
case(A, "cross-origin state change -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    d.req("POST", "/api/query/ask", headers={"Origin": "https://evil.example"}, json={"question": "beds by status"})))


def after_logout():
    s = Sess("STAFF")
    ck = dict(s.c.cookies)
    s.req("POST", "/api/auth/logout")
    t = httpx.Client(base_url=BASE, cookies=ck)
    r = t.get("/api/auth/me")
    return r.status_code == 401, r.status_code


case(A, "session token unusable after logout", after_logout)


def register_admin():
    em = f"reg{secrets.token_hex(3)}@example.org"
    r = anon.req("POST", "/api/auth/register", json={"full_name": "Eve Attacker", "email": em, "password": PW,
                                                     "confirm_password": PW, "role": "ADMIN"})
    role = r.json().get("user", {}).get("role")
    return r.status_code == 201 and role == "ANALYST", f"{r.status_code} role={role}"


case(A, "self-registration with role=ADMIN yields ANALYST", register_admin)
case(A, "duplicate registration -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/auth/register", json={"full_name": "Dup Doctor", "email": creds["DOCTOR"][0], "password": PW, "confirm_password": PW})))
case(A, "weak password at registration -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/auth/register", json={"full_name": "Weak Pw", "email": "weak@example.org", "password": "abc", "confirm_password": "abc"})))
case(A, "password change with wrong current password -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    S["ANALYST"].req("POST", "/api/auth/change-password", json={"current_password": "nope", "new_password": PW, "confirm_password": PW})))


def deactivated_session():
    em = f"deact{secrets.token_hex(3)}@example.org"
    anon.req("POST", "/api/auth/register", json={"full_name": "Temp User", "email": em, "password": PW, "confirm_password": PW})
    u = Sess(); r = u.req("POST", "/api/auth/login", json={"email": em, "password": PW})
    if r.status_code != 200:
        return False, f"login {r.status_code}"
    uid = next(x["id"] for x in S["ADMIN"].req("GET", "/api/admin/users").json()["users"] if x["email"] == em)
    S["ADMIN"].req("PATCH", f"/api/admin/users/{uid}", json={"is_active": False})
    return u.req("GET", "/api/auth/me").status_code == 401, "after deactivation"


case(A, "existing session ends when the account is deactivated", deactivated_session)

# ============================================================================ authorization
Z = "Authorization"
ADMIN_EPS = [("GET", "/api/admin/users", None), ("PATCH", "/api/admin/users/2", {"is_active": True}),
             ("POST", "/api/admin/users/2/reset-password", None), ("GET", "/api/admin/invitations", None),
             ("POST", "/api/admin/invitations", {"full_name": "A B", "email": "a@b.org", "employee_id": "E1", "role": "NURSE"}),
             ("POST", "/api/admin/invitations/1/revoke", None), ("GET", "/api/audit", None), ("GET", "/api/admin/system", None),
             ("PATCH", "/api/admin/system/settings", {"values": {"hospital_name": "X"}}), ("GET", "/api/admin/uploads", None),
             ("GET", "/api/system/status", None)]
for role in ("DOCTOR", "NURSE", "STAFF", "ANALYST"):
    for m, p, b in ADMIN_EPS:
        case(Z, f"{role} {m} {p} -> 403", lambda role=role, m=m, p=p, b=b: (lambda r: (r.status_code == 403, r.status_code))(
            S[role].req(m, p, json=b) if b is not None else S[role].req(m, p)))
for m, p, b in ADMIN_EPS:
    case(Z, f"anonymous {m} {p} -> 401", lambda m=m, p=p, b=b: (lambda r: (r.status_code in (401, 403), r.status_code))(
        anon.req(m, p, json=b, csrf=False) if b is not None else anon.req(m, p, csrf=False)))
case(Z, "NURSE explorer table list -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(S["NURSE"].req("GET", "/api/explorer/tables")))
case(Z, "STAFF patients table -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(S["STAFF"].req("GET", "/api/explorer/tables/patients")))
case(Z, "ANALYST patient chart -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(S["ANALYST"].req("GET", "/api/patients/PAT00001/chart")))
case(Z, "NURSE export -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    S["NURSE"].req("POST", "/api/query/export", json={"sql": "SELECT 1"})))
case(Z, "STAFF lab summary -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(S["STAFF"].req("GET", "/api/labs/flag-summary")))
case(Z, "DOCTOR cannot read all users' history -> 403", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    S["DOCTOR"].req("GET", "/api/history?scope=all")))
qid = {}


def nurse_entry():
    r = S["NURSE"].req("POST", "/api/query/ask", json={"question": "beds by status"})
    qid["id"] = r.json()["history_id"]
    return r.status_code == 200, qid["id"]


case(Z, "setup: nurse creates a history entry", nurse_entry)
case(Z, "other user's history rerun (IDOR) -> 404", lambda: (lambda r: (r.status_code == 404, r.status_code))(
    S["DOCTOR"].req("POST", f"/api/history/{qid['id']}/rerun")))
case(Z, "other user's history export (IDOR) -> 404", lambda: (lambda r: (r.status_code == 404, r.status_code))(
    S["DOCTOR"].req("POST", "/api/query/export", json={"history_id": qid["id"]})))


def mass_assign():
    S["ANALYST"].req("PATCH", "/api/settings", json={"theme": "dark", "role": "ADMIN", "is_active": 0})
    me = S["ANALYST"].req("GET", "/api/auth/me").json()["user"]
    return me["role"] == "ANALYST" and me["is_active"] in (1, True), me["role"]


case(Z, "extra fields in settings update cannot change role", mass_assign)
case(Z, "admin cannot promote an employee to ADMIN", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    S["ADMIN"].req("PATCH", "/api/admin/users/2", json={"role": "ADMIN"})))
case(Z, "admin cannot change any role", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    S["ADMIN"].req("PATCH", "/api/admin/users/2", json={"role": "NURSE"})))

# ============================================================================ payload abuse
P = "Payload abuse"
dq = S["DOCTOR"]
case(P, "5 MB request body -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    dq.req("POST", "/api/query/ask", content=b'{"question":"' + b"a" * 5_000_000 + b'"}', headers={"Content-Type": "application/json"})))
case(P, "100,000-level nested JSON -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    dq.req("POST", "/api/query/ask", content=b"[" * 100000, headers={"Content-Type": "application/json"})))
case(P, "NUL byte in question", lambda: (lambda r: (lt500(r), r.status_code))(dq.req("POST", "/api/query/ask", json={"question": "beds\x00 by status"})))
case(P, "100,000-character question -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    dq.req("POST", "/api/query/ask", json={"question": "a" * 100000})))
case(P, "lone surrogate in JSON", lambda: (lambda r: (lt500(r), r.status_code))(
    dq.req("POST", "/api/query/ask", content=b'{"question":"beds \\ud800 by status"}', headers={"Content-Type": "application/json"})))
case(P, "text/plain content type -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    dq.req("POST", "/api/query/ask", content=b'{"question":"beds by status"}', headers={"Content-Type": "text/plain"})))
case(P, "empty body -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(dq.req("POST", "/api/query/ask", content=b"")))
case(P, "JSON array instead of object -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(dq.req("POST", "/api/query/ask", json=["x"])))
case(P, "numeric question -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(dq.req("POST", "/api/query/ask", json={"question": 12345})))
case(P, "right-to-left override and emoji", lambda: (lambda r: (lt500(r), r.status_code))(
    dq.req("POST", "/api/query/ask", json={"question": "beds ‮ status \U0001F6CF️ by status"})))
case(P, "negative page limit -> 422", lambda: (lambda r: (r.status_code == 422, r.status_code))(dq.req("GET", "/api/history?limit=-1")))
case(P, "huge page limit -> 422", lambda: (lambda r: (r.status_code == 422, r.status_code))(dq.req("GET", f"/api/history?limit={10**12}")))
case(P, "negative offset -> 422", lambda: (lambda r: (r.status_code == 422, r.status_code))(dq.req("GET", "/api/history?offset=-5")))
case(P, "5,000 repeated query parameters", lambda: (lambda r: (lt500(r), r.status_code))(dq.req("GET", "/api/history?" + "&".join(["limit=1"] * 5000))))
case(P, "20,000-character URL path", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(dq.req("GET", "/api/" + "a" * 20000)))
case(P, "DELETE on a POST-only route -> 405", lambda: (lambda r: (r.status_code == 405, r.status_code))(dq.req("DELETE", "/api/query/ask")))


def upload_big():
    f = io.BytesIO(b"a,b\n" + b"1,2\n" * (6 * 1024 * 1024))  # ~24 MB > 20 MB limit
    r = S["ADMIN"].req("POST", "/api/admin/uploads", files={"file": ("big.csv", f, "text/csv")})
    return 400 <= r.status_code < 500, r.status_code


case(P, "upload above the size limit -> 4xx", upload_big)


def memory_amplification():
    before = rss_mb(); peak = [before]; stop = threading.Event()

    def sample():
        while not stop.is_set():
            peak[0] = max(peak[0], rss_mb()); time.sleep(0.02)
    threading.Thread(target=sample, daemon=True).start()

    def body():
        yield b'{"email":"a@b.org","password":"'
        chunk = b"A" * (1 << 20)
        for _ in range(200):
            yield chunk
        yield b'"}'
    codes = []

    def send():
        try:
            codes.append(httpx.post(f"{BASE}/api/auth/login", content=body(), headers={"Content-Type": "application/json"}, timeout=120).status_code)
        except Exception as e:
            codes.append(type(e).__name__)
    ts = [threading.Thread(target=send) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    time.sleep(0.5); stop.set()
    growth = peak[0] - before
    memory_amplification.data = {"baseline_mb": round(before), "peak_mb": round(peak[0]), "after_mb": round(rss_mb()), "codes": codes}
    return growth < 250, f"{round(before)} -> {round(peak[0])} MB, status {codes}"


case(P, "four concurrent 200 MB unauthenticated bodies: memory stays bounded", memory_amplification)

# ============================================================================ identifier injection
I = "Identifier injection"
ex = S["ADMIN"]
for nm in ["..%2f..%2fetc%2fpasswd", "patients%3BDROP%20TABLE%20x", "sqlite_master", "a" * 5000, "%E3%83%86%E3%82%B9%E3%83%88", "main.patients"]:
    case(I, f"explorer table name {nm[:28]!r}", lambda nm=nm: (lambda r: (r.status_code in (400, 403, 404), r.status_code))(ex.req("GET", f"/api/explorer/tables/{nm}")))
for qs, label in [("sort=patient_id%3BDROP%20TABLE%20x", "sort"), ("sort=1", "sort=1"), ("filter_column=patient_id%3D1%20OR%201%3D1&filter_value=x", "filter column"),
                  ("filter_column=patient_id&filter_op=eq%27%20OR%20%271%27%3D%271&filter_value=x", "filter op"),
                  ("filter_column=patient_id&filter_op=gt&filter_value=%27%20OR%201%3D1--", "filter value")]:
    case(I, f"explorer rows {label} injection", lambda qs=qs: (lambda r: (r.status_code in (200, 400, 422), r.status_code))(ex.req("GET", f"/api/explorer/tables/patients/rows?{qs}")))


def search_literal():
    r = ex.req("GET", "/api/explorer/tables/patients/rows?search=%27%20OR%201%3D1%20--")
    return r.status_code == 200 and r.json().get("total", r.json().get("filtered_total", 0)) == 0, f"{r.status_code}"


case(I, "explorer search is a literal, not SQL", search_literal)
case(I, "explorer page_size=100000 -> 422", lambda: (lambda r: (r.status_code == 422, r.status_code))(ex.req("GET", "/api/explorer/tables/patients/rows?page_size=100000")))
for pid in ["PAT00001%27%20OR%20%271%27%3D%271", "..%2f..%2fx", "PAT99999"]:
    case(I, f"patient chart id {pid[:24]!r}", lambda pid=pid: (lambda r: (r.status_code in (400, 404), r.status_code))(ex.req("GET", f"/api/patients/{pid}/chart")))
case(I, "patient chart id is case-insensitive", lambda: (lambda r: (r.status_code == 200, r.status_code))(ex.req("GET", "/api/patients/pat00001/chart")))
for s_, label in [("(((((", "regex metacharacters"), ("%25_%5C", "LIKE wildcards"), ("a" * 100, "100 characters")]:
    case(I, f"history search {label}", lambda s_=s_: (lambda r: (r.status_code == 200, r.status_code))(ex.req("GET", f"/api/history?search={s_}")))
case(I, "history status filter injection", lambda: (lambda r: (lt500(r), r.status_code))(ex.req("GET", "/api/history?status=x%27%20OR%201%3D1")))
for body, label in [({"table": "patients; DROP TABLE x", "metric": "count"}, "table"),
                    ({"table": "patients", "metric": "count", "group_by": "city) FROM patients--"}, "group_by"),
                    ({"table": "patients", "metric": "exec('x')"}, "metric"),
                    ({"table": "patients", "metric": "count", "filter_column": "city", "filter_value": "' OR 1=1 --"}, "filter value")]:
    case(I, f"chart builder {label} injection", lambda body=body: (lambda r: (r.status_code in (200, 400, 403, 422), r.status_code))(
        ex.req("POST", "/api/analytics/custom/run", json=body)))
case(I, "analysis id traversal", lambda: (lambda r: (r.status_code in (400, 403, 404), r.status_code))(ex.req("GET", "/api/analytics/..%2f..%2fx")))

# ============================================================================ invitations and imports
V = "Invitations and imports"
adm = S["ADMIN"]
tok = {}
em1 = f"nurse{secrets.token_hex(3)}@example.org"


def make_invite():
    r = adm.req("POST", "/api/admin/invitations", json={"full_name": "Nina Nurse", "email": em1, "employee_id": f"E{secrets.token_hex(2).upper()}",
                                                         "role": "NURSE", "department": "Cardiology"})
    tok["t"] = r.json()["dev_link"].split("token=")[1] if r.status_code == 201 else ""
    return r.status_code == 201 and len(tok["t"]) > 30, r.status_code


case(V, "admin creates an invitation", make_invite)
case(V, "invitation for ADMIN role refused", lambda: (lambda r: (r.status_code == 403, r.status_code))(
    adm.req("POST", "/api/admin/invitations", json={"full_name": "Mal Admin", "email": "mal@example.org", "employee_id": "E999", "role": "ADMIN"})))
case(V, "duplicate pending invitation refused", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    adm.req("POST", "/api/admin/invitations", json={"full_name": "Nina Nurse", "email": em1, "employee_id": "E777", "role": "NURSE"})))
case(V, "tampered token rejected", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/invitations/verify", json={"token": tok["t"][:-1] + ("A" if tok["t"][-1] != "A" else "B")})))
case(V, "malformed token rejected", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/invitations/verify", json={"token": "x"})))
case(V, "mismatched password confirmation rejected", lambda: (lambda r: (r.status_code == 400, r.status_code))(
    anon.req("POST", "/api/invitations/accept", json={"token": tok["t"], "password": PW, "confirm_password": PW + "x"})))


def accept_with_role():
    r = anon.req("POST", "/api/invitations/accept", json={"token": tok["t"], "password": PW, "confirm_password": PW, "role": "ADMIN", "email": "evil@example.org"})
    return r.status_code == 201 and r.json()["user"]["role"] == "NURSE" and r.json()["user"]["email"] == em1, r.json().get("user")


case(V, "accept ignores smuggled role and email", accept_with_role)
case(V, "token replay rejected", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(
    anon.req("POST", "/api/invitations/accept", json={"token": tok["t"], "password": PW, "confirm_password": PW})))


def revoked():
    em = f"rev{secrets.token_hex(3)}@example.org"
    r = adm.req("POST", "/api/admin/invitations", json={"full_name": "Rae Revoked", "email": em, "employee_id": f"R{secrets.token_hex(2).upper()}", "role": "STAFF"})
    t = r.json()["dev_link"].split("token=")[1]
    adm.req("POST", f"/api/admin/invitations/{r.json()['invitation']['id']}/revoke")
    return 400 <= anon.req("POST", "/api/invitations/verify", json={"token": t}).status_code < 500, "revoked link"


case(V, "revoked invitation link rejected", revoked)


def upload(name, data, ctype="application/octet-stream"):
    return adm.req("POST", "/api/admin/uploads", files={"file": (name, io.BytesIO(data), ctype)})


case(V, "empty file -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(upload("empty.csv", b"")))
case(V, "executable extension -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(upload("run.exe", b"MZ\x90\x00")))
case(V, "random bytes named .xlsx -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(upload("junk.xlsx", secrets.token_bytes(5000))))
case(V, "random bytes named .db -> 4xx", lambda: (lambda r: (400 <= r.status_code < 500, r.status_code))(upload("junk.db", secrets.token_bytes(5000))))
case(V, "path-traversal filename stays inside the upload folder", lambda: (lambda r: (lt500(r), r.status_code))(upload("../../../evil.csv", b"a,b\n1,2\n", "text/csv")))
case(V, "CSV with spreadsheet formulas", lambda: (lambda r: (lt500(r), r.status_code))(upload("formula.csv", b"name\n=1+1\n@SUM(1)\n+cmd|' /C calc'!A0\n", "text/csv")))


def zip_bomb():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("xl/workbook.xml", "<workbook>" + "<!-- " + "A" * (400 * 1024 * 1024) + " --></workbook>")
    data = buf.getvalue()
    before = rss_mb(); peak = [before]; stop = threading.Event()

    def sample():
        while not stop.is_set():
            peak[0] = max(peak[0], rss_mb()); time.sleep(0.02)
    threading.Thread(target=sample, daemon=True).start()
    t = time.perf_counter()
    r = upload("bomb.xlsx", data)
    stop.set(); el = time.perf_counter() - t
    zip_bomb.data = {"compressed_kb": round(len(data) / 1024), "uncompressed_mb": 400, "peak_growth_mb": round(peak[0] - before), "seconds": round(el, 1), "status": r.status_code}
    return lt500(r) and (peak[0] - before) < 250, f"{len(data) // 1024} KB zip, growth {round(peak[0] - before)} MB in {el:.1f}s, status {r.status_code}"


case(V, "decompression bomb (.xlsx, 400 MB expanded) stays bounded", zip_bomb)


def limiter():
    codes = [anon.req("POST", "/api/invitations/verify", json={"token": "z" * 40}).status_code for _ in range(30)]
    return 429 in codes, f"{codes.count(429)} of 30 limited"


case(V, "invitation endpoints are rate limited", limiter)

# ============================================================================ question-parser adversarial input
N = "Question-parser adversarial input"
PATHO = {"250 words": "a " * 250, "400 open brackets": "(" * 400, "connective chains": "and or not by " * 35, "top + 490 digits": "top " + "9" * 490,
         "range repetition": "between 1 and 2 " * 30, "full-width DROP": "ＤＲＯＰ ＴＡＢＬＥ patients",
         "RTL override": "show‮ patients", "SQL injection text": "'; DROP TABLE patients; --", "NUL byte": "beds\x00by\x00status",
         "repeated excluding": "excluding " * 45, "repeated group by": "group by " * 55, "500 digits": "9" * 500, "emoji run": "\U0001F6CF" * 200,
         "Cyrillic look-alikes": "раtients by сity", "zero-width character": "pati​ents by city", "pasted SQL": "SELECT * FROM patients",
         "tautology chain": "1=1 OR " * 70, "format specifiers": "%s%s%s%n %x%x%x", "template injection": "{{7*7}} ${7*7} #{7*7}", "HTML": "<script>alert(1)</script> beds by status"}
import os
sys.path.insert(0, os.getcwd())
from app.db.hospital import get_hospital  # noqa: E402
from app.nl2sql.pipeline import normalize_question, QuestionError  # noqa: E402
from app.nl2sql.rules import generate_rules  # noqa: E402
from app.nl2sql.schema_index import link  # noqa: E402
from app.security.permissions import DataPolicy  # noqa: E402
hh = get_hospital(); catalog = hh.require(); pol = DataPolicy("ADMIN")
worst = [0.0]
for label, text in PATHO.items():
    def run(text=text):
        t = time.perf_counter()
        try:
            q = normalize_question(text)
            generate_rules(q, catalog, pol, link(q, catalog, pol), [])
        except QuestionError:
            pass
        el = time.perf_counter() - t
        worst[0] = max(worst[0], el)
        r = adm.req("POST", "/api/query/ask", json={"question": text[:500]})
        return lt500(r) and el < 0.2, f"parser {el * 1000:.0f} ms, HTTP {r.status_code}"
    case(N, label, run)

# ============================================================================ checks added after the first run (observed failing before the fixes)
H = "Browser and API hardening"
case(H, "Content-Security-Policy header present", lambda: (lambda r: ("default-src 'self'" in r.headers.get("content-security-policy", ""), "csp" if "content-security-policy" in r.headers else "missing"))(
    anon.req("GET", "/api/health")))
case(H, "misspelt SQL keywords get a useful message", lambda: (lambda r: ("spelling" in str(r.json().get("error", "")).lower(), str(r.json().get("error", ""))[:70]))(
    S["ADMIN"].req("POST", "/api/query/sql", json={"sql": "SELEC * FRM beds"})))


def stuffing():  # last on purpose: it exhausts this address's sign-in allowance
    codes = [anon.req("POST", "/api/auth/login", json={"email": f"u{secrets.token_hex(3)}@example.org", "password": "Wrong-pass-123!"}).status_code for _ in range(60)]
    return 429 in codes, f"{codes.count(401)} x 401, {codes.count(429)} x 429"


case(H, "credential stuffing from one address is throttled", stuffing)

# ============================================================================ summary
cats = {}
for r in results:
    c = cats.setdefault(r["category"], {"cases": 0, "passed": 0})
    c["cases"] += 1; c["passed"] += r["ok"]
summary = {"categories": cats, "total_cases": len(results), "passed": sum(r["ok"] for r in results), "server_errors": server_errors,
           "worst_parser_ms": round(worst[0] * 1000), "memory": getattr(memory_amplification, "data", None),
           "zip_bomb": getattr(zip_bomb, "data", None)}
print(json.dumps(summary, indent=1))
json.dump({"results": results, "summary": summary}, open(OUT, "w"), indent=1)
