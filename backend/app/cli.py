"""Command-line administration.

    python -m app.cli status                  # database + model diagnostics
    python -m app.cli create-admin            # interactive; password typed, never echoed or stored in plain text
    python -m app.cli seed-demo-assignments   # give each doctor a few existing patients (idempotent)
    python -m app.cli seed-demo-users         # one account per role with random passwords (printed once)
    python -m app.cli verify-original         # confirm the supplied database is byte-for-byte unchanged

Non-interactive admin creation reads MEDNEXUS_BOOTSTRAP_ADMIN_EMAIL / _NAME / _PASSWORD from the
environment (use only in a controlled shell; nothing is written to disk).
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from app.db.appdb import get_appdb
from app.db.hospital import get_hospital
from app.nl2sql import llm
from app.security.permissions import ALL_ROLES
from app.services import audit, users
from app.services.users import UserError


def cmd_status(_args) -> int:
    h = get_hospital()
    print(f"Original database : {h.original_path or 'NOT FOUND'}")
    print(f"Original SHA-256  : {h.original_sha256 or '-'}")
    print(f"Working copy      : {h.working_path} ({'created now' if h.working_created else 'existing'})")
    print(f"Status            : {'available' if h.available else 'UNAVAILABLE: ' + str(h.error)}")
    if h.available:
        print(f"Tables            : {len(h.catalog.tables)} ({sum(t.row_count for t in h.catalog.tables.values()):,} rows)")
    m = llm.status(force=True)
    print(f"NL model          : {m['provider']} / {m['model']} -> {'available' if m['available'] else 'unavailable'}")
    print(f"                    {m['detail']}")
    print(f"Accounts          : {len(users.list_users())} ({users.count_admins()} active admin)")
    return 0 if h.available else 1


def cmd_verify(_args) -> int:
    h = get_hospital()
    if not h.original_path:
        print("Original database not found.")
        return 1
    ok = h.verify_original_unchanged()
    print(f"{h.original_path}\nSHA-256 {h.original_sha256}\n{'UNCHANGED' if ok else 'CHANGED!'}")
    return 0 if ok else 2


def cmd_create_admin(args) -> int:
    get_appdb()
    email = args.email or os.environ.get("MEDNEXUS_BOOTSTRAP_ADMIN_EMAIL") or input("Admin email: ").strip()
    name = args.name or os.environ.get("MEDNEXUS_BOOTSTRAP_ADMIN_NAME") or input("Full name: ").strip()
    password = os.environ.get("MEDNEXUS_BOOTSTRAP_ADMIN_PASSWORD")
    if not password:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Confirm password: "):
            print("Passwords do not match.")
            return 1
    if users.count_admins(active_only=False):
        print("The Super Admin account already exists. Only one administrator is allowed; use reset-password "
              "to recover it.")
        return 1
    try:
        # Initial provisioning: the Super Admin must choose a new password at first sign-in.
        u = users.create_user(name, email, password, "ADMIN", source="cli", must_change_password=True)
    except UserError as e:
        print(f"Error: {e}")
        return 1
    audit.record("USER_CREATE", "success", actor_email="cli", target=f"user:{u['id']}",
                 details={"email": u["email"], "role": "ADMIN", "via": "cli"})
    print(f"Administrator {u['email']} created.")
    return 0


def cmd_reset_password(args) -> int:
    """Recovery path for any account, including administrators (whose passwords cannot be reset
    through the web API). Prompts for the new password; it is never echoed or stored in plain text."""
    get_appdb()
    user = users.get_user_with_hash(args.email)
    if not user:
        print("No account with that email.")
        return 1
    password = getpass.getpass("New password: ")
    if password != getpass.getpass("Confirm new password: "):
        print("Passwords do not match.")
        return 1
    try:
        users.set_password(user["id"], password)
    except UserError as e:
        print(f"Error: {e}")
        return 1
    from app.security.sessions import revoke_user_sessions
    revoke_user_sessions(user["id"])
    audit.record("PASSWORD_RESET", "success", actor_email="cli", target=f"user:{user['id']}",
                 details={"target_email": user["email"], "via": "cli"})
    print(f"Password updated for {user['email']}; existing sessions were signed out.")
    return 0


def cmd_seed_demo(args) -> int:
    get_appdb()
    domain = args.domain
    print("Demo accounts (passwords are random and shown only once; store them securely):\n")
    for role in ALL_ROLES:
        email = f"{role.lower()}@{domain}"
        if role in {"ADMIN", "RECEPTIONIST"} and any(u["role"] == role for u in users.list_users()):
            print(f"  {role:12} (one {role.lower()} account already exists — unchanged)")
            continue
        if role == "PATIENT":
            continue  # patient accounts must be linked to a verified patient identity (Super Admin)
        if users.get_user_with_hash(email):
            print(f"  {role:8} {email:32} (already exists — unchanged)")
            continue
        pw = users.generate_temporary_password()
        u = users.create_user(f"Demo {role.title()}", email, pw, role, source="cli-demo")
        audit.record("USER_CREATE", "success", actor_email="cli", target=f"user:{u['id']}",
                     details={"email": email, "role": role, "via": "cli-demo"})
        print(f"  {role:8} {email:32} {pw}")
    return 0


def cmd_demo_assignments(args) -> int:
    get_appdb()
    from app.clinic.demo import ensure_demo_assignments
    added = ensure_demo_assignments()
    for uid, pids in added.items():
        print(f"  doctor user {uid}: {', '.join(pids)}")
    print(f"{sum(map(len, added.values()))} assignment(s) added." if added else "Nothing to add (already assigned).")
    return 0


def cmd_evaluate(args) -> int:
    """Run the NL2SQL evaluation dataset against the hospital working database and write the report."""
    from app.config import get_settings
    from app.db.hospital import get_hospital
    from app.nl2sql.evaluation import evaluate, write_report
    if args.engine != "rules":
        get_settings().nl_engine = args.engine
    from app.nl2sql.evaluation import REPORT
    rep = evaluate(get_hospital(), args.engine)
    path = write_report(rep, REPORT if args.engine == "rules" else REPORT.with_name(f"nl2sql_eval_report_{args.engine}.json"))
    print(f"{rep['passed']}/{rep['total']} cases passed (engine={rep['engine']}); report: {path}")
    for cat, c in rep["by_category"].items():
        print(f"  {cat:22} {c['passed']:>3}/{c['total']}")
    for r in rep["results"]:
        if not r["passed"]:
            print(f"  FAIL {r['id']} {r['question']!r}: {'; '.join(r['problems'])}")
    return 0 if not rep["failed"] else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("verify-original")
    ca = sub.add_parser("create-admin")
    ca.add_argument("--email")
    ca.add_argument("--name")
    sd = sub.add_parser("seed-demo-users")
    sd.add_argument("--domain", default="demo.mednexus.local")
    sub.add_parser("seed-demo-assignments")
    rp = sub.add_parser("reset-password")
    rp.add_argument("--email", required=True)
    ev = sub.add_parser("evaluate")
    ev.add_argument("--engine", choices=["rules", "hybrid", "llm"], default="rules")
    args = p.parse_args(argv)
    return {"status": cmd_status, "verify-original": cmd_verify, "create-admin": cmd_create_admin,
            "seed-demo-users": cmd_seed_demo, "seed-demo-assignments": cmd_demo_assignments, "reset-password": cmd_reset_password,
            "evaluate": cmd_evaluate}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
