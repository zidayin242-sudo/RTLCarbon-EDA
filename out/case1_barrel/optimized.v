module barrel_shifter (in, ctrl, out);
input  [7:0] in;
input  [2:0] ctrl;
output [7:0] out;

wire [7:0] ny;
bs_stg_1a  u_hi(.in(in), .s0(ctrl[0]), .ny(ny));
bs_stg_42b u_lo(.ny(ny), .c2(ctrl[2]), .c1(ctrl[1]), .out(out));
endmodule

module bs_stg_1a(input [7:0] in, input s0, output [7:0] ny);
(* keep *) wire ns0_hi = ~s0, ns0_lo = ~s0;
wire [7:0] r;
assign r[7]   = ~(in[7] & ns0_hi);
assign r[6:4] = ~(({3{ns0_hi}} & in[6:4]) | ({3{s0}} & in[7:5]));
assign r[3:0] = ~(({4{ns0_lo}} & in[3:0]) | ({4{s0}} & in[4:1]));
assign ny = {r[7], r[6], r[5], r[4], r[3], r[2], r[1], r[0]};
endmodule

module bs_stg_42b(input [7:0] ny, input c2, input c1, output [7:0] out);
wire nc1_a = ~c1, nc1_b = nc1_a;
wire n00 = c2 | c1;
wire n01 = c2 | nc1_a;
wire [3:0] nx = c2 ? ny[7:4] : ny[3:0];
assign out[7:6] = ~(ny[7:6] | {2{n00}});
assign out[5:4] = ~((ny[5:4] | {2{n00}}) & (ny[7:6] | {2{n01}}));
assign out[3:2] = ~((nx[3:2] | {2{c1}})  & (ny[5:4] | {2{n01}}));
assign out[1:0] = ~((nx[1:0] | {2{c1}})  & (nx[3:2] | {2{nc1_b}}));
endmodule
