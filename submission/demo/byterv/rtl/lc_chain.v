`default_nettype none

module lc_chain #(
    parameter WIDTH = 8,
    parameter [15:0] INIT = 16'h9696,
    parameter FF = 0
) (
    input wire clk,
    input wire en,
    input wire sr,
    input wire ci,
    input wire [WIDTH-1:0] i1,
    input wire [WIDTH-1:0] i2,
    input wire i3,
    output wire [WIDTH-1:0] o,
    output wire co
);
    wire [WIDTH:0] carry;
    lc seed (.clk(clk), .en(1'b1), .sr(1'b0), .ci(1'b0), .i1(ci), .i2(ci), .i3(1'b0), .o(), .co(carry[0]));
    genvar i;
    generate
        for (i = 0; i < WIDTH; i = i + 1) begin : bits
            lc #(.INIT(INIT), .FF(FF)) cell_i (
                .clk(clk), .en(en), .sr(sr), .ci(carry[i]), .i1(i1[i]), .i2(i2[i]), .i3(i3),
                .o(o[i]), .co(carry[i+1])
            );
        end
    endgenerate
    assign co = carry[WIDTH];
endmodule

`default_nettype wire
