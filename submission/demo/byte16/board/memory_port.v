`default_nettype none
module memory_port (
    input wire clk,
    input wire rst,
    input wire irq,
    input wire [1:0] command,
    input wire [7:0] data_in,
    output reg [7:0] data_out,
    output reg data_oe,
    output wire [15:0] mem_addr,
    output wire mem_write,
    output wire [7:0] mem_wdata,
    input wire [7:0] mem_rdata
);
    localparam [2:0] IDLE = 3'd0, TURN = 3'd1, LOW = 3'd2, HIGH = 3'd3, MORE = 3'd4, READ = 3'd5;
    localparam [15:0] VECTOR_LOW = 16'hfff0, VECTOR_HIGH = 16'hfff1, RETURN = 16'hfff2, ENABLE = 16'hfff3;
    localparam [15:0] FAR_JUMP = 16'h820e;
    reg [2:0] state;
    reg [15:0] pointer, fetch;
    reg store, narrow;
    wire send = command[1];
    wire writing = (state == HIGH & store) | state == MORE;
    wire written = state == MORE | (state == HIGH & store & narrow);
    wire loading = state == HIGH & ~store & command == 2'b01;
    wire reading = loading | state == READ;
    wire address = send & ~writing & ~reading;
    wire fetching = command == 2'b00 & ~writing & ~reading;
    wire jumping = fetching & (state == HIGH | state == LOW);
    wire [15:0] slot = fetch - 16'd2;
    wire [15:0] fetch_now = state == HIGH ? {pointer[15:1], 1'b0} : state == LOW ? {slot[15:8], pointer[15:9], 1'b0} : fetch;
    assign mem_addr = writing | reading ? pointer : fetching ? fetch_now : fetch;
    assign mem_write = writing;
    assign mem_wdata = data_in;

    reg [15:0] vector, resume, target;
    reg enabled, serving, returning;
    reg [2:0] inserted;
    wire enter = jumping & irq & enabled & ~serving;
    wire leave = jumping & returning;
    wire insert = enter | leave;
    wire [31:0] detour = {leave ? resume : enter ? vector : target, FAR_JUMP};
    wire [2:0] position = insert ? 3'd0 : inserted;
    wire consumed = fetching | written | loading;
    always @(posedge clk) begin
        if (consumed & (insert | inserted != 3'd4)) inserted <= position + 3'd1;
        if (insert) target <= leave ? resume : vector;
        if (enter) resume <= fetch_now;
        if (enter) serving <= 1'b1;
        else if (leave) serving <= 1'b0;
        if (leave) returning <= 1'b0;
        if (writing) case (pointer)
            VECTOR_LOW: vector[7:0] <= data_in;
            VECTOR_HIGH: vector[15:8] <= data_in;
            RETURN: returning <= 1'b1;
            ENABLE: enabled <= data_in[0];
        endcase
        if (rst) begin
            inserted <= 3'd4;
            enabled <= 1'b0;
            serving <= 1'b0;
            returning <= 1'b0;
        end
    end

    always @(posedge clk) begin
        if (~writing) data_out <= reading | position == 3'd4 ? mem_rdata : detour[8*position[1:0] +: 8];
        data_oe <= writing ? written : reading | ~send | (state == LOW & ~store);
        if (address) pointer <= {data_in, pointer[15:8]};
        else if (writing | reading) pointer <= pointer + 16'd1;
        if (fetching) fetch <= fetch_now + 16'd1;
        else if (written | loading) fetch <= fetch + 16'd1;
        if (address & state == TURN) store <= command[0];
        if (address & state == LOW) narrow <= command[0];
        case (state)
            TURN: state <= send ? LOW : IDLE;
            LOW: state <= send ? HIGH : IDLE;
            HIGH: state <= store ? (narrow ? IDLE : MORE) : send ? HIGH : loading ? READ : IDLE;
            MORE, READ: state <= IDLE;
            default: state <= send ? TURN : IDLE;
        endcase
        if (rst) begin
            state <= HIGH;
            store <= 1'b0;
        end
    end
endmodule
`default_nettype wire
