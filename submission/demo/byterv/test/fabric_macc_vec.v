`default_nettype none

module fabric_macc_vec #(
    parameter C_REG = 0,
    parameter ACC_OUT = 0
) (
    input wire clk,
    input wire acc_rst,
    input wire [7:0] a,
    input wire [7:0] b,
    input wire [19:0] c,
    output wire [19:0] q
);
    fabric_MACC_8x8_20 macc (
        .CLK(clk), .EN(1'b1), .ACC_RST(acc_rst), .ACC_CI(1'b0), .ACC_CO(), .A(a), .B(b), .C(c), .Q(q),
        .ConfigBits({1'b0, ACC_OUT != 0, 2'b00, C_REG != 0, 2'b00})
    );
endmodule

`default_nettype wire
