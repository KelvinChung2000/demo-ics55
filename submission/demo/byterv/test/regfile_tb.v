`timescale 1ns / 1ps
`default_nettype none

module regfile_tb;
    localparam integer CYCLES = 40000;
    localparam integer FIRST_PAIRED = 6;
    localparam [15:0] PRESENT = 16'hffc6;

    reg clk = 1'b0;
    always #5 clk = ~clk;

    reg swap = 1'b0;
    reg [3:0] write_row = 4'd0, write_col = 4'd0;
    reg [7:0] write_digit = 8'd0;
    wire [127:0] early, late;
    regfile dut (
        .clk(clk), .zero(1'b0), .swap(swap), .write_row(write_row), .write_col(write_col), .write_digit(write_digit),
        .early(early), .late(late)
    );

    reg [7:0] expected [0:15][0:3];
    reg [7:0] exchanged;
    integer cycle, k, writes = 0, swaps = 0;
    wire [1:0] written = cycle[1:0];
    wire [1:0] shown = cycle[1:0] - 2'd1;
    wire [1:0] shown_late = cycle[1:0] - 2'd2;
    wire filling = cycle < 16;

    initial begin
        for (cycle = 0; cycle < CYCLES; cycle = cycle + 1) begin
            @(negedge clk);
            if (cycle > 24)
                for (k = 0; k < 16; k = k + 1) begin
                    if (early[8*k +: 8] !== (PRESENT[k] ? expected[k][shown] : 8'd0))
                        $fatal(1, "cycle %0d: early x%0d is %h, not %h", cycle, k, early[8*k +: 8], expected[k][shown]);
                    if (late[8*k +: 8] !== (PRESENT[k] ? expected[k][shown_late] : 8'd0))
                        $fatal(1, "cycle %0d: late x%0d is %h, not %h", cycle, k, late[8*k +: 8], expected[k][shown_late]);
                end
            write_row = filling ? 4'hf : $urandom % 2 << $urandom % 4;
            write_col = filling ? 4'hf : $urandom % 2 << $urandom % 4;
            write_digit = $urandom;
            swap = !filling && $urandom % 4 == 0;
            #1;
            for (k = 0; k < 16; k = k + 1)
                if (write_row[k[1:0]] && write_col[k[3:2]]) begin
                    expected[k][written] = write_digit;
                    writes = writes + 1;
                end
            if (swap) begin
                swaps = swaps + 1;
                for (k = FIRST_PAIRED; k < 16; k = k + 2) begin
                    exchanged = expected[k][shown];
                    expected[k][shown] = expected[k+1][shown];
                    expected[k+1][shown] = exchanged;
                end
            end
        end
        $display("PASS %0d cycles, %0d writes, %0d swaps", CYCLES, writes, swaps);
        $finish;
    end
endmodule

`default_nettype wire
