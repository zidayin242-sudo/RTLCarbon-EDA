module div_16bit (
input  logic [15:0] A,
input  logic [7:0] B,
output logic [15:0] result,
output logic [15:0] odd
);
wire [7:0] rem [0:8];
wire [8:0] q;
wire b_nonzero = |B;
genvar k, i;

generate
for (k = 8; k >= 0; k = k - 1) begin : stg
    wire [8:0] cand = (k == 8) ? {1'b0, A[15:8]} : {rem[k+1], A[k]};
    wire [7:0] nb = ~B;
    wire [7:0] g  = cand[7:0] & nb;
    wire [7:0] kp = cand[7:0] | nb;
    wire G0 = g[3] | (kp[3] & (g[2] | (kp[2] & (g[1] | (kp[1] & g[0])))));
    wire G1 = g[7] | (kp[7] & (g[6] | (kp[6] & (g[5] | (kp[5] & g[4])))));
    wire K1 = kp[7] & kp[6] & kp[5] & kp[4];
    wire c0_out = G1 | (K1 & G0);
    wire gt_raw = (k == 8) ? c0_out : (cand[8] | c0_out);
    (* keep *) wire ngt = ~gt_raw;
    wire gt = ~ngt;
    assign q[k] = gt;

    wire [7:0] c1;
    assign c1[0] = 1'b1;
    assign c1[1] = kp[0];
    for (i = 1; i < 7; i = i + 1) begin : cy1
        assign c1[i+1] = g[i] | (kp[i] & c1[i]);
    end

    wire [7:0] r;
    assign r[0] = cand[0] ^ (gt & B[0]);
    for (i = 1; i < 8; i = i + 1) begin : rm
        assign r[i] = cand[i] ^ (gt & ~(B[i] ^ c1[i]));
    end
    assign rem[k] = r;
end
endgenerate

assign result = b_nonzero ? {7'd0, q} : 16'd0;
assign odd    = b_nonzero ? {8'd0, rem[0]} : 16'd0;
endmodule
