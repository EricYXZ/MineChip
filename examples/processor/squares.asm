# Independent firmware for the same Micro8 hardware.
# Consecutive odd numbers sum to successive perfect squares.
    LDI r0, 0
    LDI r1, 1
    LDI r2, 2
    LDI r3, -8
    LDI r4, 1
square:
    ADD r0, r0, r1
    ST  [r3], r0
    LD  r5, [r3]
    OUT r5
    ADD r1, r1, r2
    ADD r3, r3, r4
    BNZ r3, square
    BNZ r4, 0
