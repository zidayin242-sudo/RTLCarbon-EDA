module verified_accu(clk, rst_n, data_in, valid_in, valid_out, data_out);
input clk;
wire clk;
input rst_n;
wire rst_n;
input [7:0] data_in;
wire [7:0] data_in;
input valid_in;
wire valid_in;
output valid_out;
reg valid_out;
output [9:0] data_out;
reg [9:0] data_out;
reg [1:0] count;

wire keep_b = ~(valid_out & ~valid_in);
(* keep *) wire acc = ~(count[1] & count[0]);
wire keep_a = ~(count[1] & count[0] & keep_b);

wire [5:0] gl = data_out[5:0] & data_in[5:0];
wire [5:0] kl = data_out[5:0] | data_in[5:0];
wire cl1 = gl[0];
wire cl2 = gl[1] | (kl[1] & cl1);
wire cl3 = gl[2] | (kl[2] & cl2);
wire cl4 = gl[3] | (kl[3] & cl3);
wire cl5 = gl[4] | (kl[4] & cl4);
wire cl6 = gl[5] | (kl[5] & cl5);

wire [5:0] nal = ~(data_out[5:0] & {6{keep_a}});
wire [5:0] nbl = ~(data_in[5:0] & {6{keep_b}});
wire [5:0] ab_lo = nal ^ nbl;
wire [5:0] next_lo = { ab_lo[5:1] ^ ({cl5,cl4,cl3,cl2,cl1} & {5{acc}}), ab_lo[0] };

wire c6 = acc & cl6;
wire [3:0] na_hi = ~(data_out[9:6] & {4{keep_a}});
wire [1:0] nb_hi = ~(data_in[7:6] & {2{keep_b}});
wire gh_6 = ~(na_hi[0] | nb_hi[0]);
wire kh_6 = ~(na_hi[0] & nb_hi[0]);
wire gh_7 = ~(na_hi[1] | nb_hi[1]);
wire kh_7 = ~(na_hi[1] & nb_hi[1]);
wire c7 = gh_6 | (kh_6 & c6);
wire c8 = gh_7 | (kh_7 & c7);
wire next_6 = (na_hi[0] ^ nb_hi[0]) ^ c6;
wire next_7 = (na_hi[1] ^ nb_hi[1]) ^ c7;
wire next_8 = ~(na_hi[2] ^ c8);
wire next_9 = ~(na_hi[3] ^ (~na_hi[2] & c8));

always @(posedge clk, negedge rst_n)
if (!rst_n) data_out <= 10'h000;
else data_out <= { next_9, next_8, next_7, next_6, next_lo };

always @(posedge clk, negedge rst_n)
if (!rst_n) count <= 2'b11;
else begin
count[0] <= count[1];
count[1] <= ~(count[0] & keep_b);
end

always @(posedge clk, negedge rst_n)
if (!rst_n) valid_out <= 1'b0;
else valid_out <= count[1] & ~count[0];
endmodule
