module barrel_shifter (in, ctrl, out);
  input  [7:0] in;
  input  [2:0] ctrl;
  output [7:0] out;
  wire [7:0] x;

  // Stage 1: 4-bit right shift controlled by ctrl[2]
  sh4 u_s4 (.a(in), .s(ctrl[2]), .z(x));

  // Stage 2: fused 0..3 right shift controlled by {ctrl[1],ctrl[0]}
  sh21 u_s21 (.a(x), .s1(ctrl[1]), .s0(ctrl[0]), .z(out));

endmodule

// 4-bit right shift with constant-0 fill
module sh4 (a, s, z);
  input  [7:0] a;
  input        s;
  output [7:0] z;
  assign z[7] = a[7] & ~s;
  assign z[6] = a[6] & ~s;
  assign z[5] = a[5] & ~s;
  assign z[4] = a[4] & ~s;
  assign z[3] = s ? a[7] : a[3];
  assign z[2] = s ? a[6] : a[2];
  assign z[1] = s ? a[5] : a[1];
  assign z[0] = s ? a[4] : a[0];
endmodule

// Fused 0..3 right shift: k={s1,s0}; z[i]=a[i+k] if i+k<=7 else 0
module sh21 (a, s1, s0, z);
  input  [7:0] a;
  input        s1, s0;
  output [7:0] z;

  // z[7]: only k=0 keeps a[7]; any shift >=1 -> 0
  assign z[7] = a[7] & ~s1 & ~s0;

  // z[6]: k=0->a[6], k=1->a[7], k>=2->0
  assign z[6] = s1 ? 1'b0 : (s0 ? a[7] : a[6]);

  // z[5]: k=0->a[5], k=1->a[6], k=2->a[7], k=3->0
  assign z[5] = s1 ? (s0 ? 1'b0 : a[7]) : (s0 ? a[6] : a[5]);

  // z[4]: k=0->a[4], k=1->a[5], k=2->a[6], k=3->a[7]
  assign z[4] = s1 ? (s0 ? a[7] : a[6]) : (s0 ? a[5] : a[4]);

  // z[3]: k=0->a[3], k=1->a[4], k=2->a[5], k=3->a[6]
  assign z[3] = s1 ? (s0 ? a[6] : a[5]) : (s0 ? a[4] : a[3]);

  // z[2]: k=0->a[2], k=1->a[3], k=2->a[4], k=3->a[5]
  assign z[2] = s1 ? (s0 ? a[5] : a[4]) : (s0 ? a[3] : a[2]);

  // z[1]: k=0->a[1], k=1->a[2], k=2->a[3], k=3->a[4]
  assign z[1] = s1 ? (s0 ? a[4] : a[3]) : (s0 ? a[2] : a[1]);

  // z[0]: k=0->a[0], k=1->a[1], k=2->a[2], k=3->a[3]
  assign z[0] = s1 ? (s0 ? a[3] : a[2]) : (s0 ? a[1] : a[0]);
endmodule
