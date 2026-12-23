`default_nettype none

module core (
    input wire clk,
    input wire rst,
    input wire [7:0] din,
    output wire [7:0] dout,
    output wire drive,
    output wire [1:0] command
);
    localparam [1:0] FETCH = 2'b00, LOAD = 2'b01, ADDRESS = 2'b10, STORE = 2'b11;
    genvar i, j;

    wire fetched, first;
    reg last, phi0, run, now, literal, store_read, act, act_last, later;
    wire q_a1, q_f;
    reg q_a0, q_br, q_d0, q_d1, w1, w2, w3;
    reg x_store, x_mem, x_bus, h_zero;
    wire fetch;
    wire store_next;
    lut4 #(.INIT(16'hA888)) store_operand (.i({x_mem, q_a1, q_a0, x_store}), .o(store_next));
    always @(posedge clk)
        begin
            last <= fetched;
            phi0 <= last;
            run <= fetched | last;
            now <= phi0 & ~literal & ~(q_a0 & x_store);
            store_read <= store_next;
        end
    dff fetched_ff (.clk(clk), .en(1'b1), .sr(rst), .d(fetch), .q(fetched));
    dff #(.SET(1)) first_ff (.clk(clk), .en(1'b1), .sr(rst), .d(phi0), .q(first));
    wire taken, kill_next;
    always @(posedge clk) begin
        act <= phi0 & ~literal & ~kill_next;
        act_last <= phi0 & ~literal & ~kill_next & fetched;
        later <= fetched & ~phi0;
    end

    reg [7:0] b0, early;
    wire loading;
    wire [7:0] opcode = loading ? early : din;
    reg [3:0] kq;
    reg offset_high;
    wire far_like = din[7] & ~din[6] & ~din[5];
    wire word_now;
    wire keep_low = phi0 | literal | din[7] | din[6];
    wire drop_bit = ~phi0 & ~literal & ~din[7] & ~din[5];
    always @(posedge clk) begin
        if (phi0 | (first & literal)) b0[7:4] <= opcode[7:4];
        if (phi0 | first) begin
            b0[3:1] <= opcode[3:1] & {3{keep_low}};
            b0[0] <= opcode[0] & keep_low & ~drop_bit;
            offset_high <= word_now & first & ~literal;
        end
        if (rst) kq <= 4'd0;
        else if (first) kq <= {din[3] | far_like, din[2], din[1] & ~far_like, din[0]};
    end
    wire [3:0] major = din[7:4], k = din[3:0], m = b0[7:4], n = b0[3:0];

    wire rr0 = major == 4'd0;
    wire rr1 = major == 4'd1;
    wire is_misc = major == 4'd2;
    wire is_mem = major[3:2] == 2'b01;
    wire is_store = is_mem & ~major[0];
    wire is_branch = major == 4'd8;
    wire is_far = is_branch & n[3] & n[2];
    wire is_near = is_branch & ~(n[3] & n[2]);
    wire is_jump = rr1 & (k[3:1] == 3'd1);
    wire is_mul = rr1 & (k[3:0] == 4'd0);
    wire is_mfhi = rr1 & (k[3:0] == 4'd8);
    wire is_shift = major == 4'd15;
    wire is_subx = rr1 & (&k);
    wire is_addt = is_misc & (k == 4'd11);
    wire is_wide = is_far | (is_misc & ~is_addt);

    wire register_form = major[3:1] == 3'd0;
    wire adds_always = major[3] ? ~(major[2] ^ (major[1] & major[0])) & ~(major == 4'd11) | (major[3:1] == 3'd7) : major[2] | major[1];
    wire compares = (rr0 & k[2] & (k[3] | k[0])) | major == 4'd13 | major == 4'd14;
    wire [4:0] decoded = {
        compares,
        adds_always | (register_form & k[3]),
        major[3] ? major[2] & major[1] : k[2],
        major == 4'd13 | (register_form & k[1]),
        major == 4'd10 | major == 4'd12 | major == 4'd13 | (register_form & k[0])
    };
    reg [4:0] op;
    reg [3:0] dest;
    reg x_live, x_byte, x_near, x_far, x_wide, x_mfhi, x_shift, x_slow, x_subx, x_imm, x_fill, x_reg, x_high, x_pc;
    reg x_always, x_invert, x_kill_taken, x_kill_not;
    always @(posedge clk) begin
        if (first) begin
            x_live <= literal ? x_live & ~x_far : act & ~is_store & ~is_jump & ~(is_branch & ~(&n));
            x_mem <= act & is_mem;
            x_bus <= act & (is_mem | is_near | is_jump);
            x_near <= act & (is_near | is_jump);
            x_wide <= act & is_wide;
            x_slow <= act & (is_mul | is_shift);
            x_mfhi <= act & is_mfhi;
            x_far <= ~literal & is_far;
        end
        if (first) begin
            op <= literal ? {kq[2] & (kq[3] | kq[0]), kq} : decoded;
            x_imm <= literal | (|major[3:1]);
            x_reg <= ~literal & (major[3:1] == 3'd0);
            x_fill <= ~literal & (~(|major[3:1]) ? k[3] & k[2] : is_branch ? k[0] : major[3] & m[3] & (major[1] ^ major[0] | (major[1] & ~major[2])  | (~major[2] & major[0])));
            x_high <= ~literal & major[3];
            x_pc <= act & is_branch;
            x_subx <= ~literal & is_subx;
            x_shift <= is_shift;
        end
        if (first & ~literal) begin
            dest <= {is_mem ? m : n} & {3'b111, ~is_branch};
            x_store <= is_store;
            x_byte <= major[1];
            x_always <= ~is_branch | (n[3] & (~n[2] | n[1]));
            x_invert <= n[3] ? n[0] : n[2];
            x_kill_taken <= is_branch & (n[3] ? n[2] : ~n[1] & ~n[0]);
            x_kill_not <= is_branch & ~n[3] & n[1];
        end
    end

    reg t, carry_seed;
    wire near_now, jump_now, mem_now, slow_now, major_one, major_eight, low_zero, low_jump, major_shift;
    lut4 #(.INIT(16'h0002)) match_one (.i(din[7:4]), .o(major_one));
    lut4 #(.INIT(16'h0100)) match_eight (.i(din[7:4]), .o(major_eight));
    lut4 #(.INIT(16'h8000)) match_shift (.i(din[7:4]), .o(major_shift));
    lut4 #(.INIT(16'h0001)) match_zero (.i(din[3:0]), .o(low_zero));
    lut4 #(.INIT(16'h000C)) match_jump (.i(din[3:0]), .o(low_jump));
    lut4 #(.INIT(16'h0888)) match_near (.i({b0[3:2], major_eight, act_last}), .o(near_now));
    lut4 #(.INIT(16'h8080)) match_jump_now (.i({1'b0, low_jump, major_one, act_last}), .o(jump_now));
    lut4 #(.INIT(16'h2020)) match_mem (.i({1'b0, act_last, din[7:6]}), .o(mem_now));
    lut4 #(.INIT(16'hAA80)) match_slow (.i({major_shift, low_zero, major_one, act_last}), .o(slow_now));
    wire branch_held = (later & x_near) | (h_zero & last);
    wire mem_held = later & x_mem;
    wire slow_held = later & x_slow;
    wire start_branch = near_now | jump_now | branch_held;
    wire start_mem = mem_now | mem_held;
    wire start_slow = slow_now | slow_held;
    wire low_eight, mfhi_now;
    lut4 #(.INIT(16'h0100)) match_low_eight (.i(din[3:0]), .o(low_eight));
    lut4 #(.INIT(16'h8080)) match_mfhi (.i({1'b0, low_eight, major_one, act_last}), .o(mfhi_now));
    wire mfhi_held = later & x_mfhi;
    wire start_mfhi = mfhi_now | mfhi_held;
    assign taken = q_br & (x_always | (t ^ x_invert));
    assign kill_next = q_br & (taken ? x_kill_taken : x_kill_not);
    wire any_now;
    lut4 #(.INIT(16'hFFFE)) any_start (.i({slow_now, mem_now, jump_now, near_now}), .o(any_now));
    wire bus_held;
    lut4 #(.INIT(16'hF888)) hold_bus (.i({x_bus, later, last, h_zero}), .o(bus_held));
    wire plain = last & ~(bus_held | slow_held);
    reg q_near;
    always @(posedge clk) q_near <= taken & x_pc;
    wire short_jump = q_near & (carry_seed ~^ x_fill);
    wire resume = (q_br & ~taken) | q_f | short_jump;
    lut4 #(.INIT(16'hF2F2)) next_fetch (.i({1'b0, resume, any_now, plain}), .o(fetch));
    reg s_store, s_byte;
    always @(posedge clk) begin
        begin
            q_a0 <= start_mem;
            q_br <= start_branch;
            w1 <= start_slow;
            q_d0 <= q_a1 & x_mem;
            q_d1 <= q_d0 & ~s_byte;
            if (last) literal <= (act_last & is_wide) | (later & x_wide);
        end
        if (q_a1) begin
            s_store <= x_store;
            s_byte <= x_byte;
        end
    end
    dff #(.SET(1)) q_a1_ff (.clk(clk), .en(1'b1), .sr(rst), .d(q_a0 | taken), .q(q_a1));
    dff q_f_ff (.clk(clk), .en(1'b1), .sr(rst), .d((q_a1 & ~short_jump & (~x_mem | (x_store & x_byte))) | (q_d0 & ~(s_store & s_byte)) | w1), .q(q_f));
    wire send_data = q_d0 | q_d1;
    wire send_address = q_a0 | taken | q_a1;
    wire drives, sends_high;
    lut4 #(.INIT(16'h2AA2)) send_h (.i({x_fill, carry_seed, q_near, q_a1}), .o(sends_high));
    lut4 #(.INIT(16'hFFFE)) drive_bus (.i({bus_held, taken, q_a0, sends_high}), .o(drives));
    wire mode;
    lut4 #(.INIT(16'hF888)) address_mode (.i({x_byte, q_a1, x_store, q_a0}), .o(mode));
    wire idles = q_d0 | w1 | slow_held | mode;
    lut4 #(.INIT(16'hFFFE)) command_high (.i({drives, near_now, jump_now, mem_now}), .o(command[1]));
    lut4 #(.INIT(16'hEEEE)) command_low (.i({2'b00, idles, slow_now}), .o(command[0]));
    assign drive = send_address | (send_data & s_store);

    reg l0, l1, blank;
    always @(posedge clk) begin
        l0 <= q_d0 & ~s_store;
        l1 <= l0;
        blank <= last & s_byte;
        if (l1) early <= din;
    end
    dff loading_ff (.clk(clk), .en(1'b1), .sr(rst), .d(l1 | (loading & ~phi0)), .q(loading));

    reg [7:0] result;
    wire [7:0] wdata = loading ? din & {8{~blank}} : result;
    reg sign_a, sign_b;
    wire write = x_live & ~op[4] & ~(~op[3] & op[2] & ~t) & ~(x_subx & ~sign_a);
    reg [15:0] write_ring;
    always @(posedge clk)
        if (phi0 & ~write) write_ring <= 16'd0;
        else if (phi0) write_ring <= 16'd1 << dest;
    wire [127:0] regs;
    reg regs_run;
    always @(posedge clk) regs_run <= fetched | last | store_next;
    regfile16 file (.clk(clk), .run(regs_run), .write_ring(write_ring), .write_digit(wdata), .digit(regs));

    reg [7:0] en_a, en_b;
    reg s_a, s_b, fwd_a, fwd_b;
    wire [3:0] source_b = phi0 ? opcode[7:4] : b0[7:4];
    always @(posedge clk) begin
        if (phi0) begin
            en_a <= 8'd1 << opcode[3:1];
            s_a <= opcode[0];
            fwd_a <= literal | (write & (opcode[3:0] == dest));
            fwd_b <= write & (opcode[7:4] == dest);
        end
        if ((phi0 & ~(q_a0 & x_store)) | q_d0) begin
            en_b <= 8'd1 << source_b[3:1];
            s_b <= source_b[0];
        end
    end

    reg h_low, h_high, h_fill, h_imm;
    wire stay = first ? ~last : ~run;
    wire any_imm = |major[3:1];
    always @(posedge clk) begin
        h_low <= (literal & (phi0 | first)) | (stay & ~store_next);
        h_high <= (literal & (phi0 | first)) | (stay & ~store_next & (first ? major[3] : x_high));
        h_fill <= ~store_next & ~(literal & phi0) & (last | (first ? major[3:1] == 3'd0 : x_reg));
        h_zero <= literal & x_far;
        h_imm <= ~store_next & (phi0 ? literal : first ? literal | any_imm : x_imm);
    end
    wire [7:0] pc;
    wire ones_held = h_fill & x_fill & ~now;
    wire ones, ones_now, forward, use_b, imm_now;
    lut4 #(.INIT(16'h0008)) decode_ones (.i({din[7:6], din[3:2]}), .o(ones_now));
    lut4 #(.INIT(16'hFF20)) select_ones (.i({ones_held, now, din[5], ones_now}), .o(ones));
    lut4 #(.INIT(16'hFE00)) decode_imm (.i({now, din[7:5]}), .o(imm_now));
    lut4 #(.INIT(16'hFFF2)) select_use_b (.i({h_imm, imm_now, store_read, fwd_b}), .o(use_b));
    lut4 #(.INIT(16'h0002)) select_forward (.i({h_imm, imm_now, store_read, fwd_b}), .o(forward));
    wire use_pc = now ? is_branch : x_pc & ~store_read;
    wire use_a = use_pc | fwd_a | h_zero;
    wire [7:0] imm;
    wire low_now, low_byte_now, high_now, word_high, held_high;
    lut4 #(.INIT(16'hFC00)) decode_low (.i({now, din[7:6], 1'b0}), .o(low_now));
    lut4 #(.INIT(16'hF800)) decode_low_byte (.i({now, din[7:5]}), .o(low_byte_now));
    lut4 #(.INIT(16'hFFC0)) decode_high (.i({h_high, now, din[7], 1'b1}), .o(high_now));
    lut4 #(.INIT(16'h0020)) decode_word (.i({din[7:5], din[0]}), .o(word_now));
    lut4 #(.INIT(16'h8888)) decode_word_high (.i({2'b00, din[7], b0[4]}), .o(word_high));
    lut4 #(.INIT(16'hF888)) hold_word (.i({h_high, b0[4], h_low, offset_high}), .o(held_high));
    generate
        for (i = 0; i < 4; i = i + 1) begin : immediate_low
            lut4 #(.INIT(16'hF888)) pick (.i({i == 0 ? low_byte_now : low_now, din[i], h_low, b0[i]}), .o(imm[i]));
        end
        for (i = 5; i < 8; i = i + 1) begin : immediate_high
            lut4 #(.INIT(16'h8888)) pick (.i({2'b00, high_now, b0[i]}), .o(imm[i]));
        end
    endgenerate
    lut4 #(.INIT(16'hFEAA)) pick_word (.i({now, word_high, word_now, held_high}), .o(imm[4]));

    reg [7:0] a, b;
    generate
        for (i = 0; i < 8; i = i + 1) begin : read
            wire [7:0] pair_a, pair_b;
            wire a0, a1, b1, b2, other_a, other_b, next_a, next_b;
            for (j = 0; j < 8; j = j + 1) begin : pair
                lut4 #(.INIT(16'hCA00)) select_a (.i({en_a[j], s_a, regs[16*j+8+i], regs[16*j+i]}), .o(pair_a[j]));
                lut4 #(.INIT(16'hCA00)) select_b (.i({en_b[j], s_b, regs[16*j+8+i], regs[16*j+i]}), .o(pair_b[j]));
            end
            lut4 #(.INIT(16'hFFFE)) or_a0 (.i(pair_a[3:0]), .o(a0));
            lut4 #(.INIT(16'hFFFE)) or_a1 (.i(pair_a[7:4]), .o(a1));
            lut4 #(.INIT(16'hFFFE)) or_b0 (.i(pair_b[3:0]), .o(b1));
            lut4 #(.INIT(16'hFFFE)) or_b1 (.i(pair_b[7:4]), .o(b2));
            assign other_a = ~h_zero & (use_pc ? pc[i] : wdata[i]);
            lut4 #(.INIT(16'h7778)) invert_b (.i({ones, imm[i], forward, wdata[i]}), .o(other_b));
            lut4 #(.INIT(16'hCCFA)) mux_a (.i({use_a, a1, other_a, a0}), .o(next_a));
            lut4 #(.INIT(16'hF01E)) mux_b (.i({use_b, other_b, b2, b1}), .o(next_b));
            always @(posedge clk) begin
                if (rst) a[i] <= 1'b0;
                else if (run) a[i] <= next_a;
                if (rst) b[i] <= 1'b0;
                else if (regs_run) b[i] <= next_b;
            end
        end
    endgenerate

    reg carry_keep, t_in;
    wire invert_now, use_group, use_kind, seed_now, keep_now, seed_first, keep_first;
    lut4 #(.INIT(16'hF002)) decode_invert (.i({din[7:5], din[2]}), .o(invert_now));
    lut4 #(.INIT(16'h0008)) decode_group (.i({din[7:6], din[3], din[1]}), .o(use_group));
    lut4 #(.INIT(16'h224F)) decode_kind (.i({din[5:4], din[2], din[0]}), .o(use_kind));
    lut4 #(.INIT(16'hF8F8)) decode_seed (.i({1'b0, invert_now, use_kind, use_group}), .o(seed_now));
    lut4 #(.INIT(16'h7070)) decode_keep (.i({1'b0, invert_now, use_kind, use_group}), .o(keep_now));
    assign seed_first = act ? seed_now : kq[1] | kq[2];
    assign keep_first = act ? keep_now : ~kq[1] & kq[2];
    wire [7:0] sum;
    wire carry_out;
    wire adding = op[3] & ~send_data;
    adder8 adder (.seed(carry_seed), .keep(carry_keep), .t(t_in), .a(a), .b(b), .adding(adding), .sum(sum), .carry(carry_out));
    wire next_seed, next_keep;
    lut4 #(.INIT(16'hCACA)) mux_seed (.i({1'b0, phi0, carry_out, seed_first}), .o(next_seed));
    lut4 #(.INIT(16'hCACA)) mux_keep (.i({1'b0, phi0, carry_out, keep_first}), .o(next_keep));
    always @(posedge clk) begin
        if (phi0 | first) begin
            carry_seed <= next_seed;
            carry_keep <= next_keep;
        end
    end
    wire [7:0] logic_out;
    generate
        for (i = 0; i < 8; i = i + 1) begin : bitwise
            lut4 #(.INIT(16'h6E8C)) operate_i (.i({op[1:0], b[i], a[i]}), .o(logic_out[i]));
        end
    endgenerate

    reg din_zero, flag_carry, flag_set, flag_zero, flag_signed, flag_invert;
    wire [1:0] logic_zero, din_zeros;
    lut4 #(.INIT(16'h0001)) zero_low (.i(logic_out[3:0]), .o(logic_zero[0]));
    lut4 #(.INIT(16'h0001)) zero_high (.i(logic_out[7:4]), .o(logic_zero[1]));
    lut4 #(.INIT(16'h0001)) din_zero_low (.i(din[3:0]), .o(din_zeros[0]));
    lut4 #(.INIT(16'h0001)) din_zero_high (.i(din[7:4]), .o(din_zeros[1]));
    wire set_flag = x_live & (op[3] ? (op[4] ? op[2] : op[1] ^ op[0]) : op[1] | op[0]);
    reg load_flag, low_zero_seen;
    wire loaded_zero;
    assign loaded_zero = din_zero & low_zero_seen;
    wire polarity, polarity_in, late, late_in, t_held, other, other_in, next_t, next_t_in;
    lut4 #(.INIT(16'h7D28)) flag_polarity (.i({flag_invert, b[7], a[7], flag_signed}), .o(polarity));
    lut4 #(.INIT(16'h6666)) flag_polarity_in (.i({2'b00, polarity, inverts}), .o(polarity_in));
    lut4 #(.INIT(16'hF808)) select_late (.i({polarity, flag_carry, load_flag, loaded_zero}), .o(late));
    lut4 #(.INIT(16'hF408)) select_late_in (.i({polarity_in, flag_set, load_flag, loaded_zero}), .o(late_in));
    wire hold, inverts, t_held_in;
    lut4 #(.INIT(16'h1111)) hold_t (.i({2'b00, flag_set, load_flag}), .o(hold));
    lut4 #(.INIT(16'hE2E2)) next_inverts (.i({1'b0, din[2], act, kq[2]}), .o(inverts));
    lut4 #(.INIT(16'h8888)) held_t (.i({2'b00, hold, t}), .o(t_held));
    lut4 #(.INIT(16'h2828)) held_t_in (.i({1'b0, inverts, t, hold}), .o(t_held_in));
    lut4 #(.INIT(16'hFF80)) select_other (.i({t_held, flag_zero, logic_zero}), .o(other));
    lut4 #(.INIT(16'hFF80)) select_other_in (.i({t_held_in, flag_zero, logic_zero}), .o(other_in));
    lut4 #(.INIT(16'h66FC)) mux_t (.i({flag_carry, other, late, carry_out}), .o(next_t));
    lut4 #(.INIT(16'h663C)) mux_t_in (.i({flag_carry, other_in, late_in, carry_out}), .o(next_t_in));
    always @(posedge clk) begin
        din_zero <= blank | (&din_zeros);
        low_zero_seen <= din_zero;
        load_flag <= loading & phi0 & ~set_flag;
        flag_carry <= phi0 & set_flag & op[3];
        flag_set <= phi0 & set_flag;
        flag_zero <= phi0 & set_flag & ~op[3] & (&logic_zero);
        flag_signed <= phi0 & op[3] & op[4] & op[0];
        flag_invert <= phi0 & op[3] & op[2] & ~(op[4] & op[0]);
        t <= next_t;
        t_in <= next_t_in;
    end

    reg [7:0] ha, hb;
    wire next_macc_run;
    wire macc_held = slow_held | mfhi_held | w1 | w2 | (w3 & multiply);
    lut4 #(.INIT(16'hFEFE)) run_macc (.i({1'b0, macc_held, mfhi_now, slow_now}), .o(next_macc_run));
    reg multiply, macc_run, use_ha, use_hb, keep, clear;
    always @(posedge clk) begin
        w2 <= w1;
        w3 <= w2;
        if (w1) begin
            multiply <= ~x_shift;
            ha <= a;
            hb <= b;
        end
        macc_run <= next_macc_run;
        use_ha <= w1 & ~x_shift;
        use_hb <= (w1 & x_shift) | (w2 & multiply);
        keep <= w2 & multiply;
        clear <= (w2 & ~multiply) | start_mfhi;
        if (w2) begin
            sign_a <= a[7];
            sign_b <= b[7];
        end else if (first & x_subx) sign_a <= sign_b;
    end
    wire [19:0] acc;
    macc_vec #(.ACC_OUT(1)) multiplier (
        .clk(clk), .en(macc_run), .acc_rst(start_slow),
        .a(use_ha ? ha : a), .b((use_hb ? hb : b) & {8{~clear}}),
        .c(keep ? {2'd0, acc[17:0]} : {10'd0, acc[17:8]}), .q(acc)
    );
    reg bypass, mfhi_low;
    always @(posedge clk) begin
        mfhi_low <= start_mfhi;
        bypass <= next_bypass;
    end
    wire next_bypass;
    wire acc_held = w1 | w2 | w3 | mfhi_low;
    lut4 #(.INIT(16'hFEFE)) select_bypass (.i({1'b0, acc_held, mfhi_held, mfhi_now}), .o(next_bypass));
    wire use_sum = ~bypass & op[3];
    generate
        for (i = 0; i < 8; i = i + 1) begin : merge
            wire rest = bypass ? acc[i] : logic_out[i];
            wire next_result;
            lut4 #(.INIT(16'hCACA)) mux_result (.i({1'b0, use_sum, sum[i], rest}), .o(next_result));
            always @(posedge clk) if (~keep) result[i] <= next_result;
        end
    endgenerate

    wire [7:0] pc_new;
    wire pc_carry;
    reg [7:0] pc_out;
    wire jumped, pc_zero;
    reg jumping;
    assign pc = pc_out;
    wire pc_run = phi0 | jumping | (last & ~jumped);
    wire pc_first;
    lut4 #(.INIT(16'hB3B3)) pc_seed (.i({1'b0, pc_carry, phi0, pc_out[0]}), .o(pc_first));
    pc_chain increment (.clk(clk), .en(pc_run), .sr(rst), .ci(pc_first), .value(pc_out[7:1]), .next(pc_new[7:1]), .carry(pc_carry));
    assign pc_new[0] = pc_zero;
    wire pc_load = taken | jumping;
    always @(posedge clk) begin
        jumping <= taken;
        if (rst) pc_out <= 8'd0;
        else if (pc_run) pc_out <= {pc_load ? sum[7:1] : pc_new[7:1], ~taken & (jumping ? sum[0] : pc_new[0])};
    end
    dff jumped_ff (.clk(clk), .en(1'b1), .sr(rst), .d(~phi0 & (jumping | jumped)), .q(jumped));
    dff pc_zero_ff (.clk(clk), .en(pc_run), .sr(rst), .d(phi0 & (pc_out[0] ^ pc_carry)), .q(pc_zero));
    assign dout = sum;
endmodule

`default_nettype wire
