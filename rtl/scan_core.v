`include "timing_params.vh"

// Top: scanline timing core (not a queue, not a renderer).
//
// Mid-frame clear pulse has two mutually exclusive listening edges:
//   CLEAR_HOLD=0 / clear_hold_i=0  -> 净零重开 (rst_wipe): the clear pulse
//                                      asserts the beam reset, so line/field
//                                      scales return to the cold-start origin
//                                      and the pre-pulse segment is sealed.
//   CLEAR_HOLD=1 / clear_hold_i=1  -> 留位续扫 (rst_hold): the pulse is a
//                                      marker only; counters keep the cell
//                                      before the pulse and keep climbing, so
//                                      the in-window set continues the old one.
// The runtime port is safe when left unconnected (z compares as not-1), so all
// legacy testbenches keep the wipe behaviour byte-for-byte.
module scan_core #(
    parameter [0:0] CLEAR_HOLD = 1'b0
) (
    input  wire                 clk,
    input  wire                 rst_n,
    input  wire                 pol_h_low,
    input  wire                 pol_v_low,
    input  wire                 mid_arm,
    input  wire [`Y_W:0]        mid_line,
    input  wire                 porch_load,
    input  wire [3:0]           h_back_i,
    input  wire [3:0]           h_front_i,
    input  wire [3:0]           v_back_i,
    input  wire [3:0]           v_front_i,
    output wire                 hsync,
    output wire                 vsync,
    output wire                 de,
    output wire [`X_W-1:0]      pix_x,
    output wire [`Y_W-1:0]      pix_y,
    output wire                 frame_end,
    output wire [7:0]           frame_id,
    output wire                 mid_fire,
    output wire [3:0]           h_back_o,
    output wire [3:0]           h_front_o,
    output wire [3:0]           v_back_o,
    output wire [3:0]           v_front_o,
    input  wire                 clear_hold_i
);
    wire [`X_W:0] h_count;
    wire [`Y_W:0] v_count;
    wire          h_wrap;
    wire          v_wrap;
    wire          core_rst_n;
    wire          hsync_n_unused;
    wire          vsync_n_unused;

    // Selected listening edge: compile-time parameter OR runtime level.
    // An unconnected input reads z; the case-equality treats z/x as wipe.
    wire hold_mode = CLEAR_HOLD || (clear_hold_i === 1'b1);

    // Mid-fire can request a soft wipe of beam counters via rst_n AND, but
    // only on the 净零重开 edge. On 留位续扫 the pulse never touches counters.
    wire mid_wipe = mid_fire && !hold_mode;
    assign core_rst_n = rst_n & ~mid_wipe;

    h_beam u_h (
        .clk     (clk),
        .rst_n   (core_rst_n),
        .h_count (h_count),
        .h_wrap  (h_wrap),
        .hsync_n (hsync_n_unused)
    );

    v_beam u_v (
        .clk     (clk),
        .rst_n   (core_rst_n),
        .h_wrap  (h_wrap),
        .v_count (v_count),
        .v_wrap  (v_wrap),
        .vsync_n (vsync_n_unused)
    );

    sync_form u_sf (
        .h_count   (h_count),
        .v_count   (v_count),
        .pol_h_low (pol_h_low),
        .pol_v_low (pol_v_low),
        .hsync     (hsync),
        .vsync     (vsync)
    );

    wire            de_raw;
    wire            de_front;
    wire            de_spill;
    wire            frame_kill_unused;
    wire [`X_W-1:0] pix_x_raw;
    wire [`Y_W-1:0] pix_y_raw;
    wire            risk_latched_unused;

    active_window u_aw (
        .h_count (h_count),
        .v_count (v_count),
        .de      (de_raw),
        .pix_x   (pix_x_raw),
        .pix_y   (pix_y_raw)
    );

    // Empty-policy hooks (passthrough today): force real wiring work on forks.
    front_class u_fc (
        .de_raw  (de_raw),
        .in_front(1'b0),
        .mode_cut(1'b0),
        .de_adj  (de_front)
    );

    spill_guard u_sg (
        .de_in        (de_front),
        .sync_overlap (1'b0),
        .mode_forbid  (1'b0),
        .de_out       (de_spill),
        .frame_kill   (frame_kill_unused)
    );

    origin_pick u_op (
        .pix_x_raw  (pix_x_raw),
        .pix_y_raw  (pix_y_raw),
        .in_active  (de_spill),
        .mode_window(1'b1),
        .pix_x      (pix_x),
        .pix_y      (pix_y)
    );

    assign de = de_spill & ~frame_kill_unused;

    mid_event u_mid (
        .clk        (clk),
        .rst_n      (rst_n),
        .arm        (mid_arm),
        .fire_line  (mid_line),
        .v_count    (v_count),
        .h_wrap     (h_wrap),
        .fire_pulse (mid_fire)
    );

    latch_audit u_la (
        .clk          (clk),
        .rst_n        (rst_n),
        .suspect      (1'b0),
        .risk_latched (risk_latched_unused)
    );

    frame_stamp u_fs (
        .clk       (clk),
        .rst_n     (rst_n),
        .frame_end (frame_end),
        .frame_id  (frame_id)
    );

    porch_book u_pb (
        .clk       (clk),
        .rst_n     (rst_n),
        .load_en   (porch_load),
        .h_back_i  (h_back_i),
        .h_front_i (h_front_i),
        .v_back_i  (v_back_i),
        .v_front_i (v_front_i),
        .h_back_o  (h_back_o),
        .h_front_o (h_front_o),
        .v_back_o  (v_back_o),
        .v_front_o (v_front_o)
    );

    assign frame_end = v_wrap;
endmodule
