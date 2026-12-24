# TTL32 Linux 启动输入 / Linux boot inputs

在本目录执行下列命令。使用 Python 3.9+ 标准库。脚本只下载本地缺失的文件，先验证镜像压缩包，再按 [SHA256SUMS](SHA256SUMS) 验证两个输入。已有文件校验失败时停止并保留原文件。

Run here with Python 3.9+ and the standard library. The script downloads missing files, verifies the upstream ZIP before reading its Image member and checks both inputs against [SHA256SUMS](SHA256SUMS). A bad cache stops the operation without overwriting files.

```sh
python3 fetch.py
python3 fetch.py --check
```

离线使用时将已有的 `Image` 和 `sixtyfourmb.dtb` 放在同一目录，运行 `python3 fetch.py --from-dir /path/to/inputs`。这两个文件均被 Git 忽略。旧测试系统允许串口免密登录，仅在隔离环境仿真。

For offline use, place the raw files together and run `python3 fetch.py --from-dir /path/to/inputs`. Both files are ignored by Git. Keep this test system isolated because its serial console permits passwordless login.

| 文件 / File | 来源 / Pinned upstream |
|---|---|
| `Image` | [Linux 6.1.14 RV32 no-MMU with initramfs](https://github.com/cnlohr/mini-rv32ima-images/blob/7da8c6e486b7d510426b5c2283cd338abcf04eb7/images/linux-6.1.14-rv32nommu-cnl-1.zip) |
| `sixtyfourmb.dtb` | [mini-rv32ima 64 MiB device tree](https://github.com/cnlohr/mini-rv32ima/blob/84858f58cb41899705e2ff2d6ee3b2d5c0795bfe/mini-rv32ima/sixtyfourmb.dtb) |
