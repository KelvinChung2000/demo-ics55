`default_nettype none

module regfile (
    input wire clk,
    input wire zero,
    input wire swap,
    input wire link,
    input wire advance,
    input wire [7:0] advance_digit,
    input wire [7:0] link_digit,
    input wire [3:0] write_row,
    input wire [3:0] write_col,
    input wire [7:0] write_digit,
    output wire [127:0] early,
    output wire [127:0] late,
    output wire [7:0] link_past
);
    wire [7:0] head [0:15];
    wire [7:0] tail [0:15];
    wire [79:0] macc_in;
    wire [79:0] macc_out;

    genvar r;
    generate
        for (r = 0; r < 16; r = r + 1) begin : ring
            localparam ABSENT = r == 0 || r == 3 || r == 4 || r == 5;
            localparam PAIRED = r >= 6;
            localparam SLOT = r - 6;
            assign early[8*r +: 8] = head[r];
            assign late[8*r +: 8] = tail[r];
            if (ABSENT) begin : absent
                assign head[r] = 8'h00;
                assign tail[r] = 8'h00;
            end else begin : present
                reg [7:0] q0;
                reg [7:0] q3;
                wire [7:0] q2;
                wire [7:0] partner = PAIRED ? head[r ^ 1] : head[r];
                always @(posedge clk) begin
                    q0 <= (PAIRED != 0 && swap) ? partner : (r == 1 && advance) ? advance_digit : q3;
                    q3 <= (write_row[r[1:0]] & write_col[r[3:2]]) ? write_digit : q2;
                end
                assign head[r] = q3;
                assign tail[r] = q0;
                if (PAIRED) begin : in_macc
                    assign macc_in[8*SLOT +: 8] = q0;
                    assign q2 = macc_out[8*SLOT +: 8];
                end else begin : in_logic
                    reg [7:0] q1;
                    reg [7:0] q2_r;
                    if (r == 1) begin : past
                        assign link_past = q1;
                    end
                    always @(posedge clk) begin
                        q1 <= q0;
                        q2_r <= (r == 1 && link) ? link_digit : q1;
                    end
                    assign q2 = q2_r;
                end
            end
        end
        for (r = 0; r < 4; r = r + 1) begin : bank
            macc_vec #(
                .C_REG(1),
                .ACC_OUT(1)
            ) delay (
                .clk(clk),
                .acc_rst(1'b0),
                .a({8{zero}}),
                .b({8{zero}}),
                .c(macc_in[20*r +: 20]),
                .q(macc_out[20*r +: 20])
            );
        end
    endgenerate
endmodule

`default_nettype wire
