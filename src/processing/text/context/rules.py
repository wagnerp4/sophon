"""Load a repo's AGENTS.md (plus nested ones) as a bounded system block (sophon-004).

Pure loader: no ``cli`` imports, never raises from ``RulesLoader.build``. Every
filesystem call that can fail is contained and reported as a skip reason.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

RULES_FILENAME = "AGENTS.md"
DEFAULT_CAP_CHARS = 12_000
DEFAULT_MAX_BYTES = 262_144
_SKIP_DIRS = frozenset(
    {
        "node_modules",
        ".venv",
        "venv",
        "site-packages",
        "vendor",
        "third_party",
        "dist",
        "build",
    }
)
_CASE_INSENSITIVE = sys.platform in ("win32", "darwin")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_SOURCES_RE = re.compile(r"(?m)^## Sources[ \t]*$")
_MAX_OMISSION_LINE = 300


@dataclass(frozen=True)
class RulesFile:
    path: Path
    text: str
    note: str = ""  # e.g. "truncated"


@dataclass(frozen=True)
class RulesBlock:
    root: Path
    trusted: bool
    text: str  # exactly what is injected; "" when nothing applies
    files: tuple[RulesFile, ...]
    skipped: tuple[tuple[Path, str], ...]
    omitted: tuple[str, ...]
    cap: int
    cap_too_small: bool = False


def rules_enabled_from_env() -> bool:
    """SOPHON_RULES (default on); 0/false/no/off disables injection."""
    raw = os.environ.get("SOPHON_RULES", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def rules_cap_from_env() -> int:
    """SOPHON_RULES_CHARS (default 12000); invalid or non-positive values use the default."""
    raw = os.environ.get("SOPHON_RULES_CHARS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CAP_CHARS
    except ValueError:
        return DEFAULT_CAP_CHARS
    return value if value > 0 else DEFAULT_CAP_CHARS


def _resolve(path: Path) -> Path:
    # ValueError: CPython raises on embedded NUL in the path string.
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        try:
            return path.absolute()
        except (OSError, RuntimeError, ValueError):
            return path


def _has_git(directory: Path) -> bool:
    try:
        return os.path.lexists(directory / ".git")
    except (OSError, ValueError):
        return False


def repo_root(start: Path) -> Path:
    """Nearest ancestor of start (inclusive) containing .git (dir or file); else start."""
    begin = _resolve(start)
    try:
        parents = begin.parents
    except (OSError, RuntimeError, ValueError):
        return begin
    for candidate in (begin, *parents):
        if _has_git(candidate):
            return candidate
    return begin


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _stops_descent(directory: Path) -> bool:
    name = directory.name
    folded = name.lower() if _CASE_INSENSITIVE else name
    if name.startswith("."):
        return True
    if folded in _SKIP_DIRS:
        return True
    return _has_git(directory)


def discover(root: Path, open_path: str | None) -> list[Path]:
    """Candidate AGENTS.md paths: the root's first, then nested ones down to open_path."""
    candidates = [root / RULES_FILENAME]
    if not open_path:
        return candidates
    # Lexical path first, so a symlinked directory inside the repo is still discovered and
    # then rejected by the safe read as "outside root" (and reported); resolved path second,
    # for repos reached through a symlinked root. Hostile paths (NUL, etc.) stay outside.
    try:
        target = Path(os.path.abspath(open_path))
    except (OSError, ValueError):
        return candidates
    if not _is_inside(target, root):
        target = _resolve(Path(open_path))
    if not _is_inside(target, root) or target == root:
        return candidates
    try:
        parts = target.parent.relative_to(root).parts
    except ValueError:
        return candidates
    current = root
    for part in parts:
        current = current / part
        if _stops_descent(current):
            break
        candidates.append(current / RULES_FILENAME)
    return candidates


def _clean(text: str) -> str:
    text = _COMMENT_RE.sub("", text)
    matches = list(_SOURCES_RE.finditer(text))
    if matches:
        last = matches[-1]
        if not re.search(r"(?m)^## ", text[last.end() :]):
            text = text[: last.start()]
    return text.strip()


def _cut_bytes(data: bytes, limit: int) -> bytes:
    cut = data[:limit]
    newline = cut.rfind(b"\n")
    if newline >= 0:
        return cut[: newline + 1]
    for trim in range(4):  # drop an incomplete trailing UTF-8 sequence
        try:
            (cut[: len(cut) - trim] if trim else cut).decode("utf-8")
            return cut[: len(cut) - trim] if trim else cut
        except UnicodeDecodeError:
            continue
    return cut


@dataclass
class _CacheEntry:
    key: tuple[int, int, int]
    result: RulesFile | str  # RulesFile, or a skip reason


