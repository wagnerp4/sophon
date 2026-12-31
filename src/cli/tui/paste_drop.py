from __future__ import annotations

import codecs
import os
import re
import shlex
from pathlib import Path

from cli.file_kinds import IMAGE, SOURCE_KINDS, document_kind, not_text

_TEXT_SUFFIXES = {
    ".c",
    ".cc",
    ".cfg",
    ".cpp",
    ".cs",
    ".css",
    ".csv",
    ".go",
    ".h",
    ".hpp",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".less",
    ".log",
    ".md",
    ".mjs",
    ".php",
    ".py",
    ".rs",
    ".rst",
    ".sass",
    ".scss",
    ".sh",
    ".sql",
    ".svg",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}

_URI_RE = re.compile(r"^(?:file:///)(.+)$", re.IGNORECASE)
_MAX_ATTACH_CHARS = 24_000
_AUDIO_SUFFIXES = {
    ".aac",
    ".flac",
    ".m4a",
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
    ".wma",
}


def _strip_uri(token: str) -> str:
    raw = token.strip().strip("\"'")
    match = _URI_RE.match(raw)
    if match is None:
        return raw
    path = match.group(1)
    if re.match(r"^[A-Za-z]:/", path):
        return path.replace("/", "\\")
    if path.startswith("/") and len(path) > 2 and path[2] == ":":
        return path[1:].replace("/", "\\")
    return path


def _tokenize_paste(text: str) -> list[str]:
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []
    try:
        parts = shlex.split(cleaned, posix=False)
    except ValueError:
        parts = []
    if parts:
        return [p for p in parts if p.strip()]
    return [line.strip() for line in cleaned.split("\n") if line.strip()]


def extract_dropped_paths(text: str) -> list[Path]:
    tokens = _tokenize_paste(text)
    if not tokens:
        return []
    found: list[Path] = []
    seen: set[str] = set()
    for token in tokens:
        candidate = Path(_strip_uri(token)).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        key = str(resolved).casefold()
        if key in seen:
            continue
        if not resolved.exists():
            continue
        seen.add(key)
        found.append(resolved)
    if not found:
        return []
    if len(found) != len(tokens):
        return []
    return found


def is_audio_path(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in _AUDIO_SUFFIXES


def split_audio_paths(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    audio: list[Path] = []
    other: list[Path] = []
    for path in paths:
        if is_audio_path(path):
            audio.append(path)
        else:
            other.append(path)
    return audio, other


def format_paths_for_prompt(paths: list[Path]) -> str:
    chunks: list[str] = []
    for path in paths:
        text = str(path)
        if any(ch in text for ch in (" ", "\t")):
            chunks.append(f"\"{text}\"")
        else:
            chunks.append(text)
    return " ".join(chunks)


def describe_dropped_paths(paths: list[Path]) -> str:
    bits: list[str] = []
    for path in paths:
        kind = "dir" if path.is_dir() else "file"
        size = ""
        if path.is_file():
            try:
                nbytes = path.stat().st_size
                if nbytes < 1024:
                    size = f" · {nbytes} B"
                else:
                    size = f" · {nbytes / 1024:.1f} KiB"
            except OSError:
                size = ""
        bits.append(f"{path.name} ({kind}{size})")
    label = "file" if len(paths) == 1 else "files"
    return f"dropped {len(paths)} {label}: " + ", ".join(bits)


def looks_like_text(path: Path) -> bool:
    """If the model gets the text of this file: by its ending, or by its first bytes."""
    if path.suffix.lower() in _TEXT_SUFFIXES:
        return True
    try:
        sample = path.read_bytes()[:2048]
    except OSError:
        return False
    if b"\x00" in sample:
        return False
    try:
        # A character that is cut off where the sample ends is no fault.
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=len(sample) < 2048)
        return True
    except UnicodeDecodeError:
        return False


def build_message_with_attachments(
    user_text: str,
    paths: list[Path],
    *,
    max_chars: int = _MAX_ATTACH_CHARS,
) -> str:
    from cli.code_assist import editor_tools_enabled

    remaining = [path for path in paths if path.exists()]
    if not remaining:
        return user_text

    prompt = user_text.strip()
    path_blob = format_paths_for_prompt(remaining)
    if not prompt or prompt == path_blob:
        prompt = "Please review the attached file(s)."

    sections: list[str] = [prompt]
    budget = max(1024, int(max_chars))
    for path in remaining:
        if path.is_dir():
            sections.append(f"\n--- path: {path} (directory) ---")
            continue
        if not path.is_file():
            sections.append(f"\n--- path: {path} (missing) ---")
            continue
        kind = document_kind(path)
        # Without the tool that reads them, the source of these is better than nothing.
        if kind and (kind not in SOURCE_KINDS or editor_tools_enabled()):
            sections.append(f"\n--- file: {path} ({kind}, path only; editor_read reads its text) ---")
            continue
        if what := not_text(path):
            tool = "; editor_read shows it if you can see images" if what == IMAGE else ""
            sections.append(f"\n--- file: {path} ({what}, path only{tool}) ---")
            continue
        if not looks_like_text(path):
            sections.append(f"\n--- file: {path} (binary/unsupported, path only) ---")
            continue
        if budget <= 0:  # still named, so that the model knows of it
            sections.append(f"\n--- file: {path} (path only, no room left; editor_read reads it) ---")
            continue
        try:
            body = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            sections.append(f"\n--- file: {path} (read error: {exc}) ---")
            continue
        truncated = False
        if len(body) > budget:
            body = body[:budget]
            truncated = True
        note = " (truncated; editor_read reads the rest)" if truncated else ""
        sections.append(f"\n--- file: {path}{note} ---\n{body}\n--- end ---")
        budget -= len(body)
    return "\n".join(sections).strip()


def paths_still_in_text(text: str, paths: list[Path]) -> bool:
    if not paths:
        return False
    hay = text.replace("/", "\\")
    for path in paths:
        needle = str(path).replace("/", "\\")
        if needle not in hay and path.name not in text:
            return False
    return True


_AT_TOKEN_RE = re.compile(r"(?<![\w/\\])@([^\s]+)")
SKIP_SCAN_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
}


