"""Accounts for a small private deployment: scrypt password hashes + HMAC-signed session cookies.

Accounts live in <data_dir>/auth.json (never in config.toml, which is checked in):

    {"secret": "<random hex>", "users": [{"name": "siri", "hash": "scrypt$...", "role": "admin"},
                                         {"name": "amy", "hash": "...", "role": "reader", "mags": ["<mag id>"]},
                                         {"name": "trial", "hash": "...", "role": "reader", "trial": true}]}

`mags` (optional) limits a reader to those issues; missing means every issue. `"trial": true` instead
limits a reader to the newest translated issue of each magazine, following new issues by itself (the
public 小红书 trial account). A reader has at most one of the two. Admins ignore both.

`"guest": true` at the top level (switch it on the admin's 用户 page or with `maglens.users guest on|off`, not by hand, so
old guest sessions stay dead: see `guest_epoch`) lets anyone in without an account (the login page's 「先随便看看」): each
browser gets its own signed guest session ("游客·" + 12 hex digits, not stored here) with trial-account rights.
Turning it off ends every guest session at once.

`"invites"`: invite codes made on the 用户 page (how many may sign up with each, until when, a note, who did).
Signing up with one makes a reader with trial rights, or, with a code made with `"trial": false`, a reader
who may open every issue; the admin can change either afterwards. The account keeps the code it came by
(`"invite"`): it is one person's own, unlike a trial account the admin made to hand around.

Passwords: only scrypt hashes are stored, and nobody but the account's owner ever sees a password. On the
web the admin never types or reads one: a new account, or a password reset, gets a one-time link
(`"setup"`: the SHA-256 of a random token and when it expires; the token itself is shown to the admin once
and never stored), and whoever opens it sets the password. Until then the account has no usable password
(`"hash"` starts with "!"), so a reset also logs every old session out at once. `"created"`: when the
account was made (not there on accounts from before it was recorded). `maglens.users` on the server can
still set a password directly (the first admin, or one who forgot theirs).

No auth.json -> auth is off and every request is treated as the local admin (the old behaviour).
Manage accounts with `python -m maglens.users`.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

ROLES = ("admin", "reader")
COOKIE = "maglens_session"
SESSION_DAYS = 30
# Accounts that have logged in on this browser before (signed tags, not the names): when an account has had too
# many wrong passwords, only new devices wait (server.py login); a known one still gets in with the right one.
KNOWN_COOKIE, KNOWN_DAYS, KNOWN_MAX = "maglens_known", 365, 8
USERNAME = re.compile(r"[\w.\-]{1,32}")  # \w includes CJK, so Chinese names are fine
BAD_NAME = "用户名 1–32 个字符，只能用中英文、数字和 . _ -"
MIN_PASSWORD = 8
INVITE_MAX, INVITE_NOTE = 1000, 60  # bounds for an invite: people per code, note length


def name_ok(name: str) -> bool:
    """Also not only dots: "." and ".." would turn into other paths in /api/users/<name>/…"""
    return bool(USERNAME.fullmatch(name)) and name.strip(".") != ""


def name_key(name: str) -> str:
    """How a name looks: 'Boss' and fullwidth 'ｂｏｓｓ' both look like 'boss' (not every look-alike)."""
    return unicodedata.normalize("NFKC", name).casefold()


GUEST_PREFIX = "游客·"  # "·" can't appear in an account name (USERNAME), so a guest never looks like one
INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L: codes are typed in from a phone
INVITE_LEN = 8
INVITE_CODE = re.compile(r"[A-Z0-9]{4,16}")  # a code the admin makes up (as norm_code leaves it): short enough to type from a note
BAD_CODE = "邀请码 4–16 位，只能用英文字母和数字"
SETUP_DAYS = 7  # a set-your-password link works this long, once
NO_PASSWORD = "!"  # a "hash" starting with this matches no password: the account waits for its setup link
_N, _R, _P = 2 ** 14, 8, 1
# scrypt takes 16 MiB and tens of ms per call: at most this many at once, however many logins arrive together,
# so a burst of login attempts can't run the server out of memory (the others wait their turn)
_HASH_SLOTS = threading.BoundedSemaphore(4)
# passwords people pick first, at least MIN_PASSWORD long (the shorter ones are refused anyway); see weak_password
COMMON_PASSWORDS = frozenset("""
12345678 123456789 1234567890 0123456789 87654321 987654321 9876543210 11111111 00000000 88888888 66666666 99999999
12341234 12121212 11223344 12344321 123123123 147258369 159357456 147852369 123456aa 123456ab 123456abc
password password1 password123 passw0rd p@ssw0rd iloveyou iloveyou1 qwertyui qwerty123 qwer1234 qwertyuiop
asdfghjk asdfghjkl zxcvbnm1 zxcvbnm123 1qaz2wsx 1q2w3e4r 1q2w3e4r5t q1w2e3r4 qazwsxedc 1qazxsw2 qweasdzxc
abcd1234 abc12345 abc123456 a1234567 a12345678 a123456789 aa123456 aa12345678 qq123456 qq5201314 admin123
admin1234 administrator woaini1314 woaini520 wo5201314 5201314520 52013145 13145200 1314520520 iloveu1314
woaini123 woaini12 aini1314 zhang123 wang1234 li123456 abcdefgh abcdefg1 a1b2c3d4 a1s2d3f4 welcome1 sunshine
princess football baseball superman starwars whatever trustno1 letmein1 dragon123 monkey123 maglens maglens1
maglens123 popeye123 popeye2026 brutus123
""".split())


def weak_password(pw: str, name: str = "") -> str | None:
    """Why this password is too easy to guess (a message for the person picking it), or None.
    Only checked when a password is set: the ones people already have keep working."""
    if len(pw) < MIN_PASSWORD:
        return f"密码至少 {MIN_PASSWORD} 位"
    low = pw.casefold()
    if len(set(low)) <= 2:
        return "密码太简单了：不要只用一两个字符"
    steps = {ord(b) - ord(a) for a, b in zip(low, low[1:])}
    if steps in ({1}, {-1}):
        return "密码太简单了：不要用连着的数字或字母"
    if low in COMMON_PASSWORDS:
        return "这个密码太常见了，换一个"
    if name and len(name) >= 3 and name_key(name) in name_key(pw):
        return "密码里不要有用户名"
    return None


class AuthFileError(RuntimeError):
    """auth.json can't be read right now, so nothing was saved (the server answers 503)."""


