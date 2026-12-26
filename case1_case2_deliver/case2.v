module fp_rounding #(
parameter DAT_WIDTH = 24
) (
input wire [DAT_WIDTH-1:0]  abs_value_i,
input wire                  sign_i,
input wire [1:0]            round_sticky_bits_i,
input wire [2:0]            rnd_mode_i,
input wire                  effective_subtraction_i,
output wire [DAT_WIDTH-1:0] abs_rounded_o,
output wire                 sign_o,
output wire                 exact_zero_o
);
wire n_sticky = ~(|round_sticky_bits_i);
wire n_rm10 = ~(rnd_mode_i[1] | rnd_mode_i[0]);
wire ru_m0 = n_rm10 & round_sticky_bits_i[1] & (rnd_mode_i[2] | round_sticky_bits_i[0] | abs_value_i[0]);
wire ru_m1 = rnd_mode_i[1] & (~n_sticky) & (sign_i ^ rnd_mode_i[0]);
wire ru_clean = ru_m1 | ru_m0;
wire round_up = (rnd_mode_i[2] & (rnd_mode_i[1] | rnd_mode_i[0])) ? 1'bx : ru_clean;
wire xguard = round_up ^ round_up;
localparam NZ4 = (DAT_WIDTH + 3) / 4;
(* keep *) wire [NZ4-1:0] z4;
genvar jz;
generate for (jz = 0; jz < NZ4; jz = jz + 1) begin : gz4
    localparam ZLO = 4 * jz;
    localparam ZHI = (ZLO + 3 < DAT_WIDTH) ? (ZLO + 3) : (DAT_WIDTH - 1);
    assign z4[jz] = ~(|abs_value_i[ZHI:ZLO]);
end endgenerate
assign exact_zero_o = (&z4) & n_sticky;
assign sign_o = (exact_zero_o & effective_subtraction_i) ? (~rnd_mode_i[2] & rnd_mode_i[1] & ~rnd_mode_i[0]) : sign_i;
(* keep *) wire c0 = round_up;
wire [DAT_WIDTH-1:0] s;
generate
if (DAT_WIDTH < 21) begin : g_sm
    wire [DAT_WIDTH:0] cs;
    assign cs[0] = c0;
    genvar i;
    for (i = 0; i < DAT_WIDTH; i = i + 1) begin : gs
        assign s[i]    = abs_value_i[i] ^ cs[i];
        assign cs[i+1] = cs[i] & abs_value_i[i];
    end
end else begin : g_wd

    (* keep *) wire p_0 = &abs_value_i[3:0];
    (* keep *) wire p_1 = &abs_value_i[7:4];
    (* keep *) wire p_2 = &abs_value_i[11:8];
    (* keep *) wire p_3 = &abs_value_i[15:12];
    
    (* keep *) wire c4  = c0 & p_0;
    (* keep *) wire c8  = c4 & p_1;
    (* keep *) wire c12 = c0 & p_0 & p_1 & p_2;
    (* keep *) wire c16 = c12 & p_3;
    (* keep *) wire c19 = c16 & abs_value_i[16] & abs_value_i[17] & abs_value_i[18];

    wire ci_1 = c0 & abs_value_i[0]; wire ci_2 = ci_1 & abs_value_i[1]; wire ci_3 = ci_2 & abs_value_i[2];
    (* keep *) wire tf_0 = ~(abs_value_i[3] | ci_3);
    assign s[0] = abs_value_i[0] ^ c0; assign s[1] = abs_value_i[1] ^ ci_1; assign s[2] = abs_value_i[2] ^ ci_2; assign s[3] = ~(tf_0 | c4);

    wire ci_5 = c4 & abs_value_i[4]; wire ci_6 = ci_5 & abs_value_i[5]; wire ci_7 = ci_6 & abs_value_i[6];
    (* keep *) wire tf_1 = ~(abs_value_i[7] | ci_7);
    assign s[4] = abs_value_i[4] ^ c4; assign s[5] = abs_value_i[5] ^ ci_5; assign s[6] = abs_value_i[6] ^ ci_6; assign s[7] = ~(tf_1 | c8);

    wire ci_9 = c8 & abs_value_i[8]; wire ci_10 = ci_9 & abs_value_i[9]; wire ci_11 = ci_10 & abs_value_i[10];
    (* keep *) wire tf_2 = ~(abs_value_i[11] | ci_11);
    assign s[8] = abs_value_i[8] ^ c8; assign s[9] = abs_value_i[9] ^ ci_9; assign s[10] = abs_value_i[10] ^ ci_10; assign s[11] = ~(tf_2 | c12);

    wire ci_13 = c12 & abs_value_i[12]; wire ci_14 = ci_13 & abs_value_i[13]; wire ci_15 = ci_14 & abs_value_i[14];
    (* keep *) wire tf_3 = ~(abs_value_i[15] | ci_15);
    assign s[12] = abs_value_i[12] ^ c12; assign s[13] = abs_value_i[13] ^ ci_13; assign s[14] = abs_value_i[14] ^ ci_14; assign s[15] = ~(tf_3 | c16);

    wire ci_17 = c16 & abs_value_i[16]; wire ci_18 = ci_17 & abs_value_i[17];
    (* keep *) wire tf_4 = ~(abs_value_i[18] | ci_18);
    assign s[16] = abs_value_i[16] ^ c16; assign s[17] = abs_value_i[17] ^ ci_17; assign s[18] = ~(tf_4 | c19);

    localparam TW = DAT_WIDTH - 19;
    if (TW == 5 && 1) begin : g_tl_par
        wire p19_20 = abs_value_i[19] & abs_value_i[20];
        wire c21 = c19 & p19_20;
        wire c22 = c21 & abs_value_i[21];
        wire c23 = c22 & abs_value_i[22];
        assign s[19] = abs_value_i[19] ^ c19;
        assign s[20] = abs_value_i[20] ^ (c19 & abs_value_i[19]);
        assign s[21] = abs_value_i[21] ^ c21;
        assign s[22] = abs_value_i[22] ^ c22;
        assign s[23] = abs_value_i[23] ^ c23;
    end else begin : g_tl_rip
        wire [TW:0] ct;
        assign ct[0] = c19;
        genvar kt;
        for (kt = 0; kt < TW; kt = kt + 1) begin : gtl
            assign s[19 + kt] = abs_value_i[19 + kt] ^ ct[kt];
            assign ct[kt+1]   = ct[kt] & abs_value_i[19 + kt];
        end
    end
end
endgenerate
assign abs_rounded_o = s ^ {DAT_WIDTH{xguard}};
endmodule
