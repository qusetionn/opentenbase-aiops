"""模块一：智能问答助手。

流程：问题 → 知识库检索（错误码优先）→ 拼上下文 → LLM 生成回答。
LLM 不可用时退化为「知识库结构化答案」，功能不中断。

多模态输入：
- 文本（直接提问）
- 日志（粘贴报错日志，自动抽取关键行）
- 图片（错误截图，需配置 vision 段的视觉模型；未配置时明确告知并引导粘贴文本）
"""
from __future__ import annotations

import re
from typing import Any

from .. import knowledge, llm

_LOG_HINT = re.compile(
    r"(ERROR|FATAL|WARNING|DETAIL|HINT|CONTEXT|NOTICE)\s*:?", re.I
)


def ask(question: str, top_k: int = 4, use_llm: bool = True) -> dict[str, Any]:
    q = (question or "").strip()
    if not q:
        return {"ok": False, "error": "问题不能为空"}

    hits = knowledge.search(q, top_k=top_k)
    codes = sorted(knowledge.extract_codes(q))

    answer, source = None, "rule"
    if use_llm and llm.available():
        ctx = knowledge.context_block(hits, 6000)
        prompt = (
            f"用户问题：{q}\n\n"
            f"从知识库检索到的相关案例：\n{ctx or '（没有命中相关案例）'}\n\n"
            "请按下面结构回答：\n"
            "1. **结论**：一句话说清这是什么问题。\n"
            "2. **原因**：结合 OpenTenBase 的架构解释为什么会这样。\n"
            "3. **处理步骤**：编号列出，每条尽量给出可直接执行的命令或 SQL。\n"
            "4. **验证**：给出确认问题已解决的 SQL 或命令。\n"
            "如果知识库里的案例和问题不匹配，就基于 OpenTenBase 原理回答，并说明这是推断；"
            "绝对不要编造报错码、系统表字段或参数名。控制在 600 字以内。"
        )
        answer = llm.chat_or_none(llm.BASE_SYSTEM, prompt)
        if answer:
            source = "llm"

    if not answer:
        answer = _rule_answer(q, hits)

    return {
        "ok": True,
        "question": q,
        "answer": answer,
        "source": source,
        "detected_codes": codes,
        "sources": [
            {"id": r["case"]["id"], "title": r["case"]["title"],
             "category": r["case"]["category"], "score": r["score"],
             "code_hit": r["code_hit"], "matched": r["matched_terms"]}
            for r in hits
        ],
        "retrieval_confidence": round(hits[0]["score"], 2) if hits else 0,
    }


def _rule_answer(q: str, hits: list[dict[str, Any]]) -> str:
    if not hits:
        return ("知识库里没有检索到匹配的案例，且当前未启用大模型。\n\n"
                "建议把完整的报错文本（含 ERROR 行、DETAIL 行、执行过的 SQL）贴出来，"
                "或到知识库里按分类浏览。")
    lines = []
    for i, r in enumerate(hits[:3], 1):
        c = r["case"]
        lines.append(f"### 案例{i}：{c['title']}（{c['category']}）")
        if c.get("codes"):
            lines.append(f"**报错码**：{', '.join(c['codes'])}")
        lines.append(f"**现象**：{c.get('symptom', '')}")
        lines.append(f"**原因**：{c.get('cause', '')}")
        lines.append("**处理步骤**：")
        for j, s in enumerate(c.get("fix", []), 1):
            lines.append(f"{j}. {s}")
        if c.get("verify"):
            lines.append("**验证**：")
            lines.append("```sql")
            lines.append(c["verify"])
            lines.append("```")
        if c.get("evidence"):
            lines.append(f"**实测证据**：{c['evidence']}")
        lines.append("")
    return "\n".join(lines)


def ask_log(log_text: str, use_llm: bool = True) -> dict[str, Any]:
    """从粘贴的日志里自动抽取报错行再提问。"""
    text = (log_text or "").strip()
    if not text:
        return {"ok": False, "error": "日志内容为空"}
    lines = [ln for ln in text.splitlines() if ln.strip()]
    key_lines = [ln for ln in lines if _LOG_HINT.search(ln)]
    core = key_lines if key_lines else lines
    # 只保留最有信息量的若干行，避免把整篇日志塞给模型
    question = "\n".join(core[:12])[:2000]
    r = ask(question, top_k=4, use_llm=use_llm)
    r["extracted_lines"] = len(core)
    r["input_mode"] = "log"
    return r


def ask_image(image_b64: str, mime: str, hint: str = "", use_llm: bool = True) -> dict[str, Any]:
    """错误截图诊断（多模态通道）。"""
    from .. import config  # noqa: PLC0415

    v = config.vision_cfg()
    if not (v.get("enabled") and v.get("model")):
        return {
            "ok": False,
            "input_mode": "image",
            "error": "当前未配置视觉模型（config.json 的 vision 段），无法直接识别截图。",
            "hint": "请把截图里的报错文本复制粘贴到「日志/文本」通道；"
                    "或配置任意 OpenAI 兼容的视觉模型（如 gpt-4o、qwen-vl）后重试。",
        }
    prompt = (
        "这是一张数据库运维的报错截图。请：\n"
        "1. 逐字提取截图里的报错信息（保留 ERROR / DETAIL / HINT 等前缀和错误码）。\n"
        "2. 判断这是什么问题。\n"
        "3. 给出处理步骤。\n"
        + (f"用户补充说明：{hint}\n" if hint else "")
    )
    text = llm.analyze_image(image_b64, mime, prompt)
    if not text:
        return {"ok": False, "input_mode": "image",
                "error": "视觉模型调用失败，请改用文本通道。"}
    return {"ok": True, "input_mode": "image", "answer": text, "source": "vision",
            "sources": [], "detected_codes": sorted(knowledge.extract_codes(text))}


def list_cases() -> dict[str, Any]:
    cases = knowledge.all_cases()
    return {
        "ok": True,
        "total": len(cases),
        "categories": sorted({c["category"] for c in cases}),
        "cases": [
            {"id": c["id"], "title": c["title"], "category": c["category"],
             "codes": c.get("codes", [])} for c in cases
        ],
    }


def get_case(cid: str) -> dict[str, Any]:
    c = knowledge.by_id(cid)
    return {"ok": bool(c), "case": c} if c else {"ok": False, "error": f"案例 {cid} 不存在"}
