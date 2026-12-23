`default_nettype none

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
    wire f = INIT[{i3, i2, i1, ci}];
    generate
        if (FF) begin : registered
            reg q;
            always @(posedge clk)
                if (sr) q <= 1'b0;
                else if (en) q <= f;
            assign o = q;
        end else begin : combinational
            assign o = f;
        end
    endgenerate
    assign co = (ci & i1) | (ci & i2) | (i1 & i2);
endmodule

`default_nettype wire
