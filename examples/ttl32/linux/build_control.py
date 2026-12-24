#!/usr/bin/env python3
"""Build the RV32 no-MMU Linux control with the pinned Buildroot user space.

Run on a Linux build host with ARCH=riscv capable tools. The inputs are
local files. No toolchain, kernel sources or guest data live in this module.
"""

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = "linux-6.1.14.tar.xz"
CONFIG = "cnl-6.1.defconfig"
ABI = "0001-Experimental-RISC-V-32-bit-No-MMU-support.patch"
DIGESTS = {
    ARCHIVE: "a27076011efec7ad11e9ed0644f512c34cab4c5ed5ba42cfe71c83fabebe810d",
    CONFIG: "39322e3eca59f4fa62232c4dedd045de3b2575261aa794b29233f0ef2bbeeb7a",
    ABI: "39367da07d44d366078acd35af99f8ace77b1c0003e12ebcaa86db6c5f3c676f",
}
ROOTFS = "503148957375859756c54ba6accc207a0b2b50ffe5925c4aa040f5bfbc227eb7"
IO_ENABLE = (
    "BLOCK",
    "GPIOLIB",
    "GPIO_CDEV",
    "GPIO_SYSFS",
    "I2C",
    "I2C_ALGOBIT",
    "I2C_CHARDEV",
    "INPUT_EVDEV",
    "FB",
    "FAT_FS",
    "MSDOS_FS",
    "VFAT_FS",
    "NLS_CODEPAGE_437",
    "NLS_ISO8859_1",
)
IO_DISABLE = (
    "I2C_HELPER_AUTO",
    "BLK_DEV",
    "BLK_DEV_BSG",
    "BLK_DEV_INTEGRITY",
    "BLK_DEV_ZONED",
    "MQ_IOSCHED_DEADLINE",
    "MQ_IOSCHED_KYBER",
    "IOSCHED_BFQ",
    "FB_EFI",
    "DEBUG_BUGVERBOSE",
)
# Serial-console board. Keep the actual ttyS0, input core and framebuffer.
# The small-card profile keeps whole-volume and DOS/MBR layouts only.
LEAN_DISABLE = (
    "VT",
    "VIRTIO_MENU",
    "VIRTIO_MMIO",
    "GOLDFISH",
    "VHOST_MENU",
    "SLUB_DEBUG",
    "DEBUG_MISC",
    "SYMBOLIC_ERRNAME",
    "I2C_COMPAT",
    "BLOCK_LEGACY_AUTOLOAD",
    "EFI_PARTITION",
)
# Additional board-specific cuts. VFAT can still mount the FAT16 test card.
# Keep the ordinary serial console, POSIX timers (including the login alarm),
# /proc, sysfs, GPIO v2, and the original compiler and frame-pointer policy.
MINIMAL_DISABLE = (
    "PROC_SYSCTL",
    "SIFIVE_PLIC",
    "SERIAL_8250_16550A_VARIANTS",
    "GPIO_CDEV_V1",
    "MSDOS_FS",
    "INITRAMFS_PRESERVE_MTIME",
)
# The rest of the kernel stays at -Os so the unmodified CPIO still fits in NOR.
HOT_PATHS = ("kernel/time", "kernel/sched", "kernel/irq", "drivers/tty/serial/8250")

