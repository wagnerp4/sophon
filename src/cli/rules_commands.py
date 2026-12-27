"""`/rules`: inject the current repo's AGENTS.md into chat, gated by an explicit trust list.

sophon-004. The loader lives in processing.text.context.rules; this module owns the
session wiring, the trust file (~/.sophon/trusted-rules.txt) and the slash command.
"""

from __future__ import annotations

import os
import secrets
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from processing.text.context.rules import (
    RulesBlock,
    RulesLoader,
    repo_root,
    rules_cap_from_env,
)

TRUST_CODE_TTL_S = 600.0
_MAX_TRUST_FILE_BYTES = 1_048_576
_SHOW_FOOTER = (
    "(at call time the token-budget line and any editor context are appended to the "
    "first system message)"
)


# Where the user cannot type slash commands.
UNTRUSTED_NOTE = (
    "This project has an AGENTS.md that Sophon does not follow yet, because you have not trusted it."
)


def _emit(msg: str) -> None:
    from cli.chat import _emit as emit  # looked up at call time so tests can patch it

    emit(msg)


def _shown(path: Path | str) -> str:
    from cli.host.launch import escape_controls

    return escape_controls(str(path))


def _key(root: Path) -> str:
    try:
        resolved = root.resolve()
    except (OSError, RuntimeError):
        resolved = root.absolute()
    return os.path.normcase(str(resolved))


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _trust_path() -> Path:
    from harness.policy import trusted_rules_path

    return trusted_rules_path()


def read_trusted_roots() -> set[str]:
    """Normalised trusted roots; a missing, unreadable or malformed file means none."""
    path = _trust_path()
    try:
        with open(path, "rb") as handle:
            data = handle.read(_MAX_TRUST_FILE_BYTES + 1)
    except OSError:
        return set()
    if len(data) > _MAX_TRUST_FILE_BYTES:
        return set()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return set()
    entries = set()
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            entries.add(os.path.normcase(line))
    return entries


def is_trusted(root: Path) -> bool:
    """Exact (normalised, resolved) match against the trust file; never a prefix match."""
    return _key(root) in read_trusted_roots()


def project_skills_trusted(root: Path | str) -> bool:
    """Project-local skills (.sophon, .cursor, .claude) load under the same trust as AGENTS.md."""
    return is_trusted(repo_root(Path(root)))


def _write_trusted_roots(*, add: str | None = None, remove: str | None = None) -> str:
    """Re-read, apply add/remove, then atomically rewrite. Returns "" or an error message."""
    path = _trust_path()
    # Re-read right before writing so a concurrent trust/untrust is less likely to be lost.
    entries = read_trusted_roots()
    if add is not None:
        entries.add(add)
    if remove is not None:
        entries.discard(remove)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=path.parent, prefix=".trusted-rules.", suffix=".tmp"
        )
    except OSError as exc:
        return f"could not write {_shown(path)}: {exc.strerror or exc}"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(
                "# sophon: repos whose AGENTS.md may be injected (one path per line)\n"
            )
            for entry in sorted(entries):
                handle.write(entry + "\n")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # temp file already gone; report the original error
        return f"could not write {_shown(path)}: {exc.strerror or exc}"
    return ""


def _start_dir(state: Any) -> Path:
    workspace = getattr(state, "editor_workspace", None)
    if workspace:
        return Path(workspace)
    opened = getattr(state, "opened_root", None)
    if opened:
        return Path(opened)
    from cli.host.launch import launch_dir

    return launch_dir()


def _loader(state: Any) -> RulesLoader:
    loader = getattr(state, "rules_loader", None)
    if not isinstance(loader, RulesLoader):
        loader = RulesLoader(rules_cap_from_env())
        state.rules_loader = loader
    return loader


def _build(state: Any, trusts: Callable[[Path], bool] | None = None) -> RulesBlock:
    open_path = getattr(state, "editor_open_path", None)
    if trusts is not None:
        return _loader(state).build(_start_dir(state), open_path, trusts)
    block = _loader(state).build(_start_dir(state), open_path, is_trusted)
    state.last_rules = block
    return block


def rules_block(state: Any, *, as_trusted: bool = False) -> RulesBlock:
    """The rules of the project the session works in, as they are now, followed or not. as_trusted:
    what the model would get if they were followed; it changes nothing."""
    return _build(state, (lambda _root: True) if as_trusted else None)


def set_root_trust(root: Path, trusted: bool) -> str:
    """Trust a repo's AGENTS.md, or stop to. Only for a person's own answer. "" or an error."""
    if trusted and _has_control_chars(str(root)):
        return "a path with control characters cannot be trusted"
    key = _key(root)
    if trusted and (key.strip() != key or key.splitlines() != [key]):
        return (
            "a folder with such a name cannot be kept in the list of trusted projects"
        )
    return (
        _write_trusted_roots(add=key) if trusted else _write_trusted_roots(remove=key)
    )


