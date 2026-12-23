`default_nettype none

module byterv24 (
    inout wire [7:0] D,
    output wire [1:0] C
);
    wire clk_pad, clk, reset_pad, rst;
    (* keep *) USER_CLK clk_pad_i (.CLOCK(clk_pad));
    (* keep *) GBUF clk_buf_i (.IN(clk_pad), .OUT(clk));
    (* keep *) SYS_RESET reset_pad_i (.RESET(reset_pad));
    (* keep *) GBUF reset_buf_i (.IN(reset_pad), .OUT(rst));

    wire [7:0] din, dout;
    wire drive;
    wire [1:0] command;
    core core_i (.clk(clk), .rst(rst), .din(din), .dout(dout), .drive(drive), .command(command));

    genvar i;
    generate
        for (i = 0; i < 8; i = i + 1) begin : data
            (* keep *) IOBUF #(.IN_REG(1), .EN_REG(1), .OUT_REG(1)) pad (
                .CLK(clk), .IN(dout[i]), .EN(drive), .OUT(din[i]), .PAD(D[i])
            );
        end
        for (i = 0; i < 2; i = i + 1) begin : control
            (* keep *) IOBUF #(.IN_REG(1), .EN_REG(1), .OUT_REG(1)) pad (
                .CLK(clk), .IN(command[i]), .EN(1'b1), .OUT(), .PAD(C[i])
            );
        end
    endgenerate
endmodule

`default_nettype wire
