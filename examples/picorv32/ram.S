# Overwrite the display with 0x321, then increment it on every pass.
    addi x17, x0, 0x321
show:
    sw   x17, 0x200(x0)
    addi x17, x17, 1
    jal  x0, show
