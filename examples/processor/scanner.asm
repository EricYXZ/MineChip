# Micro8 lamp scanner. All eight registers are writable.
# Counters are bytes. The SRAM address is the bottom three bits.
    LDI r0, 1           # first one-hot lamp
    LDI r1, 1           # increment
    LDI r2, -8          # 0xf8 .. 0xff address rows 0 .. 7
forward:
    ST  [r2], r0
    LD  r3, [r2]
    OUT r3
    ADD r0, r0, r0      # next single lamp, wrap modulo 256
    ADD r2, r2, r1
    BNZ r2, forward
    LDI r4, -1          # decrement
    LDI r5, 8
backward:
    ADD r5, r5, r4
    LD  r6, [r5]
    ADD r7, r6, r4      # turn a single bit into the mask below it
    OUT r7
    BNZ r5, backward    # address 15 falls through to 0
