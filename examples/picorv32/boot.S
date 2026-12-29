# Two seeds, then F(n) = F(n-1) + F(n-2) + the live four-bit switches.
# Scratch word at 0x100, LED output at 0x200, switches at 0x204.
    addi x31, x0, 0xa5
    sw   x31, 0x200(x0)
    addi x30, x0, 0x5a
show:
    sw   x30, 0x200(x0)
    lw   x3,  0x204(x0)
    add  x29, x31, x30
    add  x29, x29, x3
    sw   x29, 0x100(x0)
    lw   x4,  0x100(x0)
    addi x31, x30, 0
    addi x30, x4, 0
    jal  x0, show
    .pad 64, jal x0, 0
