`timescale 1ps / 1ps
`default_nettype none
`include "pads.vh"

module byte16_fabric_tb;
    localparam integer HALF_PERIOD = 100000;
    localparam [15:0] HALT = 16'hfffc;

    reg clk = 1'b0;
    reg user_reset = 1'b1;
    reg resetn = 1'b1, spi_sck = 1'b0, spi_cs_n = 1'b1, spi_mosi = 1'b0;
    wire configured;
    always #HALF_PERIOD clk = ~clk;

    wire [9:0] pad_out, pad_enable;
    reg [9:0] pad_in;

    eFPGA_top fabric (
        .A_EN_top(pad_enable), .A_IN_top(pad_out), .A_OUT_top(pad_in),
        .USER_CLK(clk), .USER_RESET(user_reset), .CLK(clk), .resetn(resetn), .Rx(1'b1),
        .ComActive(), .ReceiveLED(), .spi_sck(spi_sck), .spi_cs_n(spi_cs_n), .spi_mosi(spi_mosi),
        .ConfigBusy(), .Configured(configured)
    );
    integer power_up_seed;
`ifdef EMULATION
`include "border_tiles.vh"
    task configure;
    endtask
`else
    localparam integer BITSTREAM_LIMIT = 65536;
    reg [7:0] bitstream [0:BITSTREAM_LIMIT-1];
    string bitstream_name;
    integer bytes, i;
    task configure;
        if (!$value$plusargs("bitstream=%s", bitstream_name)) $fatal(1, "give +bitstream=");
        $readmemh(bitstream_name, bitstream);
        bytes = 0;
        while (bytes < BITSTREAM_LIMIT && bitstream[bytes] !== 8'hxx) bytes = bytes + 1;
        resetn = 1'b0;
        repeat (2) @(posedge clk);
        resetn = 1'b1;
        repeat (20) @(posedge clk);
        @(negedge clk);
        spi_cs_n = 1'b0;
        repeat (4) @(negedge clk);
        for (i = 0; i < 8 * bytes; i = i + 1) begin
            spi_mosi = bitstream[i / 8][7 - i % 8];
            repeat (2) @(negedge clk);
            spi_sck = 1'b1;
            repeat (2) @(negedge clk);
            spi_sck = 1'b0;
        end
        repeat (4) @(negedge clk);
        spi_cs_n = 1'b1;
        repeat (8) @(posedge clk);
        if (configured !== 1'b1) $fatal(1, "Configured is %b after %0d bytes", configured, bytes);
        $display("loaded %0d bytes over SPI", bytes);
    endtask
`endif
`include "power_up.vh"

    localparam [8*10-1:0] PADS = `PAD_LIST;
    function automatic integer pad(input integer index);
        pad = PADS[8*index +: 8];
    endfunction

    wire [7:0] data, data_enable, read_data, write_data, device_data;
    wire [1:0] control = {pad_out[pad(9)], pad_out[pad(8)]};
    wire [1:0] control_enable = {pad_enable[pad(9)], pad_enable[pad(8)]};
    wire [15:0] address;
    wire write, device_drives;
    reg [7:0] floating = 8'd0;
    genvar g;
    generate
        for (g = 0; g < 8; g = g + 1) begin : data_pads
            assign data[g] = data_enable[g] ? pad_out[pad(g)] : device_drives ? device_data[g] : floating[g];
            assign data_enable[g] = pad_enable[pad(g)];
        end
    endgenerate

    integer k;
    always @(*) begin
        pad_in = 10'd0;
        for (k = 0; k < 8; k = k + 1) pad_in[pad(k)] = data[k];
    end

    reg [7:0] memory [0:65535];
    assign read_data = memory[address];
    memory_port port (
        .clk(clk), .rst(user_reset), .irq(1'b0), .command(control), .data_in(data), .data_out(device_data), .data_oe(device_drives),
        .mem_addr(address), .mem_write(write), .mem_wdata(write_data), .mem_rdata(read_data)
    );

    integer trace, cycle = 0;
    reg running = 1'b0;
    always @(posedge clk) begin
        floating <= $urandom(power_up_seed);
        cycle <= cycle + 1;
        if (running) begin
            if (control_enable !== 2'b11) $fatal(1, "cycle %0d: control pads are not driven", cycle);
            if (data_enable !== 8'h00 && data_enable !== 8'hff) $fatal(1, "cycle %0d: data pads are partly driven", cycle);
            if (device_drives !== 1'b0 && data_enable !== 8'h00) $fatal(1, "cycle %0d: both sides drive the data pads", cycle);
        end
        if (write && running) begin
            if (data_enable !== 8'hff) $fatal(1, "cycle %0d: data pads are not driven in a write", cycle);
            memory[address] <= write_data;
            $fdisplay(trace, "%04x %02x", address, write_data);
            if (address == HALT) begin
                $display("PASS halt after %0d cycles", cycle);
                $finish;
            end
        end
    end

    string image, trace_name;
    integer limit;
    initial begin
        if (!$value$plusargs("image=%s", image) || !$value$plusargs("trace=%s", trace_name)) $fatal(1, "give +image= and +trace=");
        if (!$value$plusargs("cycles=%d", limit)) $fatal(1, "give +cycles=");
        if (!$value$plusargs("seed=%d", power_up_seed)) $fatal(1, "give +seed=");
        for (k = 0; k < 65536; k = k + 1) memory[k] = $urandom(power_up_seed);
        $readmemh(image, memory);
        configure;
        #1 power_up;
        {port.state, port.store, port.narrow, port.enabled, port.serving, port.returning, port.inserted, port.data_out, port.data_oe} = $urandom(power_up_seed);
        {port.pointer, port.fetch} = $urandom(power_up_seed);
        {port.vector, port.resume} = $urandom(power_up_seed);
        port.target = $urandom(power_up_seed);
        trace = $fopen(trace_name, "w");
        repeat (8) @(negedge clk);
        user_reset = 1'b0;
        running = 1'b1;
        repeat (limit) @(negedge clk);
        $fatal(1, "no halt in %0d cycles", limit);
    end
endmodule

`default_nettype wire
