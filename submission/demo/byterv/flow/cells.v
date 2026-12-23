(* blackbox, keep *)
module lc #(
    parameter [15:0] INIT = 16'h0000,
    parameter FF = 0
) (
    input wire clk,
    input wire en,
    input wire sr,
    input wire ci,
    input wire i1,
    input wire i2,
    input wire i3,
    output wire o,
    output wire co
);
endmodule

(* blackbox, keep *)
module MACC_8x8_20 (
    input CLK,
    input EN,
    input ACC_RST,
    input ACC_CI,
    output ACC_CO,
    input A0, A1, A2, A3, A4, A5, A6, A7,
    input B0, B1, B2, B3, B4, B5, B6, B7,
    input C0, C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12, C13, C14, C15, C16, C17, C18, C19,
    output Q0, Q1, Q2, Q3, Q4, Q5, Q6, Q7, Q8, Q9, Q10, Q11, Q12, Q13, Q14, Q15, Q16, Q17, Q18, Q19
);
    parameter A_REG = 0;
    parameter B_REG = 0;
    parameter C_REG = 0;
    parameter SIGN_EXT = 0;
    parameter ACC_SEL = 0;
    parameter ACC_OUT = 0;
    parameter CLK_INV = 0;
endmodule

(* blackbox *)
module dff #(
    parameter SET = 0
) (
    input wire clk,
    input wire d,
    input wire en,
    input wire sr,
    output wire q
);
endmodule

(* blackbox *)
module lut4 #(
    parameter [15:0] INIT = 16'h0000
) (
    input wire [3:0] i,
    output wire o
);
endmodule


(* blackbox, keep *)
module IOBUF #(
    parameter EN_REG = 0,
    parameter IN_REG = 0,
    parameter OUT_REG = 0
) (
    input wire CLK,
    input wire IN,
    input wire EN,
    output wire OUT,
    inout wire PAD
);
endmodule

(* blackbox, keep *)
module GBUF (
    input wire IN,
    output wire OUT
);
endmodule

(* blackbox, keep *)
module SYS_RESET (
    output wire RESET
);
endmodule

(* blackbox, keep *)
module USER_CLK (
    output wire CLOCK
);
endmodule
