"""Turn transcript sentences into bounded editorial intents for the MCP layer.

This module deliberately stops at meaning and intent.  It does not invent pixel
coordinates or renderer-specific parameters; those belong to the execution
layer and the selected visual style profile.
"""
from __future__ import annotations

from collections.abc import Iterable
import re
from typing import Any

from .editing_knowledge import recommend_rules


SCHEMA = "gqai-editorial-plan-1.0"
_TEXT = re.compile(r"[\s，。！？、,.!?；;：:'\"“”‘’（）()【】\[\]-]+")
_QUESTION = re.compile(r"[？?]|(?:为什么|为何|怎么|如何|是不是|是否|难道|什么|谁|哪里|哪种|几[个种]?|吗|呢)(?:[，。！？?]|$)")
_CORE = re.compile(r"(?:核心|关键|重点|本质|最重要|记住|一定要|真正|其实|结论|答案|就是|意味着)")
_ACTION = re.compile(r"(?:打开|点击|选择|拖动|移动|放大|缩小|添加|加入|删除|调整|设置|切换|输入|导入|导出|保存|上传|下载|复制|粘贴|抠图|裁切|剪掉|合并|执行|操作|改写|克隆|生成|训练|提取|加字幕|配音乐|配乐|发布|录音|出镜)")
_EMOTION = re.compile(r"(?:情绪|开心|高兴|激动|兴奋|愤怒|生气|难过|悲伤|震惊|害怕|焦虑|紧张|遗憾|感动|可惜|惊喜|痛苦)")
_TRANSITION = re.compile(r"^(?:接下来|然后|再来看|再说|另外|同时|但是|不过|相反|最后|总结|第二|第三|下一步)")
_REVEAL = re.compile(r"(?:没想到|原来|真相|答案是|结果却|竟然|揭晓)")
_DOUBT = re.compile(r"(?:可能吗|真的吗|到底|难道|是不是|是否|为什么|为何)")
_METHOD = re.compile(r"([\u4e00-\u9fffA-Za-z0-9]{2,12}(?:法|术|模型|系统|功能|工具|框架|公式|理论))")
_PRODUCT = re.compile(
    r"((?:[A-Za-z]{2,12}\s*)?(?:智能体|数字人)(?:\s*[0-9]+(?:\.[0-9]+)?)?"
    r"|(?:真人)?口播视频|爆款链接|(?:IP|ip)\s*博主|企业老板)"
)
_BENEFIT = re.compile(r"(一键全搞定|完全不同|一模一样|直接搞定|全搞定|不用[^，。！？]{1,8}|帮你[^，。！？]{1,12})")
_CTA = re.compile(r"(?:试一试|来看看|看一看|抓紧|立即|马上|正在直播|直播间|关注|下单|咨询)")
_QUOTED = re.compile(r"[“\"《]([^”\"》]{2,12})[”\"》]")
_DEFINED = re.compile(r"(?:叫做|称为|核心是|重点是|本质是|答案是)([\u4e00-\u9fffA-Za-z0-9]{2,12})")
_PERSON_AFTER_EXAMPLE = re.compile(
    r"(?:比如|例如|像|正如)([\u4e00-\u9fff]{2,4})(?=为什么|为何|怎么|如何|曾经|就是|说|认为|，|。|！|？|$)"
)
_PERSON_WITH_TITLE = re.compile(r"([\u4e00-\u9fff]{2,4})(?:老师|先生|女士|教授|导演|博士)")


_EFFECT_BY_RULE = {
    "ip-base-caption-style": "base_caption",
    "ip-package-semantic-keywords": "semantic_keyword_emphasis",
    "ip-text-behind-subject": "subject_layered_title",
    "ip-short-simple-entry-animation": "short_entry_animation",
    "ip-keyframe-makes-room-for-next-line": "shift_previous_caption",
    "ip-opacity-keeps-context-secondary": "dim_previous_caption",
    "ip-question-uses-punctuation-device": "question_punctuation",
    "ip-named-person-picture-in-picture": "person_picture_in_picture",
    "ip-sound-effect-follows-visible-cause": "causal_sound_effect",
    "ip-opening-suspense-then-low-music": "suspense_opening_then_low_music",
    "hold-for-reaction-or-subtext": "reaction_hold",
    "sound-can-lead-transition": "audio_lead_transition",
    "silence-is-an-accent": "accent_silence",
}


def _effect_preset(rule: dict[str, Any], intent: str) -> str | None:
    explicit = rule.get("effect_preset")
    if explicit in {"subject_text_behind", "material_video_pip",
                    "person_cutout_corner_glow"}:
        return explicit
    if intent == "subject_layered_title":
        return "subject_text_behind"
    if intent == "person_picture_in_picture":
        triggers = set(rule.get("triggers", []))
        if "topic_change" in triggers:
            return "person_cutout_corner_glow"
        return "material_video_pip"
    return None


def _plain(text: str) -> str:
    return _TEXT.sub("", text)


def _keywords(text: str) -> tuple[list[str], list[str]]:
    people = [match.group(1) for pattern in (_PERSON_AFTER_EXAMPLE, _PERSON_WITH_TITLE)
              for match in pattern.finditer(text)]
    values = [*people]
    values.extend(match.group(1).strip() for match in _QUOTED.finditer(text))
    values.extend(match.group(1).strip() for match in _DEFINED.finditer(text))
    values.extend(match.group(1).strip() for match in _METHOD.finditer(text))
    values.extend(match.group(1).strip() for match in _PRODUCT.finditer(text))
    values.extend(match.group(1).strip() for match in _BENEFIT.finditer(text))
    unique: list[str] = []
    for value in values:
        if value and value not in unique:
            unique.append(value)
    return unique[:3], list(dict.fromkeys(people))[:2]


