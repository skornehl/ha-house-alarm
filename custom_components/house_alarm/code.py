"""The panel code, kept as a salted PBKDF2 hash and compared in constant time.

A short PIN cannot be protected against someone who reads the options file
and tries every PIN; the hash keeps it from being readable at a glance.
Hashing is slow on purpose, so it runs in the executor.
"""
from __future__ import annotations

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


def check_code(code: str, stored: str) -> bool:
    """Return whether a code matches the stored hash."""
    try:
        algorithm, iterations, salt, _ = stored.split("$")
        expected = hash_code(code, salt=salt, iterations=int(iterations))
    except ValueError:
        return False
    return algorithm == ALGORITHM and hmac.compare_digest(
        expected.encode(), stored.encode()
    )
