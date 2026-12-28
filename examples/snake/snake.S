# VexRiscv, byte-addressed MMIO.  The display advances only on the store.
# A single initialization, then a continuous loop with no frame data.
start:
    sw x0, 0x10c(x0)

loop:
    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)

    jal x0, loop
    .pad 64, addi x0, x0, 0
