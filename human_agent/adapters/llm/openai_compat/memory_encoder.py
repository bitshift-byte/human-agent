"""Zero-regex fast-model Structured JSON adapter implementing MemoryEncoderPort."""

from __future__ import annotations

import json
import logging
from typing import Annotated

from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from human_agent.contracts import EncodedEpisodePayload, EncodedFactChange

_LOG = logging.getLogger(__name__)
_NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _FactChangeArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    attribute: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    fact_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=320)]
    supersedes_previous: bool = True
    confidence: float = Field(default=0.88, ge=0.0, le=1.0)

    @field_validator("supersedes_previous", mode="before")
    @classmethod
    def _default_supersedes(cls, v: object) -> bool:
        return True if v is None else bool(v)

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, v: object) -> float:
        if v is None:
            return 0.88
        try:
            return max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            return 0.88


class _EpisodeEncodeArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")
    episode_summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    entities: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]] = Field(
        default_factory=list, max_length=20,
    )
    fact_changes: list[_FactChangeArgs] = Field(default_factory=list, max_length=12)
    solved_by_label: Annotated[str, StringConstraints(max_length=120)] | None = ""
    importance: float = Field(default=0.55, ge=0.0, le=1.0)

    @field_validator("episode_summary", mode="before")
    @classmethod
    def _clip_summary(cls, v: object) -> str:
        return " ".join(str(v or "").split())[:300]

    @field_validator("entities", mode="before")
    @classmethod
    def _clean_entities(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        cleaned = [" ".join(str(item).split())[:120] for item in v if item is not None]
        return [item for item in cleaned if item][:20]

    @field_validator("fact_changes", mode="before")
    @classmethod
    def _clean_facts(cls, v: object) -> list[object]:
        if not isinstance(v, list):
            return []
        return [item for item in v if isinstance(item, dict)][:12]

    @field_validator("importance", mode="before")
    @classmethod
    def _clamp_importance(cls, v: object) -> float:
        if v is None:
            return 0.55
        try:
            return max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            return 0.55


_ENCODER_SYSTEM_PROMPT = """你是类脑记忆图谱的后台情景编码器（零正则结构化抽取）。
阅读一轮刚完成的对话或任务交付记录，提炼精简结构化记忆并严格只输出一个 JSON 对象：
{
  "episode_summary": "不超过 80 字的一句话客观事实摘要，保留核心项目名、决策、数值或文件路径",
  "entities": ["核心项目/模块/人名/文件/术语，最多 8 个"],
  "fact_changes": [
    {
      "subject": "事实主体（如 database / frontend / auth / deployment / user_style）",
      "attribute": "属性槽位（如 engine / framework / policy / deadline）",
      "value": "当前生效取值",
      "fact_text": "一句完整的当前生效事实陈述",
      "supersedes_previous": true,
      "confidence": 0.9
    }
  ],
  "solved_by_label": "若为专员/同伴交付且客观成功，写一句话能力标签，否则留空字符串",
  "importance": 0.55
}
规则：
1. 普通寒暄无需编造 fact_changes，保持空数组 []。
2. 仅提取用户明确确认的约束、技术选型、业务口径、偏好变更或客观结论；假设或举例不写入 fact_changes。
3. 当新决策推翻或替换已有现行事实（existing_facts）时，使用相同的 subject 与 attribute，并将 supersedes_previous 设为 true。
4. 严禁输出 Markdown 代码块或任何额外解释文字，只输出严格合法的 JSON。"""


def _strip_fence_and_think(raw: str) -> str:
    text = (raw or "").strip()
    while True:
        start = text.find("<think>")
        if start == -1:
            break
        end = text.find("</think>", start + 7)
        if end == -1:
            break
        text = (text[:start] + text[end + 8:]).strip()
    if text.startswith("```"):
        first_nl = text.find("\n")
        if first_nl != -1:
            text = text[first_nl + 1:]
        else:
            text = text[3:].lstrip()
            if text.lower().startswith("json"):
                text = text[4:].lstrip()
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()
    lo, hi = text.find("{"), text.rfind("}")
    if 0 <= lo < hi:
        return text[lo : hi + 1]
    return text


async def encode_episode_with_fast_model(
    client: AsyncOpenAI,
    model: str,
    *,
    user_text: str,
    assistant_text: str,
    source_kind: str = "chat",
    actor_id: str | None = None,
    objective_success: bool | None = None,
    artifact_paths: list[str] | None = None,
    existing_facts: list[str] | None = None,
) -> EncodedEpisodePayload | None:
    """Call the fast LLM model and validate strict Pydantic Structured JSON output."""
    payload = {
        "source_kind": source_kind,
        "user_text": user_text[:1500],
        "assistant_text": assistant_text[:1500],
        "artifact_paths": list(artifact_paths or [])[:6],
        "actor_id": actor_id or "",
        "objective_success": objective_success,
        "existing_facts": list(existing_facts or [])[:12],
    }
    try:
        resp = await client.with_options(max_retries=1, timeout=25.0).chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": _ENCODER_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            temperature=0.0,
            max_tokens=2000,
        )
        raw = str(resp.choices[0].message.content or "")
        cleaned = _strip_fence_and_think(raw)
        if not cleaned:
            return None
        parsed = _EpisodeEncodeArgs.model_validate_json(cleaned)
        return EncodedEpisodePayload(
            episode_summary=parsed.episode_summary[:80],
            entities=[e[:64] for e in parsed.entities[:8]],
            fact_changes=[
                EncodedFactChange(
                    subject=f.subject[:64],
                    attribute=f.attribute[:64],
                    value=f.value[:120],
                    fact_text=f.fact_text[:160],
                    supersedes_previous=f.supersedes_previous,
                    confidence=f.confidence,
                )
                for f in parsed.fact_changes[:6]
            ],
            solved_by_actor_id=actor_id if objective_success is True else None,
            solved_by_label=(parsed.solved_by_label or "")[:64] if objective_success is True else "",
            importance=parsed.importance,
        )
    except (ValidationError, ValueError, Exception) as exc:
        _LOG.warning("Fast-model async episode encoding skipped (%s)", type(exc).__name__)
        return None
