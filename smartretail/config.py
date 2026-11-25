"""Settings and secrets (admin password, staff PIN), stored in data/config.json.

Passwords and PINs are never stored in clear text: only a salted PBKDF2-SHA256 hash.
"""

import hashlib
import hmac
import json
import os
import secrets
import threading
from pathlib import Path

ROUNDS = 200_000


def hash_secret(secret: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", secret.encode(), bytes.fromhex(salt), ROUNDS)
    return f"pbkdf2_sha256${ROUNDS}${salt}${digest.hex()}"


def check_secret(secret: str, stored: str) -> bool:
    try:
        _, rounds, salt, expected = stored.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", secret.encode(), bytes.fromhex(salt), int(rounds))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(digest.hex(), expected)


class Config:
    """Small JSON config. On first run it creates random admin/staff secrets and reports them once."""

    DEFAULTS = {"store_name": "Smart Retail", "snapshot_interval_s": 30}

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "config.json"
        self.lock = threading.Lock()
        self.new_secrets: dict[str, str] = {}  # filled only on first run, shown once in the terminal
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}
        changed = False
        for key, value in self.DEFAULTS.items():
            if key not in self.data:
                self.data[key] = value
                changed = True
        if "secret_key" not in self.data:
            self.data["secret_key"] = secrets.token_hex(32)
            changed = True
        if "admin_password" not in self.data:
            password = secrets.token_urlsafe(9)
            self.data["admin_password"] = hash_secret(password)
            self.new_secrets["admin password"] = password
            changed = True
        if "staff_pin" not in self.data:
            pin = f"{secrets.randbelow(10000):04d}"
            self.data["staff_pin"] = hash_secret(pin)
            self.new_secrets["staff PIN"] = pin
            changed = True
        if changed:
            self.save()

    def save(self) -> None:
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2))
            os.chmod(tmp, 0o600)  # secrets: readable by the owner only
            tmp.replace(self.path)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def check_admin(self, password: str) -> bool:
        return check_secret(password, self.data["admin_password"])

    def check_pin(self, pin: str) -> bool:
        return check_secret(pin, self.data["staff_pin"])

    def set_admin_password(self, password: str) -> None:
        if len(password) < 8:
            raise ValueError("The admin password must have at least 8 characters.")
        self.data["admin_password"] = hash_secret(password)
        self.save()

    def set_staff_pin(self, pin: str) -> None:
        if not (pin.isdigit() and 4 <= len(pin) <= 8):
            raise ValueError("The staff PIN must be 4 to 8 digits.")
        self.data["staff_pin"] = hash_secret(pin)
        self.save()
