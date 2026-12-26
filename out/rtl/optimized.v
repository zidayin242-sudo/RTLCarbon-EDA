module opt_top #(
parameter W = 8
) (
input  wire [W-1:0]   a,
input  wire [W-1:0]   b,
input  wire [W-1:0]   c,
input  wire [W-1:0]   d,
input  wire           sel,
output wire [2*W-1:0] y
);
wire [W-1:0] m0 = sel ? c : a;
wire [W-1:0] m1 = sel ? d : b;
assign y = m0 * m1;
endmodule
