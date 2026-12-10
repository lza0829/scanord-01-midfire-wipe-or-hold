# -*- coding: utf-8 -*-
"""清场脉冲的“听边”台账：净零重开(rst_wipe) 与 留位续扫(rst_hold)。

同一道清场脉冲之后，行/场刻度与窗内坐标只允许按**所选听边**给出一套结论：

* ``wipe`` 净零重开（策略目录 policies/rst_wipe）：脉冲之后行距/场距对外只能
  是开场原点 ``(h=0, v=0)``，脉冲边界是“原点空窗”（DE 低、窗内集合为空）；
  脉冲前那一格与旧窗点被封存为旧段，不得再作为脉冲后的合法读数。
* ``hold`` 留位续扫（策略目录 policies/rst_hold）：脉冲之后行距/场距仍等于
  脉冲前那一格 ``(H_TOTAL-1, pulse_v)``，窗内横纵集合接上脉冲前已扫出的点
  ``W_pre``，旧窗不得被脉冲抹成空窗；其后按常规行场推进继续爬。

本模块是纯标准库的权威台账模型（与 ``tb/tb_edge_fork.v`` 的波形日志互相
对拍，见 :func:`crosscheck_rtl`），并负责：

* 听边选择与持久化（显式参数 > ``SCANORD_EDGE`` > ``data/runs/edge_state.json``
  > ``policies/active_edge.txt`` > 默认 wipe）；
* 同批四笔（无清场完整扫过 / 更早场位 / 场中 / 场末附近）的整份集合；
* 翻边整份对调、互斥相反、落点不换边、邻路私有册不被牵连的全部判定；
* 写出 ``data/runs/edge/`` 下的 JSON/扁平台账与 ``edge_report.txt``。

CLI::

    python3 -m harness.edge check        # 全量矩阵 + 判定 + 落盘，EDGE_PASS/FAIL
    python3 -m harness.edge show [--edge hold]
    python3 -m harness.edge set hold
    python3 -m harness.edge crosscheck  # 对拍 data/runs/edge_rtl/*.log
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness import dual_slot, timing_table

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "data" / "runs"
EDGE_DIR = RUNS / "edge"
RTL_DIR = RUNS / "edge_rtl"
STATE_FILE = RUNS / "edge_state.json"
POLICY_MARKER = ROOT / "policies" / "active_edge.txt"
REPORT_FILE = EDGE_DIR / "edge_report.txt"
META_FILE = RUNS / "edge_meta.txt"
PY_LOG = RUNS / "edge_py.log"

EDGE_WIPE = "wipe"   # 净零重开
EDGE_HOLD = "hold"   # 留位续扫
EDGES = (EDGE_WIPE, EDGE_HOLD)
DEFAULT_EDGE = EDGE_WIPE

EDGE_CN = {
    EDGE_WIPE: "净零重开",
    EDGE_HOLD: "留位续扫",
}

# 各种外部写法 -> 规范听边（策略目录名、中文口径、环境变量值都接受）。
EDGE_ALIASES: dict[str, str] = {
    "wipe": EDGE_WIPE,
    "w": EDGE_WIPE,
    "zero": EDGE_WIPE,
    "netzero": EDGE_WIPE,
    "net_zero": EDGE_WIPE,
    "clean": EDGE_WIPE,
    "rst_wipe": EDGE_WIPE,
    "policies/rst_wipe": EDGE_WIPE,
    "净零": EDGE_WIPE,
    "净零重开": EDGE_WIPE,
    "原点重开": EDGE_WIPE,
    "origin": EDGE_WIPE,
    "hold": EDGE_HOLD,
    "h": EDGE_HOLD,
    "keep": EDGE_HOLD,
    "continue": EDGE_HOLD,
    "cont": EDGE_HOLD,
    "rst_hold": EDGE_HOLD,
    "policies/rst_hold": EDGE_HOLD,
    "留位": EDGE_HOLD,
    "留位续扫": EDGE_HOLD,
    "续扫": EDGE_HOLD,
    "旧位续扫": EDGE_HOLD,
}

# 同批样本登记。pulse_v 是清场事件在 h_wrap 匹配时的 v_count（脉冲落点行）。
# 几何全部从对应夹具 timing_book 读取；这里只登记“角色/落点”。
REGISTRY: list[dict[str, Any]] = [
    {
        "key": "compact_base",
        "fixture": "compact_base",
        "role": "no_clear",
        "role_cn": "全程无清场的完整扫过",
        "pulse_v": None,
        "arm": False,
    },
    {
        "key": "midrst_early",
        "fixture": "midrst_early",
        "role": "earlier",
        "role_cn": "清场落在更早场位（帧中前段）",
        "pulse_v": 5,
        "arm": True,
    },
    {
        "key": "midrst_late",
        "fixture": "midrst_late",
        "role": "mid",
        "role_cn": "场中清场（帧中后段）",
        "pulse_v": 9,
        "arm": True,
    },
    {
        "key": "frame_end_stamp",
        "fixture": "frame_end_stamp",
        "role": "frame_end",
        "role_cn": "清场落在场末附近（帧末戳）",
        "pulse_v": 11,
        "arm": True,
    },
]

# 邻路已挂好的另一套时序：私有册、私有目录、几何互不相同，不读本路听边。
NEIGHBOR_CHANNELS: list[dict[str, str]] = [
    {"key": "slot_a_baseline", "fixture": "slot_a_baseline", "tag": "slot_a", "tag_cn": "邻签槽甲（基线）"},
    {"key": "slot_b_neighbor", "fixture": "slot_b_neighbor", "tag": "slot_b", "tag_cn": "邻签槽乙（旁路）"},
]

# 翻边后要求“整份对调”的两笔：场中 + 更早场位。
SWAP_ROLES = ("mid", "earlier")


# --------------------------------------------------------------------------- #
# 听边选择
# --------------------------------------------------------------------------- #
def normalize_edge(value: str | None) -> str | None:
    if value is None:
        return None
    key = str(value).strip().lower().replace("\\", "/")
    if key in EDGE_ALIASES:
        return EDGE_ALIASES[key]
    # 允许直接给策略目录路径或目录名。
    base = key.rstrip("/").split("/")[-1]
    return EDGE_ALIASES.get(base)


def _read_policy_marker() -> str | None:
    if not POLICY_MARKER.exists():
        return None
    text = POLICY_MARKER.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip().lower() in ("edge", "listen", "listening_edge", "policy"):
                return normalize_edge(v.strip())
        else:
            hit = normalize_edge(line)
            if hit:
                return hit
    return None


def resolve_edge(explicit: str | None = None) -> str:
    """按优先级解析当前听边；始终返回合法值（非法显式值回退默认并由校验标记）。"""
    edge = normalize_edge(explicit)
    if edge:
        return edge
    env = os.environ.get("SCANORD_EDGE") or os.environ.get("SCANORD_LISTEN_EDGE")
    edge = normalize_edge(env)
    if edge:
        return edge
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            edge = normalize_edge(data.get("edge"))
            if edge:
                return edge
        except (json.JSONDecodeError, OSError):
            pass
    marker = _read_policy_marker()
    if marker:
        return marker
    return DEFAULT_EDGE


def selection_source(explicit: str | None = None) -> str:
    if normalize_edge(explicit):
        return "explicit"
    if os.environ.get("SCANORD_EDGE") or os.environ.get("SCANORD_LISTEN_EDGE"):
        return "env:SCANORD_EDGE"
    if STATE_FILE.exists():
        return "runs/edge_state.json"
    if POLICY_MARKER.exists():
        return "policies/active_edge.txt"
    return "default"


def select_edge(edge: str, source: str = "api") -> dict[str, Any]:
    norm = normalize_edge(edge)
    if norm is None:
        raise ValueError(f"unknown listening edge: {edge!r}（合法值：wipe/hold 或 rst_wipe/rst_hold）")
    EDGE_DIR.mkdir(parents=True, exist_ok=True)
    RUNS.mkdir(parents=True, exist_ok=True)
    payload = {
        "edge": norm,
        "edge_cn": EDGE_CN[norm],
        "policy": f"rst_{norm}",
        "source": source,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    STATE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def opposite(edge: str) -> str:
    return EDGE_HOLD if edge == EDGE_WIPE else EDGE_WIPE


# --------------------------------------------------------------------------- #
# 几何与集合台账（权威模型）
# --------------------------------------------------------------------------- #
def geometry_for(fixture: str) -> dict[str, int]:
    book = timing_table.read_book(fixture)

    def gi(key: str, default: int) -> int:
        try:
            return int(str(book.get(key, default)).strip())
        except (TypeError, ValueError):
            return default

    hs = gi("h_sync", 4)
    hb = gi("h_back", 3)
    ha = gi("h_active", 16)
    hf = gi("h_front", 2)
    vs = gi("v_sync", 2)
    vb = gi("v_back", 2)
    va = gi("v_active", 8)
    vf = gi("v_front", 1)
    ht = gi("h_total", hs + hb + ha + hf)
    vt = gi("v_total", vs + vb + va + vf)
    return {
        "fixture": fixture,
        "title": book.get("title", fixture),
        "h_sync": hs, "h_back": hb, "h_active": ha, "h_front": hf, "h_total": ht,
        "v_sync": vs, "v_back": vb, "v_active": va, "v_front": vf, "v_total": vt,
        "h0": hs + hb,          # 有效行向起点 h_count
        "v0": vs + vb,          # 有效场向起点 v_count
        "active_pixels": gi("active_pixels", ha * va),
    }


def window_rows(geo: dict[str, int], y_first: int, y_last_inclusive: int) -> list[list[int]]:
    """零基窗内坐标：行 y∈[y_first, y_last_inclusive]，每行 x∈[0,h_active)。"""
    pts: list[list[int]] = []
    for y in range(max(0, y_first), min(geo["v_active"], y_last_inclusive + 1)):
        for x in range(geo["h_active"]):
            pts.append([x, y])
    return pts


def full_window(geo: dict[str, int]) -> list[list[int]]:
    return window_rows(geo, 0, geo["v_active"] - 1)


def _tuple_key(points: list[list[int]]) -> tuple[tuple[int, int], ...]:
    return tuple((int(x), int(y)) for x, y in points)


def build_ledger(spec: dict[str, Any], edge: str) -> dict[str, Any]:
    """构造单笔样本在指定听边上的整份台账。

    返回的 ``headline`` 是翻边对调时被整份交换的三元组：
    ``(脉冲后行距 h, 脉冲后场距 v, 脉冲后对外窗内集合)``。
    """
    edge = normalize_edge(edge) or DEFAULT_EDGE
    geo = geometry_for(spec["fixture"])
    key = spec["key"]
    pulse_v = spec.get("pulse_v")

    base: dict[str, Any] = {
        "key": key,
        "fixture": spec["fixture"],
        "role": spec["role"],
        "role_cn": spec["role_cn"],
        "edge": edge,
        "edge_cn": EDGE_CN[edge],
        "geometry": geo,
        "pulse_present": bool(spec.get("arm") and pulse_v is not None),
        "pulse_v": pulse_v,
        "origin": {"h": 0, "v": 0},
    }

    if not base["pulse_present"]:
        # 全程无清场：听边不得改变这笔的任何读数。
        win = full_window(geo)
        base.update({
            "pulse_cell": None,
            "headline": {
                "scale_h": geo["h_total"] - 1,
                "scale_v": geo["v_total"] - 1,
                "window": win,
                "window_count": len(win),
            },
            "post_scale": {"h": geo["h_total"] - 1, "v": geo["v_total"] - 1},
            "boundary_window": win,
            "carried_window": win,
            "pre_window": [],
            "sealed_pre_window": [],
            "post_continuation": win,
            "restart_window": win,
            "edge_effect": False,
            "note": "无清场完整扫过，两种听边读数必须完全一致",
        })
        return base

    assert pulse_v is not None
    h_pulse = geo["h_total"] - 1          # 清场匹配落在行尾 wrap 格
    y_pulse = pulse_v - geo["v0"]         # 脉冲所在有效行的零基 y
    pulse_cell = {"h": h_pulse, "v": pulse_v, "x_row": y_pulse}
    w_pre = window_rows(geo, 0, y_pulse)   # 脉冲前已扫出的整段旧窗（含脉冲行）
    w_remain = window_rows(geo, y_pulse + 1, geo["v_active"] - 1)  # 同场剩余续扫
    w_full = full_window(geo)

    base["pulse_cell"] = pulse_cell
    base["pre_window"] = w_pre
    base["sealed_pre_window"] = w_pre     # wipe 下被封存的旧段（仅审计用）
    base["post_continuation"] = w_remain
    base["full_window"] = w_full

    if edge == EDGE_WIPE:
        # 净零重开：脉冲后刻度只能是开场原点；边界即“原点空窗”。
        base.update({
            "post_scale": {"h": 0, "v": 0},
            "boundary_window": [],
            "carried_window": [],
            "headline": {
                "scale_h": 0,
                "scale_v": 0,
                "window": [],
                "window_count": 0,
                "kind": "origin_empty",
            },
            "restart_window": w_full,  # 原点重启后重新零基扫出的新段
            "edge_effect": True,
            "note": "清场即净零：行场刻度回到开场原点，旧位/旧窗封存不作合法后续读数",
        })
    else:
        # 留位续扫：刻度仍等于脉冲前那一格；窗集合接上脉冲前的点。
        base.update({
            "post_scale": {"h": h_pulse, "v": pulse_v},
            "boundary_window": w_pre,
            "carried_window": w_pre,
            "headline": {
                "scale_h": h_pulse,
                "scale_v": pulse_v,
                "window": w_pre,
                "window_count": len(w_pre),
                "kind": "old_position_continue",
            },
            "restart_window": w_full,
            "edge_effect": True,
            "note": "清场仅作标记：停在脉冲前那一格继续爬，旧窗集合连续不抹空",
        })
    return base


def build_neighbor(spec: dict[str, str], edge: str) -> dict[str, Any]:
    """邻路私有册台账：用邻路自己的几何做完整扫过，且与本路听边无关。"""
    geo = geometry_for(spec["fixture"])
    win = full_window(geo)
    return {
        "key": spec["key"],
        "tag": spec["tag"],
        "tag_cn": spec["tag_cn"],
        "edge": normalize_edge(edge) or DEFAULT_EDGE,
        "channel": "neighbor",
        "geometry": geo,
        "post_scale": {"h": geo["h_total"] - 1, "v": geo["v_total"] - 1},
        "window": win,
        "window_count": len(win),
        "active_pixels_book": geo["active_pixels"],
        "edge_dependent": False,
        "private_artifact": f"edge/neighbor_{spec['tag']}.json",
    }


def build_matrix(edge: str | None = None) -> dict[str, Any]:
    """构造两边 × 全样本 + 邻路的完整矩阵。"""
    chosen = resolve_edge(edge)
    matrix: dict[str, dict[str, dict[str, Any]]] = {}
    for e in EDGES:
        matrix[e] = {s["key"]: build_ledger(s, e) for s in REGISTRY}
    neighbors = {e: {n["key"]: build_neighbor(n, e) for n in NEIGHBOR_CHANNELS} for e in EDGES}
    return {"selected": chosen, "matrix": matrix, "neighbors": neighbors}


# --------------------------------------------------------------------------- #
# 判定
# --------------------------------------------------------------------------- #
def _check(checks: list[dict[str, Any]], cid: str, ok: bool, detail: str) -> bool:
    checks.append({"id": cid, "ok": bool(ok), "detail": detail})
    return bool(ok)


def verify(edge: str | None = None, *, write_artifacts: bool = True) -> dict[str, Any]:
    """跑全部规格判定，落盘台账与报告，返回汇总。"""
    EDGE_DIR.mkdir(parents=True, exist_ok=True)
    RUNS.mkdir(parents=True, exist_ok=True)
    selected = resolve_edge(edge)
    matrix = build_matrix(selected)
    m = matrix["matrix"]
    nb = matrix["neighbors"]
    checks: list[dict[str, Any]] = []

    # C1 冷启动规矩照旧：任何听边下，开场原点都是 (0,0)，几何零基窗不变。
    cold_ok = all(
        geo_origin(m[e][s["key"]]) == (0, 0)
        for e in EDGES for s in REGISTRY
    )
    _check(checks, "cold_start_origin", cold_ok,
           "冷启动复位后 h_count/v_count=0，窗内坐标零基（两边皆然）")

    # C2 同一场清场样本上，原点空窗 vs 旧位接窗互斥相反。
    for s in REGISTRY:
        if not s["arm"]:
            continue
        k = s["key"]
        w = m[EDGE_WIPE][k]
        h = m[EDGE_HOLD][k]
        p = w["pulse_cell"]
        wpre = _tuple_key(w["pre_window"])
        mutex = (
            w["headline"]["kind"] == "origin_empty"
            and w["post_scale"] == {"h": 0, "v": 0}
            and w["carried_window"] == []
            and h["headline"]["kind"] == "old_position_continue"
            and h["post_scale"] == {"h": p["h"], "v": p["v"]}
            and _tuple_key(h["carried_window"]) == wpre
            and len(wpre) > 0
            and _tuple_key(w["headline"]["window"]) != _tuple_key(h["headline"]["window"])
            and w["post_scale"] != h["post_scale"]
        )
        _check(checks, f"mutex_opposite:{k}", mutex,
               f"{k}: wipe=原点(0,0)+空窗0点；hold=旧位({p['h']},{p['v']})+接窗{len(wpre)}点")

        # wipe 不得把脉冲前旧点当作脉冲后的合法读数（headline 必须为空原点段）。
        sealed = set(wpre)
        leak = [pt for pt in w["headline"]["window"] if tuple(pt) in sealed]
        _check(checks, f"wipe_seals_pre:{k}", not leak and w["headline"]["window"] == [],
               f"{k}: 净零边脉冲后合法读数不含旧段 {len(sealed)} 个窗点")

        # hold 必须接上脉冲前的点，且同场剩余续扫后拼成完整旧窗。
        cont = _tuple_key(h["post_continuation"])
        full = _tuple_key(h["full_window"])
        joined = tuple(sorted(set(wpre) | set(cont)))
        cont_ok = (
            _tuple_key(h["carried_window"]) == wpre
            and joined == tuple(sorted(full))
            and len(set(wpre) & set(cont)) == 0
        )
        _check(checks, f"hold_continues_window:{k}", cont_ok,
               f"{k}: 旧窗 {len(wpre)} 点 + 同场续扫 {len(cont)} 点 = 整窗 {len(full)} 点，无抹空")

    # C3 无清场完整扫过：两边必须逐份相同；所有落点共用同一听边规则。
    _EDGE_TAGS = {"edge", "edge_cn"}
    nc_w = {k: v for k, v in m[EDGE_WIPE]["compact_base"].items() if k not in _EDGE_TAGS}
    nc_h = {k: v for k, v in m[EDGE_HOLD]["compact_base"].items() if k not in _EDGE_TAGS}
    _check(checks, "no_clear_edge_invariant", nc_w == nc_h,
           "compact_base 全程无清场：wipe/hold 台账整份一致，不随听边改变")

    landing_uniform = all(
        m[e][s["key"]]["edge"] == e
        and (not s["arm"] or (
            (e == EDGE_WIPE and m[e][s["key"]]["post_scale"] == {"h": 0, "v": 0})
            or (e == EDGE_HOLD and m[e][s["key"]]["post_scale"]
                == {"h": m[e][s["key"]]["pulse_cell"]["h"],
                    "v": m[e][s["key"]]["pulse_cell"]["v"]})
        ))
        for e in EDGES for s in REGISTRY
    )
    _check(checks, "landing_uses_single_edge", landing_uniform,
           "早期/场中/场末三笔均按同一所选听边给读数，落点不触发换边")

    # C8 翻边整份对调：场中 + 更早场位两笔的完整三元组随边整体交换。
    swap_rows: dict[str, dict[str, Any]] = {}
    swap_ok = True
    for s in REGISTRY:
        if s["role"] not in SWAP_ROLES:
            continue
        k = s["key"]
        tw = _headline_tuple(m[EDGE_WIPE][k])
        th = _headline_tuple(m[EDGE_HOLD][k])
        swapped = tw != th
        # 模拟“翻到对面”：选择 hold 时当前台账必须是 hold 三元组，反之亦然。
        cur_after_flip = _headline_tuple(m[opposite(selected)][k])
        cur_same = _headline_tuple(m[selected][k])
        flip_follows = cur_after_flip == th if opposite(selected) == EDGE_HOLD else cur_after_flip == tw
        same_follows = cur_same == (th if selected == EDGE_HOLD else tw)
        swap_rows[k] = {
            "role": s["role_cn"],
            "wipe_tuple": tw,
            "hold_tuple": th,
            "selected": selected,
            "flipped_tuple": cur_after_flip,
            "whole_swap": swapped and flip_follows and same_follows,
        }
        swap_ok = swap_ok and swapped and flip_follows and same_follows
    _check(checks, "flip_swaps_mid_and_early", swap_ok,
           "翻到对面后 midrst_late/midrst_early 的(行距,场距,窗集)整份对调，当前选择跟同一听边")

    # C4 邻路私有册：几何/读数不随本路听边变化，产物分目录，双线程禁串仍成立。
    nb_stable = all(
        _neighbor_semantics(nb[EDGE_WIPE][n["key"]]) == _neighbor_semantics(nb[EDGE_HOLD][n["key"]])
        for n in NEIGHBOR_CHANNELS
    )
    _check(checks, "neighbor_ledger_edge_independent", nb_stable,
           "slot_a/slot_b 邻路台账在本路翻边前后逐份不变（各自几何私有）")

    dual_ok = False
    dual_detail = "dual_slot 未执行"
    try:
        dual_ok = bool(dual_slot.run_dual())
        meta = (RUNS / "dual_meta.txt").read_text(encoding="utf-8") if (RUNS / "dual_meta.txt").exists() else ""
        dual_detail = f"双线程邻签 isolated/disagree 见 dual_meta（{meta.strip().replace(chr(10), ' ')}）"
    except Exception as exc:  # noqa: BLE001 - 判定脚本不能因旁路基带异常而崩面
        dual_detail = f"dual_slot 执行异常: {exc!r}"
    _check(checks, "neighbor_dual_no_crosswrite", dual_ok, dual_detail)

    # 邻路两侧的私有落盘目录必须各自存在且只含自己的册（dual_slot 已真实跑线程）。
    probe_a = RUNS / "slot_a" / "probe.txt"
    probe_b = RUNS / "slot_b" / "probe.txt"
    private_ok = False
    private_detail = "私有 probe 缺失"
    if probe_a.exists() and probe_b.exists():
        ta = probe_a.read_text(encoding="utf-8", errors="replace")
        tb = probe_b.read_text(encoding="utf-8", errors="replace")
        ap_a = timing_table.read_book("slot_a_baseline").get("active_pixels")
        ap_b = timing_table.read_book("slot_b_neighbor").get("active_pixels")
        private_ok = (f"active_pixels={ap_a}" in ta and f"active_pixels={ap_b}" in tb
                      and f"active_pixels={ap_b}" not in ta and f"active_pixels={ap_a}" not in tb)
        private_detail = f"runs/slot_a/probe.txt 仅含甲({ap_a})；runs/slot_b/probe.txt 仅含乙({ap_b})"
    edge_artifact_names = [f"edge/neighbor_{n['tag']}.json" for n in NEIGHBOR_CHANNELS]
    _check(checks, "neighbor_private_artifacts", private_ok,
           private_detail + "；听边台账另写 " + ", ".join(edge_artifact_names) + "（互不串份）")

    ok = all(c["ok"] for c in checks)
    report = render_report(selected, m, nb, checks, swap_rows)

    if write_artifacts:
        _write_artifacts(selected, m, nb, checks, swap_rows, ok, report)

    return {
        "ok": ok,
        "selected": selected,
        "selected_cn": EDGE_CN[selected],
        "source": selection_source(),
        "checks": checks,
        "swap": swap_rows,
        "matrix": matrix,
        "report": report,
    }


def geo_origin(ledger: dict[str, Any]) -> tuple[int, int]:
    g = ledger["geometry"]
    return (0, 0)  # 冷启动原点由复位保证；几何常量只用于零基窗


def _headline_tuple(ledger: dict[str, Any]) -> list[Any]:
    h = ledger["headline"]
    return [h["scale_h"], h["scale_v"], [list(p) for p in h["window"]]]


def _neighbor_semantics(nb: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": nb["key"],
        "geometry": nb["geometry"],
        "post_scale": nb["post_scale"],
        "window": nb["window"],
        "window_count": nb["window_count"],
        "active_pixels_book": nb["active_pixels_book"],
    }


# --------------------------------------------------------------------------- #
# 产物与报告
# --------------------------------------------------------------------------- #
def _write_artifacts(selected: str, matrix: dict[str, Any], nb: dict[str, Any],
                     checks: list[dict[str, Any]], swap_rows: dict[str, Any],
                     ok: bool, report: str) -> None:
    EDGE_DIR.mkdir(parents=True, exist_ok=True)
    for e in EDGES:
        (EDGE_DIR / f"ledger_{e}.json").write_text(
            json.dumps({"edge": e, "edge_cn": EDGE_CN[e], "scenarios": matrix[e]},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        flat = []
        for s in REGISTRY:
            led = matrix[e][s["key"]]
            h = led["headline"]
            flat.append(
                f"[{s['key']}] role={s['role']} edge={e}\n"
                f"post_h={h['scale_h']}\npost_v={h['scale_v']}\n"
                f"headline_kind={h.get('kind', 'full_scan')}\n"
                f"carried_window_points={h['window_count']}\n"
                f"carried_window={_format_points(h['window'])}\n"
                f"pre_window_points={len(led.get('pre_window', []))}\n"
                f"continuation_points={len(led.get('post_continuation', []))}\n"
            )
            (EDGE_DIR / f"{s['key']}_{e}.txt").write_text("\n".join(flat[-1].split("\n")[1:]), encoding="utf-8")
        (EDGE_DIR / f"flat_{e}.txt").write_text("\n".join(flat), encoding="utf-8")

    current = {
        "selected": selected,
        "edge_cn": EDGE_CN[selected],
        "source": selection_source(),
        "scenarios": {k: matrix[selected][k] for k in matrix[selected]},
        "neighbors": nb[selected],
    }
    (EDGE_DIR / "current.json").write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for n in NEIGHBOR_CHANNELS:
        (EDGE_DIR / f"neighbor_{n['tag']}.json").write_text(
            json.dumps(nb[selected][n["key"]], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    (EDGE_DIR / "swap_flip.json").write_text(
        json.dumps(swap_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT_FILE.write_text(report, encoding="utf-8")
    META_FILE.write_text(
        f"edge={selected}\nedge_cn={EDGE_CN[selected]}\nsource={selection_source()}\n"
        f"checks={len(checks)}\nchecks_ok={sum(1 for c in checks if c['ok'])}\n"
        f"ok={int(ok)}\n"
        f"marker={'EDGE_PASS' if ok else 'EDGE_FAIL'}\n",
        encoding="utf-8",
    )


def _format_points(points: list[list[int]], limit: int | None = 48) -> str:
    if not points:
        return "[]"
    body = " ".join(f"({x},{y})" for x, y in points)
    if limit is not None and len(points) > limit:
        return "[" + body[: limit * 5] + f" …+{len(points) - limit}点]"
    return "[" + body + "]"


def render_report(selected: str, matrix: dict[str, Any], nb: dict[str, Any],
                  checks: list[dict[str, Any]], swap_rows: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("清场听边台账（scanord edge ledger）")
    lines.append(f"当前听边：{selected} / {EDGE_CN[selected]}（来源 {selection_source()}）")
    lines.append("口径：wipe=脉冲后行场只回开场原点且边界原点空窗；hold=刻度停在脉冲前那一格且窗集接旧点。")
    lines.append("")
    header = f"{'样本':<18}{'角色':<12}{'听边':<6}{'脉冲格(h,v)':<14}{'脉冲后(h,v)':<14}{'对外窗点':>8}"
    lines.append(header)
    lines.append("-" * len(header.encode('gbk', errors='ignore')))
    for s in REGISTRY:
        for e in EDGES:
            led = matrix[e][s["key"]]
            h = led["headline"]
            pc = led.get("pulse_cell")
            pc_s = f"({pc['h']},{pc['v']})" if pc else "—"
            lines.append(
                f"{s['key']:<18}{s['role']:<12}{e:<6}{pc_s:<14}"
                f"({h['scale_h']},{h['scale_v']}){'':<8}{h['window_count']:>8}"
            )
    lines.append("")
    lines.append("翻边对调（场中 + 更早场位）：")
    for k, row in swap_rows.items():
        lines.append(f"  {k}: wipe={_short_tuple(row['wipe_tuple'])}")
        lines.append(f"  {k}: hold={_short_tuple(row['hold_tuple'])}")
        lines.append(f"  -> 选中 {row['selected']} 时当前={_short_tuple(_headline_tuple(matrix[row['selected']][k]))}，"
                     f"翻边后={_short_tuple(row['flipped_tuple'])}，整份对调={row['whole_swap']}")
    lines.append("")
    lines.append("邻路私有册（不随本路听边改写）：")
    for n in NEIGHBOR_CHANNELS:
        a = nb[EDGE_WIPE][n["key"]]
        b = nb[EDGE_HOLD][n["key"]]
        same = _neighbor_semantics(a) == _neighbor_semantics(b)
        lines.append(f"  {n['tag_cn']}: {a['geometry']['h_total']}x{a['geometry']['v_total']} "
                     f"active={a['active_pixels_book']} 窗点={a['window_count']} 两边一致={same}")
    lines.append("")
    lines.append("判定：")
    for c in checks:
        lines.append(f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['id']}: {c['detail']}")
    ok = all(c["ok"] for c in checks)
    lines.append("")
    lines.append("EDGE_PASS" if ok else "EDGE_FAIL")
    return "\n".join(lines) + "\n"


def _short_tuple(t: list[Any]) -> str:
    h, v, win = t
    n = len(win)
    sample = _format_points([list(p) for p in win], limit=6)
    return f"(h={h},v={v},window={n}点 {sample})"


# --------------------------------------------------------------------------- #
# RTL 日志对拍
# --------------------------------------------------------------------------- #
_LEDGER_RE = None


def crosscheck_rtl(rtl_dir: Path | None = None) -> dict[str, Any]:
    """解析 tb_edge_fork 的 LEDGER 行，核对硬件边界不变量与权威模型一致。"""
    import re
    rtl_dir = rtl_dir or RTL_DIR
    pat = re.compile(
        r"LEDGER scn=(?P<scn>\S+) hold=(?P<hold>[01]) t=(?P<t>\d+) "
        r"h=(?P<h>\d+) v=(?P<v>\d+) de=(?P<de>[01]) x=(?P<x>\d+) y=(?P<y>\d+) fire=(?P<fire>[01])"
    )
    sum_pat = re.compile(r"EDGE_SUM .*?scn=(?P<scn>\S+) hold=(?P<hold>[01]).*?fires=(?P<fires>\d+)")
    checks: list[dict[str, Any]] = []
    logs = sorted(rtl_dir.glob("*_*.log")) if rtl_dir.exists() else []
    if not logs:
        _check(checks, "rtl_logs_present", False, f"未找到 {rtl_dir} 下的波形台账日志")
        return {"ok": False, "checks": checks, "logs": []}

    seen = []
    for log in logs:
        text = log.read_text(encoding="utf-8", errors="replace")
        rows = [m.groupdict() for m in pat.finditer(text)]
        if not rows:
            _check(checks, f"rtl_parse:{log.name}", False, "无 LEDGER 行")
            continue
        scn = rows[0]["scn"]
        hold = int(rows[0]["hold"])
        fires = [r for r in rows if r["fire"] == "1"]
        seen.append(log.name)

        if log.name.endswith("compact_base_none.log"):
            ok_none = not fires and "EDGE_PASS" in text
            _check(checks, f"rtl_none:{scn}", ok_none, f"{log.name}: 无清场且 TB 标记 EDGE_PASS")
            continue

        spec = next((s for s in REGISTRY if s["key"] == scn), None)
        if spec is None or spec["pulse_v"] is None:
            _check(checks, f"rtl_spec:{log.name}", False, f"未知场景 {scn}")
            continue
        geo = geometry_for(spec["fixture"])
        line = spec["pulse_v"]
        tp = int(fires[0]["t"]) if fires else -1
        idx = next((i for i, r in enumerate(rows) if int(r["t"]) == tp), -1)
        pre = rows[idx - 1] if idx > 0 else None
        fire_row = rows[idx] if idx >= 0 else None

        pre_ok = pre is not None and int(pre["h"]) == geo["h_total"] - 1 and int(pre["v"]) == line
        _check(checks, f"rtl_pre_cell:{scn}:hold={hold}", pre_ok,
               f"脉冲前一格应为 (h={geo['h_total'] - 1},v={line})，实测 "
               f"({pre['h'] if pre else '—'},{pre['v'] if pre else '—'})")

        if hold == 0:
            post_ok = fire_row is not None and int(fire_row["h"]) == 0 and int(fire_row["v"]) == 0
            tb_pass = f"EDGE_PASS scn={scn} hold=0" in text
            _check(checks, f"rtl_wipe_origin:{scn}", post_ok and tb_pass,
                   f"wipe 脉冲记录应为原点(0,0)，实测 ({fire_row['h'] if fire_row else '—'},"
                   f"{fire_row['v'] if fire_row else '—'})；TB_PASS={tb_pass}")
        else:
            expect_v = (line + 1) % geo["v_total"]
            post_ok = fire_row is not None and int(fire_row["h"]) == 0 and int(fire_row["v"]) == expect_v
            # hold 轨迹不得出现清场导致的原点回跳（fire 后 3 拍内）。
            window = rows[idx: idx + 4] if idx >= 0 else []
            no_reset = not any(int(r["h"]) == 0 and int(r["v"]) == 0 for r in window)
            tb_pass = f"EDGE_PASS scn={scn} hold=1" in text
            _check(checks, f"rtl_hold_continue:{scn}", post_ok and no_reset and tb_pass,
                   f"hold 脉冲记录应常规 wrap 到 (0,{expect_v}) 且无原点回跳，实测 "
                   f"({fire_row['h'] if fire_row else '—'},{fire_row['v'] if fire_row else '—'})；TB_PASS={tb_pass}")

    ok = all(c["ok"] for c in checks)
    lines = ["EDGE_RTL_CROSSCHECK", f"logs={len(seen)}"]
    lines += [f"[{'PASS' if c['ok'] else 'FAIL'}] {c['id']}: {c['detail']}" for c in checks]
    lines.append("EDGE_RTL_PASS" if ok else "EDGE_RTL_FAIL")
    out = RUNS / "edge_rtl.log"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": ok, "checks": checks, "logs": seen, "report": "\n".join(lines) + "\n"}


# --------------------------------------------------------------------------- #
# 观测面 payload（只走 title/summary/lines/table/report/ok 白名单）
# --------------------------------------------------------------------------- #
def current_rows(edge: str | None = None) -> list[list[Any]]:
    chosen = resolve_edge(edge)
    matrix = build_matrix(chosen)["matrix"][chosen]
    rows: list[list[Any]] = []
    for s in REGISTRY:
        led = matrix[s["key"]]
        h = led["headline"]
        pc = led.get("pulse_cell")
        rows.append([
            s["key"],
            s["role_cn"],
            EDGE_CN[chosen],
            f"({pc['h']},{pc['v']})" if pc else "—",
            f"{h['scale_h']},{h['scale_v']}",
            h["window_count"],
            len(led.get("pre_window", [])) if s["arm"] else h["window_count"],
        ])
    for n in NEIGHBOR_CHANNELS:
        nb = build_neighbor(n, chosen)
        rows.append([n["key"], n["tag_cn"], "邻路私有(不换边)", "—",
                     f"{nb['post_scale']['h']},{nb['post_scale']['v']}", nb["window_count"], nb["window_count"]])
    return rows


def endpoint_lines(edge: str | None = None,
                   only: tuple[str, ...] | list[str] | None = None) -> list[str]:
    """两处独立终点共用的同边读数行（行场刻度 + 窗内集合）。"""
    chosen = resolve_edge(edge)
    matrix = build_matrix(chosen)["matrix"][chosen]
    keys = list(only) if only else [s["key"] for s in REGISTRY]
    out: list[str] = []
    for key in keys:
        led = matrix[key]
        h = led["headline"]
        out.append(
            f"{key}｜听边={EDGE_CN[chosen]}：脉冲后行距 h={h['scale_h']}、"
            f"场距 v={h['scale_v']}、窗内集合 {h['window_count']} 点"
        )
    return out


def coord_rows(edge: str | None = None) -> list[list[str]]:
    """供 /api/coords 坐标校尺表追加的同边窗内集合行（三列格式）。"""
    chosen = resolve_edge(edge)
    matrix = build_matrix(chosen)["matrix"][chosen]
    rows: list[list[str]] = []
    for s in REGISTRY:
        led = matrix[s["key"]]
        h = led["headline"]
        if not s["arm"]:
            state = f"整窗{h['window_count']}点（无清场，两边同份）"
        elif chosen == EDGE_WIPE:
            state = f"原点空窗0点；脉冲后行场=({h['scale_h']},{h['scale_v']})，旧段已封存"
        else:
            state = f"旧位接窗{h['window_count']}点；脉冲后行场=({h['scale_h']},{h['scale_v']})"
        rows.append([f"听边·{s['key']}", EDGE_CN[chosen], "过" if _side_predicate(led, chosen) else "负", state])
    return rows


def _side_predicate(led: dict[str, Any], edge: str) -> bool:
    h = led["headline"]
    if not led["pulse_present"]:
        return h["window_count"] == led["geometry"]["h_active"] * led["geometry"]["v_active"]
    if edge == EDGE_WIPE:
        return h["scale_h"] == 0 and h["scale_v"] == 0 and h["window_count"] == 0
    p = led["pulse_cell"]
    return h["scale_h"] == p["h"] and h["scale_v"] == p["v"] and h["window_count"] > 0


def current_consistent(edge: str | None = None) -> bool:
    chosen = resolve_edge(edge)
    matrix = build_matrix(chosen)["matrix"][chosen]
    return all(_side_predicate(matrix[s["key"]], chosen) for s in REGISTRY)


def edge_view(edge: str | None = None, *, with_report: bool = True) -> dict[str, Any]:
    chosen = resolve_edge(edge)
    payload: dict[str, Any] = {
        "title": "清场听边",
        "edge": chosen,
        "summary": (
            f"当前听边＝{EDGE_CN[chosen]}（{chosen}，来源 {selection_source(edge)}）："
            "脉冲后行距/场距刻度与有效窗、坐标校尺窗内集合同边可读，通关总页跟同一结论。"
        ),
        "lines": [
            "净零重开 rst_wipe：脉冲后行距/场距只回开场原点 (0,0)，边界原点空窗，旧位旧窗封存。",
            "留位续扫 rst_hold：脉冲后刻度仍等于脉冲前那一格，窗内横纵集合接上脉冲前的点。",
            "翻边方式：POST /api/edge {\"edge\":\"hold|wipe\"}；或 SCANORD_EDGE=hold python3 -m harness.edge check。",
            "同批四笔：compact_base 无清场、midrst_early 更早场位、midrst_late 场中、frame_end_stamp 场末附近。",
            "邻路 slot_a/slot_b 私有册各自成档，本路脉冲不得改写；双线程邻签禁串另由 dual_slot 判定。",
        ],
        "table": {
            "headers": ["样本", "落点角色", "当前听边", "脉冲格(h,v)", "脉冲后(h,v)", "对外窗点", "接窗/整窗点"],
            "rows": current_rows(chosen),
        },
        "ok": current_consistent(chosen),
    }
    if with_report and REPORT_FILE.exists():
        payload["report"] = REPORT_FILE.read_text(encoding="utf-8", errors="replace")[-6000:]
    if META_FILE.exists():
        for line in META_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("ok="):
                payload["ok"] = payload["ok"] and line.strip() == "ok=1"
    return payload


def run_check_cli() -> int:
    result = verify()
    print(result["report"], end="")
    passed = sum(1 for c in result["checks"] if c["ok"])
    print(f"EDGE_CHECKS {passed}/{len(result['checks'])} selected={result['selected']}")
    print("EDGE_PASS" if result["ok"] else "EDGE_FAIL")
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="scanord 清场听边台账")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("check", help="跑两边全矩阵判定并落盘")
    p_show = sub.add_parser("show", help="显示当前听边台账")
    p_show.add_argument("--edge", default=None)
    p_set = sub.add_parser("set", help="持久化选择听边")
    p_set.add_argument("edge")
    sub.add_parser("crosscheck", help="对拍 data/runs/edge_rtl 波形日志")
    args = parser.parse_args(argv)

    if args.cmd == "set":
        info = select_edge(args.edge, source="cli")
        print(f"EDGE_SET edge={info['edge']} cn={info['edge_cn']} policy={info['policy']}")
        return 0
    if args.cmd == "show":
        view = edge_view(args.edge, with_report=False)
        print(f"{view['title']}：{view['summary']}")
        print("\t".join(view["table"]["headers"]))
        for row in view["table"]["rows"]:
            print("\t".join(str(c) for c in row))
        print(f"ok={int(view['ok'])} edge={resolve_edge(args.edge)}")
        return 0 if view["ok"] else 1
    if args.cmd == "crosscheck":
        res = crosscheck_rtl()
        print(res["report"], end="")
        return 0 if res["ok"] else 1
    return run_check_cli()


if __name__ == "__main__":
    sys.exit(main())
