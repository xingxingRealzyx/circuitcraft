# TTL32 离线自检 / Offline smoke test

[smoke.S](smoke.S) 用 RV32 的 `mul` 指令计算 74 × 32，向 `0x80001003` 写入 32 位结果并读回。地址跨越两个总线字，读写各占两拍。结果为 2368 时，UART 输出一行 `TTL32_OK`，程序向 SYSCON 写入 `0x5555` 关机。若结果不符，程序直接写入 `0x7777` 请求重启。

The bundled 110-byte [smoke.bin](smoke.bin) needs no Linux image or assembler. The program multiplies 74 by 32, stores and reloads the result across a word boundary, then compares it with 2368. A successful run prints `TTL32_OK` and powers off. A mismatch requests a reboot without printing the success line.

| 检查 / Check | 预期 / Expected |
|---|---|
| `registers[7]`, `registers[28]`, `registers[30]` | 2368 |
| `bus.split` | 2 |
| `retired` | 63 |
| `halt` | `poweroff` |

可选重建命令，在本目录使用支持 RISC-V 的 LLVM 和 LLD。
Optional rebuild from this directory using LLVM with RISC-V support and LLD.

```sh
llvm-mc -triple=riscv32-unknown-elf -mattr=+m,+a -filetype=obj smoke.S -o smoke.o
ld.lld -m elf32lriscv --no-relax --oformat=binary -Ttext=0x80000000 smoke.o -o rebuilt.bin
cmp smoke.bin rebuilt.bin
```
