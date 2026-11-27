"""知识库检索：错误码精确匹配 + 关键词打分（TF-IDF 变体）。

为什么不用向量检索：本项目知识库只有几十条、且条目里带大量专有名词和报错码，
精确的报错码匹配 + 关键词权重比向量召回更准、更快、更可解释（前端能显示命中了哪些词）。
如果知识库增长到几千条以上，可以在这里把 search() 换成 embedding 检索，接口不变。
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

_KB_PATH = Path(__file__).resolve().parent.parent / "knowledge" / "cases.json"

_cases: list[dict[str, Any]] | None = None
_doc_terms: list[set[str]] | None = None
_idf: dict[str, float] | None = None

_CODE_RE = re.compile(r"\b(?:[0-9]{5}|[0-9][0-9A-Z]{4}|[A-Z0-9]{5})\b")
_ASCII_WORD = re.compile(r"[a-z][a-z0-9_]{1,}")


def _tokenize(text: str) -> set[str]:
    """ASCII 按词切，中文按 2-gram 切。"""
    if not text:
        return set()
    t = text.lower()
    toks: set[str] = set(_ASCII_WORD.findall(t))
    # 中文 2-gram
    for chunk in re.findall(r"[\u4e00-\u9fff]+", t):
        if len(chunk) == 1:
            toks.add(chunk)
        for i in range(len(chunk) - 1):
            toks.add(chunk[i : i + 2])
    return toks


def extract_codes(text: str) -> set[str]:
    return set(_CODE_RE.findall((text or "").upper()))


def _case_text(c: dict[str, Any]) -> str:
    parts = [
        c.get("title", ""),
        c.get("category", ""),
        " ".join(c.get("keywords", [])),
        c.get("symptom", ""),
        c.get("cause", ""),
        " ".join(c.get("fix", [])),
        " ".join(c.get("codes", [])),
        c.get("evidence", ""),
    ]
    return "\n".join(parts)


def load() -> list[dict[str, Any]]:
    global _cases, _doc_terms, _idf
    if _cases is not None:
        return _cases
    with _KB_PATH.open(encoding="utf-8") as f:
        data = json.load(f)
    _cases = data["cases"]
    _doc_terms = [_tokenize(_case_text(c)) for c in _cases]
    # IDF
    n = len(_cases)
    df: dict[str, int] = {}
    for terms in _doc_terms:
        for t in terms:
            df[t] = df.get(t, 0) + 1
    _idf = {t: math.log((n + 1) / (d + 0.5)) + 1.0 for t, d in df.items()}
    return _cases


def meta() -> dict[str, Any]:
    p = _KB_PATH
    return {
        "path": str(p),
        "count": len(load()),
        "categories": sorted({c["category"] for c in load()}),
    }


def all_cases() -> list[dict[str, Any]]:
    return load()


def by_id(cid: str) -> dict[str, Any] | None:
    for c in load():
        if c["id"] == cid:
            return c
    return None


def search(query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """返回 [{case, score, matched_terms, code_hit}]，按分数降序。"""
    load()
    assert _doc_terms is not None and _idf is not None
    qt = _tokenize(query)
    qcodes = extract_codes(query)
    qlow = (query or "").lower()

    results = []
    for idx, case in enumerate(_cases or []):
        score = 0.0
        matched: set[str] = set()

        # 1) 报错码精确命中 —— 最强信号
        ccodes = {str(x).upper() for x in case.get("codes", [])}
        code_hit = bool(qcodes & ccodes)
        if code_hit:
            score += 40.0
            matched |= qcodes & ccodes
        # 报错码出现在 symptom 文本里也算
        for code in qcodes - ccodes:
            if code in _case_text(case).upper():
                score += 18.0
                matched.add(code)

        # 2) 词项 TF-IDF
        terms = _doc_terms[idx]
        for t in qt:
            if t in terms:
                w = _idf.get(t, 1.0)
                # 关键词表命中额外加权（人工标注过，比正文更可信）
                if t in _tokenize(" ".join(case.get("keywords", []))):
                    w *= 1.8
                score += w
                matched.add(t)

        # 3) 标题/症状 子串命中（应对中文长句）
        title = case.get("title", "").lower()
        symptom = case.get("symptom", "").lower()
        for frag in _fragments(query):
            if len(frag) >= 3 and frag in title:
                score += 6.0
                matched.add(frag)
            elif len(frag) >= 4 and frag in symptom:
                score += 3.0
                matched.add(frag)

        # 4) 整句包含关键报错片段
        if qlow.strip() and qlow.strip() in _case_text(case).lower():
            score += 10.0

        if score > 0:
            results.append(
                {
                    "case": case,
                    "score": round(score, 2),
                    "matched_terms": sorted(matched)[:14],
                    "code_hit": code_hit,
                }
            )

    results.sort(key=lambda r: (-r["score"], r["case"]["id"]))
    return results[:top_k]


def _fragments(query: str) -> list[str]:
    """把查询切成若干候选片段，用于子串匹配。"""
    q = (query or "").lower()
    frags = [f for f in re.split(r"[\s,，。；;:：\n\t]+", q) if f]
    # 再加一些较长的连续中文片段
    for chunk in re.findall(r"[\u4e00-\u9fff]{4,}", q):
        frags.append(chunk)
    return frags


def context_block(results: list[dict[str, Any]], max_chars: int = 6000) -> str:
    """把检索到的案例拼成给 LLM 的上下文。"""
    out = []
    total = 0
    for i, r in enumerate(results, 1):
        c = r["case"]
        block = (
            f"【案例{i}】{c['title']}（分类：{c['category']}，id={c['id']}）\n"
            f"- 报错码：{', '.join(c.get('codes') or ['无'])}\n"
            f"- 现象：{c.get('symptom', '')}\n"
            f"- 原因：{c.get('cause', '')}\n"
            f"- 处理步骤：\n"
            + "\n".join(f"  {j}. {s}" for j, s in enumerate(c.get("fix", []), 1))
            + f"\n- 验证：{c.get('verify', '')}\n"
            + (f"- 实测证据：{c['evidence']}\n" if c.get("evidence") else "")
        )
        if total + len(block) > max_chars:
            break
        out.append(block)
        total += len(block)
    return "\n".join(out)