def mention_roots(extra: list[Path] | None = None) -> list[Path]:
    """Where an @name is looked for, in this order. extra: the open project, which comes first."""
    from processing.text.retrieval.corpus.sources import read_vault_path_from_env
    from utils.device.env_bootstrap import sophon_project_root

    roots: list[Path] = []
    seen: set[str] = set()
    candidates = [*(extra or []), sophon_project_root(), Path.cwd()]
    vault = read_vault_path_from_env()
    if vault is not None:
        candidates.append(vault)
    for item in candidates:
        try:
            resolved = item.expanduser().resolve()
        except OSError:
            continue
        if not resolved.is_dir():
            continue
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        roots.append(resolved)
    return roots


def extract_at_tokens(text: str) -> list[str]:
    return [tok.rstrip(".,;:)") for tok in _AT_TOKEN_RE.findall(text or "")]


def resolve_mention_path(token: str, roots: list[Path]) -> Path | None:
    raw = (token or "").strip().strip("\"'")
    if not raw:
        return None
    direct = Path(raw)
    try:
        direct = direct.expanduser()  # fails for a user that does not exist, or a NUL in the name
        # A relative name counts from the project, not from where Sophon was started.
        if direct.is_absolute() and direct.is_file():
            return direct.resolve()
    except (OSError, RuntimeError, ValueError):
        pass
    name = Path(raw).name.lower()
    for root in roots:
        candidate = root / raw
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
        # A bare name in a folder of the project comes before the same name in the next root.
        if name == raw.lower() and (found := _file_named(name, root)):
            return found
    if name == raw.lower():
        return None  # looked for everywhere
    return next((found for root in roots if (found := _file_named(name, root))), None)


def _file_named(name: str, root: Path) -> Path | None:
    """The first file below root with this name, in any case."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_SCAN_DIRS]
        for filename in filenames:
            if filename.lower() == name:
                return Path(dirpath) / filename
    return None


def suggest_at_completion(fragment: str, roots: list[Path], *, limit: int = 400) -> str | None:
    # TODO: cache workspace/vault file lists instead of walking on each keystroke
    needle = (fragment or "").replace("\\", "/").lower()
    hits: list[str] = []
    for root in roots:
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_SCAN_DIRS]
                rel_dir = Path(dirpath).relative_to(root).as_posix()
                for filename in filenames:
                    rel = filename if rel_dir in (".", "") else rel_dir + "/" + filename
                    lowered = rel.lower()
                    if needle and not lowered.startswith(needle) and needle not in lowered:
                        continue
                    hits.append(rel)
                    if len(hits) >= limit:
                        break
                if len(hits) >= limit:
                    break
        except OSError:
            continue
        if len(hits) >= limit:
            break
    if not hits:
        return None
    if needle:
        hits.sort(key=lambda item: (0 if item.lower().startswith(needle) else 1, len(item), item.lower()))
    else:
        hits.sort(key=lambda item: item.lower())
    return hits[0]


def expand_at_paths(text: str, roots: list[Path], *, attach: bool) -> str:
    tokens = extract_at_tokens(text)
    if not tokens:
        return text
    resolved: list[Path] = []
    seen: set[str] = set()
    for token in tokens:
        path = resolve_mention_path(token, roots)
        if path is None:
            continue
        key = str(path).casefold()
        if key in seen:
            continue
        seen.add(key)
        resolved.append(path)
    if not resolved:
        return text
    if not attach:
        return text
    return build_message_with_attachments(text, resolved)

