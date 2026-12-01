"""What the bridge keeps on disk: run records, run tokens, its one setting, counts and audit.

Layout (every directory mode 0700, every file mode 0600, written atomically):

- ``<state>/runs/<run_id>.json``: one record per run the bridge submitted: the
  run's owner (the chat identity that may answer it), its conversation, the
  last run event handled, and what was posted;
- ``<tokens>/<run_id>``: the run's token, kept the way the culture-agents CLI
  keeps it (by default in the same directory, so ``agents runs answer`` works
  for the same user while the bridge is stopped). Never logged or posted;
- ``<state>/settings.json``: ``pass_replies``, the off switch (default on);
- ``<state>/counts.json`` and ``<state>/audit.jsonl``: each reply not passed on,
  counted by reason and written as one audit line;
- ``<state>/chat.json``: the last chat log position the bridge handled;
- ``<state>/run.lock``: held (``flock``) by the one ``bridge run`` serving this state.

Reads create nothing and change no mode (``bridge status`` is read-only). A write
creates a missing directory with mode 0700 and never changes the mode of one that
exists. A write goes to a temporary file that is renamed into place, and removed
when the write fails.

Both default directories are under the user's state directory
(``$XDG_STATE_HOME``, else ``~/.local/state``), never under ``/tmp``.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from culture_chat.paths import state_dir as chat_state_dir

RUN_ID = re.compile(
    r"^[a-z0-9]{1,32}-[a-z0-9_]+(-[a-z0-9_]+)*\.run\.[0-9A-HJKMNP-TV-Z]{26}\Z", re.ASCII
)
TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}\Z", re.ASCII)


_SETTINGS = "settings.json"


class StoreError(ValueError):
    """A path or a value the bridge refuses to keep."""


class StoreLocked(OSError):
    """Another ``culture-chat bridge run`` serves this state directory."""


def default_state_dir(env: Mapping[str, str] | None = None) -> Path:
    return chat_state_dir(env) / "bridge"


def default_token_dir(env: Mapping[str, str] | None = None) -> Path:
    """The culture-agents CLI's token directory (its ``_tokens.token_dir``)."""
    e = os.environ if env is None else env
    if e.get("CULTURE_CHAT_BRIDGE_TOKEN_DIR"):
        return Path(e["CULTURE_CHAT_BRIDGE_TOKEN_DIR"])
    state = e.get("XDG_STATE_HOME", "")
    if not state.startswith("/"):
        state = os.path.join(e.get("HOME") or os.path.expanduser("~"), ".local", "state")
    return Path(state) / "culture-agents" / "tokens"


def _private_dir(path: Path) -> Path:
    """``path``, created 0700 when missing; the mode of an existing directory is left alone."""
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path, 0o700)  # mkdir's mode is narrowed by the umask, never widened
    return path


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class BridgeStore:
    def __init__(self, state: str | Path | None = None, tokens: str | Path | None = None):
        self.root = Path(state) if state else default_state_dir()
        self.tokens = Path(tokens) if tokens else default_token_dir()

    def _dir(self, *parts: str) -> Path:
        """A directory to write into (created 0700 when missing)."""
        return _private_dir(self.root.joinpath(*parts))

    def _at(self, *parts: str) -> Path:
        """A path to read; nothing is created."""
        return self.root.joinpath(*parts)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Hold ``<state>/run.lock`` while serving; :class:`StoreLocked` when another holds it."""
        path = self._dir() / "run.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreLocked(
                    f"another culture-chat bridge run serves {self.root} (it holds {path})"
                ) from None
            yield
        finally:
            os.close(fd)  # closing the descriptor releases the lock

    # -- tokens -----------------------------------------------------------------

    def _token_path(self, run_id: str, *, create: bool = False) -> Path:
        if not RUN_ID.fullmatch(run_id):
            raise StoreError("not a run id")
        return (_private_dir(self.tokens) if create else self.tokens) / run_id

    def save_token(self, run_id: str, token: str) -> None:
        if not TOKEN.fullmatch(token):
            raise StoreError("not a run token")
        _write(self._token_path(run_id, create=True), token)

    def token(self, run_id: str) -> str | None:
        try:
            found = self._token_path(run_id).read_text(encoding="ascii").strip()
        except (OSError, ValueError):  # StoreError is a ValueError
            return None
        return found if TOKEN.fullmatch(found) else None

    def forget_token(self, run_id: str) -> None:
        try:
            self._token_path(run_id).unlink()
        except (OSError, StoreError):
            pass

    # -- run records ------------------------------------------------------------

    def save_record(self, record: dict[str, Any]) -> None:
        run_id = record["run_id"]
        if not RUN_ID.fullmatch(run_id):
            raise StoreError("not a run id")
        _write(self._dir("runs") / f"{run_id}.json", json.dumps(record, sort_keys=True))

    def record(self, run_id: str) -> dict[str, Any] | None:
        if not RUN_ID.fullmatch(run_id):
            return None
        return _read_json(self._at("runs", f"{run_id}.json"), None)

    def records(self) -> Iterator[dict[str, Any]]:
        for path in sorted(self._at("runs").glob("*.json")):
            found = _read_json(path, None)
            if isinstance(found, dict) and found.get("run_id") == path.stem:
                yield found

    # -- the off switch -----------------------------------------------------------

    def pass_replies(self) -> bool:
        """Read at every reply, so switching it off takes effect without a restart."""
        return _read_json(self._at(_SETTINGS), {}).get("pass_replies", True) is not False

    def set_pass_replies(self, on: bool) -> None:
        settings = _read_json(self._at(_SETTINGS), {})
        settings["pass_replies"] = bool(on)
        _write(self._dir() / _SETTINGS, json.dumps(settings, sort_keys=True))

    # -- counts and audit ---------------------------------------------------------

    def not_passed(self, reason: str, **fields: Any) -> dict[str, Any]:
        """Count one reply not passed on and write its audit line; returns the line."""
        return self.audit("reply_not_passed", reason, count=True, **fields)

    def audit(self, what: str, reason: str, *, count: bool = False, **fields: Any) -> dict:
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "what": what}
        line.update(reason=reason, **fields)
        if count:
            counts = self.counts()
            counts[reason] = counts.get(reason, 0) + 1
            _write(self._dir() / "counts.json", json.dumps(counts, sort_keys=True))
        fd = os.open(self._dir() / "audit.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True, ensure_ascii=False) + "\n")
        return line

    def counts(self) -> dict[str, int]:
        found = _read_json(self._at("counts.json"), {})
        return {k: v for k, v in found.items() if isinstance(v, int)}

    def audit_lines(self) -> list[dict[str, Any]]:
        try:
            text = self._at("audit.jsonl").read_text(encoding="utf-8")
        except OSError:
            return []
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    # -- the chat cursor ----------------------------------------------------------

    def chat_position(self) -> int:
        found = _read_json(self._at("chat.json"), {}).get("position", 0)
        return found if isinstance(found, int) and found >= 0 else 0

    def set_chat_position(self, position: int) -> None:
        _write(self._dir() / "chat.json", json.dumps({"position": position}))
