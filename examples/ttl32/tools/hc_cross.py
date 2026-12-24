"""Optional independent RV32 regression. Clock each board before running the CLI."""

import argparse
import hashlib
import random
import tempfile
from pathlib import Path

import bare
import hc_bench
import hc_cpu
from check74 import check

R = random.Random(0xD8C25)


def r(dst, a, b, f=0, top=0):
    return top << 25 | b << 20 | a << 15 | f << 12 | dst << 7 | 0x33


def i(dst, a, val, f=0, code=0x13):
    return (val & 4095) << 20 | a << 15 | f << 12 | dst << 7 | code


def s(data, base=31, off=0, f=2):
    return ((off >> 5) & 127) << 25 | data << 20 | base << 15 | f << 12 | (off & 31) << 7 | 0x23


def br(a, b, f, delta):
    d = delta & 8191
    return (
        (d >> 12) << 31
        | ((d >> 5) & 63) << 25
        | b << 20
        | a << 15
        | f << 12
        | ((d >> 1) & 15) << 8
        | ((d >> 11) & 1) << 7
        | 0x63
    )


def jal(dst, delta):
    d = delta & 0x1FFFFF
    return (
        (d >> 20) << 31
        | ((d >> 1) & 1023) << 21
        | ((d >> 11) & 1) << 20
        | ((d >> 12) & 255) << 12
        | dst << 7
        | 0x6F
    )


def auipc(rd, hi=0):
    return (hi & 0xFFFFF) << 12 | rd << 7 | 0x17


def csr(rd, num, src=0, f=2):
    return i(rd, src, num, f, 0x73)


def li(reg, x):
    return [((x + 2048) & 0xFFFFF000) | reg << 7 | 0x37, i(reg, reg, x)]


prefix = li(31, 0x80001000) + [i(11, 0, 0)]
suffix = li(30, 0x11100000) + li(29, 0x5555) + [s(29, 30)]


def ops():
    pairs = [(0x80000000, -1), (-1, 0), (1, 31), (0x7FFFFFFF, 32), (0x80000000, 0x80000000)] + [
        (R.getrandbits(32), R.getrandbits(32)) for _ in range(3)
    ]
    p = []
    for a, b in pairs:
        p += li(1, a) + li(2, b)
        for f, top in [(f, 0) for f in range(8)] + [(0, 32), (5, 32)] + [(f, 1) for f in range(8)]:
            dst = R.randrange(3, 30)
            p += [r(dst, 1, 2, f, top), s(dst)]
    return p


def immediates():
    p = []
    for a in [0, 1, -1, 0x7FFFFFFF, 0x80000000, R.getrandbits(32)]:
        p += li(1, a)
        for val in [-2048, -1, 31, 2047]:
            for f in (0, 2, 3, 4, 6, 7):
                p += [i(2, 1, val, f), s(2)]
        for shift in (0, 1, 17, 31):
            for f, variant in ((1, 0), (5, 0), (5, 0x400)):
                p += [i(2, 1, shift | variant, f), s(2)]
        p += [auipc(2, R.getrandbits(20)), s(2)]
    return p


def branches():
    p = []
    for a, b in ((0, 0), (-1, 1), (0x80000000, 0x7FFFFFFF), (0x7FFFFFFF, -1)):
        p += li(1, a) + li(2, b)
        for f in (0, 1, 4, 5, 6, 7):
            p += [br(1, 2, f, 8), i(3, 3, 1), s(3)]
    p += [i(1, 0, 5), i(1, 1, -1), br(1, 0, 1, -4), s(1)]
    p += [jal(5, 8), i(3, 3, 1), s(5)]
    p += [auipc(6), i(6, 6, 13, 0, 0x67), i(3, 3, 1), s(6)]
    p += [jal(5, 12), i(4, 4, 1), jal(0, 12), s(5), i(0, 5, 0, 0, 0x67)]
    p += [br(0, 0, 1, 2), i(3, 3, 1), s(3)]
    return p


