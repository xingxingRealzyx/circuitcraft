#!/usr/bin/env python3
"""Generate a self-checking RV32IMA binary and independently check its UART trace."""
from __future__ import annotations

import collections
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results/bare"
CLI = Path(
    os.environ.get("CIRCUITCRAFT", ROOT.parents[1] / "target/release/circuitcraft")
).resolve()
SEED = 0x7428_3574
BASE, DATA, UART, SYSCON = 0x80000000, 0x81000000, 0x10000000, 0x11100000
OK, FAIL = "TTL32_BARE_OK", "TTL32_BARE_FAIL"
MASK = 0xFFFF_FFFF
# Register convention of the guest checker, independent of the C ABI.
VALUE, EXPECT, TX, LINK, TMP, DIGIT, PTR = 24, 25, 26, 28, 29, 30, 31


def require(condition, why):
    if not condition:
        raise RuntimeError(why)


def signed(n):
    return n if n < 1 << 31 else n - (1 << 32)


def quotient(a, b):
    if not b:
        return -1
    magnitude = abs(a) // abs(b)
    return -magnitude if (a < 0) != (b < 0) else magnitude


# Reference values use unbounded arithmetic. Reduce to 32 bits only at checks.
ALU = {
    "add": (0, 0, lambda a, b: a + b),
    "sub": (0, 32, lambda a, b: a - b),
    "sll": (1, 0, lambda a, b: a << (b % 32)),
    "slt": (2, 0, lambda a, b: signed(a) < signed(b)),
    "sltu": (3, 0, lambda a, b: a < b),
    "xor": (4, 0, lambda a, b: a ^ b),
    "srl": (5, 0, lambda a, b: a >> (b % 32)),
    "sra": (5, 32, lambda a, b: signed(a) >> (b % 32)),
    "or": (6, 0, lambda a, b: a | b),
    "and": (7, 0, lambda a, b: a & b),
}
MULDIV = {
    "mul": lambda a, b: a * b,
    "mulh": lambda a, b: (signed(a) * signed(b)) >> 32,
    "mulhsu": lambda a, b: (signed(a) * b) >> 32,
    "mulhu": lambda a, b: (a * b) >> 32,
    "div": lambda a, b: quotient(signed(a), signed(b)),
    "divu": quotient,
    "rem": lambda a, b: signed(a) - signed(b) * quotient(signed(a), signed(b)),
    "remu": lambda a, b: a % b if b else a,
}
BRANCH = {
    "beq": (0, lambda a, b: a == b),
    "bne": (1, lambda a, b: a != b),
    "blt": (4, lambda a, b: signed(a) < signed(b)),
    "bge": (5, lambda a, b: signed(a) >= signed(b)),
    "bltu": (6, lambda a, b: a < b),
    "bgeu": (7, lambda a, b: a >= b),
}
AMO = {
    "amoswap": (1, lambda a, b: b),
    "amoadd": (0, lambda a, b: a + b),
    "amoxor": (4, lambda a, b: a ^ b),
    "amoor": (8, lambda a, b: a | b),
    "amoand": (12, lambda a, b: a & b),
    "amomin": (16, lambda a, b: min(signed(a), signed(b))),
    "amomax": (20, lambda a, b: max(signed(a), signed(b))),
    "amominu": (24, min),
    "amomaxu": (28, max),
}


def imm(rd, rs, offset, funct=0, opcode=0x13):
    require(-2048 <= offset < 2048, "I-immediate out of range")
    return (offset & 4095) << 20 | rs << 15 | funct << 12 | rd << 7 | opcode


def store(src, base, offset=0, funct=2):
    require(-2048 <= offset < 2048, "S-immediate out of range")
    return (offset & 0xFE0) << 20 | src << 20 | base << 15 | funct << 12 | (offset & 31) << 7 | 0x23


def branch(funct, a, b, distance):
    require(distance % 4 == 0 and -4096 <= distance < 4096, "branch out of range")
    return (
        (distance & 4096) << 19
        | (distance & 2016) << 20
        | b << 20
        | a << 15
        | funct << 12
        | (distance & 30) << 7
        | (distance & 2048) >> 4
        | 0x63
    )


def jump(rd, distance):
    require(distance % 4 == 0 and -(1 << 20) <= distance < 1 << 20, "JAL out of range")
    return (
        (distance & 0x100000) << 11
        | (distance & 0x7FE) << 20
        | (distance & 0x800) << 9
        | (distance & 0xFF000)
        | rd << 7
        | 0x6F
    )


