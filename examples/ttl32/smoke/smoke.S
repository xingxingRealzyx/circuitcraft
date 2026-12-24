    .option norvc
    .option norelax
    .text
    .globl _start
_start:
    li      t0, 74
    li      t1, 32
    mul     t2, t0, t1          # x7 = 2368
    li      t3, 2368            # independent expected value
    li      t4, 0x80001000
    sw      t2, 3(t4)           # split across two 32-bit bus words
    lw      t5, 3(t4)           # x30 must match the original product
    li      t6, 0x11100000      # SYSCON
    bne     t5, t3, .Lfail

    li      a0, 0x10000000      # UART TX
    lla     a1, .Lmessage
.Lput:
    lbu     a2, 0(a1)
    beqz    a2, .Ldone
    sb      a2, 0(a0)
    addi    a1, a1, 1
    j       .Lput

.Ldone:
    li      a3, 0x5555          # power off
    sw      a3, 0(t6)
.Lfail:
    li      a3, 0x7777          # request reboot on mismatch
    sw      a3, 0(t6)
.Lhalt:
    j       .Lhalt

.Lmessage:
    .asciz  "TTL32_OK\n"