IO_INIT = ("ttl_gpio_init", "ttl_video_init", "ttl_sd_init", "ttl_i2c_init", "ttl_keyboard_init")
IO_SYSCALLS = {30: "sys_ioprio_set", 31: "sys_ioprio_get"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def guest():
    # These offsets describe only the digest-pinned Image. Never substitute
    # the baseline kernel bytes into a board or edit the CPIO records.
    sha = {
        name: key
        for key, name in (s.split() for s in (HERE / "SHA256SUMS").read_text().splitlines())
    }
    image = (HERE / "Image").read_bytes()
    if digest(image) != sha["Image"]:
        raise ValueError("expected the original Linux image")
    cpio = image[0x1917C4:0x2E1FE4]
    if digest(cpio) != ROOTFS:
        raise ValueError("unexpected initramfs")
    return cpio


# Kconfig alone cannot distinguish -Os from an extra -O2 in a subdirectory.
# Keep a small record of the flags Kbuild used, without recording host paths.
FLAG_SAMPLES = (
    "init/main.o",
    "kernel/time/timekeeping.o",
    "kernel/sched/core.o",
    "kernel/irq/irqdesc.o",
    "drivers/tty/serial/8250/8250_core.o",
)


def record_flags(obj, out):
    samples = {}
    for relative in FLAG_SAMPLES:
        target = obj / relative
        command = target.with_name("." + target.name + ".cmd").read_text().splitlines()[0]
        options = [arg for arg in command.split() if arg.startswith("-O")]
        if not options:
            raise ValueError(f"missing optimization level for {relative}")
        samples[relative] = options[-1]
    record = {"kernel_sha256": digest((out / "Image").read_bytes()), "optimization": samples}
    (out / "optimization.json").write_text(json.dumps(record, indent=2) + "\n")


def check_flags(directory, data, lean):
    path = directory / "optimization.json"
    if not path.is_file():
        raise ValueError("missing Kbuild optimization record for --trim")
    record = json.loads(path.read_text())
    expected = {
        name: "-O2" if lean and str(Path(name).parent) in HOT_PATHS else "-Os"
        for name in FLAG_SAMPLES
    }
    if record.get("kernel_sha256") != digest(data) or record.get("optimization") != expected:
        raise ValueError("kernel image or Kbuild optimization settings do not match")


def check_output(directory, hz, peripherals=False, lean=False, profile=None):
    data = (directory / "Image").read_bytes()
    if len(data) > (4 << 20) - (16 << 10) or data[48:53] != b"RISCV" or data[8:16] != bytes(8):
        raise ValueError("expected an M-mode Linux Image that fits the NOR partition")
    if data.count(guest()) != 1:
        raise ValueError("expected one byte-identical original initramfs")
    flags = set((directory / "control.config").read_text().splitlines())
    required = {
        "ARCH_RV32I=y",
        "CLINT_TIMER=y",
        "RISCV_M_MODE=y",
        "HZ_PERIODIC=y",
        f"HZ={hz}",
        "PAGE_OFFSET=0x80000000",
        "BINFMT_FLAT=y",
        "SERIAL_8250_CONSOLE=y",
    }
    unwanted = {"MMU", "FPU", "RISCV_ISA_C", "RISCV_SBI", "SMP"}
    if peripherals:
        required.update(f"{name}=y" for name in IO_ENABLE)
        required.update({"INPUT=y", "DEVTMPFS=y", "DEVTMPFS_MOUNT=y", "MSDOS_PARTITION=y"})
        unwanted.update(IO_DISABLE)
    if profile:
        check_flags(directory, data, lean)
    if profile == "minimal":
        required.difference_update(f"{name}=y" for name in MINIMAL_DISABLE)
        unwanted.update(MINIMAL_DISABLE)
    elif profile == "board":
        required.update(f"{name}=y" for name in MINIMAL_DISABLE)
    if lean or profile:
        required.update(
            {
                "MSDOS_PARTITION=y",
                "PARTITION_ADVANCED=y",
                "TTY=y",
                "CC_OPTIMIZE_FOR_SIZE=y",
                "STACKPROTECTOR_STRONG=y",
                "FRAME_POINTER=y",
                "POSIX_TIMERS=y",
                "UNIX98_PTYS=y",
                "PROC_FS=y",
                "SYSFS=y",
            }
        )
        unwanted.update((*LEAN_DISABLE, "VIRTIO", "VT_CONSOLE", "MMAP_ALLOW_UNINITIALIZED"))
    if any("CONFIG_" + x not in flags for x in required) or any(
        "CONFIG_" + x + "=y" in flags for x in unwanted
    ):
        raise ValueError("incompatible kernel configuration")

    # Compare syscall availability, not linked addresses. The 451 slots
    # correspond to this kernel release. This catches a missing time32 ABI
    # even if a kernel boots through /init and reports the expected ISA.
    symbols = {}
    initcalls = {}
    names = {
        "_start",
        "sys_call_table",
        "sys_ni_syscall",
        "clocksource_jiffies",
        *IO_INIT,
        *IO_SYSCALLS.values(),
    }
    for row in (directory / "System.map").read_text().splitlines():
        address, _, name = row.split()[:3]
        if name in names:
            symbols[name] = int(address, 16)
        if peripherals and name.startswith("__initcall"):
            for driver in IO_INIT:
                if name.endswith("_" + driver + "6"):
                    initcalls[driver] = int(address, 16)
    if symbols.get("_start") != 0x80000000:
        raise ValueError("incorrect entry address")
    if "sys_call_table" not in symbols or "sys_ni_syscall" not in symbols:
        raise ValueError("missing syscall symbols")
    # In the 6.1 RV32 ABI, the read pointer and aligned 64-bit mask
    # precede the two u32 fixed-point fields of struct clocksource.
    start = symbols.get("clocksource_jiffies", 0) - symbols["_start"]
    if not 0 <= start <= len(data) - 24:
        raise ValueError("missing fallback clocksource")
    mult, shift = struct.unpack_from("<II", data, start + 16)
    tick_ns = (1_000_000_000 + hz // 2) // hz
    if shift > 31 or mult != tick_ns << shift or mult + mult * 11 // 100 >= 1 << 32:
        raise ValueError("invalid fallback clocksource or insufficient adjustment range")
    table = struct.unpack_from("<451I", data, symbols["sys_call_table"] - symbols["_start"])
    bitmap = bytearray(addr != symbols["sys_ni_syscall"] for addr in table)
    enabled = sum(bitmap)
    if peripherals:
        # Linux 6.1 block/Makefile adds ioprio.o with CONFIG_BLOCK. Check both
        # asm-generic/unistd.h slots before comparing the original 451-bit ABI.
        for index, name in IO_SYSCALLS.items():
            if not bitmap[index] or table[index] != symbols.get(name):
                raise ValueError(f"expected syscall {index} to point to {name}")
            bitmap[index] = 0
        # This RV32 target stores absolute pointers in the level-6 initcall table.
        for driver in IO_INIT:
            offset = initcalls.get(driver, 0) - symbols["_start"]
            if not 0 <= offset <= len(data) - 4 or (
                struct.unpack_from("<I", data, offset)[0] != symbols.get(driver)
            ):
                raise ValueError(f"missing or incorrect device_initcall for {driver}")
    if digest(bitmap) != "3ea832c1668388967a8c6fe3de78bbd5452f831c7498d2c63eb3ebd94253e4e3":
        raise ValueError("syscall availability differs from the pinned guest")
    print(f"Image {digest(data)}, {hz} Hz, {enabled} syscall slots, matching Buildroot CPIO")


def prepare(source, inputs, hz):
    for name, expected in DIGESTS.items():
        with (inputs / name).open("rb") as stream:
            sha = hashlib.sha256()
            for block in iter(lambda: stream.read(1 << 20), b""):
                sha.update(block)
        if sha.hexdigest() != expected:
            raise ValueError(f"unexpected SHA-256 for {name}")
    subprocess.run(
        ["tar", "-xJf", inputs / ARCHIVE, "--strip-components=1"], cwd=source, check=True
    )
    with (inputs / ABI).open("rb") as patch:
        subprocess.run(["patch", "-p1"], cwd=source, stdin=patch, check=True)
    if hz == 100:
        return
    kconfig = source / "kernel/Kconfig.hz"
    s = kconfig.read_text()
    for marker, add in [
        ("\tconfig HZ_100\n", f'\tconfig HZ_{hz}\n\t\tbool "{hz} HZ"\n\n'),
        ("\tdefault 100 if HZ_100\n", f"\tdefault {hz} if HZ_{hz}\n"),
    ]:
        if s.count(marker) != 1:
            raise ValueError("unexpected kernel HZ choices")
        s = s.replace(marker, add + marker)
    kconfig.write_text(s)
    if hz < 17:
        adjust_jiffies(source, hz)


def adjust_jiffies(source, hz):
    # The fallback clocksource stores a 32-bit nanosecond multiplier.
    # Leave room for the kernel's 11% adjustment without changing TICK_NSEC.
    header = source / "kernel/time/tick-internal.h"
    marker = "#if HZ < 34\n"
    text = header.read_text()
    if text.count(marker) != 1:
        raise ValueError("unexpected kernel jiffies scale")
    tick = (1_000_000_000 + hz // 2) // hz
    mult = tick << 5
    if mult + (mult * 11 // 100) >= 1 << 32:
        raise ValueError("jiffies multiplier cannot represent the requested tick rate")
    header.write_text(
        text.replace(marker, "#if HZ < 17\n#define JIFFIES_SHIFT\t5\n#elif HZ < 34\n")
    )


def add_peripherals(source, config, env):
    misc = source / "drivers/misc"
    for path in (HERE / "ttl32_board.c", HERE / "ttl32_inputs.c", HERE.parent / "tools/hc_sd.h"):
        shutil.copyfile(path, misc / path.name)
    with (misc / "Makefile").open("a") as makefile:
        makefile.write("\nobj-y += ttl32_board.o ttl32_inputs.o\n")
    # Disable I2C_HELPER_AUTO so olddefconfig preserves the explicit I2C_ALGOBIT selection.
    cmd = ["scripts/config", "--file", config]
    for action, options in (("--disable", IO_DISABLE), ("--enable", IO_ENABLE)):
        for option in options:
            cmd.extend((action, option))
    subprocess.run(cmd, cwd=source, env=env, check=True)


def trim(source, config, env, profile):
    """Change only Kconfig. Never change compiler flags or the tick rate here."""
    cmd = ["scripts/config", "--file", config]
    disabled = LEAN_DISABLE + (MINIMAL_DISABLE if profile == "minimal" else ())
    for option in disabled:
        cmd.extend(("--disable", option))
    cmd.extend(("--enable", "PARTITION_ADVANCED", "--enable", "MSDOS_PARTITION"))
    subprocess.run(cmd, cwd=source, env=env, check=True)


def optimize_hot_paths(source):
    """Retain the separate compiler policy of the original --lean builds."""
    for path in HOT_PATHS:
        with (source / path / "Makefile").open("a") as makefile:
            makefile.write("\nsubdir-ccflags-y += -O2\n")


def build(inputs, out, hz, jobs, peripherals=False, lean=False, profile=None):
    inputs = inputs.resolve()
    rootfs = guest()
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="ttl32-control-") as tmp:
        workspace = Path(tmp)
        source = workspace / "source"
        obj = workspace / "obj"
        source.mkdir()
        obj.mkdir()
        prepare(source, inputs, hz)
        archive = workspace / "rootfs.cpio"
        archive.write_bytes(rootfs)
        config = obj / ".config"
        shutil.copyfile(inputs / CONFIG, config)
        env = dict(
            os.environ,
            ARCH="riscv",
            KBUILD_OUTPUT=str(obj),
            KBUILD_BUILD_TIMESTAMP="Sat Mar 25 13:20:08 UTC 2023",
            SOURCE_DATE_EPOCH="1679749208",
            KBUILD_BUILD_VERSION="1",
            KBUILD_BUILD_USER="ttl32",
            KBUILD_BUILD_HOST="rv32-control",
        )
        subprocess.run(
            [
                "scripts/config",
                "--file",
                config,
                "--disable",
                "HZ_100",
                "--enable",
                f"HZ_{hz}",
                "--disable",
                "MMU",
                "--disable",
                "RISCV_ISA_C",
                "--disable",
                "FPU",
                "--disable",
                "SMP",
                "--enable",
                "NONPORTABLE",
                "--enable",
                "ARCH_RV32I",
                "--set-str",
                "INITRAMFS_SOURCE",
                archive,
            ],
            cwd=source,
            env=env,
            check=True,
        )
        make = ["make", f"-j{jobs}"]
        subprocess.run([*make, "olddefconfig"], cwd=source, env=env, check=True)
        if peripherals:
            add_peripherals(source, config, env)
            subprocess.run([*make, "olddefconfig"], cwd=source, env=env, check=True)
        if lean or profile:
            trim(source, config, env, profile)
            subprocess.run([*make, "olddefconfig"], cwd=source, env=env, check=True)
        if lean:
            optimize_hot_paths(source)
        subprocess.run([*make, "Image"], cwd=source, env=env, check=True)
        for name, path in [
            ("control.config", config),
            ("System.map", obj / "System.map"),
            ("Image", obj / "arch/riscv/boot/Image"),
        ]:
            shutil.copyfile(path, out / name)
        if profile:
            record_flags(obj, out)
    check_output(out, hz, peripherals, lean, profile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--from-dir", type=Path, help="directory with the pinned source, config and ABI patch"
    )
    parser.add_argument(
        "--hz",
        type=int,
        choices=(12, 16, 20, 100),
        help="periodic scheduler rate, default 12 Hz with --lean and 20 Hz otherwise",
    )
    parser.add_argument(
        "--lean",
        action="store_true",
        help="trim virtual hardware, VT, GPT and debugging, optimize clock/IRQ/scheduler/8250",
    )
    parser.add_argument(
        "--trim",
        choices=("board", "minimal"),
        help="Kconfig only. board removes virtual hardware. minimal also removes sysctl, PLIC, "
        "extra UART probes, legacy GPIO/MSDOS interfaces and initramfs mtime restoration",
    )
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--check", action="store_true", help="only verify an existing build")
    parser.add_argument(
        "--peripherals",
        action="store_true",
        help="build or verify TTL32 GPIO, I2C, PS/2, SD and VGA support",
    )
    parser.add_argument(
        "directory", type=Path, help="new build output, or existing build with --check"
    )
    args = parser.parse_args()
    if args.hz is None:
        args.hz = 12 if args.lean else 20
    if (args.lean or args.trim) and not args.peripherals:
        parser.error("--lean and --trim require --peripherals")
    if args.check:
        check_output(args.directory, args.hz, args.peripherals, args.lean, args.trim)
    elif not args.from_dir or args.jobs < 1:
        parser.error("a build requires --from-dir and a positive job count")
    else:
        build(
            args.from_dir,
            args.directory,
            args.hz,
            args.jobs,
            args.peripherals,
            args.lean,
            args.trim,
        )


if __name__ == "__main__":
    main()
