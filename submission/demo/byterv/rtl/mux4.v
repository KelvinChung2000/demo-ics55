`default_nettype none

module mux4 (
    input wire [3:0] d,
    input wire [1:0] s,
    output wire y
);
    wire low;
    lut4 #(.INIT(16'hF0CA)) first (.i({s[1], s[0], d[1], d[0]}), .o(low));
    lut4 #(.INIT(16'hCAF0)) second (.i({s[1], low, d[3], d[2]}), .o(y));
endmodule

`default_nettype wire
