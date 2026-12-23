`default_nettype none

module adder8 (
    input wire seed,
    input wire keep,
    input wire t,
    input wire [7:0] a,
    input wire [7:0] b,
    input wire adding,
    output wire [7:0] sum,
    output wire carry
);
    wire [8:0] chain;
    wire start;
    lc seed_i (.clk(1'b0), .en(1'b1), .sr(1'b0), .ci(1'b0), .i1(seed), .i2(seed), .i3(1'b0), .o(), .co(start));
    lc select_i (.clk(1'b0), .en(1'b1), .sr(1'b0), .ci(start), .i1(keep), .i2(t), .i3(1'b0), .o(), .co(chain[0]));
    genvar i;
    generate
        for (i = 0; i < 8; i = i + 1) begin : bits
            lc #(.INIT(16'h96F0)) cell_i (
                .clk(1'b0), .en(1'b1), .sr(1'b0), .ci(chain[i]), .i1(a[i]), .i2(b[i]), .i3(adding),
                .o(sum[i]), .co(chain[i+1])
            );
        end
    endgenerate
    lc #(.INIT(16'hAAAA)) read_i (.clk(1'b0), .en(1'b1), .sr(1'b0), .ci(chain[8]), .i1(1'b0), .i2(1'b0), .i3(1'b0), .o(carry), .co());
endmodule

`default_nettype wire
