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
wire ru_m1 = (~n_sticky) & (sign_i ^ rnd_mode_i[0]);
wire ru_m0 = ~rnd_mode_i[0] & round_sticky_bits_i[1] & (rnd_mode_i[2] | round_sticky_bits_i[0] | abs_value_i[0]);
wire ru_clean = rnd_mode_i[1] ? ru_m1 : ru_m0;
wire round_up = (rnd_mode_i[2] & (rnd_mode_i[1] | rnd_mode_i[0])) ? 1'bx : ru_clean;
wire xguard = round_up ^ round_up;

localparam NZ4 = (DAT_WIDTH + 3) / 4;
(* keep *) wire [NZ4-1:0] z4;
genvar jz;
generate for (jz = 0; jz < NZ4; jz = jz + 1) begin : gz4
    assign z4[jz] = ~(|abs_value_i[4*jz +: 4]);
end endgenerate
assign exact_zero_o = (&z4) & n_sticky;
assign sign_o = (exact_zero_o & effective_subtraction_i) ? (~rnd_mode_i[2] & rnd_mode_i[1] & ~rnd_mode_i[0]) : sign_i;

(* keep *) wire c0  = round_up;
(* keep *) wire p_0 = &abs_value_i[3:0];
(* keep *) wire c4  = c0  & p_0;
(* keep *) wire c7  = c4  & abs_value_i[4]  & abs_value_i[5]  & abs_value_i[6];
(* keep *) wire c10 = c7  & abs_value_i[7]  & abs_value_i[8]  & abs_value_i[9];
(* keep *) wire c13 = c10 & abs_value_i[10] & abs_value_i[11] & abs_value_i[12];
(* keep *) wire c16 = c13 & abs_value_i[13] & abs_value_i[14] & abs_value_i[15];
(* keep *) wire c19 = c16 & abs_value_i[16] & abs_value_i[17] & abs_value_i[18];
(* keep *) wire c21 = c19 & abs_value_i[19] & abs_value_i[20];

wire [DAT_WIDTH-1:0] s;
wire ci_1 = c0 & abs_value_i[0]; wire ci_2 = ci_1 & abs_value_i[1]; wire ci_3 = ci_2 & abs_value_i[2];
(* keep *) wire tf_0 = ~(abs_value_i[3] | ci_3);
assign s[0] = abs_value_i[0] ^ c0; assign s[1] = abs_value_i[1] ^ ci_1; assign s[2] = abs_value_i[2] ^ ci_2; assign s[3] = ~(tf_0 | c4);

wire ci_5 = c4 & abs_value_i[4]; wire ci_6 = ci_5 & abs_value_i[5];
(* keep *) wire tf_1 = ~(abs_value_i[6] | ci_6);
assign s[4] = abs_value_i[4] ^ c4; assign s[5] = abs_value_i[5] ^ ci_5; assign s[6] = ~(tf_1 | c7);

wire ci_8 = c7 & abs_value_i[7]; wire ci_9 = ci_8 & abs_value_i[8];
(* keep *) wire tf_2 = ~(abs_value_i[9] | ci_9);
assign s[7] = abs_value_i[7] ^ c7; assign s[8] = abs_value_i[8] ^ ci_8; assign s[9] = ~(tf_2 | c10);

wire ci_11 = c10 & abs_value_i[10]; wire ci_12 = ci_11 & abs_value_i[11];
(* keep *) wire tf_3 = ~(abs_value_i[12] | ci_12);
assign s[10] = abs_value_i[10] ^ c10; assign s[11] = abs_value_i[11] ^ ci_11; assign s[12] = ~(tf_3 | c13);

wire ci_14 = c13 & abs_value_i[13]; wire ci_15 = ci_14 & abs_value_i[14];
(* keep *) wire tf_4 = ~(abs_value_i[15] | ci_15);
assign s[13] = abs_value_i[13] ^ c13; assign s[14] = abs_value_i[14] ^ ci_14; assign s[15] = ~(tf_4 | c16);

wire ci_17 = c16 & abs_value_i[16]; wire ci_18 = ci_17 & abs_value_i[17];
(* keep *) wire tf_5 = ~(abs_value_i[18] | ci_18);
assign s[16] = abs_value_i[16] ^ c16; assign s[17] = abs_value_i[17] ^ ci_17; assign s[18] = ~(tf_5 | c19);

wire ci_20 = c19 & abs_value_i[19];
(* keep *) wire tf_6 = ~(abs_value_i[20] | ci_20);
assign s[19] = abs_value_i[19] ^ c19; assign s[20] = ~(tf_6 | c21);

wire ci_22 = c21 & abs_value_i[21]; wire ci_23 = ci_22 & abs_value_i[22];
assign s[21] = abs_value_i[21] ^ c21; assign s[22] = abs_value_i[22] ^ ci_22; assign s[23] = abs_value_i[23] ^ ci_23;

assign abs_rounded_o = s ^ {DAT_WIDTH{xguard}};
endmodule
