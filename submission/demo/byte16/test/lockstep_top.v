`default_nettype none
module lockstep_top (input wire clk, input wire rst, input wire irq, output wire [15:0] mem_addr, output wire mem_write, output wire [7:0] mem_wdata, input wire [7:0] mem_rdata, output wire clash,
    output wire lo_write, output wire hi_write, output wire [3:0] write_reg, output wire [7:0] write_digit, output wire flag, output wire jumped, output wire entered);
    wire [15:0] ring = core_i.write_ring;
    assign lo_write = core_i.last & |ring;
    assign hi_write = core_i.phi0 & |ring;
    assign write_reg = {|ring[15:8], |(ring & 16'hF0F0), |(ring & 16'hCCCC), |(ring & 16'hAAAA)};
    assign write_digit = core_i.wdata;
    assign flag = core_i.t;
    assign jumped = board.jumping;
    assign entered = board.enter;
    wire [7:0] core_out; wire core_drive; wire [1:0] core_command;
    reg [7:0] pad_out, pad_in; reg pad_drive; reg [1:0] pad_command;
    core core_i (.clk(clk), .rst(rst), .din(pad_in), .dout(core_out), .drive(core_drive), .command(core_command));
    wire [7:0] board_out; wire board_oe;
    wire [7:0] pads = pad_drive ? pad_out : board_oe ? board_out : 8'hxx;
    assign clash = pad_drive & board_oe;
    always @(posedge clk) begin pad_out <= core_out; pad_drive <= core_drive; pad_command <= core_command; pad_in <= pads; end
    memory_port board (.clk(clk), .rst(rst), .irq(irq), .command(pad_command), .data_in(pads), .data_out(board_out), .data_oe(board_oe),
        .mem_addr(mem_addr), .mem_write(mem_write), .mem_wdata(mem_wdata), .mem_rdata(mem_rdata));
endmodule
`default_nettype wire
