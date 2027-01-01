import hashlib
import os
import secrets
import threading
import time


API_KEY_TAG = "dxwp_sk_"


def now():
    return int(time.time())


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 210000).hex()


def sha256(value):
    return hashlib.sha256(value.encode()).hexdigest()


def generate_api_key():
    """Generate a high-entropy (>=256-bit) user API/login key and its digest + safe prefix."""
    raw = API_KEY_TAG + secrets.token_urlsafe(32)
    return raw, sha256(raw), raw[:14]


class LoginRateLimiter:
    MAX_KEYS = 4096

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets = {}

    def _cfg(self):
        def env_int(name, default, minimum=1):
            try:
                return max(minimum, int(os.environ.get(name, str(default))))
            except ValueError:
                return default
        window = env_int("R2_DRIVE_LOGIN_WINDOW_SEC", 300, 1)
        max_user = env_int("R2_DRIVE_LOGIN_MAX_ATTEMPTS", 5, 1)
        max_ip = env_int("R2_DRIVE_LOGIN_IP_MAX_ATTEMPTS", 15, max_user)
        cooldown = env_int("R2_DRIVE_LOGIN_COOLDOWN_SEC", 60, 1)
        max_cooldown = env_int("R2_DRIVE_LOGIN_MAX_COOLDOWN_SEC", 300, cooldown)
        return window, max_user, max_ip, cooldown, max_cooldown

    def _prune(self, current, window):
        if len(self._buckets) < 512:
            return
        stale = [
            k for k, v in self._buckets.items()
            if v["blocked_until"] <= current and not [t for t in v["fails"] if current - t < window]
        ]
        for k in stale:
            del self._buckets[k]
        if len(self._buckets) >= self.MAX_KEYS:
            oldest = sorted(self._buckets.items(), key=lambda kv: kv[1]["last_seen"])[: len(self._buckets) - self.MAX_KEYS + 256]
            for k, _ in oldest:
                del self._buckets[k]

    def check(self, ip, username):
        current = time.time()
        window, _, _, _, _ = self._cfg()
        keys = [(ip, (username or "").strip().lower()), (ip, "*")]
        with self._lock:
            self._prune(current, window)
            retry = 0
            for key in keys:
                entry = self._buckets.get(key)
                if entry and entry["blocked_until"] > current:
                    retry = max(retry, int(entry["blocked_until"] - current) + 1)
            return retry

    def record_failure(self, ip, username):
        current = time.time()
        window, max_user, max_ip, cooldown, max_cooldown = self._cfg()
        targets = [((ip, (username or "").strip().lower()), max_user), ((ip, "*"), max_ip)]
        with self._lock:
            self._prune(current, window)
            for key, limit in targets:
                entry = self._buckets.get(key) or {"fails": [], "blocked_until": 0.0, "strikes": 0, "last_seen": current}
                entry["fails"] = [t for t in entry["fails"] if current - t < window]
                entry["fails"].append(current)
                entry["last_seen"] = current
                if len(entry["fails"]) >= limit:
                    entry["strikes"] = min(entry["strikes"] + 1, 4)
                    duration = min(max_cooldown, cooldown * (2 ** (entry["strikes"] - 1)))
                    entry["blocked_until"] = max(entry["blocked_until"], current + duration)
                    entry["fails"] = []
                self._buckets[key] = entry

    def record_success(self, ip, username):
        key = (ip, (username or "").strip().lower())
        with self._lock:
            self._buckets.pop(key, None)


LOGIN_LIMITER = LoginRateLimiter()
