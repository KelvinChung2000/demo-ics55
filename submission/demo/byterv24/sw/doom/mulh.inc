.macro HIGH_PRODUCT helper, rd, rs1, rs2
    sw ra, -4(sp)
    sw \rs1, -8(sp)
    sw \rs2, -12(sp)
    jal ra, \helper
    lw ra, -4(sp)
    lw \rd, -8(sp)
.endm
.macro mulhu rd, rs1, rs2
    HIGH_PRODUCT __mulhu_on_stack, \rd, \rs1, \rs2
.endm
.macro mulh rd, rs1, rs2
    HIGH_PRODUCT __mulh_on_stack, \rd, \rs1, \rs2
.endm
.macro mulhsu rd, rs1, rs2
    HIGH_PRODUCT __mulhsu_on_stack, \rd, \rs1, \rs2
.endm
