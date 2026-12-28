# Seed the accumulator from the hardware on every reset.
# The low byte of x1 is the head index. Addition wraps modulo 256.
# x2 samples the latched turn. Each store commits one step.
start:
    sw x0, 0x10c(x0)
    lw x1, 0x100(x0)

loop:
    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    lw x2, 0x104(x0)
    add x1, x2, x1
    sw x1, 0x108(x0)

    jal x0, loop
    .pad 64, addi x0, x0, 0