def _untrusted_note() -> str:
    from cli.session_io import active_io

    if active_io().takes_commands:
        return "rules: this repo has an AGENTS.md that is not trusted. /rules shows it; /rules trust loads it."
    return UNTRUSTED_NOTE


def build_rules_block(state: Any) -> str | None:
    """The rules text to inject this turn, or None (off, untrusted, or nothing found)."""
    if not getattr(state, "rules_enabled", False):
        return None
    block = _build(state)
    if not block.trusted and block.files:
        notified = getattr(state, "rules_notified", None)
        if notified is None:
            notified = set()
            state.rules_notified = notified
        key = _key(block.root)
        if key not in notified:
            notified.add(key)
            # No path here: this fires unprompted, so keep repo-controlled text out of it.
            _emit(_untrusted_note())
    return block.text or None


def _status_lines(state: Any, block: RulesBlock) -> list[str]:
    enabled = bool(getattr(state, "rules_enabled", False))
    lines = [
        f"rules: {'on' if enabled else 'off'}  root: {_shown(block.root)}",
        f"trusted: {'yes' if block.trusted else 'no'}  cap: {block.cap} chars  "
        + f"injected: {len(block.text)} chars",
    ]
    if not block.files and not block.skipped:
        lines.append("files: none (no AGENTS.md in this repo)")
    for item in block.files:
        note = f" ({item.note})" if item.note else ""
        lines.append(f"  file: {_shown(item.path)}  {len(item.text)} chars{note}")
    for path, reason in block.skipped:
        lines.append(f"  skipped: {_shown(path)}  ({reason})")
    if block.omitted:
        lines.append(
            "omitted for budget: " + ", ".join(_shown(t) for t in block.omitted)
        )
    if block.cap_too_small:
        lines.append(f"cap too small: {block.cap} chars cannot hold even the headers")
    if not block.trusted and block.files:
        lines.append("not injected: run /rules trust to load this repo's rules")
    return lines


def _request_trust(state: Any, root: Path) -> None:
    if _has_control_chars(str(root)):
        _emit("rules: refusing to trust a path with control characters")
        return
    codes = getattr(state, "rules_trust_codes", None)
    if codes is None:
        codes = {}
        state.rules_trust_codes = codes
    key = _key(root)
    previous = codes.get(key, ("", 0.0))[0]
    code = previous
    while code == previous:
        code = f"{secrets.randbelow(10**6):06d}"
    codes[key] = (code, time.monotonic() + TRUST_CODE_TTL_S)
    _emit(f"Trust rules from {_shown(root)}? Type: /rules trust {code}")


def _confirm_trust(state: Any, root: Path, code: str) -> None:
    codes = getattr(state, "rules_trust_codes", None) or {}
    key = _key(root)
    pending = codes.pop(key, None)  # any attempt uses up the pending code
    if pending is None or time.monotonic() > pending[1] or code != pending[0]:
        _emit(
            "rules: no matching trust request (codes are single-use and expire after 10 min)"
        )
        return
    error = _write_trusted_roots(add=key)
    if error:
        _emit(f"rules: {error}")
        return
    _emit(
        f"rules: trusted {_shown(root)}; its AGENTS.md is injected from the next turn"
    )


def handle_rules(state: Any, arg: str) -> bool:
    """/rules [show|on|off|trust [code]|untrust]."""
    parts = (arg or "").split()
    sub = parts[0].lower() if parts else ""
    if sub in ("on", "off"):
        state.rules_enabled = sub == "on"
        _emit(f"rules: {sub}")
        return False
    block = _build(state)
    if sub == "":
        for line in _status_lines(state, block):
            _emit(line)
        return False
    if sub == "show":
        from cli.key_prompt import redact_secrets

        if not block.text:
            _emit("rules: nothing injected (off, untrusted, or no AGENTS.md)")
            return False
        _emit(redact_secrets(block.text))
        _emit(_SHOW_FOOTER)
        return False
    if sub == "trust":
        if len(parts) == 1:
            _request_trust(state, block.root)
        else:
            _confirm_trust(state, block.root, parts[1])
        return False
    if sub == "untrust":
        key = _key(block.root)
        if key not in read_trusted_roots():
            _emit("rules: this repo was not trusted")
            return False
        error = _write_trusted_roots(remove=key)
        _emit(f"rules: {error}" if error else f"rules: untrusted {_shown(block.root)}")
        return False
    _emit("usage: /rules [show | on | off | trust [code] | untrust]")
    return False