class Program:
    def __init__(self):
        self.words = [0]  # Entry point jumps over the shared comparison routine.
        self.cases = []
        self.atomic_count = 0
        self.split_count = 0
        self.rng = random.Random(SEED)
        self.final = [0, SYSCON, 0x5555] + [self.random() for _ in range(29)]
        self.checker = self.pc
        self.check_routine()
        self.words[0] = jump(0, self.pc - BASE)

    @property
    def pc(self):
        return BASE + len(self.words) * 4

    def random(self):
        return self.rng.getrandbits(32)

    def emit(self, *words):
        self.words.extend(words)

    def li(self, reg, n):
        # Always emit both words, including ADDI when the low 12 bits are zero.
        low = ((n + 2048) & 4095) - 2048
        self.emit(((n - low) & MASK) | reg << 7 | 0x37, imm(reg, reg, low))

    def uart(self, text):
        for ch in text:
            self.emit(imm(TMP, 0, ord(ch)), store(TMP, TX, 0, 0))

    def check_routine(self):
        # Send the actual value, before comparing. No stores to scratch RAM.
        for shift in range(28, -1, -4):
            self.emit(
                imm(DIGIT, VALUE, shift, 5),
                imm(DIGIT, DIGIT, 15, 7),
                imm(TMP, DIGIT, 10, 3),
                branch(1, TMP, 0, 8),
                imm(DIGIT, DIGIT, 39),
                imm(DIGIT, DIGIT, 48),
                store(DIGIT, TX, 0, 0),
            )
        self.uart("\n")
        self.emit(branch(1, VALUE, EXPECT, 8), imm(0, LINK, 0, opcode=0x67))
        self.uart(FAIL + "\n")
        self.li(1, SYSCON)
        self.li(2, 0x7777)
        self.emit(store(2, 1))

    def check(self, label, expected, src=3, args=()):
        self.emit(imm(VALUE, src, 0))
        self.li(EXPECT, expected)
        # Save the index of ADDI for the deliberate bad-reference test.
        self.cases.append((len(self.words) - 1, label, expected & MASK, args))
        self.emit(jump(LINK, self.checker - self.pc))

    def registers(self):
        # Snapshot every register before the checking convention overwrites any.
        initial = [0] + [self.random() for _ in range(30)] + [DATA]
        for r in range(31, -1, -1):
            self.li(r, initial[r] if r else MASK)
        for r in range(32):
            self.emit(store(r, PTR, 128 + 4 * r))
        self.li(TX, UART)
        for r, n in enumerate(initial):
            self.emit(imm(3, PTR, 128 + 4 * r, 2, 3))
            self.check("register", n, args=(r,))

    def arithmetic(self, a, b):
        self.li(1, a)
        self.li(2, b)
        for name, (funct, variant, reference) in ALU.items():
            self.emit(variant << 25 | 2 << 20 | 1 << 15 | funct << 12 | 3 << 7 | 0x33)
            self.check(name, reference(a, b), args=(a, b))
            if name == "sub":
                continue
            rhs = ((b + 2048) % 4096) - 2048
            if name in ("sll", "sra", "srl"):
                rhs = b % 32
            self.emit(imm(3, 1, rhs + (variant << 5), funct))
            mnemonic = "sltiu" if name == "sltu" else name + "i"
            self.check(mnemonic, reference(a, rhs & MASK), args=(a, rhs & MASK))
        for funct, (name, reference) in enumerate(MULDIV.items()):
            self.emit(1 << 25 | 2 << 20 | 1 << 15 | funct << 12 | 3 << 7 | 0x33)
            self.check(name, reference(a, b), args=(a, b))
        for name, (funct, condition) in BRANCH.items():
            taken = condition(a, b)
            self.emit(imm(3, 0, 1), branch(funct, 1, 2, 8), imm(3, 0, 0))
            self.check(name + (".taken" if taken else ".fallthrough"), int(taken), args=(a, b))

    def control(self):
        # Backward branch, direct link, and indirect link with an odd target.
        self.li(1, 33)
        self.emit(imm(3, 0, 0), imm(3, 3, 1), branch(4, 3, 1, -4))
        self.check("backward", 33)
        pc = self.pc
        self.emit(jump(3, 8), imm(3, 0, -1))
        self.check("jal", pc + 4)
        pc = self.pc
        self.emit(1 << 7 | 0x17, imm(3, 1, 13, opcode=0x67), imm(3, 0, -1))
        self.check("jalr", pc + 8)
        self.check("auipc", pc, src=1)

    def memory(self):
        for funct, size in enumerate([1, 2, 4]):
            for offset in range(4):
                for n in (0, MASK, *[self.random() for _ in range(6)]):
                    before = [self.random(), self.random()]
                    buf = bytearray()
                    for i, seed in enumerate(before):
                        self.li(1, seed)
                        self.emit(store(1, PTR, i * 4))
                        buf.extend(seed.to_bytes(4, "little"))
                    self.li(2, n)
                    self.emit(store(2, PTR, offset, funct))
                    buf[offset : offset + size] = n.to_bytes(4, "little")[:size]
                    args = (offset, n, *before)
                    key = ("sb", "sh", "sw")[funct]
                    for i in range(2):
                        self.emit(imm(3, PTR, 4 * i, 2, 3))
                        self.check(
                            key + (".lo" if i == 0 else ".hi"),
                            int.from_bytes(buf[4 * i : 4 * i + 4], "little"),
                            args=args,
                        )
                    for unsigned in [False, True] if size < 4 else [False]:
                        self.emit(imm(3, PTR, offset, funct + 4 * unsigned, 3))
                        name = ("lb", "lh", "lw")[funct] + ("u" if unsigned else "")
                        self.check(
                            name,
                            int.from_bytes(
                                buf[offset : offset + size], "little", signed=not unsigned
                            ),
                            args=args,
                        )
                    if offset + size > 4:
                        self.split_count += 3 if size == 2 else 2

    def atomic(self, code, rd, src, ordering):
        self.emit(code << 27 | ordering << 25 | src << 20 | PTR << 15 | 2 << 12 | rd << 7 | 0x2F)
        self.atomic_count += 1

    def atomics(self, a, b, ordering):
        self.li(1, a)
        self.li(2, b)
        args = (a, b, ordering)
        for name, (code, reference) in AMO.items():
            self.emit(store(1, PTR))
            self.atomic(code, 3, 2, ordering)
            self.emit(imm(4, PTR, 0, 2, 3))
            self.check(name + ".old", a, src=3, args=args)
            self.check(name + ".new", reference(a, b), src=4, args=args)
        self.emit(store(1, PTR))
        self.atomic(2, 3, 0, ordering)  # LR.W
        self.atomic(3, 4, 2, ordering)  # SC.W succeeds.
        self.atomic(3, 5, 1, ordering)  # First SC consumed the reservation.
        self.emit(imm(6, PTR, 0, 2, 3))
        self.check("lr", a, src=3, args=args)
        self.check("sc.success", 0, src=4, args=args)
        self.check("sc.no-reservation", 1, src=5, args=args)
        self.check("sc.memory", b, src=6, args=args)
        self.atomic(2, 3, 0, ordering)
        self.emit(store(1, PTR))
        self.atomic(3, 4, 2, ordering)  # Local store invalidates the reservation.
        self.emit(imm(5, PTR, 0, 2, 3))
        self.check("sc.after-store", 1, src=4, args=args)
        self.check("sc.preserved", a, src=5, args=args)

    def build(self):
        self.registers()
        self.control()
        edge = (0, 1, 2, 31, 32, 0x7FF, 0x800, 0x7FFFFFFF, 0x80000000, 0x80000001, 0xFFFFFFFE, MASK)
        pairs = [(a, b) for a in edge for b in edge]
        pairs.extend((self.random(), self.random()) for _ in range(96))
        for a, b in pairs:
            self.arithmetic(a, b)
        self.memory()
        for i, (a, b) in enumerate(pairs):
            self.atomics(a, b, i % 4)
        self.uart(OK + "\n")
        for r, n in enumerate(self.final):
            self.li(r, n if r else MASK)
        self.emit(store(2, 1))
        require(self.pc < DATA, "program overlaps scratch RAM")
        return b"".join(word.to_bytes(4, "little") for word in self.words)


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def project(folder, binary):
    # Rebase every pinned file, including future wiring inputs, without altering hashes.
    def rebase(node):
        if isinstance(node, list):
            for item in node:
                rebase(item)
        elif isinstance(node, dict):
            if "file" in node:
                node["file"] = os.path.relpath(ROOT / node["file"], folder)
            for item in node.values():
                rebase(item)

    request = json.loads((ROOT / "smoke.json").read_text())
    require("wiring" in request, "pin-netlist project required")
    request.pop("dtb", None)
    rebase(request)
    image = folder / "stress.bin"
    image.write_bytes(binary)
    request.update(
        image={"file": image.name, "sha256": hashlib.sha256(binary).hexdigest()},
        console=[],
        expect=[OK],
        trace_beats=96,
        max_steps=2_000_000,
    )
    save(folder / "bare.json", request)
    return request


