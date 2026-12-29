# Independent eight-word payloads. Assemble for RV32I without relaxation.
# The tests each begin at PC 0. Targets use relative byte displacements.
.option norvc
.option norelax

# Arithmetic and comparisons
addi x1, x0, -16
addi x2, x0, 3
add x3, x1, x2
sub x4, x1, x2
slt x5, x1, x2
sltu x6, x1, x2
sw x4, 512(x0)
ebreak

# Immediate and register shifts, sign propagation and upper registers
lui x31, 0x80000
addi x17, x0, 4
sra x18, x31, x17
srl x19, x31, x17
sll x20, x17, x17
srai x21, x31, 31
srli x22, x31, 31
ebreak

# Logical immediates and a 31-place left shift
addi x1, x0, -1
slli x2, x1, 31
slti x3, x2, 0
sltiu x4, x2, 1
xori x5, x2, -1
andi x6, x5, 85
ori x7, x6, 256
ebreak

# Register logic and PC-relative upper immediate
addi x1, x0, 85
addi x2, x0, 51
xor x3, x1, x2
or x4, x1, x2
and x5, x1, x2
auipc x6, 1
fence
ebreak

# The last word at 0x11c aliases unused slot 7 in the RAM program.
addi x1, x0, -2
sw x0, 284(x0)
sb x1, 285(x0)
lb x2, 285(x0)
lbu x3, 285(x0)
lw x4, 284(x0)
ebreak
nop

addi x1, x0, -128
sw x0, 284(x0)
sh x1, 286(x0)
lh x2, 286(x0)
lhu x3, 286(x0)
lw x4, 284(x0)
ebreak
nop

# The skipped instructions would trap. The final jump writes PC+4 = 32.
addi x1, x0, -1
beq x1, x1, 8
ebreak
bne x1, x0, 8
ebreak
blt x1, x0, 8
ebreak
jal x31, 0

addi x1, x0, -1
bge x0, x1, 8
ebreak
bltu x0, x1, 8
ebreak
bgeu x1, x0, 8
ebreak
jal x31, 0

# JALR must clear bit zero of the odd target address.
jal x1, 8
ebreak
addi x2, x0, 21
jalr x3, 0(x2)
ebreak
addi x4, x0, 127
sw x4, 512(x0)
ebreak

# Unsupported encoding, misaligned data load, environment call
.word 0xffffffff
addi x1, x0, 1
sw x1, 512(x0)
.balign 32
lw x7, 257(x0)
addi x1, x0, 1
sw x1, 512(x0)
.balign 32
ecall
addi x1, x0, 1
sw x1, 512(x0)
.balign 32
