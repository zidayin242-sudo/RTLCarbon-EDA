module verified_adder_64bit #(
    parameter DATA_WIDTH = 64,
    parameter STG_WIDTH = 16
) (
    input clk,
    input rst_n,
    input i_en,
    input [DATA_WIDTH-1:0] adda,
    input [DATA_WIDTH-1:0] addb,
    output [DATA_WIDTH:0] result,
    output reg o_en
);
localparam NB4 = STG_WIDTH / 4;

reg stage1, stage2, stage3;
reg [STG_WIDTH:0] q1_0, q1_1, q1_2, q1_3;
reg [STG_WIDTH-1:0] q2_0;
reg [STG_WIDTH:0] q2_1, q2_2, q2_3;
reg [2*STG_WIDTH-1:0] q3_lo;
reg [STG_WIDTH:0] q3_2, q3_3;
reg [DATA_WIDTH:0] p4;

always @(posedge clk, negedge rst_n) begin
    if (!rst_n) begin
        stage1 <= 1'b0; stage2 <= 1'b0; stage3 <= 1'b0; o_en <= 1'b0;
    end else begin
        stage1 <= i_en; stage2 <= stage1; stage3 <= stage2; o_en <= stage3;
    end
end

wire [STG_WIDTH:0] s1_pre [0:3];
genvar s, j;
generate for (s = 0; s < 4; s = s + 1) begin : g_add16
    wire [STG_WIDTH-1:0] a = adda[s*STG_WIDTH +: STG_WIDTH];
    wire [STG_WIDTH-1:0] b = addb[s*STG_WIDTH +: STG_WIDTH];
    wire [STG_WIDTH-1:0] p = a ^ b, g = a & b, k = a | b;
    wire [NB4-2:0] G4, P4;
    for (j = 0; j < NB4 - 1; j = j + 1) begin : gb4
        (* keep *) wire gk = g[4*j+3] | (k[4*j+3] & (g[4*j+2] | (k[4*j+2] & (g[4*j+1] | (k[4*j+1] & g[4*j])))));
        assign G4[j] = gk;
        assign P4[j] = (j == 0) ? 1'b0 : (&k[4*j +: 4]);
    end
    wire [NB4-1:0] C4;
    assign C4[0] = 1'b0;
    assign C4[1] = G4[0];
    assign C4[2] = G4[1] | (P4[1] & G4[0]);
    assign C4[3] = G4[2] | (P4[2] & (G4[1] | (P4[1] & G4[0])));
    wire [STG_WIDTH-1:0] sm;
    wire co16;
    for (j = 0; j < NB4; j = j + 1) begin : gsum
        wire c0 = C4[j];
        wire c1 = g[4*j]   | (p[4*j]   & c0);
        wire c2 = g[4*j+1] | (p[4*j+1] & c1);
        wire c3 = g[4*j+2] | (p[4*j+2] & c2);
        assign sm[4*j +: 4] = p[4*j +: 4] ^ {c3, c2, c1, c0};
        if (j == NB4 - 1) begin : gco
            (* keep *) wire g_hi3 = g[STG_WIDTH-1] | (k[STG_WIDTH-1] & (g[STG_WIDTH-2] | (k[STG_WIDTH-2] & g[STG_WIDTH-3])));
            wire p_hi3 = k[STG_WIDTH-1] & k[STG_WIDTH-2] & k[STG_WIDTH-3];
            assign co16 = g_hi3 | (p_hi3 & c1);
        end
    end
    assign s1_pre[s] = {co16, sm};
end endgenerate

wire [STG_WIDTH:0] inc_in [0:2];
wire [2:0] inc_cin;
wire [STG_WIDTH:0] inc_out [0:2];
assign inc_in[0] = q1_1; assign inc_cin[0] = q1_0[STG_WIDTH];
assign inc_in[1] = q2_2; assign inc_cin[1] = q2_1[STG_WIDTH];
assign inc_in[2] = q3_3; assign inc_cin[2] = q3_2[STG_WIDTH];