def run(folder):
    proc = subprocess.run([CLI, "rv32", folder / "bare.json"], capture_output=True, timeout=180)
    require(proc.stdout, proc.stderr.decode(errors="replace"))
    return proc.returncode, json.loads(proc.stdout)


def negative_control(program, binary):
    # Alter exactly one immediate bit, recompute the input digest, require guest failure.
    damaged = bytearray(binary)
    index = program.cases[0][0]
    damaged[index * 4 + 2] ^= 0x10
    with tempfile.TemporaryDirectory(dir=OUT) as scratch:
        project(Path(scratch), damaged)
        rc, result = run(Path(scratch))
    require(
        rc != 0
        and not result["passed"]
        and result["halt"] == "reboot"
        and result["uart"] == "00000000\n" + FAIL + "\n"
        and result["traps"] == 0,
        "corrupt reference was not rejected by guest",
    )
    return {
        "mutated_pc": hex(BASE + index * 4),
        "changed_bit": 20,
        "exit": rc,
        "uart": result["uart"],
        "halt": result["halt"],
        "detected": True,
    }


def main():
    OUT.mkdir(exist_ok=True, parents=True)
    # A failed invocation must never leave a stale success report behind.
    save(OUT / "report.json", {"passed": False, "status": "incomplete"})
    program = Program()
    binary = program.build()
    request = project(OUT, binary)
    rc, result = run(OUT)
    save(OUT / "result.json", result)
    lines = result["uart"].splitlines()
    counts = collections.Counter()
    with (OUT / "vectors.tsv").open("w") as table:
        print("id", "call_pc", "op", "expected", "actual", "inputs", sep="\t", file=table)
        for i, (index, name, expected, args) in enumerate(program.cases):
            received = lines[i] if i < len(lines) else "<missing>"
            wanted = f"{expected:08x}"
            pc = BASE + 4 * (index + 1)
            print(
                i,
                f"{pc:08x}",
                name,
                wanted,
                received,
                ",".join(f"{n:08x}" for n in args),
                sep="\t",
                file=table,
            )
            require(
                received == wanted, f"case {i} {name} at {pc:#x}: {received!r}, expected {wanted}"
            )
            counts[name] += 1
    require(lines[len(program.cases) :] == [OK], "unexpected final UART data")
    require(
        rc == 0 and result["passed"] and result["halt"] == "poweroff" and result["power"] == 0x5555,
        "guest did not power off cleanly",
    )
    require(result["registers"] == program.final, "post-run register snapshot mismatch")
    require(
        result["steps"] == result["retired"]
        and not result["traps"]
        and not result["cpu"]["illegal"],
        "unexpected trap or non-retired instruction",
    )
    require(
        result["cpu"]["mul_div"] == sum(counts[op] for op in MULDIV)
        and result["cpu"]["atomics"] == program.atomic_count,
        "operation count mismatch",
    )
    bus = result["bus"]
    require(
        not bus["driver_faults"] and not bus["unmapped"] and bus["split"] == program.split_count,
        "bus traffic mismatch",
    )
    require(result["profile"]["alu"] == "pin-netlist", "pin ALU was not used")
    for key, digest in (("image", "image_sha256"), ("library", "logic_sha256")):
        require(result["inputs"][digest] == request[key]["sha256"], f"unverified input: {key}")
    for key, item in request["wiring"].items():
        if isinstance(item, dict) and "sha256" in item:
            require(
                result["wiring"].get(key + "_sha256") == item["sha256"], f"unverified wiring: {key}"
            )
    bad = negative_control(program, binary)
    report = {
        "passed": True,
        "seed": hex(SEED),
        "checks": len(program.cases),
        "register_snapshot": "all 32 registers match",
        "negative_control": bad,
        "halt": result["halt"],
        "uart_final_line": lines[-1],
        "uart_sha256": result["uart_sha256"],
        "retired": result["retired"],
        "traps": result["traps"],
        "atomics": program.atomic_count,
        "mul_div": result["cpu"]["mul_div"],
        "inputs": result["inputs"],
        "wiring": result["wiring"],
        "bus": bus,
        "checks_by_operation": dict(sorted(counts.items())),
    }
    save(OUT / "report.json", report)
    print(
        f"{OK}: {len(program.cases)} checks, {result['retired']} retired, "
        f"{program.atomic_count} atomics, {program.split_count} split transfers, "
        "corrupt reference rejected"
    )


if __name__ == "__main__":
    main()