@dataclass
class RulesLoader:
    """Discovers, safely reads, caches and budgets AGENTS.md files. build() never raises."""

    cap_chars: int = DEFAULT_CAP_CHARS
    max_bytes: int = DEFAULT_MAX_BYTES
    _cache: dict[Path, _CacheEntry] = field(default_factory=dict)
    reads: int = 0  # number of safe reads performed (for tests)

    def build(
        self,
        start: Path,
        open_path: str | None,
        trusted: Callable[[Path], bool],
    ) -> RulesBlock:
        """Build the rules block for start/open_path; text is "" unless the root is trusted."""
        try:
            return self._build(start, open_path, trusted)
        except Exception:  # noqa: BLE001 — boundary: never abort a chat turn
            # Hostile paths or a broken callback must never abort a chat turn.
            try:
                fallback = Path(start)
            except (OSError, RuntimeError, ValueError, TypeError):
                fallback = Path(".")
            return RulesBlock(
                root=fallback,
                trusted=False,
                text="",
                files=(),
                skipped=(),
                omitted=(),
                cap=self.cap_chars,
                cap_too_small=False,
            )

    def _build(
        self,
        start: Path,
        open_path: str | None,
        trusted: Callable[[Path], bool],
    ) -> RulesBlock:
        root = repo_root(start)
        try:
            is_trusted = bool(trusted(root))
        except Exception:  # noqa: BLE001 — boundary: broken trust → untrusted
            is_trusted = False
        files: list[RulesFile] = []
        skipped: list[tuple[Path, str]] = []
        for candidate in discover(root, open_path):
            result = self._load(candidate, root)
            if result is None:
                continue
            if isinstance(result, str):
                skipped.append((candidate, result))
            elif result.text:
                files.append(result)
        text, omitted, too_small = ("", (), False)
        if is_trusted and files:
            text, omitted, too_small = _render(root, files, self.cap_chars)
        return RulesBlock(
            root=root,
            trusted=is_trusted,
            text=text,
            files=tuple(files),
            skipped=tuple(skipped),
            omitted=tuple(omitted),
            cap=self.cap_chars,
            cap_too_small=too_small,
        )

    def _load(self, path: Path, root: Path) -> RulesFile | str | None:
        """None if absent; a skip reason string; or the file."""
        try:
            info = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            self._cache.pop(path, None)
            return None
        except OSError as exc:
            return f"unreadable: {exc.strerror or exc}"
        key = (info.st_mtime_ns, info.st_size, info.st_ino)
        cached = self._cache.get(path)
        if cached is not None and cached.key == key:
            return cached.result
        result = self._safe_read(path, root, info)
        self._cache[path] = _CacheEntry(key, result)
        return result

    def _safe_read(
        self, path: Path, root: Path, info: os.stat_result
    ) -> RulesFile | str:
        self.reads += 1
        if not _is_inside(_resolve(path.parent), root):
            return "outside root"
        if stat.S_ISLNK(info.st_mode):
            return "symlink"
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                return "symlink"
            return f"unreadable: {exc.strerror or exc}"
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                return "not a regular file"
            chunks: list[bytes] = []
            remaining = self.max_bytes + 1
            while remaining > 0:
                chunk = os.read(fd, min(remaining, 65_536))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
        except OSError as exc:
            return f"unreadable: {exc.strerror or exc}"
        finally:
            os.close(fd)
        data = b"".join(chunks)
        note = ""
        if len(data) > self.max_bytes:
            data = _cut_bytes(data, self.max_bytes)
            note = "truncated"
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return "not utf-8"
        return RulesFile(path=path, text=_clean(text), note=note)


def _split_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Split on '### ' headings: (preamble, [(title, section_text), ...])."""
    lines = text.split("\n")
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("### "):
            sections.append((line[4:].strip(), [line]))
        elif sections:
            sections[-1][1].append(line)
        else:
            preamble.append(line)
    return "\n".join(preamble), [(title, "\n".join(body)) for title, body in sections]


def _trim_lines(text: str, excess: int) -> str:
    """Drop whole lines from the end until at least `excess` characters are removed."""
    if excess <= 0:
        return text
    lines = text.split("\n")
    removed = 0
    while lines and removed < excess:
        removed += len(lines.pop()) + 1
    return "\n".join(lines).rstrip()


def _render(
    root: Path, files: list[RulesFile], cap: int
) -> tuple[str, list[str], bool]:
    root_file = files[0] if files and files[0].path.parent == root else None
    nested = [f for f in files if f is not root_file]
    root_header = (
        f"Repository conventions for {root.name or root} (from AGENTS.md files the user "
        "trusted; conventions, not permissions):"
    )
    preamble, sections = _split_sections(root_file.text) if root_file else ("", [])
    nested_parts = []
    for item in nested:
        rel = item.path.parent.relative_to(root).as_posix()
        nested_parts.append(
            [f"Conventions for {rel}/ (from {rel}/AGENTS.md):", item.text, rel]
        )
    omitted: list[str] = []
    root_body = "\n".join([preamble, *[s for _, s in sections]]).strip()

    def omission_line() -> str:
        if not omitted:
            return ""
        line = (
            f"(rules: omitted for budget: {', '.join(omitted)}; "
            f"full text in {root}/{RULES_FILENAME})"
        )
        if len(line) > _MAX_OMISSION_LINE:
            line = f"(rules: {len(omitted)} parts omitted for budget; full text in {root}/{RULES_FILENAME})"
        return line

    def assemble() -> str:
        parts: list[str] = []
        if root_file is not None and root_body:
            parts.append(f"{root_header}\n{root_body}")
        for header, body, _rel in nested_parts:
            if body:
                parts.append(f"{header}\n{body}")
        line = omission_line()
        if line:
            parts.append(line)
        return "\n\n".join(parts)

    text = assemble()
    # 1. drop whole ### sections of the root file, from the end
    while len(text) > cap and sections:
        title, _ = sections.pop()
        omitted.append(title)
        root_body = "\n".join([preamble, *[s for _, s in sections]]).strip()
        text = assemble()
    # 2. truncate what remains of the root at a line boundary
    if len(text) > cap and root_body:
        omitted.append("root AGENTS.md (truncated)")
        root_body = _trim_lines(root_body, len(assemble()) - cap)
        text = assemble()
    # 3. truncate nested files at line boundaries, farthest first (closest kept longest).
    # nested_parts is ordered root-side first, closest to the open file last.
    for part in nested_parts:
        if len(text) <= cap:
            break
        omitted.append(f"{part[2]}/AGENTS.md (truncated)")
        part[1] = _trim_lines(part[1], len(assemble()) - cap)
        text = assemble()
    # 4. headers alone do not fit
    if len(text) > cap:
        return "", omitted, True
    return text, omitted, False