generate
    begin : gi_0
        wire [STG_WIDTH-1:0] a = inc_in[0][STG_WIDTH-1:0];
        (* keep *) wire c0   = inc_cin[0];
        (* keep *) wire p0_7 = &a[7:0];
        (* keep *) wire c4   = c0  & a[0]  & a[1] & a[2] & a[3];
        (* keep *) wire c8   = c0  & p0_7;
        (* keep *) wire c10  = c8  & a[8]  & a[9];
        (* keep *) wire c12  = c10 & a[10] & a[11];
        (* keep *) wire c14  = c12 & a[12] & a[13];
        wire [STG_WIDTH-1:0] sm;
        wire c1 = c0 & a[0]; wire c2 = c1 & a[1];
        (* keep *) wire t0 = ~(a[3] | (c2 & a[2]));
        assign sm[0] = a[0] ^ c0; assign sm[1] = a[1] ^ c1; assign sm[2] = a[2] ^ c2; assign sm[3] = ~(t0 | c4);
        wire c5 = c4 & a[4]; wire c6 = c5 & a[5];
        (* keep *) wire t1 = ~(a[7] | (c6 & a[6]));
        assign sm[4] = a[4] ^ c4; assign sm[5] = a[5] ^ c5; assign sm[6] = a[6] ^ c6; assign sm[7] = ~(t1 | c8);
        assign sm[8]  = a[8]  ^ c8;  assign sm[9]  = a[9]  ^ (c8  & a[8]);
        assign sm[10] = a[10] ^ c10; assign sm[11] = a[11] ^ (c10 & a[10]);
        assign sm[12] = a[12] ^ c12; assign sm[13] = a[13] ^ (c12 & a[12]);
        assign sm[14] = a[14] ^ c14; assign sm[15] = a[15] ^ (c14 & a[14]);
        assign inc_out[0] = {inc_in[0][STG_WIDTH] | (c14 & a[14] & a[15]), sm};
    end
    begin : gi_1
        wire [STG_WIDTH-1:0] a = inc_in[1][STG_WIDTH-1:0];
        (* keep *) wire c0   = inc_cin[1];
        (* keep *) wire p0_7 = &a[7:0];
        (* keep *) wire c2   = c0  & a[0]  & a[1];
        (* keep *) wire c4   = c2  & a[2]  & a[3];
        (* keep *) wire c6   = c4  & a[4]  & a[5];
        (* keep *) wire c8   = c0  & p0_7;
        (* keep *) wire c10  = c8  & a[8]  & a[9];
        (* keep *) wire c12  = c10 & a[10] & a[11];
        (* keep *) wire c14  = c12 & a[12] & a[13];
        wire [STG_WIDTH-1:0] cy;
        assign cy[0]  = c0;  assign cy[1]  = c0  & a[0];
        assign cy[2]  = c2;  assign cy[3]  = c2  & a[2];
        assign cy[4]  = c4;  assign cy[5]  = c4  & a[4];
        assign cy[6]  = c6;  assign cy[7]  = c6  & a[6];
        assign cy[8]  = c8;  assign cy[9]  = c8  & a[8];
        assign cy[10] = c10; assign cy[11] = c10 & a[10];
        assign cy[12] = c12; assign cy[13] = c12 & a[12];
        assign cy[14] = c14; assign cy[15] = c14 & a[14];
        assign inc_out[1] = {inc_in[1][STG_WIDTH] | (c14 & a[14] & a[15]), a ^ cy};
    end
    begin : gi_2
        wire [STG_WIDTH-1:0] a = inc_in[2][STG_WIDTH-1:0];
        (* keep *) wire c0   = inc_cin[2];
        (* keep *) wire p0_7 = &a[7:0];
        (* keep *) wire p8_11 = &a[11:8];
        (* keep *) wire c4   = c0  & a[0]  & a[1] & a[2] & a[3];
        (* keep *) wire c8   = c0  & p0_7;
        (* keep *) wire c10  = c8  & a[8]  & a[9];
        (* keep *) wire c12  = c0  & p0_7  & p8_11;
        (* keep *) wire c14  = c12 & a[12] & a[13];
        wire [STG_WIDTH-1:0] sm;
        wire c1 = c0 & a[0]; wire c2 = c1 & a[1];
        (* keep *) wire t0 = ~(a[3] | (c2 & a[2]));
        assign sm[0] = a[0] ^ c0; assign sm[1] = a[1] ^ c1; assign sm[2] = a[2] ^ c2; assign sm[3] = ~(t0 | c4);
        wire c5 = c4 & a[4]; wire c6 = c5 & a[5];
        (* keep *) wire t1 = ~(a[7] | (c6 & a[6]));
        assign sm[4] = a[4] ^ c4; assign sm[5] = a[5] ^ c5; assign sm[6] = a[6] ^ c6; assign sm[7] = ~(t1 | c8);
        assign sm[8]  = a[8]  ^ c8;  assign sm[9]  = a[9]  ^ (c8  & a[8]);
        assign sm[10] = a[10] ^ c10; assign sm[11] = a[11] ^ (c10 & a[10]);
        assign sm[12] = a[12] ^ c12; assign sm[13] = a[13] ^ (c12 & a[12]);
        assign sm[14] = a[14] ^ c14; assign sm[15] = a[15] ^ (c14 & a[14]);
        assign inc_out[2] = {inc_in[2][STG_WIDTH] | (c14 & a[14] & a[15]), sm};
    end
endgenerate

always @(posedge clk) begin
    q1_0  <= s1_pre[0]; q1_1 <= s1_pre[1]; q1_2 <= s1_pre[2]; q1_3 <= s1_pre[3];
    q2_0  <= q1_0[STG_WIDTH-1:0]; q2_1 <= inc_out[0]; q2_2 <= q1_2; q2_3 <= q1_3;
    q3_lo <= {q2_1[STG_WIDTH-1:0], q2_0}; q3_2 <= inc_out[1]; q3_3 <= q2_3;
end

always @(posedge clk, negedge rst_n) begin
    if (!rst_n) p4 <= {(DATA_WIDTH+1){1'b0}};
    else if (stage3) p4 <= {inc_out[2], q3_2[STG_WIDTH-1:0], q3_lo};
end

assign result = p4;
endmodule
