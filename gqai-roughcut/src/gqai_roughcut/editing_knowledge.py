"""Load and query the rough-cut editorial knowledge base.

The bundled data contains original, compact decision rules with provenance.  It
does not contain copied book text.  Callers pass semantic signals produced by a
script/voice analysis step and receive ranked rules for the planning layer.
"""
from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from importlib.resources import files
import json
import os
from pathlib import Path


class KnowledgeBaseError(ValueError):
    """Raised when the bundled knowledge data is incomplete or inconsistent."""


def _read_json(name: str) -> dict:
    path = files("gqai_roughcut.knowledge").joinpath(name)
    return json.loads(path.read_text(encoding="utf-8"))


def _learned_path() -> Path:
    configured = os.environ.get("GQAI_LEARNED_KNOWLEDGE", "").strip()
    if configured:
        return Path(configured).resolve()
    return Path(os.environ.get("GQAI_ROUGHCUT_RUNTIME", "runtime")).resolve() / "learned-knowledge.json"


def load_knowledge_base(*, learned_path: Path | None = None, include_learned: bool = True) -> dict:
    """Return validated sources and executable editorial rules."""
    sources = _read_json("sources.json")
    rules = _read_json("editing_rules.json")
    source_rows = list(sources.get("sources", []))
    rule_rows = list(rules.get("rules", []))
    path = learned_path or _learned_path()
    if include_learned and path.is_file():
        try:
            learned = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise KnowledgeBaseError("本地学习知识库无法读取") from exc
        if learned.get("schema") != "gqai-learned-editorial-knowledge-1.0":
            raise KnowledgeBaseError("本地学习知识库格式无效")
        source_rows.extend(learned.get("sources", []))
        rule_rows.extend(learned.get("rules", []))
    source_ids = {item.get("id") for item in source_rows}
    if None in source_ids or (rule_rows and not source_ids):
        raise KnowledgeBaseError("知识来源缺少 id，或已有规则但来源目录为空")
    seen: set[str] = set()
    for rule in rule_rows:
        rule_id = rule.get("id")
        if not isinstance(rule_id, str) or not rule_id or rule_id in seen:
            raise KnowledgeBaseError("知识规则 id 缺失或重复")
        seen.add(rule_id)
        unknown = set(rule.get("source_refs", [])) - source_ids
        if unknown:
            raise KnowledgeBaseError(f"规则 {rule_id} 引用了未知来源：{sorted(unknown)}")
        triggers = rule.get("triggers")
        if not isinstance(triggers, list) or not triggers:
            raise KnowledgeBaseError(f"规则 {rule_id} 缺少触发信号")
        required = rule.get("required_signals", [])
        if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
            raise KnowledgeBaseError(f"规则 {rule_id} 的 required_signals 无效")
        if rule.get("effect_preset", "") not in {
                "", "subject_text_behind", "material_video_pip", "person_cutout_corner_glow"}:
            raise KnowledgeBaseError(f"规则 {rule_id} 的 effect_preset 无效")
    return {"schema": rules.get("schema"), "sources": source_rows,
            "rules": rule_rows}


def recommend_rules(signals: Iterable[str], *, limit: int = 8) -> list[dict]:
    """Rank rules for normalized semantic signals such as ``core_claim``.

    Rules tagged ``always`` form the editing baseline.  Other rules are returned
    only when at least one caller signal matches, so visual style never decides
    the meaning of the sentence by itself.
    """
    if limit < 1:
        raise ValueError("limit 必须大于 0")
    normalized = {str(signal).strip().casefold() for signal in signals if str(signal).strip()}
    candidates = []
    for rule in load_knowledge_base()["rules"]:
        triggers = {item.casefold() for item in rule["triggers"]}
        required = {item.casefold() for item in rule.get("required_signals", [])}
        if not required.issubset(normalized):
            continue
        matched = sorted(normalized & triggers)
        if "always" not in triggers and not matched:
            continue
        candidate = deepcopy(rule)
        candidate["matched_signals"] = matched
        score = int(rule.get("priority", 0)) * 10 + len(matched)
        candidates.append((score, candidate))
    candidates.sort(key=lambda item: (-item[0], item[1]["id"]))
    return [item for _, item in candidates[:limit]]