class InviteError(ValueError):
    """Signing up with an invite failed; the message is for the person signing up."""


def norm_code(code: str) -> str:
    return re.sub(r"[\s-]", "", str(code)).upper()


def code_key(code: str) -> str:
    """How a code reads when it is typed in from a note: O and 0, I / L and 1 look the same there."""
    return norm_code(code).translate(str.maketrans("OIL", "011"))


def _valid_invite(inv) -> bool:
    """An invite in auth.json, with the same bounds the API sets."""
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if not isinstance(inv, dict):
        return False
    used = inv.get("used", [])
    return (isinstance(inv.get("code"), str) and norm_code(inv["code"]) != ""
            and isinstance(inv.get("note", ""), str) and len(inv.get("note", "")) <= INVITE_NOTE
            and isinstance(inv.get("max"), int) and not isinstance(inv["max"], bool) and 1 <= inv["max"] <= INVITE_MAX
            and num(inv.get("expires")) and num(inv.get("created", 0))
            and isinstance(used, list) and all(isinstance(x, str) for x in used)
            and isinstance(inv.get("disabled", False), bool) and isinstance(inv.get("trial", True), bool))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    with _HASH_SLOTS:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=dklen)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${_scrypt(password, salt, _N, _R, _P, 32).hex()}"


_DUMMY: list[str] = []  # one real hash, made on first use, to compare against when there is nothing to compare


def _dummy_hash() -> str:
    if not _DUMMY:
        _DUMMY.append(hash_password(secrets.token_hex(8)))
    return _DUMMY[0]


