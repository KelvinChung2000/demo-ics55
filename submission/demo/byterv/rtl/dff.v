`default_nettype none

module dff #(
    parameter SET = 0
) (
    input wire clk,
    input wire en,
    input wire sr,
    input wire d,
    output reg q
);
    always @(posedge clk)
        if (sr) q <= SET != 0;
        else if (en) q <= d;
endmodule

`default_nettype wire
