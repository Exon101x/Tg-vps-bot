"""Bot state that used to live in plain dicts and died on every restart.

Five machines held their working set only in RAM: confirmations, pending
passwords, /multi collections, /ask pickers, terminal mode. A deploy or crash
mid-flow lost them; worse, the flow silently continued as if nothing happened
(a /term user's next message ran as a shell command after a restart). Each
machine now keeps its data in one named kv blob that is written through to the
database and re-hydrated on boot, so the bot resumes instead of forgetting.

Values must be plain JSON (no message objects, no closures) and every entry
carries its own expiry; sweep() drops what is stale, so the blob cannot grow
without bound. Everything is encrypted at rest by store's Fernet key, so a
password waiting for its server is never plaintext in the database.
"""
import asyncio
import json
import logging
import time

import store

log = logging.getLogger("persist")

DEBOUNCE = 3.0  # s between blob writes; flush() forces one for shutdown / tests


def _now():
    return time.time()


class State:
    """One named JSON document, persisted to the kv table behind a debounce.

    A plain dict subclass would invite storing live objects; the deliberate
    friction of .get()/.pop()/.__setitem__() only, plus a serialisation check
    on every write, keeps the blob reloadable forever.
    """

    def __init__(self, name, ttl=None, preload=True):
        self.name, self.ttl = name, ttl
        self._data, self._dirty, self._last = {}, False, 0.0
        self._pending = None  # the armed trailing flush (see _schedule)
        if preload:
            self.load()

    # ---- lifecycle
    def load(self):
        """Hydrate from the database (encrypted kv blob). A corrupt blob is logged and
        dropped, never fatal: the bot starts with empty state rather than not at all."""
        try:
            raw = store.load_blob(self.name)
            self._data = json.loads(raw) if raw else {}
        except Exception as e:
            log.warning("state %s unreadable (%s); starting empty", self.name, e)
            self._data = {}
        if self._pending is not None:
            self._pending.cancel()  # the data it would have written is gone
            self._pending = None
        self._dirty, self._last = False, 0.0

    def flush(self, force=False):
        """Write the blob back if dirty. Debounced: a busy /multi session edits its
        entry on every part, and one write per DEBOUNCE seconds is plenty. A write that
        lands inside the window arms a trailing flush instead of being dropped: the old
        version waited for a later write that might never come, so the last edit (a
        password, a /multi collection) was lost on a crash before the next one."""
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None
        if not self._dirty:
            return
        wait = DEBOUNCE - (_now() - self._last)
        if not force and wait > 0:
            self._schedule(wait)
            return
        try:
            store.save_blob(self.name, json.dumps(self._data).encode())  # fails here, not in the database
            self._dirty, self._last = False, _now()
        except Exception as e:
            log.error("state %s not saved (%s)", self.name, e)

    def _schedule(self, delay):
        """Arm the trailing write. On the bot's event loop a timer does it; where there is no
        running loop (tests, plain worker threads) write through at once rather than lose it."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.flush(force=True)
            return
        self._pending = loop.call_later(delay, self._trailing)

    def _trailing(self):
        self._pending = None
        self.flush(force=True)

    def touch(self):
        """Mark dirty after mutating a nested structure in place (State cannot see that)."""
        self._dirty = True
        self.flush()

    # ---- housekeeping
    def sweep(self, now=None):
        """Drop entries whose own 'ts' (or the entry itself, for bare timestamps like TERM)
        is older than ttl; called from the monitor loop so the blob shrinks as flows expire
        even if the user never returns."""
        if not self.ttl:
            return
        now = now or _now()
        stale = []
        for k, v in self._data.items():
            ts = v.get("ts", now) if isinstance(v, dict) else v if isinstance(v, (int, float)) else now
            if now - ts > self.ttl:
                stale.append(k)
        for k in stale:
            del self._data[k]
            self._dirty = True
        if stale:
            self.flush(force=True)

    # ---- dict-like access (the only surface the bot is allowed to use)
    def get(self, key, default=None):
        return self._data.get(self._k(key), default)

    def __contains__(self, key):
        return self._k(key) in self._data

    def __getitem__(self, key):
        return self._data[self._k(key)]

    def __setitem__(self, key, value):
        self._data[self._k(key)] = value
        self._dirty = True
        self.flush()

    def __delitem__(self, key):
        k = self._k(key)
        if k in self._data:
            del self._data[k]
            self._dirty = True
            self.flush()

    def pop(self, key, default=None):
        k = self._k(key)
        if k in self._data:
            self._dirty = True
            v = self._data.pop(k)
            self.flush()
            return v
        return default

    def setdefault(self, key, default):
        k = self._k(key)
        if k not in self._data:
            self._data[k] = default
            self._dirty = True
            self.flush()
        return self._data[k]

    def items(self):
        return self._data.items()

    def keys(self):
        return self._data.keys()

    def __len__(self):
        return len(self._data)

    def __iter__(self):
        return iter(self._data)

    @staticmethod
    def _k(key):
        """JSON turns int keys into strings on reload; writing them as strings from the start
        keeps an in-session State and a reloaded one answering the same lookups."""
        return key if isinstance(key, str) else str(key)


def sweep_all(states):
    """One sweep over many States (the monitor loop calls it once per cycle)."""
    for s in states:
        try:
            s.sweep()
        except Exception:
            log.exception("sweeping %s failed", s.name)
