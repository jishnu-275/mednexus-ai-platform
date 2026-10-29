"""Password hashing (Argon2id) and password-strength policy."""

from __future__ import annotations

import re

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()  # Argon2id with library-recommended parameters

MIN_LENGTH = 10
MAX_LENGTH = 128
COMMON_PASSWORDS = {"password", "password1", "password123", "qwerty123", "letmein123",
                    "welcome123", "admin12345", "1234567890", "iloveyou12", "changeme123"}


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# A valid Argon2 hash used to equalise timing when the account does not exist.
DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


def password_problems(password: str, email: str | None = None, full_name: str | None = None) -> list[str]:
    problems = []
    if len(password) < MIN_LENGTH:
        problems.append(f"Password must be at least {MIN_LENGTH} characters.")
    if len(password) > MAX_LENGTH:
        problems.append(f"Password must be at most {MAX_LENGTH} characters.")
    if not re.search(r"[a-z]", password):
        problems.append("Password must contain a lowercase letter.")
    if not re.search(r"[A-Z]", password):
        problems.append("Password must contain an uppercase letter.")
    if not re.search(r"\d", password):
        problems.append("Password must contain a digit.")
    if not re.search(r"[^A-Za-z0-9]", password):
        problems.append("Password must contain a symbol.")
    if password.lower() in COMMON_PASSWORDS:
        problems.append("Password is too common.")
    if email and email.split("@")[0].lower() in password.lower() and len(email.split("@")[0]) >= 4:
        problems.append("Password must not contain your email name.")
    return problems
