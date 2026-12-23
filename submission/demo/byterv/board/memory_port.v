`default_nettype none

module memory_port (
    input wire clk,
    input wire [1:0] command,
    input wire [7:0] data_in,
    output reg [7:0] data_out,
    output reg data_oe,
    output wire [15:0] mem_addr,
    output wire mem_write,
    output wire [7:0] mem_wdata,
    input wire [7:0] mem_rdata
);
    localparam [1:0] FETCH = 2'b00, ADDRESS = 2'b10, STORE = 2'b11;

    reg [15:0] pointer;
    reg [15:2] fetch;
    reg [1:0] slot;
    reg jump;
    wire is_fetch = command == FETCH;
    wire [15:2] fetch_base = jump ? pointer[15:2] : fetch;

    assign mem_addr = is_fetch ? {fetch_base, slot[0], slot[1]} : pointer;
    assign mem_write = command == STORE;
    assign mem_wdata = data_in;

    always @(posedge clk) begin
        data_out <= mem_rdata;
        data_oe <= ~command[1];
        jump <= command == ADDRESS;
        slot <= is_fetch ? slot + 2'd1 : 2'd0;
        if (command == ADDRESS) pointer <= {data_in, pointer[15:8]};
        else if (!is_fetch) pointer <= pointer + 16'd1;
        if (is_fetch) fetch <= fetch_base + {13'd0, slot == 2'd3};
    end
endmodule

`default_nettype wire
