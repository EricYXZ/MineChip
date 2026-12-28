# Single-step loop for the same snake board. No level or frame table.
# Swap the two load destinations, ADD into x3, and jump after every step.
start:
    sw x0, 0x10c(x0)
loop:
    lw x2, 0x100(x0)
    lw x1, 0x104(x0)
    add x3, x2, x1
    sw x3, 0x108(x0)
    jal x0, loop
    .pad 64, addi x0, x0, 0
