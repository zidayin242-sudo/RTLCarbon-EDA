module LIFObuffer (
input [3:0] dataIn,
input RW,
input EN,
input Rst,
input clk,
output wire EMPTY,
output reg FULL,
output reg [3:0] dataOut
);
reg [3:0] ns0, ns1, ns2, ns3;
reg [2:0] st;

assign EMPTY = st[2];

wire [2:0] st_push = {1'b0, st[1] | st[0], ~st[2] & ~st[1]};
wire [2:0] st_pop  = {~st[1] & ~st[0], st[1] & ~st[0], st[1]};

wire act      = EN & ~Rst;
wire not_full = ~(st[1] & ~st[0]);
(* keep *) wire sh_push_0 = act & ~RW & not_full;
(* keep *) wire sh_push_1 = act & ~RW & not_full;
(* keep *) wire sh_push_2 = act & ~RW & not_full;
(* keep *) wire sh_pop_0  = act & RW;
(* keep *) wire sh_pop_1  = act & RW;
(* keep *) wire sh_pop_2  = act & RW;
(* keep *) wire sh_hold_0 = ~(act & (RW | not_full));
(* keep *) wire sh_hold_1 = ~(act & (RW | not_full));
(* keep *) wire sh_hold_2 = ~(act & (RW | not_full));

always @ (posedge clk) begin
if (EN) begin
if (Rst) begin
st <= 3'b100;
dataOut <= 4'h0;
end else begin
st <= RW ? st_pop : st_push;
FULL <= ~RW & st[1];
dataOut <= (RW & ~st[2]) ? ~ns0 : 4'hx;
end
end
end

always @ (posedge clk) begin
ns0 <= ({4{sh_push_0}} & ~dataIn) | ({4{sh_pop_0}} & ns1) | ({4{sh_hold_0}} & ns0);
ns1 <= ({4{sh_push_1}} & ns0)     | ({4{sh_pop_1}} & ns2) | ({4{sh_hold_1}} & ns1);
ns2 <= ({4{sh_push_2}} & ns1)     | ({4{sh_pop_2}} & ns3) | ({4{sh_hold_2}} & ns2);
if (sh_push_0) ns3 <= ns2;
end
endmodule
