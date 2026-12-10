#!/bin/sh
# 清场听边合取闸：
#   1) Python 权威台账：两边 × 四笔 + 邻路私有册 + 翻边对调/互斥判定（EDGE_PASS）
#   2) RTL 波形矩阵：tb_edge_fork 对 early/mid/frame_end 跑 wipe/hold，
#      compact_base 跑无清场；TB 自检 EDGE_PASS
#   3) Python 解析 LEDGER 与权威模型对拍（EDGE_RTL_PASS）
# 任一环节失败即非零退出。
set -e

ROOT="$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/data/runs"
EDGEOUT="$OUT/edge_rtl"
mkdir -p "$OUT" "$EDGEOUT"
cd "$ROOT"

# 兼容精简镜像：若 agent 在用户前缀里解包了 iverilog/yosys，补进 PATH。
for _d in /tmp/toolbin "$HOME/.local/bin" /usr/local/iverilog/bin; do
    if [ -x "$_d/iverilog" ]; then
        case ":$PATH:" in
            *":$_d:"*) ;;
            *) PATH="$_d:$PATH" ;;
        esac
    fi
done
export PATH

RTL="rtl/h_beam.v rtl/v_beam.v rtl/active_window.v rtl/sync_form.v rtl/mid_event.v rtl/frame_stamp.v rtl/porch_book.v rtl/front_class.v rtl/spill_guard.v rtl/origin_pick.v rtl/latch_audit.v rtl/scan_core.v"

: > "$OUT/edge.log"

# ---- 1) 权威台账与规格判定（纯 Python，stdout 同时落 edge_py.log） ----------
python3 -m harness.edge check 2>&1 | tee "$OUT/edge_py.log"
grep -q "EDGE_PASS" "$OUT/edge_py.log"
grep -q "^ok=1" "$OUT/edge_meta.txt"
echo "EDGE_PASS python_ledger" >> "$OUT/edge.log"

# ---- 2) RTL 听边矩阵（工具齐备时；run_conj 的其它脚本同样依赖 iverilog） ---
if command -v iverilog >/dev/null 2>&1 && command -v vvp >/dev/null 2>&1; then
    iverilog -g2012 -I rtl -o "$OUT/tb_edge_fork.vvp" $RTL tb/tb_edge_fork.v

    # 场景 落点行  （与 harness/edge.py REGISTRY 的 pulse_v 保持一致）
    for spec in "midrst_early 5" "midrst_late 9" "frame_end_stamp 11"; do
        set -- $spec
        scn=$1
        line=$2
        for hold in 0 1; do
            if [ "$hold" = "0" ]; then edge=wipe; else edge=hold; fi
            log="$EDGEOUT/${scn}_${edge}.log"
            vvp "$OUT/tb_edge_fork.vvp" +SCN="$scn" +LINE="$line" +HOLD="$hold" +ARM=1 2>&1 | tee "$log"
            grep -q "EDGE_PASS scn=${scn} hold=${hold}" "$log"
        done
    done

    # 全程无清场完整扫过（听边开关不应产生任何脉冲）
    vvp "$OUT/tb_edge_fork.vvp" +SCN=compact_base +LINE=0 +HOLD=0 +ARM=0 2>&1 | tee "$EDGEOUT/compact_base_none.log"
    grep -q "EDGE_PASS scn=compact_base hold=0" "$EDGEOUT/compact_base_none.log"
    echo "EDGE_PASS rtl_matrix" >> "$OUT/edge.log"

    # ---- 3) 波形日志 ↔ 权威台账对拍 ---------------------------------------
    python3 -m harness.edge crosscheck 2>&1 | tee "$OUT/edge_rtl.log"
    grep -q "EDGE_RTL_PASS" "$OUT/edge_rtl.log"
    echo "EDGE_RTL_PASS" >> "$OUT/edge.log"
else
    echo "EDGE_SKIP rtl_matrix (iverilog/vvp not found)" | tee -a "$OUT/edge.log"
fi

echo "EDGE_SUITE_PASS" | tee -a "$OUT/edge.log"
