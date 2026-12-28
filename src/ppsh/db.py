"""Declarative Knowledge DB loader and two-phase lookup engine."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class EntryKind(StrEnum):
    TOOL = "tool"
    EVENT = "event"
    FIELD = "field"
    ENV_VAR = "env_var"
    FRONTMATTER_KEY = "frontmatter_key"
    MODEL_TIER = "model_tier"
    FORMAT = "format"


class Fidelity(StrEnum):
    EXACT = "exact"
    SHIM = "shim"
    PARTIAL = "partial"
    INFERRED = "inferred"
    MISSING = "missing"


MODEL_ALIASES: dict[str, str] = {
    "claude": "claude-code",
    "claude-code": "claude-code",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "cursor": "cursor",
    "codex": "codex",
    "gemini": "gemini-cli",
    "gemini-cli": "gemini-cli",
}

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "or",
        "the",
        "to",
        "used",
        "when",
        "with",
    }
)


def normalize_model_name(name: str) -> str:
    key = name.strip().lower()
    return MODEL_ALIASES.get(key, key)


def _tokenize(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {t for t in tokens if t not in _STOPWORDS and len(t) > 1}


class DbEntry(BaseModel):
    model: str
    kind: EntryKind
    command: str
    description: str
    canonical: str | None = None
    aliases: list[str] = Field(default_factory=list)
    contract: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None


class MappingResult(BaseModel):
    source_model: str
    target_model: str
    kind: EntryKind
    source_command: str
    target_command: str | None = None
    fidelity: Fidelity
    matched_via: str  # "canonical" | "description" | "none"
    confidence: float = 1.0
    reason: str = ""
    source_entry: DbEntry | None = None
    target_entry: DbEntry | None = None


class KnowledgeDB:
    """In-memory index over per-model YAML knowledge files."""

    def __init__(self, entries: list[DbEntry] | None = None) -> None:
        self._entries: list[DbEntry] = []
        self._by_command: dict[tuple[str, EntryKind, str], DbEntry] = {}
        self._by_canonical: dict[tuple[str, EntryKind, str], DbEntry] = {}
        self._by_model_kind: dict[tuple[str, EntryKind], list[DbEntry]] = {}
        if entries:
            for entry in entries:
                self.add_entry(entry)

    def add_entry(self, entry: DbEntry) -> None:
        self._entries.append(entry)
        self._by_command[(entry.model, entry.kind, entry.command)] = entry
        for alias in entry.aliases:
            self._by_command[(entry.model, entry.kind, alias)] = entry
        if entry.canonical:
            self._by_canonical[(entry.model, entry.kind, entry.canonical)] = entry
        self._by_model_kind.setdefault((entry.model, entry.kind), []).append(entry)

    @classmethod
    def default_models_dir(cls) -> Path:
        # Repo layout: <root>/src/ppsh/db.py -> <root>/db/models
        return Path(__file__).resolve().parents[2] / "db" / "models"

    @classmethod
    def load_dir(cls, models_dir: Path) -> KnowledgeDB:
        if not models_dir.is_dir():
            raise FileNotFoundError(f"Knowledge DB directory not found: {models_dir}")
        entries: list[DbEntry] = []
        for path in sorted(models_dir.glob("*.yaml")):
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
            if not isinstance(raw, list):
                raise ValueError(f"Expected list of entries in {path}")
            for item in raw:
                entries.append(DbEntry.model_validate(item))
        return cls(entries)

    @classmethod
    def default(cls) -> KnowledgeDB:
        return cls.load_dir(cls.default_models_dir())

    def list_models(self) -> list[str]:
        return sorted({e.model for e in self._entries})

    def entries_for_model(self, model: str) -> list[DbEntry]:
        norm = normalize_model_name(model)
        return [e for e in self._entries if e.model == norm]

    def get_entry(self, model: str, kind: EntryKind, command: str) -> DbEntry | None:
        norm = normalize_model_name(model)
        return self._by_command.get((norm, kind, command))

    def resolve(
        self,
        source_model: str,
        target_model: str,
        kind: EntryKind,
        command: str,
        *,
        min_semantic_score: float = 0.35,
    ) -> MappingResult:
        src_m = normalize_model_name(source_model)
        tgt_m = normalize_model_name(target_model)
        src_entry = self._by_command.get((src_m, kind, command))

        if src_entry is None:
            return MappingResult(
                source_model=src_m,
                target_model=tgt_m,
                kind=kind,
                source_command=command,
                fidelity=Fidelity.MISSING,
                matched_via="none",
                confidence=0.0,
                reason=f"Source command '{command}' ({kind}) not found in DB for '{src_m}'.",
            )

        # Phase 1: Deterministic fast path via canonical key
        if src_entry.canonical:
            tgt_entry = self._by_canonical.get((tgt_m, kind, src_entry.canonical))
            if tgt_entry is not None:
                fidelity = Fidelity.EXACT
                reasons: list[str] = []
                if src_entry.contract.get("shim_required") or tgt_entry.contract.get("shim_required"):
                    fidelity = Fidelity.SHIM
                    reasons.append("Requires schema/payload shim")
                if tgt_entry.contract.get("supports_additional_context") is False:
                    fidelity = Fidelity.PARTIAL
                    reasons.append("Target event lacks additionalContext support")
                if tgt_entry.notes:
                    reasons.append(tgt_entry.notes)
                return MappingResult(
                    source_model=src_m,
                    target_model=tgt_m,
                    kind=kind,
                    source_command=command,
                    target_command=tgt_entry.command,
                    fidelity=fidelity,
                    matched_via="canonical",
                    confidence=1.0,
                    reason="; ".join(reasons) if reasons else f"Exact canonical match ({src_entry.canonical}).",
                    source_entry=src_entry,
                    target_entry=tgt_entry,
                )

        # Phase 2: Fallback semantic lookup by description within same kind
        src_tokens = _tokenize(src_entry.description)
        best_score = 0.0
        best_target: DbEntry | None = None
        for candidate in self._by_model_kind.get((tgt_m, kind), []):
            cand_tokens = _tokenize(candidate.description)
            union = src_tokens | cand_tokens
            if not union:
                continue
            score = len(src_tokens & cand_tokens) / len(union)
            if score > best_score:
                best_score = score
                best_target = candidate

        if best_target is not None and best_score >= min_semantic_score:
            note = best_target.notes or "Semantic description fallback; verify behavioral differences."
            return MappingResult(
                source_model=src_m,
                target_model=tgt_m,
                kind=kind,
                source_command=command,
                target_command=best_target.command,
                fidelity=Fidelity.INFERRED,
                matched_via="description",
                confidence=round(best_score, 3),
                reason=note,
                source_entry=src_entry,
                target_entry=best_target,
            )

        return MappingResult(
            source_model=src_m,
            target_model=tgt_m,
            kind=kind,
            source_command=command,
            fidelity=Fidelity.MISSING,
            matched_via="none",
            confidence=round(best_score, 3),
            reason=f"No equivalent in '{tgt_m}' for '{command}' (canonical={src_entry.canonical}).",
            source_entry=src_entry,
        )


def promote_mapping(
    models_dir: Path,
    source_model: str,
    target_model: str,
    kind: EntryKind,
    source_command: str,
    target_command: str,
) -> str:
    """Promote a validated mapping in the local YAML DB by assigning a shared canonical key."""
    src_m = normalize_model_name(source_model)
    tgt_m = normalize_model_name(target_model)
    canonical_key = f"promoted.{kind.value}.{source_command.lower().replace(' ', '_')}"

    for model_name, cmd in ((src_m, source_command), (tgt_m, target_command)):
        yaml_path = models_dir / f"{model_name}.yaml"
        if not yaml_path.is_file():
            raise FileNotFoundError(f"Model DB file not found: {yaml_path}")
        raw: list[dict[str, Any]] = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or []
        updated = False
        for item in raw:
            if item.get("kind") == kind.value and item.get("command") == cmd:
                item["canonical"] = canonical_key
                updated = True
                break
        if not updated:
            raw.append(
                {
                    "model": model_name,
                    "kind": kind.value,
                    "command": cmd,
                    "description": f"Promoted mapping for {cmd}.",
                    "canonical": canonical_key,
                }
            )
        yaml_path.write_text(
            yaml.safe_dump(raw, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
    return canonical_key


_REPORT_HEADER_RE = re.compile(r"\(`([^`]+)`\s*→\s*`([^`]+)`\)")
_REPORT_INFERRED_RE = re.compile(
    r"^- \*\*\[([^\]]+)\]\*\* `([^`]+)`\s*→\s*`([^`]+)` \(`inferred`\):"
)


def promote_from_report(
    report_path: Path,
    models_dir: Path | None = None,
) -> list[str]:
    """Parse inferred mappings from REPORT.md and promote them into the YAML DB."""
    if not report_path.is_file():
        raise FileNotFoundError(f"Report not found: {report_path}")
    target_dir = models_dir or KnowledgeDB.default_models_dir()
    text = report_path.read_text(encoding="utf-8")

    header_m = _REPORT_HEADER_RE.search(text)
    if not header_m:
        return []
    src_model, tgt_model = header_m.group(1), header_m.group(2)

    promoted: list[str] = []
    valid_kinds = {k.value for k in EntryKind}
    for line in text.splitlines():
        m = _REPORT_INFERRED_RE.match(line.strip())
        if not m:
            continue
        cat, src_cmd, tgt_cmd = m.group(1), m.group(2), m.group(3)
        if cat not in valid_kinds:
            continue
        key = promote_mapping(
            target_dir,
            src_model,
            tgt_model,
            EntryKind(cat),
            src_cmd,
            tgt_cmd,
        )
        promoted.append(f"{src_cmd} -> {tgt_cmd} ({key})")
    return promoted
