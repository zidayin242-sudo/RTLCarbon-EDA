module barrel_shifter (in, ctrl, out);
input [7:0] in; input [2:0] ctrl; output [7:0] out;
wire [7:0] ny;
bs_r1 u_hi(.in(in), .s0(ctrl[0]), .ny(ny));
bs_r2 u_lo(.ny(ny), .c2(ctrl[2]), .c1(ctrl[1]), .out(out));
endmodule
module bs_r1(input [7:0] in, input s0, output [7:0] ny);
wire ns0 = ~s0;
(* keep *) wire a3 = s0 & in[4];
assign ny[7] = ~(in[7] & ns0);
assign ny[6:4] = ~(s0 ? in[7:5] : in[6:4]);
assign ny[3] = ~(a3 | (ns0 & in[3]));
assign ny[2:0] = ~(s0 ? in[3:1] : in[2:0]);
endmodule
module bs_r2(input [7:0] ny, input c2, input c1, output [7:0] out);
(* keep *) wire nc1 = ~c1;
wire n00 = c2 | c1;
wire n01 = c2 | nc1;
(* keep *) wire n10 = ~(c2 & nc1);
(* keep *) wire [1:0] nx32 = c2 ? ny[7:6] : ny[3:2];
wire nx0 = c2 ? ny[4] : ny[0];
assign out[7:6] = ~(ny[7:6] | {2{n00}});
assign out[5:4] = ~((ny[5:4] | {2{n00}}) & (ny[7:6] | {2{n01}}));
assign out[3:2] = ~((nx32    | {2{c1}})  & (ny[5:4] | {2{n01}}));
assign out[1]   = ~((ny[1]   | n00)      & (ny[5]   | n10) & (nx32[1] | nc1));
assign out[0]   = ~((nx0     | c1)       & (nx32[0] | nc1));
endmodule