def csrops():
    p = [csr(0, 0x300, 0, 5), csr(0, 0x306, 0, 5)]
    for address in (0x340, 0x341, 0x342, 0x343, 0x304, 0x300):
        for f in (1, 2, 3, 5, 6, 7):
            val = R.getrandbits(32)
            if address == 0x300:
                val = val & ~0x1800 | 0x1800
            p += li(2, val) + [csr(2, address, 2 if f < 4 else 31, f), s(2), csr(3, address), s(3)]
    p += [csr(7, 0xF14), s(7), csr(7, 0x344), s(7)]
    return p


def traps():
    handler = [
        csr(6, 0x342),
        s(6),
        csr(6, 0x343),
        s(6),
        csr(6, 0x300),
        s(6),
        csr(6, 0x341),
        s(6),
        i(6, 6, 4),
        csr(0, 0x341, 6, 1),
        0x30200073,
    ]
    p = (
        li(1, 0x80000000 + 4 * (len(prefix) + 4))
        + [csr(0, 0x305, 1, 1), jal(0, 4 + len(handler) * 4)]
        + handler
    )
    p += [
        0x73,
        0x100073,
        0xFFFFFFFF,
        0,
        csr(3, 0xF14, 2, 1),
        i(5, 0, 8, 2, 3),
        s(1, 0, 32),
        jal(4, 2),
        br(0, 0, 0, 2),
    ]
    p += [
        csr(0, 0x300, 0, 5),
        auipc(7),
        i(7, 7, 16),
        csr(0, 0x341, 7, 1),
        0x30200073,
        0x73,
        csr(4, 0x300),
        0x30200073,
        0x10500073,
    ]
    return p


def memory():
    p = []
    for offset in range(0, 16, 4):
        p += li(2, R.getrandbits(32)) + [s(2, 31, offset)]
    for f in (0, 1, 2, 4, 5):
        for off in range(8):
            p += [i(3, 31, off, f, 3), s(3, 31, 12)]
    return p


def amo():
    def atomic(op, rd, addr, src, aqrl):
        return (op << 27) | (aqrl << 25) | (src << 20) | (addr << 15) | (2 << 12) | (rd << 7) | 0x2F

    p = []
    for a, b in [
        (0x80000000, -1),
        (0x7FFFFFFF, -1),
        (1, 2),
        (R.getrandbits(32), R.getrandbits(32)),
    ]:
        p += li(1, a) + li(2, b)
        for op in (0, 1, 4, 8, 12, 16, 20, 24, 28):
            p += [
                s(1),
                atomic(op, 3, 31, 2, R.randrange(4)),
                s(3, 31, 8),
                i(4, 31, 0, 2, 3),
                s(4, 31, 12),
            ]
        p += [
            atomic(2, 3, 31, 0, 3),
            atomic(3, 4, 31, 2, 3),
            atomic(3, 5, 31, 2, 3),
            s(3, 31, 4),
            s(4, 31, 8),
            s(5, 31, 12),
        ]
    return p


def mixed():
    p = []
    for reg in range(1, 31):
        p += li(reg, R.getrandbits(32))
    for j in range(170):
        dst = R.randrange(31)
        a = R.choice([dst, R.randrange(31)])
        b = R.choice([dst, R.randrange(31)])
        f = R.randrange(8)
        op = R.choice(["I", "M", "R", "R", "I", "M", "U"])
        if op == "I":
            p += [
                i(
                    dst,
                    a,
                    R.randrange(32) + (0x400 if f == 5 else 0)
                    if f in (1, 5)
                    else R.randrange(4096),
                    f,
                )
            ]
        if op == "R":
            p += [r(dst, a, b, f, 32 if f in (0, 5) else 0)]
        if op == "M":
            p += [r(dst, a, b, f, 1)]
        if op == "U":
            p += [auipc(dst, R.getrandbits(20))]
        p += [s(dst)]
    return p