def verify_password(password: str, stored: str) -> bool:
    """Every call costs one scrypt, also for an unknown account or one without a password yet: how long a
    failed login takes says nothing about whether the name exists."""
    try:
        algo, n, r, p, salt, want = stored.split("$")
        if algo != "scrypt":
            raise ValueError(algo)
        dk = _scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p), len(want) // 2)
    except (ValueError, TypeError):
        if stored != _dummy_hash():
            verify_password(password, _dummy_hash())
        return False
    return hmac.compare_digest(dk.hex(), want)


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode()).hexdigest()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Auth:
    def __init__(self, path: Path):
        self.path = path
        self.secret = b""
        self.users: dict[str, dict] = {}
        self.guest = False  # anyone may come in as a guest (trial rights); off unless auth.json says so
        self.guest_epoch = ""  # changes on every switch, so guest sessions from before never come back
        self.invites: dict[str, dict] = {}  # code -> {code, note, max, used: [names], expires, disabled, created, trial}
        self._mtime: tuple | None = None
        self.ok = True  # False while auth.json is missing/unreadable but accounts are still loaded
        self._lock = threading.RLock()
        self.reload()

    @property
    def enabled(self) -> bool:
        return bool(self.users)

    def _stat(self):
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        except OSError as e:
            return ("error", str(e))  # differs from any real stat, so a fixed file is picked up
        return st.st_ino, st.st_mtime_ns, st.st_size  # save() replaces the file, so the inode changes too

    def refresh(self) -> bool:
        """Pick up edits made by another process (e.g. `maglens.users` on the server): one stat() call.

        Fails closed: if auth.json is missing (while accounts are loaded), unreadable or malformed, the
        accounts already in memory stay in force instead of turning login off or taking the site down.
        Returns False in that state, so account edits can refuse to overwrite a file they can't read.
        To revoke every account, use `maglens.users remove` or restart the service."""
        with self._lock:
            st = self._stat()
            if st == self._mtime:
                return self.ok
            try:
                if st is None and self.users:
                    raise FileNotFoundError(self.path)
                self._load()
            except Exception:  # noqa: BLE001 — any bad file keeps the loaded accounts
                self.ok = False
            self._mtime = st  # also on failure: re-read only once the file changes again
            return self.ok

    def reload(self):
        """Read auth.json now; raises ValueError with a readable message if it is broken."""
        with self._lock:
            try:
                self._load()
            except Exception as e:  # noqa: BLE001
                raise ValueError(f"{self.path} 格式有误，请修好或从备份恢复：{e}") from e
            self._mtime = self._stat()

    def _load(self):
        """Parse and validate first, then swap everything in at once."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if self.users:  # never let a vanished file switch login off
                raise
            text = None
        if text is None:
            secret, users, guest, epoch, invites = b"", {}, False, "", {}
        else:
            raw = json.loads(text)
            secret = bytes.fromhex(raw["secret"])
            guest, epoch = raw.get("guest", False), raw.get("guest_epoch", "")
            if not isinstance(guest, bool):
                raise ValueError("guest 只能是 true 或 false")
            if not isinstance(epoch, str):
                raise ValueError("guest_epoch 应该是一串字符")
            users = {u["name"]: u for u in raw.get("users", [])}
            num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
            for u in users.values():
                mags, trial, setup = u.get("mags"), u.get("trial", False), u.get("setup")
                if not (isinstance(u["name"], str) and isinstance(u.get("hash"), str) and u.get("role") in ROLES
                        and (mags is None or (isinstance(mags, list) and all(isinstance(x, str) for x in mags)))
                        and isinstance(trial, bool) and not (trial and mags is not None)
                        and isinstance(u.get("invite", ""), str) and num(u.get("created", 0))
                        and isinstance(u.get("shared", False), bool) and isinstance(u.get("by_hand", False), bool)
                        and (setup is None or (isinstance(setup, dict) and isinstance(setup.get("hash"), str)
                                               and num(setup.get("expires"))))):
                    raise ValueError(f"账号 {u.get('name')!r} 的字段不对")
            invites = {}
            for inv in raw.get("invites", []):
                if not _valid_invite(inv):
                    raise ValueError(f"邀请码 {inv.get('code') if isinstance(inv, dict) else inv!r} 的字段不对")
                code = norm_code(inv["code"])  # typed in by hand: same form redeem() looks codes up by
                if code in invites:
                    raise ValueError(f"邀请码 {code} 重复了")
                invites[code] = {"note": "", "used": [], "disabled": False, "created": 0, "trial": True, **inv, "code": code}
        self.secret, self.users, self.guest, self.guest_epoch, self.ok = secret, users, guest, epoch, True
        self.invites = invites

    def save(self):
        if not self.secret:
            self.secret = secrets.token_bytes(32)
        data = {"secret": self.secret.hex(), "users": sorted(self.users.values(), key=lambda u: u["name"])}
        if self.guest:
            data["guest"] = True
        if self.guest_epoch:
            data["guest_epoch"] = self.guest_epoch
        if self.invites:
            data["invites"] = sorted(self.invites.values(), key=lambda i: i["created"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(self.path)
        self._mtime = self._stat()

    # accounts --------------------------------------------------------------
    def set_user(self, name: str, password: str, role: str, mags: list[str] | None = None, trial: bool = False):
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        new = name not in self.users
        if new and not name_ok(name):
            raise ValueError(BAD_NAME)
        pw_hash = hash_password(password)  # slow: outside the lock

        def change():  # auth.json was just re-read: check again what we decided above
            if new and name in self.users:  # someone signed up with this name while we were hashing
                raise ValueError(f"账号已存在：{name}")
            if not new and name not in self.users:  # removed meanwhile: a password reset mustn't bring it back
                raise KeyError(name)
            old = self.users.get(name, {})
            self.users[name] = {"name": name, "hash": pw_hash, "role": old.get("role", role)}
            for k in ("invite", "created", "shared", "by_hand"):  # a password reset doesn't change whose account it is
                if k in old:
                    self.users[name][k] = old[k]
            if new:
                self.users[name]["created"] = int(time.time())
            self._new_role(self.users[name], role)  # (the CLI's `add --role` does what the 用户 page's role does)
            self._scope(self.users[name], mags, trial)  # (and a pending setup link is void: the password is set)
        self._commit(change)

    def add_pending(self, name: str, role: str, mags: list[str] | None = None, trial: bool = False,
                    shared: bool = False) -> str:
        """A new account without a password, and a one-time link token for its owner to set one (the
        admin never sees the password). ValueError if the name can't be used or is taken."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        if not name_ok(name):
            raise ValueError(BAD_NAME)
        token = secrets.token_urlsafe(24)

        def change():
            key = name_key(name)
            if any(name_key(u) == key for u in self.users):  # also 'Boss' next to 'boss', as for sign-ups
                raise ValueError(f"账号已存在：{name}")
            self.users[name] = {"name": name, "hash": NO_PASSWORD + secrets.token_hex(8), "role": role,
                                "created": int(time.time()), "setup": self._setup(token)}
            if shared and role == "reader":
                self.users[name]["shared"] = True
            self._scope(self.users[name], mags, trial)
        self._commit(change)
        return token

    def set_shared(self, name: str, shared: bool):
        """Mark a reader's account as handed around (see is_shared), or as one person's own."""
        def change():
            u = self._user(name)
            if u["role"] == "admin" or u.get("invite"):
                raise ValueError("管理员和自己注册的账号不能设成公用")
            u["shared"] = bool(shared)
        self._commit(change)

    def reset_link(self, name: str) -> str:
        """Take the account's password away and make a one-time link to set a new one. Every session of the
        account ends now (the session check follows the hash), not only once the link is used. KeyError if
        there is no such account."""
        token = secrets.token_urlsafe(24)

        def change():
            u = self._user(name)
            u["hash"] = NO_PASSWORD + secrets.token_hex(8)
            u["setup"] = self._setup(token)
        self._commit(change)
        return token

    @staticmethod
    def _setup(token: str) -> dict:
        return {"hash": _token_hash(token), "expires": int(time.time()) + SETUP_DAYS * 86400}

    def setup_account(self, token: str) -> dict | None:
        """The account a set-your-password link is for, while the link can still be used."""
        want, now = _token_hash(token), time.time()
        with self._lock:
            for u in self.users.values():
                s = u.get("setup")
                if s and hmac.compare_digest(s["hash"], want) and now < s["expires"]:
                    return u
        return None

    def use_setup(self, token: str, pw_hash: str) -> dict:
        """Set the password with a one-time link (`pw_hash` from hash_password, made outside the lock).
        The link is used up. KeyError if it can't be used (unknown, used, expired, account removed)."""
        def change():
            u = self.setup_account(token)
            if not u:
                raise KeyError("setup")
            u["hash"] = pw_hash
            del u["setup"]
            return self.public(u)
        return self._commit(change)

    def set_password(self, name: str, pw_hash: str, old_hash: str):
        """An account owner's own new password. `old_hash`: the hash the old password was checked against
        just now; if it changed meanwhile (a reset, another change) nothing is saved (KeyError)."""
        def change():
            u = self._user(name)
            if not hmac.compare_digest(u["hash"], old_hash):
                raise KeyError(name)
            u["hash"] = pw_hash
            u.pop("setup", None)
        self._commit(change)

    def set_mags(self, name: str, mags: list[str] | None, trial: bool = False):
        """None (and not trial) = every issue. The admin's own change: an account that came with an invite
        code is no longer changed with its batch (`"by_hand"`, see set_invite_scope)."""
        def change():
            u = self._user(name)
            self._pin_shared(u)
            if u.get("invite"):
                u["by_hand"] = True
            self._scope(u, mags, trial)
        self._commit(change)

    @staticmethod
    def _pin_shared(u: dict):
        """An account from before the "shared" flag is shared by the old rule, which follows its scope: write
        down what it is now, so changing its scope doesn't quietly change that too."""
        if "shared" not in u and "created" not in u and u["role"] == "reader" and not u.get("invite"):
            u["shared"] = Auth.is_shared(u)

    def _user(self, name: str) -> dict:
        """An account that must exist; KeyError if another process removed it meanwhile."""
        if name not in self.users:
            raise KeyError(name)
        return self.users[name]

    def set_role(self, name: str, role: str):
        """An admin sees everything, so becoming one drops any issue limit."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")

        self._commit(lambda: self._new_role(self._user(name), role))

    @staticmethod
    def _new_role(u: dict, role: str):
        """Every role change, from the web or the CLI: an invite account is now changed by hand (no longer with
        its code's batch), and an admin keeps nothing of a reader's that could come back if made one again."""
        if u["role"] != role and u.get("invite"):
            u["by_hand"] = True
        u["role"] = role
        if role == "admin":
            u.pop("mags", None)
            u.pop("trial", None)
            u.pop("shared", None)

    @staticmethod
    def _scope(u: dict, mags: list[str] | None, trial: bool):
        u.pop("mags", None)
        u.pop("trial", None)
        if trial:
            u["trial"] = True
        elif mags is not None:
            u["mags"] = list(mags)

    @staticmethod
    def is_shared(u: dict) -> bool:
        """An account whose password is handed around (the public trial account): many strangers use it, so it
        keeps no reading place on the server, can't change its password, and isn't locked by wrong guesses.
        The admin says so (`"shared"`, set when making it or later); never an admin or someone's own sign-up.
        Accounts from before the flag (no `"shared"`, no `"created"`) keep the old rule: made by the admin
        and limited to some issues or the trial."""
        if u["role"] == "admin" or u.get("invite"):
            return False
        if "shared" in u:
            return bool(u["shared"])
        return "created" not in u and (u.get("mags") is not None or bool(u.get("trial")))

    @staticmethod
    def public(u: dict) -> dict:
        out = {"name": u["name"], "role": u["role"]}
        if u.get("mags") is not None:
            out["mags"] = list(u["mags"])
        if u.get("trial"):
            out["trial"] = True
        if u.get("invite"):  # signed up by themselves: one person's own account, whatever it may open
            out["own"] = True
        if Auth.is_shared(u):
            out["shared"] = True
        return out

    @staticmethod
    def admin_view(u: dict) -> dict:
        """An account as the admin's 用户 page lists it: never its hash or link token, only whether a
        password is set yet and until when its link works."""
        out = Auth.public(u)
        if u.get("invite"):
            out["invite"] = u["invite"]
            if u.get("by_hand"):
                out["by_hand"] = True  # no longer changed with its code's batch
        if u.get("created"):
            out["created"] = u["created"]
        if u["hash"].startswith(NO_PASSWORD):
            out["pending"] = True  # no password: waiting for the link (or its link ran out)
            if u.get("setup"):
                out["link_expires"] = u["setup"]["expires"]
        return out

    def remove_user(self, name: str) -> bool:
        def change():
            if name not in self.users:
                return False
            del self.users[name]
            for inv in self.invites.values():  # the record of who came in stays (and the slot stays taken),
                inv["used"] = [f"{u}（已删除）" if u == name else u for u in inv["used"]]  # marked: the name may come back
            if not self.users:  # no accounts: no guest mode and no open invites, so a new first account
                self.guest, self.guest_epoch = False, ""  # doesn't quietly reopen either
                for inv in self.invites.values():
                    inv["disabled"] = True
            return True
        return self._commit(change)

    def check_login(self, name: str, password: str) -> dict | None:
        u = self.users.get(name)
        ok = verify_password(password, u["hash"] if u else _dummy_hash())  # one scrypt either way
        return self.public(u) if ok and u else None

    def password_hash(self, name: str) -> str | None:
        """For set_password: the hash a password was just checked against."""
        u = self.users.get(name)
        return u["hash"] if u else None

    # sessions --------------------------------------------------------------
    @staticmethod
    def _ver(u: dict) -> str:
        """Changes whenever the password changes, so resetting a password logs out old sessions."""
        return hashlib.sha256(u["hash"].encode()).hexdigest()[:12]

    def _sign(self, payload: dict, days: int) -> str:
        body = _b64(json.dumps({**payload, "exp": int(time.time()) + days * 86400}).encode())
        return f"{body}.{_b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())}"

    def make_token(self, user: dict, days: int = SESSION_DAYS) -> str:
        u = self.users[user["name"]]
        return self._sign({"u": u["name"], "v": self._ver(u)}, days)

    @property
    def guest_open(self) -> bool:
        """Guests may come in: accounts exist, guest mode is on, and it was switched on properly (with an
        epoch; "guest": true typed into auth.json by hand without one stays closed)."""
        return self.enabled and self.guest and bool(self.guest_epoch)

    def set_guest(self, on: bool):
        """Switch guest mode. Each real switch starts a new epoch, so guest cookies from before stay dead
        (switching it by hand in auth.json doesn't: use this, i.e. the 用户 page or `maglens.users guest`)."""
        def change():
            if bool(on) != self.guest or not self.guest_epoch:
                self.guest_epoch = secrets.token_hex(8)
            self.guest = bool(on)
        self._commit(change)

    def _commit(self, change):
        """Apply `change()` and save, under the lock; if either fails, put everything back, so memory always
        matches auth.json. `change` may raise to refuse (nothing is saved then). auth.json is re-read first:
        another process (the CLI, or the server while the CLI waits at its password prompt) may have
        saved since we last looked, and saving our older copy would drop its accounts."""
        with self._lock:
            if not self.refresh():
                raise AuthFileError(f"{self.path} 读取失败，没有保存：先修好它")
            old = ({k: dict(v) for k, v in self.users.items()},
                   {k: {**v, "used": list(v["used"])} for k, v in self.invites.items()}, self.guest, self.guest_epoch)
            try:
                out = change()
                self.save()
                return out
            except Exception:
                self.users, self.invites, self.guest, self.guest_epoch = old
                raise

    # invites -------------------------------------------------------------

    def create_invite(self, max_uses: int, days: int, note: str = "", trial: bool = True, code: str = "") -> dict:
        """A new code. `trial`: who signs up with it is a trial reader (False: may open every issue).
        `code`: one the admin made up instead of a random one. Raises InviteError when that one cannot be
        used (the message is for the admin), KeyError when it is there already."""
        want = norm_code(code)
        if str(code).strip() and not INVITE_CODE.fullmatch(want):  # something was typed: never swapped for a random one
            raise InviteError(BAD_CODE)

        def change():
            code = want
            if code and self.find_invite(code):  # never overwrite an existing code's record, nor look like one
                raise KeyError(code)
            while not code or code in self.invites:
                code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_LEN))
            now = int(time.time())
            inv = {"code": code, "note": note.strip()[:INVITE_NOTE], "max": int(max_uses), "used": [],
                   "expires": now + int(days) * 86400, "disabled": False, "created": now, "trial": bool(trial)}
            self.invites[code] = inv
            return dict(inv)
        return self._commit(change)

    def set_invite_disabled(self, code: str, disabled: bool) -> bool:
        """False if there is no such code (any more)."""
        def change():
            inv = self.find_invite(code)
            if not inv:
                return False
            inv["disabled"] = bool(disabled)
            return True
        return self._commit(change)

    def set_invite_scope(self, code: str, trial: bool) -> tuple[list[str], list[str]] | None:
        """What a code gives, from now on and to everyone who signed up with it (readers only). An account the
        admin changed by hand since (its scope or role: `"by_hand"`) is left as it is, as is one that doesn't
        have what the code gave. Returns (changed, left as they were), or None if there is no such code."""
        def change():
            inv = self.find_invite(code)
            if not inv:
                return None
            was = inv.get("trial", True)
            came = sorted(n for n, u in self.users.items() if u.get("invite") == inv["code"] and u["role"] == "reader")
            if bool(trial) == was:  # gives that already (a second tab, a double click): nothing to change
                return [], came
            names = [n for n in came if not self.users[n].get("by_hand")
                     and bool(self.users[n].get("trial")) == was and self.users[n].get("mags") is None]
            inv["trial"] = bool(trial)
            for n in names:
                self._scope(self.users[n], None, bool(trial))
            return names, [n for n in came if n not in names]
        return self._commit(change)

    def find_invite(self, code: str) -> dict | None:
        """The invite a typed-in code means: that very code, or one that reads the same (code_key)."""
        want = norm_code(code)
        if want in self.invites:
            return self.invites[want]
        key = code_key(want)
        return next((inv for c, inv in self.invites.items() if code_key(c) == key), None) if want else None

    @staticmethod
    def invite_open(inv: dict, now: float | None = None) -> bool:
        return Auth.invite_state(inv, now) == "可用"

    @staticmethod
    def invite_state(inv: dict, now: float | None = None) -> str:
        now = now if now is not None else time.time()
        return ("已停用" if inv["disabled"] else "已用完" if len(inv["used"]) >= inv["max"]
                else "已过期" if now >= inv["expires"] else "可用")

    def check_signup(self, code: str, name: str) -> dict:
        """Would this sign-up work right now? Raises InviteError. Cheap: run it before hashing a password."""
        if not name_ok(name):
            raise InviteError(BAD_NAME)
        with self._lock:
            inv = self.find_invite(code)
            if not inv or not self.invite_open(inv):
                raise InviteError("邀请码不对，或者已经用完 / 过期了")
            key = name_key(name)
            if any(name_key(u) == key for u in self.users):  # also 'Boss' / 'ｂｏｓｓ' next to 'boss'
                raise InviteError("这个用户名已经有人用了，换一个吧")
            if any(u.endswith("（已删除）") and name_key(u[:-len("（已删除）")]) == key for u in inv["used"]):
                raise InviteError("这个邀请码不能再用这个名字注册")  # removed by the admin: not back in the same way
            return inv

    def redeem(self, code: str, name: str, password: str | None = None, pw_hash: str | None = None) -> dict:
        """Sign up with an invite: a reader with trial rights, or with every issue open when the code was
        made that way. Raises InviteError (message for the person).
        Pass `pw_hash` (from hash_password, done outside any lock) to keep the slow part out of the caller's lock."""
        if pw_hash is None:
            if why := weak_password(password or "", name):  # same rule as the API, for any caller
                raise InviteError(why)
            self.check_signup(code, name)  # wrong codes and taken names never cost a password hash
            pw_hash = hash_password(password)

        def change():
            inv = self.check_signup(code, name)  # again: things may have changed while hashing
            self.users[name] = {"name": name, "hash": pw_hash, "role": "reader", "invite": inv["code"],
                                "created": int(time.time())}
            if inv.get("trial", True):  # anything but a plain false stays a trial
                self.users[name]["trial"] = True
            inv["used"].append(name)
            return self.public(self.users[name])
        return self._commit(change)

    def make_guest_token(self, days: int = SESSION_DAYS) -> str:
        return self._sign({"g": secrets.token_hex(6), "e": self.guest_epoch}, days)

    @staticmethod
    def guest_user(gid: str) -> dict:
        return {"name": GUEST_PREFIX + gid, "role": "reader", "trial": True, "guest": True}

    @staticmethod
    def is_guest_token(token: str | None) -> bool:
        """Is this cookie, valid or not, a guest's? Only for routing (an expired account session goes to the
        login page, an expired guest gets a new guest session); never for granting anything."""
        try:
            return "g" in json.loads(_unb64(token.rsplit(".", 1)[0]))
        except Exception:  # noqa: BLE001 - anything unreadable is simply not a guest's
            return False

    def _verify(self, token: str | None) -> dict | None:
        """The payload of a token we signed (expiry not checked here), or None."""
        if not token or not isinstance(token, str) or "." not in token or not self.secret:
            return None
        body, sig = token.rsplit(".", 1)
        want = _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return None
        try:
            data = json.loads(_unb64(body))
        except ValueError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("exp", 0), (int, float)):
            return None
        return data

    def _known_tag(self, u: dict) -> str:
        """Tied to the password (like sessions): a reset or a change forgets every browser that knew the old one."""
        return _b64(hmac.new(self.secret, f"known:{u['name']}:{self._ver(u)}".encode(), hashlib.sha256).digest()[:12])

    def known_here(self, token: str | None, name: str) -> bool:
        """Has `name` logged in, with its current password, on the browser that sent this KNOWN_COOKIE?"""
        u, data = self.users.get(name), self._verify(token)
        tags = data.get("k") if data and data.get("exp", 0) >= time.time() else None
        return bool(u) and isinstance(tags, list) and self._known_tag(u) in tags

    def make_known(self, token: str | None, name: str) -> str:
        """KNOWN_COOKIE with `name` added (the most recent KNOWN_MAX accounts). Only tags: whoever reads the
        cookie can't tell which accounts they are. Never a session: it has no "u" or "g"."""
        data = self._verify(token)
        fresh = data and isinstance(data.get("k"), list) and data.get("exp", 0) >= time.time()
        old = [t for t in data["k"] if isinstance(t, str)] if fresh else []
        u = self.users.get(name)
        if not u:  # removed meanwhile (another process): nothing to remember
            return token or ""
        tag = self._known_tag(u)
        return self._sign({"k": ([t for t in old if t != tag] + [tag])[-KNOWN_MAX:]}, KNOWN_DAYS)

    def read_token(self, token: str | None) -> dict | None:
        """Valid, unexpired token for a user that still exists -> {name, role[, mags]} (read fresh)."""
        data = self._verify(token)
        if data is None:
            return None
        if "g" in data:  # a guest session: valid while guest mode is on, and since it was last switched on
            gid = data["g"]
            ok = (self.guest_open and data.get("e") == self.guest_epoch and isinstance(gid, str) and len(gid) == 12
                  and data.get("exp", 0) >= time.time())
            return self.guest_user(gid) if ok else None
        u = self.users.get(data.get("u"))
        if not u or data.get("exp", 0) < time.time() or data.get("v") != self._ver(u):
            return None
        return self.public(u)
