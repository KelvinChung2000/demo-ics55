`timescale 1ns / 1ps
`default_nettype none

module USER_CLK (output wire CLOCK);
    assign CLOCK = byte16_pads_tb.clk;
endmodule

module SYS_RESET (output wire RESET);
    assign RESET = byte16_pads_tb.user_reset;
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

module byte16_pads_tb;
    localparam [15:0] HALT = 16'hfffc;

    reg clk = 1'b0;
    reg user_reset = 1'b1;
    always #50 clk = ~clk;

    wire [7:0] data, read_data, write_data, device_data;
    wire [1:0] control;
    wire [15:0] address;
    wire write, device_drives;
    byte16 dut (.D(data), .C(control));

    reg [7:0] memory [0:65535];
    assign read_data = memory[address];
    assign data = device_drives ? device_data : 8'hzz;
    memory_port port (
        .clk(clk), .rst(user_reset), .irq(1'b0), .command(control), .data_in(data), .data_out(device_data), .data_oe(device_drives),
        .mem_addr(address), .mem_write(write), .mem_wdata(write_data), .mem_rdata(read_data)
    );

    integer trace, cycle = 0;
    reg running = 1'b0;
    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (write && running) begin
            memory[address] <= write_data;
            $fdisplay(trace, "%04x %02x", address, write_data);
            if (address == HALT) begin
                $display("PASS halt after %0d cycles", cycle);
                $finish;
            end
        end
    end

    reg [8*512-1:0] image, trace_name;
    integer limit;
    initial begin
        if (!$value$plusargs("image=%s", image) || !$value$plusargs("trace=%s", trace_name)) $fatal(1, "give +image= and +trace=");
        if (!$value$plusargs("cycles=%d", limit)) $fatal(1, "give +cycles=");
        $readmemh(image, memory);
        trace = $fopen(trace_name, "w");
        repeat (8) @(negedge clk);
        user_reset = 1'b0;
        running = 1'b1;
        repeat (limit) @(negedge clk);
        $fatal(1, "no halt in %0d cycles", limit);
    end
endmodule

`default_nettype wire
