/* Two moving pieces at once. The first jump skips 13 NOPs so the
   second programmable immediate remains at ROM word 16. */
start:
    addi x1, x0, 0xFA
    sw   x1, 0x100(x0)
    jal  x0, right
    .pad 16, addi x0, x0, 0

right:
    addi x2, x0, 0xF5
    slli x3, x2, 4
    sw   x3, 0x108(x0)

    # Fourteen interleaved right/left drops, one bus write per movement.
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)

    sw x0, 0x10C(x0)
    sw x0, 0x104(x0)
    sw x0, 0x110(x0)
    jal x0, start
    .pad 64, addi x0, x0, 0
