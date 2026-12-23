`default_nettype none
module regfile16 (
    input wire clk,
    input wire run,
    input wire [15:0] write_ring,
    input wire [7:0] write_digit,
    output wire [127:0] digit
);
    wire [79:0] macc_in, macc_out;
    genvar r, k;
    generate
        for (r = 0; r < 16; r = r + 1) begin : ring
            wire [7:0] out;
            wire [7:0] next = write_ring[r] ? write_digit : out;
            assign digit[8*r +: 8] = out;
            if (r < 10) begin : in_macc
                for (k = 0; k < 8; k = k + 1) begin : place
                    assign macc_in[20*(k/2) + 2*r + k%2] = next[k];
                    assign out[k] = macc_out[20*(k/2) + 2*r + k%2];
                end
            end else begin : in_logic
                reg [7:0] s0, s1;
                always @(posedge clk) if (run) begin s0 <= next; s1 <= s0; end
                assign out = s1;
            end
        end
        for (r = 0; r < 4; r = r + 1) begin : bank
            macc_vec #(.C_REG(1), .ACC_OUT(1)) delay (
                .clk(clk), .en(run), .acc_rst(1'b0), .a(8'd0), .b(8'd0), .c(macc_in[20*r +: 20]), .q(macc_out[20*r +: 20]));
        end
    endgenerate
endmodule
`default_nettype wire
