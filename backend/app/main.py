"""
场序控制面：只回 title/summary/lines/table/report/ok，禁止把原始结构包甩给页面。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Body, Query
from fastapi.middleware.cors import CORSMiddleware

from harness import dual_slot, edge, suite

app = FastAPI(title="场序", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def ui_only(payload: dict) -> dict:
    out: dict[str, Any] = {
        "title": payload.get("title") or "",
        "summary": payload.get("summary") or "",
        "lines": list(payload.get("lines") or []),
    }
    if payload.get("table") is not None:
        out["table"] = payload["table"]
    if payload.get("report"):
        out["report"] = payload["report"]
    if "ok" in payload:
        out["ok"] = bool(payload["ok"])
    if "edge" in payload:
        out["edge"] = payload["edge"]
    return out


@app.get("/api/health")
def health():
    return ui_only(
        {
            "title": "健康",
            "summary": "场序控制面可用",
            "lines": ["扫描线时序观测就绪"],
            "ok": True,
        }
    )


@app.get("/api/catalog")
def api_catalog():
    return ui_only(suite.catalog_view())


@app.post("/api/hline")
def api_hline():
    return ui_only(suite.run_simulation())


@app.get("/api/vline")
def api_vline():
    return ui_only(suite.vline_view())


@app.get("/api/sync")
def api_sync():
    return ui_only(suite.sync_view())


@app.post("/api/porch")
def api_porch():
    return ui_only(suite.run_porch())


@app.get("/api/window")
def api_window():
    return ui_only(suite.window_view())


@app.get("/api/coords")
def api_coords():
    return ui_only(suite.coords_view())


@app.get("/api/edge")
def api_edge_get(edge_name: str | None = Query(default=None, alias="edge")):
    # ?edge=hold 只临时查看对面听边的台账，不改持久选择；翻边落盘用 POST。
    return ui_only(edge.edge_view(edge_name))


@app.post("/api/edge")
def api_edge_post(payload: dict = Body(default_factory=dict)):
    chosen = payload.get("edge") or payload.get("policy") or payload.get("listen")
    if chosen:
        try:
            edge.select_edge(str(chosen), source="api")
        except ValueError as exc:
            return ui_only(
                {
                    "title": "清场听边",
                    "summary": f"未知听边：{chosen}",
                    "lines": [str(exc)],
                    "ok": False,
                }
            )
    # 翻边后重跑两边全矩阵判定并落盘，保证坐标校尺/通关总页读到同一选择。
    result = edge.verify()
    view = edge.edge_view()
    view["summary"] = (
        f"听边已切到 {edge.EDGE_CN[edge.resolve_edge()]}（{edge.resolve_edge()}）；"
        f"台账判定 {sum(1 for c in result['checks'] if c['ok'])}/{len(result['checks'])} 通过，"
        f"全矩阵 ok={result['ok']}"
    )
    view["ok"] = bool(view["ok"] and result["ok"])
    return ui_only(view)


@app.post("/api/mid")
def api_mid():
    return ui_only(suite.run_mid())


@app.post("/api/synth")
def api_synth():
    return ui_only(suite.run_synth())


@app.get("/api/dual")
def api_dual():
    return ui_only(dual_slot.dual_view())


@app.post("/api/neighbor")
def api_neighbor():
    return ui_only(suite.run_neighbor())


@app.post("/api/suite")
def api_suite():
    return ui_only(suite.run_suite())


@app.get("/api/guide")
def api_guide():
    return ui_only(suite.guide_view())
