"""Codes, kept as salted PBKDF2 hashes and compared in constant time.

A short PIN cannot be protected against someone who reads the options file
and tries every PIN; the hash keeps it from being readable at a glance.
Hashing is slow on purpose, so it runs in the executor.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
import hashlib
import hmac
import secrets

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 200_000
MIN_LENGTH = 4


def hash_code(code: str, *, salt: str | None = None, iterations: int = ITERATIONS) -> str:
    """Return "pbkdf2_sha256$<iterations>$<salt>$<hash>" for a code."""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", code.encode(), bytes.fromhex(salt), iterations)
    return f"{ALGORITHM}${iterations}${salt}${digest.hex()}"


def find_code(code: str, stored: Iterable[str]) -> str | None:
    """Return the stored hash a code belongs to, or None.

    Hashes with the same salt need one calculation together. All of them are
    compared, so the time does not tell which one it was.
    """
    found = None
    calculated: dict[tuple[str, str], str] = {}
    for item in stored:
        try:
            _, iterations, salt, _ = item.split("$")
            if (key := (iterations, salt)) not in calculated:
                calculated[key] = hash_code(code, salt=salt, iterations=int(iterations))
        except ValueError:
            continue
        if hmac.compare_digest(calculated[key].encode(), item.encode()):
            found = item
    return found


def check_code(code: str, stored: str) -> bool:
    """Return whether a code matches the stored hash."""
    return find_code(code, [stored]) is not None


def hash_new_code(code: str, stored: Sequence[str]) -> str | None:
    """Return the hash of a new code, or None if somebody else has it.

    It takes the salt of the others. They give nothing away that way, as no two
    are the same, and a code is checked as fast as with one user.
    """
    if find_code(code, stored) is not None:
        return None
    for item in stored:
        try:
            _, iterations, salt, _ = item.split("$")
            return hash_code(code, salt=salt, iterations=int(iterations))
        except ValueError:
            continue
    return hash_code(code)
