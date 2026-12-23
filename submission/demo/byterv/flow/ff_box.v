module \$_DFF_P_ (input D, C, output Q); dff _TECHMAP_REPLACE_ (.clk(C), .d(D), .q(Q), .en(1'b1), .sr(1'b0)); endmodule
module \$_DFFE_PP_ (input D, C, E, output Q); dff _TECHMAP_REPLACE_ (.clk(C), .d(D), .q(Q), .en(E), .sr(1'b0)); endmodule
module \$_SDFF_PP0_ (input D, C, R, output Q); dff _TECHMAP_REPLACE_ (.clk(C), .d(D), .q(Q), .en(1'b1), .sr(R)); endmodule
module \$_SDFF_PP1_ (input D, C, R, output Q); dff #(.SET(1)) _TECHMAP_REPLACE_ (.clk(C), .d(D), .q(Q), .en(1'b1), .sr(R)); endmodule
module \$_SDFFE_PP0P_ (input D, C, E, R, output Q); dff _TECHMAP_REPLACE_ (.clk(C), .d(D), .q(Q), .en(E), .sr(R)); endmodule
module \$_SDFFE_PP1P_ (input D, C, E, R, output Q); dff #(.SET(1)) _TECHMAP_REPLACE_ (.clk(C), .d(D), .q(Q), .en(E), .sr(R)); endmodule
