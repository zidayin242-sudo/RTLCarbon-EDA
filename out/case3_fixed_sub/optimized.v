module fixed_point_subtractor #(
    parameter Q = 15,
    parameter N = 32
) (
    input  [N-1:0] a,
    input  [N-1:0] b,
    output [N-1:0] c
);
localparam W    = N - 1;
localparam W1   = 2;
localparam W0   = (W - W1) / 2;
localparam W2   = W - W0 - W1;
localparam TOPK = 3;
localparam LOW  = W - TOPK;
localparam NB   = (LOW + 3) / 4;
localparam PW   = 4 * NB;
localparam PAD  = PW - LOW;

wire sa = a[N-1];
wire sb = b[N-1];
wire same = ~(sa ^ sb);
wire [W-1:0] ma = a[W-1:0];
wire [W-1:0] mb = b[W-1:0];
wire [W-1:0] pa = ma ^ mb;
wire [W-1:0] ps = ~pa;
wire [W-1:0] ga = ma & mb;
wire [W-1:0] gs = ma & ~mb;

integer i;
reg [W0:0] ca_b0, cs_b0;
reg [W1:0] ca_g1, cs_g1, ca_b1, cs_b1;
reg [W2:0] ca_b2, cs_b2;

always @(*) begin
    ca_b0[0] = 1'b0;
    cs_b0[0] = 1'b1;
    for (i = 0; i < W0; i = i + 1) begin
        ca_b0[i+1] = ga[i] | (pa[i] & ca_b0[i]);
        cs_b0[i+1] = gs[i] | (ps[i] & cs_b0[i]);
    end
end
(* keep *) wire ca_G0 = ca_b0[W0];
(* keep *) wire cs_G0 = cs_b0[W0];

always @(*) begin
    ca_g1[0] = 1'b0;
    cs_g1[0] = 1'b0;
    for (i = 0; i < W1; i = i + 1) begin
        ca_g1[i+1] = ga[W0+i] | (pa[W0+i] & ca_g1[i]);
        cs_g1[i+1] = gs[W0+i] | (ps[W0+i] & cs_g1[i]);
    end
end
(* keep *) wire ca_G1 = ca_g1[W1];
(* keep *) wire ca_P1 = &pa[W0 +: W1];
(* keep *) wire cs_G1 = cs_g1[W1];
(* keep *) wire cs_P1 = &ps[W0 +: W1];
wire ca_CK2 = ca_G1 | (ca_P1 & ca_G0);
wire cs_CK2 = cs_G1 | (cs_P1 & cs_G0);

always @(*) begin
    ca_b1[0] = ca_G0;
    cs_b1[0] = cs_G0;
    for (i = 0; i < W1; i = i + 1) begin
        ca_b1[i+1] = ga[W0+i] | (pa[W0+i] & ca_b1[i]);
        cs_b1[i+1] = gs[W0+i] | (ps[W0+i] & cs_b1[i]);
    end
    ca_b2[0] = ca_CK2;
    cs_b2[0] = cs_CK2;
    for (i = 0; i < W2; i = i + 1) begin
        ca_b2[i+1] = ga[W0+W1+i] | (pa[W0+W1+i] & ca_b2[i]);
        cs_b2[i+1] = gs[W0+W1+i] | (ps[W0+W1+i] & cs_b2[i]);
    end
end

wire [W-1:0] ca_c = {ca_b2[W2-1:0], ca_b1[W1-1:0], ca_b0[W0-1:0]};
wire [W-1:0] cs_c = {cs_b2[W2-1:0], cs_b1[W1-1:0], cs_b0[W0-1:0]};
wire a_gt_b = cs_b2[W2] & ~(&ps);
wire [W-1:0] mag = pa ^ (same ? ~cs_c : ca_c);

wire [PW-1:0] mag_lo_p = {{PAD{1'b0}}, mag[LOW-1:0]};
(* keep *) wire [NB-1:0] z4;
genvar jz;
generate for (jz = 0; jz < NB; jz = jz + 1) begin : g_z4
    assign z4[jz] = ~(|mag_lo_p[4*jz +: 4]);
end endgenerate
wire top_nz = |(pa[W-1:LOW] ^ (ma[W-2:LOW-1] | mb[W-2:LOW-1]));
wire sum_nz = (~(&z4)) | top_nz;
wire res_sign = same ? sa : (sum_nz & (sa ? a_gt_b : ~a_gt_b));
assign c = {res_sign, mag};
endmodule
