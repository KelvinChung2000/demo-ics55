`default_nettype none

module USER_CLK (output wire CLOCK);
    assign CLOCK = system.clk;
endmodule

module SYS_RESET (output wire RESET);
    assign RESET = system.user_reset;
endmodule

module GBUF (input wire IN, output wire OUT);
    assign OUT = IN;
endmodule

module IOBUF #(
    parameter EN_REG = 0,
    parameter IN_REG = 0,
    parameter OUT_REG = 0
) (
    input wire CLK,
    input wire IN,
    input wire EN,
    output wire OUT,
    inout wire PAD
);
    reg en_q, in_q, out_q;
    always @(posedge CLK) {en_q, in_q, out_q} <= {EN, IN, PAD};
    assign PAD = (EN_REG ? en_q : EN) ? (IN_REG ? in_q : IN) : 1'bz;
    assign OUT = OUT_REG ? out_q : PAD;
endmodule

module system (
    input wire clk,
    input wire user_reset,
    output wire [23:0] address,
    output wire write,
    output wire [7:0] write_data,
    input wire [7:0] read_data
);
    wire [7:0] data, device_data;
    wire [1:0] control;
    wire device_drives;
    byterv24 dut (.D(data), .C(control));
    assign data = device_drives ? device_data : 8'hzz;
    memory_port port (
        .clk(clk), .command(control), .data_in(data), .data_out(device_data), .data_oe(device_drives),
        .mem_addr(address), .mem_write(write), .mem_wdata(write_data), .mem_rdata(read_data)
    );
endmodule

`default_nettype wire
