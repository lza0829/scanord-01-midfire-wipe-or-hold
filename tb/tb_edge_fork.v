`timescale 1ns/1ps
`include "timing_params.vh"

// Edge-fork ledger testbench for the mid-frame clear pulse.
//
// Plusargs (driven by scripts/run_edge.sh):
//   +SCN=<name>   scenario label for the log (midrst_early/midrst_late/frame_end_stamp/compact_base)
//   +LINE=<n>     v_count at the h_wrap where the clear event is armed to fire
//   +HOLD=<0|1>   scan_core clear_hold_i level: 0 = 净零重开(wipe), 1 = 留位续扫(hold)
//   +ARM=<0|1>    whether the mid clear is armed (0 = full scan with no clear)
//
// Every settled cycle is emitted as a LEDGER line so the Python canonical
// ledger (harness/edge.py) can cross-check the hardware trajectory. The TB
// itself also asserts the spec-level boundary invariants and finishes with
// EDGE_PASS / EDGE_FAIL.
module tb_edge_fork;
    reg clk;
    reg rst_n;
    reg mid_arm;
    reg [4:0] mid_line;
    reg edge_hold;

    wire hsync, vsync, de, frame_end, mid_fire;
    wire [`X_W-1:0] pix_x;
    wire [`Y_W-1:0] pix_y;
    wire [7:0] frame_id;
    wire [3:0] h_back_o, h_front_o, v_back_o, v_front_o;

    scan_core dut (
        .clk       (clk),
        .rst_n     (rst_n),
        .pol_h_low (1'b1),
        .pol_v_low (1'b1),
        .mid_arm   (mid_arm),
        .mid_line  (mid_line),
        .porch_load(1'b0),
        .h_back_i  (4'd0),
        .h_front_i (4'd0),
        .v_back_i  (4'd0),
        .v_front_i (4'd0),
        .hsync     (hsync),
        .vsync     (vsync),
        .de        (de),
        .pix_x     (pix_x),
        .pix_y     (pix_y),
        .frame_end (frame_end),
        .frame_id  (frame_id),
        .mid_fire  (mid_fire),
        .h_back_o  (h_back_o),
        .h_front_o (h_front_o),
        .v_back_o  (v_back_o),
        .v_front_o (v_front_o),
        .clear_hold_i(edge_hold)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    integer t;
    integer log_n;
    integer fires;
    integer fire_t;
    integer prev_h;
    integer prev_v;
    integer fire_h;
    integer fire_v;
    integer origin_after;
    integer normal_cont;
    integer fail;
    integer rc;
    reg [127:0] scn_str;
    integer arm_arg;
    integer hold_arg;
    integer line_arg;

    initial begin
        scn_str = "edge_scn";
        arm_arg = 1;
        hold_arg = 0;
        line_arg = 5;
        rc = $value$plusargs("SCN=%s", scn_str);
        rc = $value$plusargs("ARM=%d", arm_arg);
        rc = $value$plusargs("HOLD=%d", hold_arg);
        rc = $value$plusargs("LINE=%d", line_arg);

        mid_line = line_arg[4:0];
        edge_hold = hold_arg[0];
        mid_arm = 1'b0;
        rst_n = 1'b0;
        fires = 0;
        fire_t = -1;
        prev_h = 0;
        prev_v = 0;
        fire_h = 0;
        fire_v = 0;
        origin_after = 0;
        normal_cont = 0;
        fail = 0;
        log_n = `H_TOTAL * `V_TOTAL * 2 + 80;

        repeat (4) @(posedge clk);
        @(posedge clk);
        rst_n = 1'b1;
        @(posedge clk);
        if (arm_arg == 1) begin
            mid_arm = 1'b1;
            @(posedge clk);
            mid_arm = 1'b0;
        end

        for (t = 0; t < log_n; t = t + 1) begin
            @(posedge clk);
            #2; // let NBA counter updates settle before sampling
            $display("LEDGER scn=%0s hold=%0d t=%0d h=%0d v=%0d de=%0d x=%0d y=%0d fire=%0d",
                     scn_str, edge_hold, t, dut.h_count, dut.v_count, de, pix_x, pix_y, mid_fire);

            if (mid_fire) begin
                fires = fires + 1;
                if (fire_t < 0) begin
                    fire_t = t;
                    // Record immediately before the fire record is the state
                    // the match edge evaluated: the pulse cell at line wrap.
                    fire_h = dut.h_count;
                    fire_v = dut.v_count;
                end
            end

            if (fire_t >= 0 && t >= fire_t && t <= fire_t + 3) begin
                if (dut.h_count == 0 && dut.v_count == 0) origin_after = origin_after + 1;
            end

            if (fire_t >= 0 && t == fire_t) begin
                // Hold edge must walk the ordinary wrap: h returns to 0 and
                // v advances one line (mod V_TOTAL), never an async origin.
                if (dut.h_count == 0 &&
                    dut.v_count == ((line_arg + 1) % `V_TOTAL))
                    normal_cont = 1;
            end

            prev_h = dut.h_count;
            prev_v = dut.v_count;
        end

        $display("EDGE_SUM scn=%0s hold=%0d arm=%0d line=%0d fires=%0d fire_t=%0d fire_h=%0d fire_v=%0d origin_after=%0d normal_cont=%0d",
                 scn_str, edge_hold, arm_arg, line_arg, fires, fire_t, fire_h, fire_v,
                 origin_after, normal_cont);

        if (arm_arg == 0) begin
            if (fires != 0) begin
                $display("EDGE_FAIL scn=%0s why=no_clear_but_fired fires=%0d", scn_str, fires);
                fail = 1;
            end
        end else begin
            if (fires < 1) begin
                $display("EDGE_FAIL scn=%0s hold=%0d why=no_fire", scn_str, edge_hold);
                fail = 1;
            end
            if (edge_hold == 1'b0) begin
                // 净零重开: the wipe must put the scales back at the opening
                // origin within a couple of cycles after the pulse.
                if (origin_after < 1) begin
                    $display("EDGE_FAIL scn=%0s edge=wipe why=no_origin_reset fire_t=%0d", scn_str, fire_t);
                    fail = 1;
                end
            end else begin
                // 留位续扫: no origin jump; the normal wrap continuation is
                // exactly the pre-pulse cell climbing onward.
                if (normal_cont != 1) begin
                    $display("EDGE_FAIL scn=%0s edge=hold why=no_continue fire_h=%0d fire_v=%0d expect_v=%0d",
                             scn_str, fire_h, fire_v, (line_arg + 1) % `V_TOTAL);
                    fail = 1;
                end
                if (origin_after != 0) begin
                    $display("EDGE_FAIL scn=%0s edge=hold why=unexpected_origin_reset", scn_str);
                    fail = 1;
                end
            end
        end

        if (fail) begin
            $display("EDGE_FAIL scn=%0s hold=%0d", scn_str, edge_hold);
            $finish;
        end
        $display("EDGE_PASS scn=%0s hold=%0d fires=%0d", scn_str, edge_hold, fires);
        $finish;
    end
endmodule
