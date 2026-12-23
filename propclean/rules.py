"""Load rules.yaml into a Rules object.

Rules are data, not code: the same structure can come from the YAML defaults
or from edits saved in the database. `Rules.from_dict` checks the structure,
so a bad edit is refused instead of silently changing behaviour.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "rules.yaml"


class RulesError(ValueError):
    """The rules are malformed (for example, one spelling mapped to two names)."""


def alias_key(text: str) -> str:
    """Comparison key for spellings: case, spaces, _ - . and / are ignored."""
    return re.sub(r"[\s_\-./]+", " ", str(text).lower()).strip()


def _invert(vocab: dict[str, list[str] | None], section: str) -> dict[str, str]:
    """{"Fort Worth": ["ft worth"]} -> {"fort worth": "Fort Worth", "ft worth": "Fort Worth"}."""
    out: dict[str, str] = {}
    for canonical, variants in (vocab or {}).items():
        for spelling in [canonical, *(variants or [])]:
            key = alias_key(spelling)
            if key in out and out[key] != canonical:
                raise RulesError(
                    f"In '{section}', '{spelling}' is listed for both "
                    f"'{out[key]}' and '{canonical}'."
                )
            out[key] = canonical
    return out


@dataclass(frozen=True)
class Rules:
    raw: dict[str, Any]
    version: int
    fingerprint: str
    required_columns: tuple[str, ...]
    canonical_columns: tuple[str, ...]
    column_aliases: dict[str, str] = field(repr=False)
    source_aliases: dict[str, str] = field(repr=False)
    city_aliases: dict[str, str] = field(repr=False)
    property_type_aliases: dict[str, str] = field(repr=False)
    status_aliases: dict[str, str] = field(repr=False)
    date_group_by_source: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Rules":
        if not isinstance(data, dict):
            raise RulesError("Rules must be a mapping.")
        columns = data.get("columns") or {}
        aliases = columns.get("aliases") or {}
        if not aliases:
            raise RulesError("'columns.aliases' must list the known columns.")
        required = tuple(columns.get("required") or ())
        unknown_required = [c for c in required if c not in aliases]
        if unknown_required:
            raise RulesError(f"Required columns not defined in aliases: {unknown_required}")

        canonical_json = json.dumps(data, sort_keys=True, default=str)
        return cls(
            raw=data,
            version=int(data.get("version", 1)),
            fingerprint=hashlib.sha256(canonical_json.encode()).hexdigest()[:12],
            required_columns=required,
            canonical_columns=tuple(aliases),
            column_aliases=_invert(aliases, "columns.aliases"),
            source_aliases=_invert(data.get("sources"), "sources"),
            city_aliases=_invert(data.get("cities"), "cities"),
            property_type_aliases=_invert(data.get("property_types"), "property_types"),
            status_aliases=_invert(data.get("statuses"), "statuses"),
            date_group_by_source=bool((data.get("dates") or {}).get("group_inference_by_source", False)),
        )


def load_rules(path: str | Path | None = None) -> Rules:
    with open(path or DEFAULT_RULES_PATH, encoding="utf-8") as fh:
        return Rules.from_dict(yaml.safe_load(fh))
