"""Prompt construction and profile loading."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from .model import Job, list_text, rate_text


DEFAULT_PROFILE = """求职者档案：
- 正在寻找可远程完成、时间安排相对灵活的兼职或项目制工作。
- 偏好数据整理、文本处理、内容审核、信息检索、Python 自动化等通用技能任务。
- 不接受：需要线下到岗、固定时段全职在线、方言或外语口语、专业执业资质（医师/律师/注册会计师等）的工作。
- 纯体力拍摄/录屏类视为低价值。
- 竞争度：同等条件下申请人数越少越优先；几百上千人申请的条目应明显降星。"""

OUTPUT_RULES = """评分要求：
1. 每个候选项给一个 0-10 的整数星，不要小数。
2. reason 用中文，不超过 40 字。
3. 只输出一个 JSON 数组，不要 Markdown 代码块，不要任何解释或前后缀。
4. 数组元素格式：{"id":"...","stars":7,"reason":"..."}"""


def load_profile(path: Path | None) -> str:
    """Load a custom profile, or return the built-in profile when unset."""

    if path is None:
        return DEFAULT_PROFILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError(f"scoring profile not found: {path}") from None
    except OSError as exc:
        raise ValueError(
            f"cannot read scoring profile {path}: {type(exc).__name__}"
        ) from None
    if not text.strip():
        raise ValueError(f"scoring profile {path} is empty")
    return text.strip()


def _clean(value: object) -> str:
    if value is None:
        return ""
    return (
        str(value)
        .replace("|", "/")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .strip()
    )


def build_prompt(
    profile_text: str,
    candidates: Sequence[Job],
    *,
    output_rules: str = OUTPUT_RULES,
) -> str:
    """Build the single scoring prompt for a list of normalized jobs."""

    if not candidates:
        raise ValueError("cannot build a scoring prompt without candidates")
    if not isinstance(profile_text, str) or not profile_text.strip():
        raise ValueError("scoring profile cannot be empty")

    lines = [
        "你是招聘机会评分员。请严格按下面的求职者档案，"
        "对每个候选项给出 0-10 的整数星级（10 = 最值得投递）。",
        "",
        profile_text.strip(),
        "",
        output_rules.strip(),
        "",
        "候选项"
        "（id | 项目号 | 名称 | 时薪 | 申请人数 | 设备 | 领域 | 类型）：",
    ]
    for job in candidates:
        lines.append(
            " | ".join(
                [
                    _clean(job.id) or "—",
                    _clean(job.raw.get("projectDisplayId")) or "—",
                    _clean(job.title) or "未命名招募",
                    rate_text(job),
                    _clean(job.applicants) or "—",
                    list_text(job.devices),
                    list_text(job.tags),
                    _clean(job.raw.get("itemType")) or "—",
                ]
            )
        )
    return "\n".join(lines)


__all__ = [
    "DEFAULT_PROFILE",
    "OUTPUT_RULES",
    "build_prompt",
    "load_profile",
]
