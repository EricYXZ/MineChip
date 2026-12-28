/* RV32I. Both display controls are encoded as ADDI immediate fields.
   The low nibble is the top row, the high nibble is the second row. */
start:
    addi x1, x0, 0xF3
    sw x1, 0x100(x0)       # Load the left well
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)
    sw x0, 0x104(x0)

right:
    addi x1, x0, 0xFC
    slli x1, x1, 4
    sw x1, 0x108(x0)       // Load the right well
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x10C(x0)
    sw x0, 0x110(x0)       # Clear only a complete row
    jal x0, start

    # Words 35..63 reproduce the old bus data after the jump.
    # A speculative read there must never commit.
    .pad 64, sw x0, 268(x0)
