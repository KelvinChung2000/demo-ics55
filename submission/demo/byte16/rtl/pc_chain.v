`default_nettype none

module pc_chain (
    input wire clk,
    input wire en,
    input wire sr,
    input wire ci,
    input wire [6:0] value,
    output wire [6:0] next,
    output wire carry
);
    wire [7:0] chain;
    genvar i;
    lc seed_i (.clk(clk), .en(1'b1), .sr(1'b0), .ci(1'b0), .i1(ci), .i2(ci), .i3(1'b0), .o(), .co(chain[0]));
    generate
        for (i = 0; i < 7; i = i + 1) begin : bits
            lc #(.INIT(16'h6666), .FF(1)) cell_i (
                .clk(clk), .en(en), .sr(sr), .ci(chain[i]), .i1(value[i]), .i2(1'b0), .i3(1'b0),
                .o(next[i]), .co(chain[i+1])
            );
        end
    endgenerate
    lc #(.INIT(16'hAAAA), .FF(1)) read_i (
        .clk(clk), .en(en), .sr(sr), .ci(chain[7]), .i1(1'b0), .i2(1'b0), .i3(1'b0), .o(carry), .co()
    );
endmodule

`default_nettype wire
