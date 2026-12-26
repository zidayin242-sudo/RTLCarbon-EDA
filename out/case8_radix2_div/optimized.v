`timescale 1ns/1ps
module verified_radix2_div(
input wire clk,
input wire rst,
input wire [7:0] dividend,
input wire [7:0] divisor,
input wire sign,
input wire opn_valid,
output wire res_valid,
input wire res_ready,
output wire [15:0] result
);
function [7:0] cneg8(input [7:0] a, input en);
reg [6:0] nz;
reg o01, o02, o03, o45;
begin
o01 = a[0] | a[1];
o02 = o01 | a[2];
o03 = o02 | a[3];
o45 = a[4] | a[5];
nz[0] = a[0];
nz[1] = o01;
nz[2] = o02;
nz[3] = o03;
nz[4] = o03 | a[4];
nz[5] = o03 | o45;
nz[6] = o03 | o45 | a[6];
cneg8 = a ^ {({7{en}} & nz), 1'b0};
end
endfunction

reg [15:1] SR;
reg [7:0] NEG_DIVISOR;
reg div_sign, q_sign;
reg [3:0] st;

wire busy = st[3];
assign res_valid = ~st[3] & st[0];
wire sr0 = ~st[3] & st[1];
wire all20 = &st[2:0];
wire done = st[3] & all20;
wire load = ~st[3] & ~st[0] & opn_valid;

wire [7:0] R = SR[15:8];
wire [7:0] Q = {SR[7:1], sr0};

wire [7:0] sg = R & NEG_DIVISOR;
wire [7:0] sk = R | NEG_DIVISOR;
wire [7:0] sc;
assign sc[0] = 1'b0;
assign sc[1] = sg[0];
assign sc[2] = sg[1] | (sk[1] & sg[0]);
assign sc[3] = sg[2] | (sk[2] & sc[2]);
(* keep *) wire G0 = sg[3] | (sk[3] & sc[3]);
(* keep *) wire G1 = sg[7] | (sk[7] & (sg[6] | (sk[6] & (sg[5] | (sk[5] & sg[4])))));
(* keep *) wire K1 = &sk[7:4];
assign sc[4] = G0;
assign sc[5] = sg[4] | (sk[4] & G0);
assign sc[6] = sg[5] | (sk[5] & sc[5]);
assign sc[7] = sg[6] | (sk[6] & sc[6]);
wire CO = G1 | (K1 & G0);
wire [7:0] mux_result = R ^ ({8{CO}} & (NEG_DIVISOR ^ sc[7:0]));

wire [7:0] divident_abs = cneg8(dividend, sign & dividend[7]);
wire [7:0] neg_divisor  = cneg8(divisor, ~(sign & divisor[7]));
wire [7:0] remainer     = cneg8(R, sign & div_sign);
wire [7:0] quotient     = cneg8(Q, sign & q_sign);
assign result = {remainer, quotient};

always @(posedge clk) if(load) begin
div_sign <= dividend[7];
q_sign <= dividend[7] ^ divisor[7];
end

always @(posedge clk) if(~busy) NEG_DIVISOR <= neg_divisor;

always @(posedge clk) if(rst) st <= 4'b0000; else begin
st[3] <= load | (st[3] & ~all20);
st[2] <= st[3] & ~all20 & (st[2] ^ (st[1] & st[0]));
st[1] <= load ? 1'b0 : (st[3] ? (all20 ? CO : (st[1] ^ st[0])) : st[1]);
st[0] <= load ? 1'b0 : (st[3] ? (all20 | ~st[0]) : (st[0] & ~res_ready));
end

wire load_en  = ~rst & load;
wire keep_hi  = ~rst & ~load & ~busy;
wire shift_en = ~rst & busy & ~done;
wire done_en  = ~rst & busy & done;
wire keep_lo  = ~rst & ~load & ~(busy & ~done);

always @(posedge clk) begin
SR[15:9] <= ({7{keep_hi}} & SR[15:9]) | ({7{shift_en}} & mux_result[6:0]) | ({7{done_en}} & mux_result[7:1]);
SR[8]    <= (keep_hi & SR[8]) | (load_en & divident_abs[7]) | (shift_en & SR[7]) | (done_en & mux_result[0]);
SR[7:1]  <= ({7{keep_lo}} & SR[7:1]) | ({7{load_en}} & divident_abs[6:0]) | ({7{shift_en}} & {SR[6:1], CO});
end
endmodule
