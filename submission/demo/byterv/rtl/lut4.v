`default_nettype none

module lut4 #(
    parameter [15:0] INIT = 16'h0000
) (
    input wire [3:0] i,
    output wire o
);
    assign o = INIT[i];
endmodule

`default_nettype wire
