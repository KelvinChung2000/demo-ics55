`default_nettype none

module core (
    input wire clk,
    input wire rst,
    input wire [7:0] din,
    output wire [7:0] dout,
    output wire drive,
    output wire [1:0] command
);
    (* keep *) wire p0, p1, p2, p3;
    dff #(.SET(1)) phase_0 (.clk(clk), .en(1'b1), .sr(rst), .d(p3), .q(p0));
    dff phase [2:0] (.clk(clk), .en(1'b1), .sr(rst), .d({p2, p1, p0}), .q({p3, p2, p1}));

    reg [7:0] b0, b1, b2, b3;
    reg [3:0] imm_low;
    reg capture;
    reg rs2_is_low_pair, is_shift, is_slt, is_slti, is_add_op;
    reg en_b1, en_b2, en_b3;
    wire en_b0 = p2 & capture;
    always @(posedge clk) begin
        en_b2 <= en_b0;
        en_b1 <= en_b2;
        en_b3 <= en_b1;
        if (en_b0) b0 <= din;
        if (en_b2) b2 <= din;
        if (en_b1) b1 <= din;
        if (en_b3) b3 <= din ^ {8{is_slti}};
        if (en_b2) rs2_is_low_pair <= din[7:5] == 3'b011;
        if (en_b1) begin
            imm_low <= (is_store ? {din[2:0], b0[7]} : b2[7:4]) ^ {4{is_opimm & (din[6:5] == 2'b01)}};
            is_shift <= is_alu & (din[5:4] == 2'b01);
            is_slt <= is_alu & (din[6:5] == 2'b01);
            is_slti <= is_opimm & (din[6:5] == 2'b01);
            is_add_op <= b0[5] & (din[6:4] == 3'b000);
        end
    end

    wire [2:0] f3 = b1[6:4];
    wire is_load = ~b0[6] & ~b0[5] & ~b0[4];
    wire is_store = ~b0[6] & b0[5] & ~b0[4];
    wire is_branch = b0[6] & ~b0[2];
    wire is_jal = b0[3];
    wire is_jalr = b0[6] & b0[2] & ~b0[3];
    wire is_op = b0[4] & b0[5] & ~b0[2];
    wire is_opimm = b0[4] & ~b0[5];
    wire is_lui = b0[4] & b0[2];
    wire is_alu = b0[4] & ~b0[2];
    wire [7:0] b3_now = en_b3 ? din ^ {8{is_slti}} : b3;

    wire valid, address_frame, load_frame, store_frame, link_frame;
    reg [2:0] remaining;
    wire first = remaining == 3'd0;
    reg start, restart, load_h;

    wire mispredict;
    wire live = valid & ~mispredict;

    wire f7_mul = b3_now[1];
    wire f7_alt = b3_now[6];
    wire is_mul = is_op & f7_mul;
    wire is_reg_shift = is_shift & b0[5];

    reg more, more_rows, first_op;
    wire decoded_repeat = start & (is_shift | is_slt);
    wire more_next;
    lut4 #(.INIT(16'hFEEE)) more_select (.i({first_op, f7_mul, decoded_repeat, more_rows}), .o(more_next));
    always @(posedge clk) begin
        more_rows <= valid & (remaining[2] | remaining[1]);
        first_op <= valid & first & is_op;
        if (p1) begin
            more <= more_next;
            capture <= ~(address_frame | load_frame | store_frame) & ~more_next;
        end
    end

    wire branch_q;
    reg predict_q, cmp_lt_q, cmp_flip_q;
    wire predict = is_jal | (is_branch & b3[7]);
    wire next_load, next_store, next_link, next_bubble;
    dff next_load_ff (.clk(clk), .en(1'b1), .sr(mispredict), .d(valid & (is_load | is_lui)), .q(next_load));
    dff next_store_ff (.clk(clk), .en(1'b1), .sr(mispredict), .d(valid & is_store), .q(next_store));
    dff next_link_ff (.clk(clk), .en(1'b1), .sr(mispredict), .d(valid & (is_jal | is_jalr)), .q(next_link));
    dff #(.SET(1)) next_bubble_ff (
        .clk(clk), .en(1'b1), .sr(mispredict), .q(next_bubble),
        .d(valid & (is_load | is_store | is_jalr | is_lui | predict))
    );
    wire bubble = next_bubble | address_frame;
    reg [1:0] adr_sel;
    reg adr_load, adr_inc;
    localparam [1:0] ADR_NEXT = 2'b11, ADR_DATA = 2'b01, ADR_ALT = 2'b10, ADR_RESUME = 2'b00;

    wire go_data = live & (is_load | is_store | is_jalr);
    wire go_alt = (live & predict) | (mispredict & ~predict_q);
    wire go_lui = live & is_lui;
    wire go_next = live & ~more & ~go_data & ~predict & ~is_lui;
    always @(posedge clk) begin
        adr_sel <= go_next ? ADR_NEXT : {go_alt, go_data};
        adr_load <= go_alt | go_data;
        adr_inc <= ~(mispredict & predict_q) & ~go_lui;
        if (p2) begin
            predict_q <= b3[7];
            cmp_lt_q <= f3_q[2];
            cmp_flip_q <= f3_q[0] ^ b3[7];
        end
    end

    dff branch_ff (.clk(clk), .en(p2), .sr(rst), .d(live & is_branch), .q(branch_q));
    dff valid_ff (.clk(clk), .en(p3), .sr(rst), .d(~bubble), .q(valid));
    dff #(.SET(1)) address_ff (.clk(clk), .en(p3), .sr(rst), .d(next_bubble), .q(address_frame));
    wire load_pending, store_pending;
    dff load_pending_ff (.clk(clk), .en(p3), .sr(rst), .d(next_load), .q(load_pending));
    dff store_pending_ff (.clk(clk), .en(p3), .sr(rst), .d(next_store), .q(store_pending));
    dff load_ff (.clk(clk), .en(p3), .sr(rst), .d(load_pending), .q(load_frame));
    dff store_ff (.clk(clk), .en(p3), .sr(rst), .d(store_pending), .q(store_frame));
    dff link_ff (.clk(clk), .en(p3), .sr(rst), .d(next_link), .q(link_frame));

    reg [3:0] rd_q;
    reg [2:0] f3_q;
    always @(posedge clk)
        if (p1 & valid) begin
            rd_q <= {b1[2:0], b0[7]};
            f3_q <= {f3[2], f3[1:0] | {2{is_lui}}};
        end

    reg [7:0] result;
    wire [3:0] write_row;
    reg [3:0] write_col;
    wire squash = p2 & mispredict;
    reg renamed;
    wire write = (valid & ~more & is_alu) | load_frame | link_frame;
    wire write_paired = rd_q[3] | (rd_q[2] & rd_q[1]);
    wire write_parity = rd_q[0] ^ (write_paired & b1[7]);
    always @(posedge clk) begin
        if (p2) begin
            write_col <= 4'b0001 << rd_q[3:2];
        end
        if (p3) renamed <= b1[7];
    end
    dff write_row_ff [3:0] (.clk(clk), .en(p2), .sr(squash), .d({4{write}} & (4'b0001 << {rd_q[1], write_parity})), .q(write_row));

    wire [127:0] early, late;
    regfile regs (
        .clk(clk), .zero(1'b0), .swap(swap),
        .write_row(write_row), .write_col(write_col), .write_digit(result),
        .early(early), .late(late)
    );

    reg post_frame;
    wire [2:0] sel_a;
    wire read_link = p0 & link_frame;
    dff sel_a_low (.clk(clk), .en(p0), .sr(read_link), .d(b2[0]), .q(sel_a[0]));
    dff #(.SET(1)) sel_a_mid (.clk(clk), .en(p0), .sr(read_link), .d(b2[1]), .q(sel_a[1]));
    dff sel_a_high (.clk(clk), .en(p0), .sr(read_link), .d(b2[2]), .q(sel_a[2]));
    wire rs1_odd = en_b1 ? din[7] : b1[7];
    wire swap;
    lut4 #(.INIT(16'h35CA)) swap_select (.i({renamed, en_b1, din[7], b1[7]}), .o(swap));
    wire rs1_is_x0 = (b2[2:0] == 3'd0) & ~rs1_odd;
    wire no_rs1 = ~link_frame & (~valid | is_lui | is_jal | post_frame | rs1_is_x0);
    reg zero_a;
    always @(posedge clk) zero_a <= p0 ? no_rs1 : zero_a | (p2 & link_frame);
    reg arith_fill;
    wire source_a = zero_a ? ~(arith_fill & a[7]) : sel_a[2];

    reg kill_b;
    always @(posedge clk)
        if (p3) kill_b <= bubble | ~(is_op | is_branch | is_store);
    wire [3:0] rs2 = b2[7:4];
    wire rs2_swapped = rs2[0] ^ renamed;
    wire b_kill = kill_b | (p1 & is_reg_shift);
    wire b_drop_first = b_kill | (rs2 == 4'd0) | (rs2[3] & rs2_swapped);
    wire b_drop_second = b_kill | ~(rs2[3] & rs2_swapped);
    wire [1:0] b_sel = {rs2[2], rs2[1] & ~(rs2_is_low_pair & rs2_swapped)};
    reg [15:0] pcf;
    reg [7:0] a;
    wire [7:0] b_first, b_second;
    genvar i;
    generate
        for (i = 0; i < 8; i = i + 1) begin : read
            wire a_low, a_high, b_low, b_high, b_third;
            mux4 mux_a_low (.d({late[8*6+i], pcf[i], late[8*2+i], late[8*1+i]}), .s(sel_a[1:0]), .y(a_low));
            mux4 mux_a_high (.d({late[8*14+i], late[8*12+i], late[8*10+i], late[8*8+i]}), .s(sel_a[1:0]), .y(a_high));
            mux4 mux_b_low (.d({early[8*6+i], early[8*7+i], early[8*2+i], early[8*1+i]}), .s(b_sel), .y(b_low));
            mux4 mux_b_high (.d({early[8*14+i], early[8*12+i], early[8*10+i], early[8*8+i]}), .s(rs2[2:1]), .y(b_high));
            mux4 mux_b_third (.d({early[8*15+i], early[8*13+i], early[8*11+i], early[8*9+i]}), .s(rs2[2:1]), .y(b_third));
            always @(posedge clk) a[i] <= source_a ? a_high & ~zero_a : a_low | zero_a;
            dff first_ff (.clk(clk), .en(1'b1), .sr(b_drop_first), .d(rs2[3] ? b_high : b_low), .q(b_first[i]));
            dff second_ff (.clk(clk), .en(1'b1), .sr(b_drop_second), .d(b_third), .q(b_second[i]));
        end
    endgenerate

    reg imm_i, imm_s, invert_cmp, invert_alu;
    always @(posedge clk)
        if (p0) begin
            imm_i <= valid & (is_load | is_jalr | is_opimm);
            imm_s <= valid & is_store;
            invert_cmp <= valid & is_branch;
            invert_alu <= valid & is_alu;
        end
    wire sub_now;
    lut4 #(.INIT(16'hCA00)) subtract (.i({is_add_op, en_b3, din[6], b3[6]}), .o(sub_now));
    wire invert = invert_cmp
        | (invert_alu & is_slt)
        | (invert_alu & sub_now);
    wire has_imm = imm_i | imm_s;
    wire imm_first = p1 & has_imm;
    wire imm_second = p2 & has_imm;
    wire extend = has_imm ? b3[7] : invert;
    wire [1:0] low_sel = {imm_second | (extend & ~imm_first), imm_first | (extend & ~imm_second)};
    wire [3:0] imm_high = {b3_now[3:1], imm_s ? b1[3] : b3_now[0]};
    wire [7:0] w;
    assign w[7:4] = imm_first ? imm_high : {4{extend}};
    assign w[3:0] = low_sel[1] ? (low_sel[0] ? 4'hf : b3[7:4]) : (low_sel[0] ? imm_low : 4'h0);

    wire [15:2] adr, alt;
    reg [7:0] b;
    always @(posedge clk) b <= ((b_first | b_second) & {8{~imm_s}}) ^ w;

    reg [1:0] logic_op;
    reg sum_en, unsigned_cmp;
    always @(posedge clk)
        if (p1) begin
            sum_en <= link_frame | (valid & ~(is_alu & ((f3 != 3'b000) | is_mul)));
            logic_op <= {2{valid & is_alu & f3[2] & (f3[1:0] != 2'b01)}} & {f3[1], f3[1] ~^ f3[0]};
            unsigned_cmp <= is_branch ? f3[1] : f3[0];
        end

    wire carry_q, carry_top, carry_past;
    wire [7:0] sum;
    lc_chain #(.WIDTH(8), .INIT(16'h9600)) adder (
        .clk(clk), .en(1'b1), .sr(1'b0), .ci(carry_q), .i1(a), .i2(b), .i3(sum_en), .o(sum), .co(carry_top)
    );
    wire not_p1 = ~p1;
    lc #(.INIT(16'hEE22), .FF(1)) carry_reg (
        .clk(clk), .en(1'b1), .sr(1'b0), .ci(carry_top), .i1(p1), .i2(not_p1), .i3(invert), .o(carry_q), .co(carry_past)
    );
    wire less;
    lc #(.INIT(16'h55D4), .FF(1)) compare (
        .clk(clk), .en(1'b1), .sr(1'b0), .ci(carry_past), .i1(a[7]), .i2(b[7]), .i3(unsigned_cmp), .o(less), .co()
    );

    reg equal;
    always @(posedge clk) equal <= (p2 | equal) & (&(a ^ b));
    wire wrong_way;
    lut4 #(.INIT(16'h35CA)) resolve (.i({cmp_flip_q, cmp_lt_q, less, equal}), .o(wrong_way));
    assign mispredict = branch_q & wrong_way;

    reg load_byte, load_low;
    wire load_sign;
    wire load_more = p1 ? ~(f3_q[1] & f3_q[0]) : p2 ? f3_q[1] | f3_q[0] : f3_q[1];
    wire load_more_low = p1 ? ~(f3_q[1] & f3_q[0]) : p2 ? f3_q[1] ^ f3_q[0] : f3_q[1];
    always @(posedge clk) begin
        load_byte <= load_more & (load_frame | (load_byte & ~p1));
        load_low <= load_more_low & (load_frame | (load_byte & ~p1));
    end
    dff sign_ff (.clk(clk), .en(1'b1), .sr(p1), .d(load_byte ? din[7] & ~f3_q[2] : load_sign), .q(load_sign));

    reg [7:0] t0, t1, t2, t3;
    reg slt_live;
    always @(posedge clk) if (p1) slt_live <= valid & (remaining == 3'd1) & is_slt;
    wire [7:0] tap, acc_low;
    wire take_low;
    wire [7:0] logic_out = logic_op == 2'b00 ? 8'h00 : logic_op == 2'b01 ? a ^ b : logic_op == 2'b10 ? a | b : a & b;
    wire [7:0] merged, logic_or_less, rest;
    assign logic_or_less = logic_out | {7'b0, slt_live & p2 & less};
    generate
        for (i = 0; i < 8; i = i + 1) begin : merge
            lut4 #(.INIT(16'hFEEE)) gather (.i({i < 4 ? load_low : load_byte, din[i], logic_or_less[i], tap[i]}), .o(rest[i]));
            lut4 #(.INIT(16'hFEEE)) any (.i({take_low, acc_low[i], sum[i], rest[i]}), .o(merged[i]));
        end
    endgenerate
    always @(posedge clk) result <= merged;

    wire [15:2] offset;
    wire jump = b0[2];
    assign offset[4:2] = jump ? {b3[0], b2[7:6]} : b1[3:1];
    assign offset[10:5] = b3[6:1];
    assign offset[11] = jump ? b2[4] : b0[7];
    assign offset[15:12] = jump ? b1[7:4] : {4{b3[7]}};
    wire [15:2] adr_x;
    generate
        for (i = 2; i < 16; i = i + 1) begin : next_address
            localparam [15:0] INIT = i == 2 ? 16'hFCA0 : 16'h0CA0;
            lut4 #(.INIT(INIT)) select (.i({adr_sel, alt[i], i < 8 ? result[i] : sum[i - 8]}), .o(adr_x[i]));
        end
    endgenerate
    lc_chain #(.WIDTH(14), .FF(1)) target (
        .clk(clk), .en(p2 & ~mispredict), .sr(1'b0), .ci(1'b0), .i1(pcf[15:2]), .i2(offset), .i3(1'b0), .o(alt), .co()
    );
    lc_chain #(.WIDTH(14), .INIT(16'hF096), .FF(1)) address (
        .clk(clk), .en(p3), .sr(rst), .ci(adr_inc), .i1(pcf[15:2]), .i2(adr_x), .i3(adr_load), .o(adr), .co()
    );
    reg pcf_load;
    always @(posedge clk) begin
        pcf_load <= (p2 & valid & ~more) | (p0 & link_frame)
            | (p2 & address_frame & ~load_pending & ~store_pending & ~mispredict);
        if (pcf_load)
            pcf <= p1 ? {pcf[15:8], pcf[15:8]} : {adr, 2'b00};
    end

    wire [1:0] adl;
    dff low_address [1:0] (
        .clk(clk), .en(p3), .sr(rst), .q(adl), .d({2{adr_sel == ADR_DATA}} & result[1:0])
    );

    localparam [1:0] FETCH = 2'b00, LOAD = 2'b01, ADDRESS = 2'b10, STORE = 2'b11;
    wire send_address = p3 ? next_bubble : address_frame;
    wire send_store = p3 ? store_pending : store_frame & (f3_q[1] | (p0 & f3_q[0]));
    wire send_data = p3 ? load_pending | store_pending : load_frame | store_frame | (p2 & ~capture);
    assign command = send_address ? ADDRESS : send_store ? STORE : send_data ? LOAD : FETCH;
    wire drive_address = address_frame & (p1 | p2);
    assign drive = send_store | drive_address;
    wire [7:0] address_byte = p1 ? {adr[7:2], adl} : adr[15:8];
    reg is_mul_q, shift_q, is_reg_shift_q;
    always @(posedge clk)
        if (p2) begin
            is_mul_q <= valid & is_mul;
            shift_q <= valid & is_shift;
            is_reg_shift_q <= valid & is_reg_shift;
        end

    reg arith_late;
    wire row_next;
    dff row_next_ff (.clk(clk), .en(p3), .sr(rst), .d(first & is_reg_shift_q & ~bubble), .q(row_next));
    always @(posedge clk)
        if (p3) begin
            post_frame <= row_next | (first & shift_q & ~is_reg_shift_q);
            if (bubble | ~valid | ~more) remaining <= 3'd0;
            else if (first) remaining <= {is_mul_q, is_reg_shift_q | arith_late, is_reg_shift_q ~^ arith_late};
            else remaining <= remaining - 3'd1;
        end

    always @(posedge clk) begin
        start <= p0 & valid & first;
        restart <= p1 & valid & first & is_reg_shift;
        load_h <= (p0 & valid & first)
            | (p1 & valid & first & is_reg_shift)
            | (p0 ? valid & is_store : imm_s)
            | (is_mul_q & ((p3 & first) | ((p1 | p2) & remaining[2] & remaining[0])
                | (p0 & (remaining == 3'd3)) | (p1 & (remaining == 3'd2))));
    end
    reg [4:0] amount_q;
    always @(posedge clk) amount_q <= p0 ? {1'b0, b2[7:4]} : b_first[4:0] | b_second[4:0];
    wire [4:0] amount = {start ? b3_now[0] : amount_q[4], amount_q[3:0]};
    wire right = f3[2];
    wire partial_digit = amount[2:0] != 3'd0;
    wire [2:0] advance = {1'b0, amount[4:3]} + {2'b00, partial_digit};
    wire [2:0] bit_shift = right ? -amount[2:0] : amount[2:0];
    reg [1:0] delay;
    reg insert_0, insert_1, insert_2, tap_ring, tap_low, tap_high;
    always @(posedge clk)
        if (start | restart) begin
            delay <= {2{is_shift & ~right}} & amount[4:3];
            insert_0 <= is_shift & (~right | (advance == 3'd0) | (advance[2] & b3_now[6]));
            insert_1 <= is_shift & right & (advance == 3'd1);
            insert_2 <= is_mul | (is_shift & right & (advance == 3'd2));
            tap_ring <= is_mul | (is_shift & (~right | (advance[2] ? b3_now[6] : advance[1:0] != 2'd3)));
            tap_low <= is_shift & right & (advance == 3'd3);
            tap_high <= is_shift & right & advance[2] & ~b3_now[6];
            arith_late <= is_shift & right & advance[2] & b3_now[6];
        end

    reg [7:0] h;
    wire [7:0] one_hot = {8{is_shift}} & (8'd1 << bit_shift);
    always @(posedge clk) if (load_h) h <= b_first | b_second | one_hot;

    always @(posedge clk) arith_fill <= post_frame & right & b3[6];

    wire [19:0] acc;
    reg acc_rst, add_row;
    reg [7:0] addend;
    wire row_carry, row_carry_next;
    always @(posedge clk) begin
        addend <= t1;
        add_row <= is_mul_q & ~acc_rst & ~(p2 & first);
    end
    lc_chain #(.WIDTH(8), .INIT(16'h96F0)) accumulate (
        .clk(clk), .en(1'b1), .sr(1'b0), .ci(row_carry), .i1(addend), .i2(acc[7:0]), .i3(add_row), .o(acc_low), .co(row_carry_next)
    );
    lc #(.INIT(16'hAA00), .FF(1)) row_carry_reg (
        .clk(clk), .en(1'b1), .sr(1'b0), .ci(row_carry_next), .i1(1'b0), .i2(1'b0), .i3(add_row), .o(row_carry), .co()
    );
    always @(posedge clk) acc_rst <= p0 & (first | row_next | (is_mul_q & (remaining != 3'd2)));
    macc_vec #(.ACC_OUT(1)) multiplier (
        .clk(clk), .acc_rst(acc_rst), .a(a), .b(h), .c({12'd0, acc[15:8]}), .q(acc)
    );

    reg t_run, tap_gate;
    wire t_hold_next = p0 ? (post_frame & delay[1]) | (is_mul_q & remaining[0])
        : p1 ? post_frame & (delay != 2'd0)
        : p3 & (((row_next | (first & shift_q & ~is_reg_shift_q)) & (delay == 2'd3)) | (is_mul_q & (remaining == 3'd2)));
    always @(posedge clk) begin
        t_run <= ~t_hold_next;
        tap_gate <= ~(p1 & (delay != 2'd0)) & ~(p3 & (delay == 2'd3)) & ~(p2 & delay[1]) & (p1 | ~is_mul_q);
    end
    wire insert_blocked = remaining[2] ? ~p3 : (remaining[1:0] == 2'd2) & p3;
    wire insert_product = insert_2 & ~insert_blocked;
    assign take_low = tap_low | (is_mul_q & ~p2);
    wire load_fill = load_sign & ~load_byte;
    wire [1:0] tap_select = {tap_high | load_fill, (tap_ring & tap_gate) | load_fill};
    assign tap = tap_select == 2'b11 ? 8'hff : ({8{tap_select[0]}} & t2) | ({8{tap_select[1]}} & acc[15:8]);
    assign dout = drive_address ? address_byte : t3;
    reg store_live;
    always @(posedge clk) begin
        store_live <= imm_s;
        if (start) {t3, t2, t1, t0} <= 32'd0;
        else if (t_run) begin
            t0 <= insert_0 ? acc_low : t3;
            t1 <= insert_1 ? acc_low : t0;
            t2 <= insert_product ? acc_low : t1;
            t3 <= store_live ? h : t2;
        end
    end
endmodule

`default_nettype wire
