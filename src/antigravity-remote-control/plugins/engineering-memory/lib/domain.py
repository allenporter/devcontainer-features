"""Bounded `DOMAIN.md` store with hard 4096-byte cap and in-place section replacement."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from .storage import (
    DEFAULT_DOMAIN_HEADER,
    DOMAIN_FILENAME,
    atomic_write_text,
    init_memory_dir,
    resolve_memory_dir,
)

DOMAIN_MAX_BYTES = 4096
_SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*```")


class DomainBudgetError(ValueError):
    """Raised when an update would cause `DOMAIN.md` to exceed `DOMAIN_MAX_BYTES`."""

    def __init__(self, message: str, *, proposed_bytes: int, budget: int, sections: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.proposed_bytes = proposed_bytes
        self.budget = budget
        self.sections = sections


@dataclass
class DomainDocument:
    """Parsed `DOMAIN.md` structure preserving preamble and ordered sections."""

    preamble: str
    sections: list[tuple[str, str]]  # [(heading, body_text), ...]

    def render(self) -> str:
        parts: list[str] = []
        pre = self.preamble.strip()
        if pre:
            parts.append(pre)
        for heading, body in self.sections:
            clean_body = body.strip()
            if clean_body:
                parts.append(f"## {heading.strip()}\n\n{clean_body}")
            else:
                parts.append(f"## {heading.strip()}")
        rendered = "\n\n".join(parts).rstrip() + "\n"
        return rendered


def parse_domain_markdown(text: str) -> DomainDocument:
    """Parse `DOMAIN.md` into preamble + ordered `## Section` blocks, respecting code fences."""
    preamble_lines: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    in_fence = False
    current_heading: str | None = None
    current_lines: list[str] = []

    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        if not in_fence:
            match = _SECTION_HEADING_RE.match(line)
            if match:
                if current_heading is not None:
                    sections.append((current_heading, current_lines))
                current_heading = match.group(1).strip()
                current_lines = []
                continue
        if current_heading is None:
            preamble_lines.append(line)
        else:
            current_lines.append(line)

    if current_heading is not None:
        sections.append((current_heading, current_lines))

    preamble = "\n".join(preamble_lines).strip()
    parsed_sections = [(h, "\n".join(lines).strip()) for h, lines in sections]
    return DomainDocument(preamble=preamble, sections=parsed_sections)


def _section_stats(doc: DomainDocument) -> list[dict[str, Any]]:
    stats: list[dict[str, Any]] = []
    for heading, body in doc.sections:
        block = f"## {heading}\n\n{body}".strip()
        stats.append(
            {
                "section": heading,
                "bytes": len(block.encode("utf-8")),
            }
        )
    return stats


def _format_iff_content(content: str, iff: str | None) -> str:
    clean = content.strip()
    if not iff or not iff.strip():
        return clean
    cond = iff.strip()
    if re.search(r"\[iff\s+[^\]]+\]", clean, re.IGNORECASE):
        return clean
    lines = clean.splitlines()
    if len(lines) == 1:
        line = lines[0].lstrip()
        if line.startswith("- "):
            return f"- [iff {cond}] {line[2:].lstrip()}"
        return f"- [iff {cond}] {line}"
    # Multi-line: prefix first non-empty bullet or prepend [iff ...] line
    return f"- [iff {cond}]\n{clean}"


def domain_show(memory_dir: str | Path | None = None) -> dict[str, Any]:
    """Read `DOMAIN.md` and return content, UTF-8 byte count, budget, and section breakdown."""
    root = resolve_memory_dir(memory_dir)
    path = root / DOMAIN_FILENAME
    if not path.is_file():
        content = DEFAULT_DOMAIN_HEADER
        exists = False
    else:
        content = path.read_text(encoding="utf-8")
        exists = True

    doc = parse_domain_markdown(content)
    used_bytes = len(content.encode("utf-8"))
    return {
        "exists": exists,
        "path": str(path),
        "bytes": used_bytes,
        "budget": DOMAIN_MAX_BYTES,
        "remaining_bytes": max(0, DOMAIN_MAX_BYTES - used_bytes),
        "over_budget": used_bytes > DOMAIN_MAX_BYTES,
        "sections": _section_stats(doc),
        "content": content,
    }


def domain_set(
    *,
    section: str,
    content: str = "",
    iff: str | None = None,
    delete: bool = False,
    memory_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Replace `## <section>` in place (or delete it), enforcing `DOMAIN_MAX_BYTES` (4096)."""
    clean_section = section.strip()
    if not clean_section:
        raise ValueError("Section name must not be empty")
    if "\n" in clean_section or "\r" in clean_section:
        raise ValueError("Section name must be a single line")

    init_info = init_memory_dir(memory_dir)
    path = Path(init_info["domain_path"])
    existing_text = path.read_text(encoding="utf-8")
    doc = parse_domain_markdown(existing_text)
    if not doc.preamble:
        doc.preamble = DEFAULT_DOMAIN_HEADER.strip()

    target_norm = clean_section.lower()
    matched_idx: int | None = None
    for idx, (heading, _) in enumerate(doc.sections):
        if heading.strip().lower() == target_norm:
            matched_idx = idx
            break

    action: str
    if delete:
        if matched_idx is not None:
            doc.sections.pop(matched_idx)
            action = "deleted"
        else:
            action = "unchanged"
    else:
        formatted = _format_iff_content(content, iff)
        if not formatted:
            raise ValueError("Section content must not be empty unless --delete is specified")
        if matched_idx is not None:
            doc.sections[matched_idx] = (clean_section, formatted)
            action = "replaced"
        else:
            doc.sections.append((clean_section, formatted))
            action = "added"

    rendered = doc.render()
    proposed_bytes = len(rendered.encode("utf-8"))
    if proposed_bytes > DOMAIN_MAX_BYTES:
        stats = _section_stats(doc)
        raise DomainBudgetError(
            (
                f"DOMAIN.md update rejected: {proposed_bytes} bytes exceeds "
                f"{DOMAIN_MAX_BYTES}-byte cap by {proposed_bytes - DOMAIN_MAX_BYTES} bytes. "
                "Replace or prune existing sections in place before adding new clauses."
            ),
            proposed_bytes=proposed_bytes,
            budget=DOMAIN_MAX_BYTES,
            sections=stats,
        )

    atomic_write_text(path, rendered)
    return {
        "action": action,
        "section": clean_section,
        "path": str(path),
        "bytes": proposed_bytes,
        "budget": DOMAIN_MAX_BYTES,
        "remaining_bytes": DOMAIN_MAX_BYTES - proposed_bytes,
        "sections": _section_stats(doc),
    }
