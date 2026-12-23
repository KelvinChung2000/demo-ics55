`timescale 1ns / 1ps
`default_nettype none

module lc_check #(
    parameter [15:0] INIT = 16'h0000,
    parameter FF = 0
) (
    input wire clk,
    input wire [5:0] stimulus,
    output wire same
);
    wire o, co, fabric_o, fabric_co;
    wire [3:0] operand = stimulus[3:0];
    lc #(.INIT(INIT), .FF(FF)) model (
        .clk(clk), .en(stimulus[4]), .sr(stimulus[5]), .ci(operand[0]), .i1(operand[1]), .i2(operand[2]), .i3(operand[3]), .o(o), .co(co)
    );
    FABULOUS_LC fabric (
        .I({operand[3:1], 1'b0}), .O(fabric_o), .Ci(operand[0]), .Co(fabric_co), .SR(stimulus[5]), .EN(stimulus[4]), .CLK(clk),
        .ConfigBits({1'b0, 1'b1, FF != 0, INIT})
    );
    assign same = {o, co} === {fabric_o, fabric_co};
endmodule

module macc_check #(
    parameter C_REG = 0,
    parameter ACC_OUT = 0
) (
    input wire clk,
    input wire acc_rst,
    input wire [35:0] stimulus,
    output wire same
);
    wire [19:0] q, fabric_q;
    macc_vec #(.C_REG(C_REG), .ACC_OUT(ACC_OUT)) model (
        .clk(clk), .acc_rst(acc_rst), .a(stimulus[7:0]), .b(stimulus[15:8]), .c(stimulus[35:16]), .q(q)
    );
    fabric_macc_vec #(.C_REG(C_REG), .ACC_OUT(ACC_OUT)) fabric (
        .clk(clk), .acc_rst(acc_rst), .a(stimulus[7:0]), .b(stimulus[15:8]), .c(stimulus[35:16]), .q(fabric_q)
    );
    assign same = q === fabric_q;
endmodule

module primitives_tb;
    localparam integer CYCLES = 20000;
    reg clk = 1'b0;
    always #5 clk = ~clk;

    reg [5:0] lc_stimulus = 6'b100000;
    reg [35:0] macc_stimulus = 36'd0;
    reg acc_rst = 1'b1;
    wire [8:0] same;
    lc_check #(.INIT(16'h9600)) adder (.clk(clk), .stimulus(lc_stimulus), .same(same[0]));
    lc_check #(.INIT(16'h9696), .FF(1)) branch_target (.clk(clk), .stimulus(lc_stimulus), .same(same[1]));
    lc_check #(.INIT(16'hF096), .FF(1)) next_address (.clk(clk), .stimulus(lc_stimulus), .same(same[2]));
    lc_check #(.INIT(16'h96F0)) accumulator (.clk(clk), .stimulus(lc_stimulus), .same(same[3]));
    lc_check #(.INIT(16'hEE22), .FF(1)) carry (.clk(clk), .stimulus(lc_stimulus), .same(same[4]));
    lc_check #(.INIT(16'h55D4), .FF(1)) compare (.clk(clk), .stimulus(lc_stimulus), .same(same[5]));
    macc_check #(.C_REG(1), .ACC_OUT(1)) delay_line (.clk(clk), .acc_rst(1'b0), .stimulus({macc_stimulus[35:16], 16'd0}), .same(same[6]));
    macc_check #(.ACC_OUT(1)) multiplier (.clk(clk), .acc_rst(acc_rst), .stimulus(macc_stimulus), .same(same[7]));

    reg [3:0] d;
    reg [1:0] s;
    wire y;
    mux4 mux (.d(d), .s(s), .y(y));
    assign same[8] = y === d[s];

    integer cycle;
    initial begin
        {d, s} = 6'd0;
        for (cycle = 0; cycle < CYCLES; cycle = cycle + 1) begin
            @(negedge clk);
            if (cycle > 3 && same !== 9'h1ff) $fatal(1, "cycle %0d: models differ from the fabric, match mask %b", cycle, same);
            lc_stimulus = cycle < 2 ? 6'b100000 : $urandom;
            macc_stimulus = {$urandom, $urandom};
            acc_rst = cycle < 2 || $urandom % 8 == 0;
            {d, s} = $urandom;
        end
        $display("PASS %0d cycles", CYCLES);
        $finish;
    end
endmodule

`default_nettype wire
