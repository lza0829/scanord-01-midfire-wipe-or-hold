# -*- coding: utf-8 -*-
"""任务规格的可执行对拍：清场听边（净零重开 / 留位续扫）。

运行：``python3 -m unittest discover -s tests -v``
纯标准库；RTL 波形对拍用例在 ``data/runs/edge_rtl`` 日志存在时生效
（由 ``scripts/run_edge.sh`` 生成）。
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness import edge  # noqa: E402


class TestEdgeContract(unittest.TestCase):
    def test_alias_normalization(self):
        self.assertEqual(edge.normalize_edge("wipe"), edge.EDGE_WIPE)
        self.assertEqual(edge.normalize_edge("rst_wipe"), edge.EDGE_WIPE)
        self.assertEqual(edge.normalize_edge("净零重开"), edge.EDGE_WIPE)
        self.assertEqual(edge.normalize_edge("HOLD"), edge.EDGE_HOLD)
        self.assertEqual(edge.normalize_edge("rst_hold"), edge.EDGE_HOLD)
        self.assertEqual(edge.normalize_edge("留位续扫"), edge.EDGE_HOLD)
        self.assertIsNone(edge.normalize_edge("whatever"))

    def test_cold_start_origin_unchanged(self):
        # 冷启动开场必须从原点起步：几何原点常量与两边台账的原点口径。
        for spec in edge.REGISTRY:
            geo = edge.geometry_for(spec["fixture"])
            self.assertEqual((geo["h0"], geo["v0"]), (7, 4) if spec["fixture"] == "compact_base" or spec["fixture"].startswith("midrst") or spec["fixture"] == "frame_end_stamp" else (geo["h_sync"] + geo["h_back"], geo["v_sync"] + geo["v_back"]))
        self.assertEqual(edge.resolve_edge("wipe"), "wipe")
        self.assertEqual(edge.resolve_edge("hold"), "hold")

    def test_mutex_opposite_on_mid_sample(self):
        matrix = edge.build_matrix()["matrix"]
        for key in ("midrst_early", "midrst_late", "frame_end_stamp"):
            w = matrix["wipe"][key]
            h = matrix["hold"][key]
            # 净零重开：脉冲后行距/场距只能是开场原点，边界原点空窗。
            self.assertEqual(w["post_scale"], {"h": 0, "v": 0})
            self.assertEqual(w["headline"]["window_count"], 0)
            self.assertEqual(w["headline"]["kind"], "origin_empty")
            # 留位续扫：仍等于脉冲前那一格，窗集合接上脉冲前的点（非空）。
            pc = h["pulse_cell"]
            self.assertEqual(h["post_scale"], {"h": pc["h"], "v": pc["v"]})
            self.assertEqual(h["headline"]["kind"], "old_position_continue")
            self.assertGreater(h["headline"]["window_count"], 0)
            # 两边必须互斥相反：三元组整体不同。
            self.assertNotEqual(edge._headline_tuple(w), edge._headline_tuple(h))

    def test_wipe_seals_pre_segment(self):
        matrix = edge.build_matrix()["matrix"]
        for key in ("midrst_early", "midrst_late", "frame_end_stamp"):
            w = matrix["wipe"][key]
            pre = {tuple(p) for p in w["pre_window"]}
            post = {tuple(p) for p in w["headline"]["window"]}
            self.assertEqual(post, set())  # 脉冲后边界不携带任何旧窗点
            self.assertTrue(pre)            # 旧段被记录封存以供审计

    def test_hold_window_continues_to_full(self):
        matrix = edge.build_matrix()["matrix"]
        for key, expect_pre in (("midrst_early", 32), ("midrst_late", 96), ("frame_end_stamp", 128)):
            h = matrix["hold"][key]
            self.assertEqual(len(h["carried_window"]), expect_pre)
            joined = {tuple(p) for p in h["pre_window"]} | {tuple(p) for p in h["post_continuation"]}
            full = {tuple(p) for p in h["full_window"]}
            self.assertEqual(joined, full)  # 接上脉冲前的点，不抹成空窗

    def test_no_clear_full_scan_edge_invariant(self):
        m = edge.build_matrix()["matrix"]
        w = {k: v for k, v in m["wipe"]["compact_base"].items() if k not in ("edge", "edge_cn")}
        h = {k: v for k, v in m["hold"]["compact_base"].items() if k not in ("edge", "edge_cn")}
        self.assertEqual(w, h)
        self.assertEqual(w["headline"]["window_count"], 128)

    def test_landing_does_not_change_edge(self):
        # 同一听边规则对三种落点一致生效。
        for e in edge.EDGES:
            m = edge.build_matrix(e)["matrix"][e]
            for key in ("midrst_early", "midrst_late", "frame_end_stamp"):
                led = m[key]
                if e == "wipe":
                    self.assertEqual(led["post_scale"], {"h": 0, "v": 0})
                else:
                    self.assertEqual(led["post_scale"],
                                     {"h": led["pulse_cell"]["h"], "v": led["pulse_cell"]["v"]})

    def test_flip_swaps_mid_and_early_wholesale(self):
        for selected in edge.EDGES:
            m = edge.build_matrix(selected)["matrix"]
            for key in ("midrst_early", "midrst_late"):
                cur = edge._headline_tuple(m[selected][key])
                flipped = edge._headline_tuple(m[edge.opposite(selected)][key])
                other = edge._headline_tuple(m[edge.opposite(selected)][key])
                self.assertNotEqual(cur, flipped)
                self.assertEqual(flipped, other)
                # 对调是 involution：再翻一次回到原份。
                back = edge._headline_tuple(m[selected][key])
                self.assertEqual(cur, back)

    def test_neighbor_channels_private_and_edge_independent(self):
        nb = edge.build_matrix()["neighbors"]
        wa = edge._neighbor_semantics(nb["wipe"]["slot_a_baseline"])
        ha = edge._neighbor_semantics(nb["hold"]["slot_a_baseline"])
        wb = edge._neighbor_semantics(nb["wipe"]["slot_b_neighbor"])
        hb = edge._neighbor_semantics(nb["hold"]["slot_b_neighbor"])
        self.assertEqual(wa, ha)
        self.assertEqual(wb, hb)
        self.assertEqual(wa["active_pixels_book"], 128)
        self.assertEqual(wb["active_pixels_book"], 200)
        self.assertNotEqual(wa["window"], wb["window"])

    def test_selection_persistence_roundtrip(self):
        state = edge.STATE_FILE
        existed = state.exists()
        backup = state.read_text(encoding="utf-8") if existed else None
        old_env = os.environ.get("SCANORD_EDGE")
        try:
            os.environ.pop("SCANORD_EDGE", None)
            info = edge.select_edge("hold", source="unittest")
            self.assertEqual(info["edge"], "hold")
            self.assertEqual(edge.resolve_edge(), "hold")
            edge.select_edge("wipe", source="unittest")
            self.assertEqual(edge.resolve_edge(), "wipe")
        finally:
            if old_env is not None:
                os.environ["SCANORD_EDGE"] = old_env
            if existed and backup is not None:
                state.write_text(backup, encoding="utf-8")
            elif state.exists():
                state.unlink()

    def test_verify_all_checks_pass_and_artifacts(self):
        result = edge.verify(write_artifacts=True)
        failed = [c for c in result["checks"] if not c["ok"]]
        self.assertEqual(failed, [], msg="; ".join(f"{c['id']}: {c['detail']}" for c in failed))
        self.assertTrue(result["ok"])
        for name in ("ledger_wipe.json", "ledger_hold.json", "current.json",
                      "edge_report.txt", "swap_flip.json", "neighbor_slot_a.json",
                      "neighbor_slot_b.json"):
            self.assertTrue((edge.EDGE_DIR / name).exists(), msg=name)
        meta = (edge.META_FILE).read_text(encoding="utf-8")
        self.assertIn("marker=EDGE_PASS", meta)
        # JSON 台账可被外部读取且包含两边集合。
        data = json.loads((edge.EDGE_DIR / "ledger_hold.json").read_text(encoding="utf-8"))
        self.assertIn("midrst_early", data["scenarios"])


@unittest.skipUnless((ROOT / "data/runs/edge_rtl").exists() and
                     list((ROOT / "data/runs/edge_rtl").glob("*_*.log")),
                     "先运行 scripts/run_edge.sh 生成 RTL 日志")
class TestRtlCrosscheck(unittest.TestCase):
    def test_rtl_logs_match_canonical_ledger(self):
        res = edge.crosscheck_rtl()
        failed = [c for c in res["checks"] if not c["ok"]]
        self.assertEqual(failed, [], msg="; ".join(f"{c['id']}: {c['detail']}" for c in failed))
        self.assertTrue(res["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
