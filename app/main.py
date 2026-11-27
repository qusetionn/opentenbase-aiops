"""OpenTenBase AIOps 平台 —— FastAPI 入口。

统一原则：
- 所有接口都返回 JSON，异常统一包装成 {ok:false, error}，前端不会因为一个模块报错而白屏；
- 诊断类接口都带 narrative + narrative_source（llm / rule），前端能显示"这条结论是大模型给的还是规则引擎给的"；
- 有副作用的操作（终止会话、改 GUC）都要求显式 confirm。
"""
from __future__ import annotations

import base64
from typing import Any

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, knowledge, llm
from .modules import health, qa, session_diag, slow_query, sql_audit

app = FastAPI(title="OpenTenBase AIOps", version="1.0.0",
              description="基于 OpenTenBase + LLM 的智能运维平台")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

WEB_DIR = config.ROOT / "web"
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


# ---------------------------------------------------------------- 通用包装

def _wrap(fn, *a, **kw) -> JSONResponse:
    try:
        return JSONResponse(fn(*a, **kw))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(
            {"ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}"}, status_code=200)


class QAReq(BaseModel):
    question: str
    use_llm: bool = True


class LogReq(BaseModel):
    log_text: str
    use_llm: bool = True


class SQLReq(BaseModel):
    sql: str
    use_llm: bool = True
    with_analyze: bool = True


class AuditReq(BaseModel):
    sql: str
    use_llm: bool = True


class TermReq(BaseModel):
    pid: int
    confirm: bool = False


class AskHealthReq(BaseModel):
    question: str


class GucReq(BaseModel):
    threshold_ms: int = 500


# ---------------------------------------------------------------- 元信息

@app.get("/")
def index():
    p = WEB_DIR / "index.html"
    if p.exists():
        return FileResponse(str(p))
    return JSONResponse({"ok": False, "error": "web/index.html 不存在"})


@app.get("/api/meta")
def meta():
    def _f():
        nodes = db.nodes()
        return {
            "ok": True,
            "app": {"name": "OpenTenBase AIOps", "version": "1.0.0"},
            "cluster": {
                "version": db.server_version(),
                "cn": config.cluster()["cn"],
                "nodes": nodes,
                "ping": {n: db.ping(n) for n in ["cn", "dn0001", "dn0002"]},
            },
            "llm": llm.stats(),
            "knowledge": knowledge.meta(),
            "sampler": {"running": slow_query.sampler.running,
                        "last_tick": slow_query.sampler.last_tick,
                        "samples": slow_query.sampler.samples},
        }
    return _wrap(_f)


# ---------------------------------------------------------------- 模块二：健康巡检

@app.get("/api/health/checks")
def health_checks():
    return _wrap(health.inspect)


@app.post("/api/health/report")
def health_report(use_llm: bool = True):
    return _wrap(health.report, use_llm=use_llm)


@app.post("/api/health/ask")
def health_ask(req: AskHealthReq):
    return _wrap(health.diagnose_from_question, req.question)


# ---------------------------------------------------------------- 模块三：会话诊断

@app.get("/api/sessions")
def sessions():
    def _f():
        return {"ok": True,
                "sessions": session_diag.sessions(30),
                "blocking_pairs": session_diag.blocking_pairs(),
                "idle_transactions": session_diag.idle_transactions()}
    return _wrap(_f)


@app.post("/api/sessions/diagnose")
def sessions_diagnose(use_llm: bool = True, focus: str | None = None):
    return _wrap(session_diag.diagnose, focus)


@app.post("/api/sessions/terminate")
def sessions_terminate(req: TermReq):
    return _wrap(session_diag.terminate, req.pid, req.confirm)


# ---------------------------------------------------------------- 模块四：慢查询

@app.get("/api/slow/history")
def slow_history():
    return _wrap(lambda: {"ok": True, "stats": slow_query.history_stats(),
                          "items": slow_query.history(50)})


@app.get("/api/slow/live")
def slow_live(threshold_ms: int = 500):
    return _wrap(lambda: {"ok": True, "items": slow_query.live_long_queries(threshold_ms)})


@app.get("/api/slow/log")
def slow_log(limit: int = 30):
    return _wrap(lambda: {"ok": True, **slow_query.log_slow(limit)})


@app.post("/api/slow/diagnose")
def slow_diagnose(req: SQLReq):
    return _wrap(slow_query.diagnose, req.sql, req.with_analyze, req.use_llm)


@app.post("/api/slow/enable-log")
def slow_enable_log(req: GucReq):
    return _wrap(slow_query.enable_slow_log, req.threshold_ms)


@app.post("/api/slow/capture")
def slow_capture():
    return _wrap(lambda: {"ok": True, "new": slow_query.sampler.capture_once(),
                          "stats": slow_query.history_stats()})


@app.post("/api/slow/clear")
def slow_clear():
    return _wrap(slow_query.clear_history)


# ---------------------------------------------------------------- 模块五：SQL 审核

@app.post("/api/audit")
def audit(req: AuditReq):
    return _wrap(sql_audit.audit, req.sql, req.use_llm)


# ---------------------------------------------------------------- 模块一：智能问答

@app.post("/api/qa/ask")
def qa_ask(req: QAReq):
    return _wrap(qa.ask, req.question, 4, req.use_llm)


@app.post("/api/qa/log")
def qa_log(req: LogReq):
    return _wrap(qa.ask_log, req.log_text, req.use_llm)


@app.post("/api/qa/image")
async def qa_image(file: UploadFile = File(...), hint: str = Form("")):
    def _f():
        raw = file.file.read()
        if len(raw) > 8 * 1024 * 1024:
            return {"ok": False, "error": "图片超过 8MB"}
        b64 = base64.b64encode(raw).decode()
        mime = file.content_type or "image/png"
        return qa.ask_image(b64, mime, hint)
    return _wrap(_f)


@app.get("/api/knowledge/cases")
def kb_cases():
    return _wrap(qa.list_cases)


@app.get("/api/knowledge/case/{cid}")
def kb_case(cid: str):
    return _wrap(qa.get_case, cid)


# ---------------------------------------------------------------- 生命周期

@app.on_event("startup")
def _startup():
    slow_query.sampler.start()


@app.on_event("shutdown")
def _shutdown():
    slow_query.sampler.stop()
    db.close()