def diff_mpp():
    return li(1, 1 << 11) + [csr(0, 0x300, 1, 1), csr(2, 0x300), s(2)]


def compare(case, *, overlap=False, pipeline=False):
    words = prefix + case() + suffix
    image = b"".join(x.to_bytes(4, "little") for x in words)
    measured = hc_bench.run(
        hc_cpu.build(image, fast=overlap or pipeline, overlap=overlap, pipeline=pipeline),
        limit=45000,
    )
    check(measured["halt"] == "poweroff", f"{case.__name__}: unexpected stop")
    # Reference outputs are never visible to the gate evaluator.
    with tempfile.TemporaryDirectory(prefix="ttl32-cross-") as folder:
        path = Path(folder).resolve()
        request = bare.project(path, image)
        request.update(expect=[], trace_beats=4096, max_steps=len(words) * 3 + 256)
        bare.save(path / "bare.json", request)
        rc, ref = bare.run(path)
    check(ref["bus"]["driver_faults"] == 0, "CLI bus contention")
    if case is traps:
        # This negative control intentionally issues one unmapped read and
        # one unmapped write. The CLI must reject the run even after recovery.
        check(
            rc == 1 and not ref["passed"] and ref["bus"]["unmapped"] == 2 and ref["traps"] == 13,
            "missing expected CLI access failures",
        )
        check(
            any(t["cause"] == 5 and t["tval"] == 8 for t in measured["traps"]),
            "missing hardware load access fault",
        )
    else:
        check(rc == 0 and ref["passed"], "CLI reference failed")
    for prop in ("halt", "pc", "retired", "registers", "uart"):
        check(measured[prop] == ref[prop], f"{case.__name__}: {prop} mismatch")
    check(len(measured["traps"]) == ref["traps"], "exception count")
    check(ref["bus"]["beats"] == len(ref["trace"]), "truncated reference")
    expected = ref["trace"]
    rejected = []
    if case is traps:
        # The CLI logs an unmapped write attempt. No chip enables a lane for
        # it on this board. Require the access fault and compare every *valid*
        # transfer including its instruction number.
        rejected = [t for t in expected if t["address"] == 32 and t["write"]]
        check(len(rejected) == 1, "expected a single rejected write to 32")
        check(
            any(t["cause"] == 7 and t["tval"] == 32 for t in measured["traps"]),
            "missing hardware store access fault",
        )
        expected = [t for t in expected if t not in rejected]
    check(len(measured["trace"]) == len(expected), f"{case.__name__}: transfer count")
    for i, (actual, exp) in enumerate(zip(measured["trace"], expected), 1):
        check(actual == dict(exp, number=i), f"{case.__name__}: transfer {i} differs")
    return {
        "case": case.__name__,
        "image_sha256": hashlib.sha256(image).hexdigest(),
        "retired": measured["retired"],
        "clocks": measured["clocks"],
        "traps": ref["traps"],
        "unmapped": ref["bus"]["unmapped"],
        "cli_exit": rc,
        "valid_beats": len(expected),
        "rejected_cli_writes": rejected,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cpu = parser.add_mutually_exclusive_group()
    cpu.add_argument("--pipeline", action="store_true", help="check the dual-read AC/ACT board")
    cpu.add_argument("--overlap", action="store_true", help="check the AC/ACT overlapped board")
    args = parser.parse_args()
    rows = []
    for case in (ops, immediates, branches, csrops, traps, memory, amo, mixed, diff_mpp):
        row = compare(case, overlap=args.overlap, pipeline=args.pipeline)
        rows.append(row)
        print(
            f"{case.__name__}  {row['retired']} retired, {row['valid_beats']} valid transfers",
            flush=True,
        )
    out = (
        bare.ROOT
        / "results"
        / ("ac-pipeline" if args.pipeline else "ac-overlap" if args.overlap else "hc")
    )
    out.mkdir(parents=True, exist_ok=True)
    bare.save(out / "cross.json", rows)


if __name__ == "__main__":
    main()
