"""Per-section token counts for /tokens: what each block of the next prompt costs."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

SECTION_NAMES: tuple[str, ...] = (
    "system prompt",
    "tool schemas",
    "instructions",
    "rules",
    "memory pack",
    "skills catalog",
    "retrieval",
    "editor context",
    "conversation",
)

ESTIMATE_METHOD = "estimate, chars/4"
TOKENIZER_METHOD = "backend tokenizer"

TokenCounter = Callable[[str], int]


@dataclass(frozen=True)
class SectionCount:
    name: str
    tokens: int


@dataclass(frozen=True)
class SectionReport:
    sections: tuple[SectionCount, ...]
    total: int
    window: int
    method: str


def estimate_tokens(text: str) -> int:
    """Chars/4 estimate, the same rule the chat stats use when no tokenizer is loaded."""
    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


def tokenizer_counter(processor: object | None) -> TokenCounter | None:
    """Counter over a loaded HF or MLX processor, or None when it has no encode()."""
    tokenizer = getattr(processor, "tokenizer", None) or processor
    encode = getattr(tokenizer, "encode", None)
    if not callable(encode):
        return None

    def count(text: str) -> int:
        if not text:
            return 0
        try:
            ids = encode(text, add_special_tokens=False)
        except TypeError:
            # Tokenizers without the HF keyword take the plain signature.
            ids = encode(text)
        return len(ids)

    return count


def build_report(
    texts: Mapping[str, str],
    *,
    window: int,
    counter: TokenCounter | None = None,
) -> SectionReport:
    """Count each named section. Falls back to the estimate if the counter fails."""
    method = ESTIMATE_METHOD if counter is None else TOKENIZER_METHOD
    active = counter
    counts: dict[str, int] = {}
    for name in SECTION_NAMES:
        text = str(texts.get(name) or "")
        if active is None:
            counts[name] = estimate_tokens(text)
            continue
        try:
            counts[name] = active(text) if text else 0
        except (ValueError, TypeError, AttributeError, RuntimeError) as exc:
            # Surface the failure in the report; the counts below are estimates.
            method = f"{ESTIMATE_METHOD} (tokenizer failed: {type(exc).__name__})"
            active = None
            counts[name] = estimate_tokens(text)
    sections = tuple(SectionCount(name, counts[name]) for name in SECTION_NAMES)
    return SectionReport(
        sections=sections,
        total=sum(counts.values()),
        window=max(int(window), 1),
        method=method,
    )


def format_report(report: SectionReport, *, window_note: str = "") -> list[str]:
    """Plain lines, 80 columns or fewer, one per section plus a total."""
    lines = [f"sections ({report.method}; window {report.window}{window_note}):"]
    for section in report.sections:
        pct = 100.0 * section.tokens / report.window
        lines.append(f"  {section.name:<16}{section.tokens:>8}  {pct:>5.1f}%")
    total_pct = 100.0 * report.total / report.window
    lines.append(f"  {'total':<16}{report.total:>8}  {total_pct:>5.1f}%")
    return lines