def _signals_for(
    segment: dict[str, Any], previous: dict[str, Any] | None, index: int,
    style_signals: set[str],
) -> tuple[list[str], list[str], list[str]]:
    text = str(segment.get("text", "")).strip()
    plain = _plain(text)
    signals = set(style_signals)
    signals.update({"ordinary_caption", "caption_entry"})
    reasons = ["所有有效语句都需要基础字幕"]
    keywords, people = _keywords(text)

    if index == 0:
        signals.add("opening")
        reasons.append("这是首句")
    if _QUESTION.search(text):
        signals.update({"question", "doubt"})
        reasons.append("检测到疑问标点或疑问表达")
    if _CORE.search(text):
        signals.update({"core_claim", "emphasis"})
        reasons.append("检测到核心观点提示词")
    if _ACTION.search(text):
        signals.update({"action", "movement", "demonstration", "motion"})
        reasons.append("检测到明确操作动词")
    if _EMOTION.search(text):
        signals.update({"emotion", "emphasis"})
        reasons.append("检测到情绪表达")
    if _PRODUCT.search(text):
        signals.update({"key_noun", "core_concept", "function_name", "keyword_entry"})
        reasons.append("检测到产品、功能或受众名称")
    if _BENEFIT.search(text):
        signals.update({"core_claim", "benefit", "emphasis"})
        reasons.append("检测到结果或差异化卖点")
    if _CTA.search(text):
        signals.update({"call_to_action", "emphasis"})
        reasons.append("检测到行动号召")
    if _TRANSITION.search(text):
        signals.update({"transition", "topic_change"})
        reasons.append("检测到段落转折或步骤切换")
    if _REVEAL.search(text):
        signals.update({"reveal", "emotional_peak"})
        reasons.append("检测到揭示或反转表达")
    if _DOUBT.search(text):
        signals.add("doubt")
    if people:
        signals.update({"named_person", "person_example"})
        reasons.append("检测到示例人物或人物称谓")
    if keywords:
        signals.update({"key_noun", "core_concept", "keyword_entry"})
        reasons.append("提取到被定义、引用或命名的关键词")
    if _METHOD.search(text) or _PRODUCT.search(text):
        signals.update({"named_method", "function_name"})
    if text.endswith(("。", "！", "？", ".", "!", "?")):
        signals.add("sentence_end")
    if plain and len(plain) <= 5:
        signals.update({"short_fragment", "orphan_word", "sentence_tail"})
        reasons.append("句子过短，需检查是否应并入上一句")
    if previous is not None:
        gap = float(segment.get("start", 0)) - float(previous.get("end", 0))
        combined = len(_plain(str(previous.get("text", "")))) + len(plain)
        if gap <= .8 and combined <= 28 and "topic_change" not in signals:
            signals.update({"next_line", "stacked_caption", "sentence_continuation"})
            reasons.append("与上一句间隔短且合计字数适合连续排版")
    if index == 0 and ("core_claim" in signals or "question" in signals or keywords):
        signals.update({"opening_claim", "hero_keyword"})
    return sorted(signals), keywords, reasons


def build_editorial_plan(
    segments: Iterable[dict[str, Any]], *, style_profile: str = "generic",
) -> dict[str, Any]:
    """Build a deterministic, inspectable semantic-to-effect handoff.

    ``style_profile`` stays independent from sentence meaning.  The same copy
    can therefore produce a different plan when a customer selects a different
    profile, without changing the semantic classifier.
    """
    if style_profile not in {"generic", "ip_talking_head"}:
        raise ValueError(f"不支持的剪辑风格：{style_profile}")
    style_signals = set() if style_profile == "generic" else {style_profile}
    rows = [item for item in segments if isinstance(item, dict) and str(item.get("text", "")).strip()]
    planned: list[dict[str, Any]] = []
    previous: dict[str, Any] | None = None
    for index, segment in enumerate(rows):
        signals, keywords, reasons = _signals_for(segment, previous, index, style_signals)
        # The plan keeps every matching rule.  A low display limit could hide a
        # more specific effect behind high-priority baseline guidance.
        rules = recommend_rules(signals, limit=100)
        effects: list[dict[str, str]] = []
        for rule in rules:
            intent = rule.get("effect_intent") or _EFFECT_BY_RULE.get(rule["id"])
            preset = _effect_preset(rule, intent) if intent else None
            identity = (intent, preset)
            if intent and not any((item["intent"], item.get("preset")) == identity for item in effects):
                effect = {"intent": intent, "rule_id": rule["id"]}
                if preset:
                    effect["preset"] = preset
                effects.append(effect)
        planned.append({
            "segment_id": str(segment.get("id", f"seg_{index:04d}")),
            "range_seconds": [float(segment.get("start", 0)), float(segment.get("end", 0))],
            "text": str(segment["text"]).strip(),
            "signals": signals,
            "keywords": keywords,
            "reasons": reasons,
            "rule_ids": [rule["id"] for rule in rules],
            "effect_intents": effects,
        })
        previous = segment
    return {
        "schema": SCHEMA,
        "planner": "local-semantic-rules-v1",
        "style_profile": style_profile,
        "segments": planned,
    }
