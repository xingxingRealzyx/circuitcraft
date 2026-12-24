"""5 V parallel NOR boot path and a 32 bank x 4 lane SRAM backplane.

Only the NOR chips get programming data. The SRAMs have no load or seed
port. Their contents change through the same DQ and /WE pins at boot and
during instruction execution.
"""

import base64
import hashlib
import json

from hc_storage import STORAGE
from pins74 import G, V, digest

CAPACITY = 1 << 26
FLASH = 1 << 22
DTB_SLOT = 1 << 14
DTB = 0x80000000 + CAPACITY - DTB_SLOT


def _pulled(c, name):
    lines = c.bus(name)
    ps = c.netlist["passives"]
    n = sum(1 for p in ps if p["ref"].startswith("R"))
    for i, wire in enumerate(lines, n + 1):
        ps.append(
            dict(
                c.catalog["passives"]["10k"],
                ref=f"R{i}",
                model="10k",
                section="weak_low",
                pins={"1": wire, "2": G},
            )
        )
    return lines


def _buffer(c, model, src, dest, en):
    for n in range(0, 32, 8):
        c.chip(
            model,
            {
                "DIR": V,
                "/OE": c.not_(en),
                **{f"A{i + 1}": src[n + i] for i in range(8)},
                **{f"B{i + 1}": dest[n + i] for i in range(8)},
            },
        )


def _ic(c, model, address, dq, ce, oe, we):
    c.chip(
        model,
        {
            **dict(zip(c.bus("A", 19), address)),
            **dict(zip(c.bus("DQ", 8), dq)),
            "/CE": c.not_(ce),
            "/OE": c.not_(oe),
            "/WE": c.not_(we),
        },
    )
    return c.netlist["chips"][-1]["ref"]


def _write_strobes(c, mem, pulse, pipeline):
    """Positive lane strobes. The final /WE inversion is wired by _ic."""
    And, Or = c.and_, c.or_
    # Deassert /WE directly on external reset, before resetting the
    # address counter can propagate through the address distribution tree.
    if pipeline:
        # W*_SET holds the original address, beat and byte mask for a
        # complete cycle. Register each permitted lane at the entering
        # rise, then gate only the subsequent low write phase. Neither
        # reads nor a failed store can assert a CPU write pulse.
        write_phase = pulse("W0", "W1")
        strobes = [
            And(write_phase, c.dff(f"SRAM_WRITE_ARMED_{i}", And(mem["ram_target"], bit), "CLK"))
            for i, bit in enumerate(mem["lanes"])
        ]
        return [And("RESET_N", Or(pulse("DMA_WRITE"), strobe)) for strobe in strobes]
    return [
        And("RESET_N", Or(pulse("DMA_WRITE"), And(mem["ram_write"], bit))) for bit in mem["lanes"]
    ]


def connect(c, image, dtb, mem, write, controls, scrub, *, fetch=None, pipeline=False):
    if not 0 < len(image) <= FLASH - DTB_SLOT or not 0 < len(dtb) <= DTB_SLOT:
        raise ValueError("kernel or device tree exceeds physical NOR partition")
    c.parts.update(json.loads(STORAGE.read_bytes())["models"])
    c.netlist.update(
        storage_sha256=digest(STORAGE),
        flash={},
        scrub=scrub,
        dtb_sha256=hashlib.sha256(dtb).hexdigest(),
        dtb_bytes=len(dtb),
    )
    _state, active, pulse, chain, fork = controls
    And, Or, inv = c.and_, c.or_, c.not_
    c.section = "loader"
    # 24-bit word counter, stable throughout the write and hold periods.
    # The compact electrical test variant jumps across unused addresses.
    q = c.bus("DMA_COUNT_", 24)
    increment, _ = c.add(q, c.const(1, 24))
    if scrub:
        last = And(*q)
    else:
        increment = c.mux(
            c.eq(q, (len(image) - 1) // 4), increment, c.const((CAPACITY - DTB_SLOT) // 4, 24)
        )
        last = c.eq(q, ((CAPACITY - DTB_SLOT) + len(dtb) - 1) // 4)
    for name, d in zip(q, increment):
        c.dff(name, d, pulse("DMA_COUNT"))
    chain("DMA_WRITE", "DMA_HOLD")
    fork("DMA_HOLD", last, "ARG_ADDR", "DMA_COUNT")
    chain("DMA_COUNT", "DMA_WRITE")
    chain("ARG_ADDR", "ARG_WRITE", "ARG_OFF", "IDLE")
    dma = active("DMA_WRITE", "DMA_HOLD", "DMA_COUNT")
    program = active("DMA_WRITE", "DMA_HOLD")
    # The last 16 KiB NOR page maps exclusively to the high DTB address.
    # Every other word outside the kernel partition is driven to zero.
    use_flash = Or(And(c.eq(q[20:], 0), inv(And(*q[12:20]))), And(*q[12:]))
    content = image.ljust(FLASH - DTB_SLOT, b"\0") + dtb.ljust(DTB_SLOT, b"\0")
    c.section = "boot_flash"
    fq = _pulled(c, "FLASH_DQ_")
    for bank in range(2):
        en = And(program, use_flash, c.eq(q[19:20], bank))
        for lane in range(4):
            ref = _ic(c, "FLASH512K", q[:19], fq[8 * lane : 8 * lane + 8], en, V, G)
            offset = bank * (1 << 21)
            raw = content[offset + lane : offset + (1 << 21) : 4]
            c.netlist["flash"][ref] = base64.b64encode(raw).decode("ascii")
    flash_data = c.bus("FLASH_TTL_")
    _buffer(c, "74HCT245", fq, flash_data, V)
    zeros = c.const(0)
    src = c.mux(dma, c.bus("DB"), c.mux(use_flash, zeros, flash_data))
    # Hold write data on both sides of /WE. Do not gate the transceivers
    # with the narrow strobe. Each group has an isolated local DQ bus.
    address = c.mux(dma, mem["address"][2:26], q)
    row = [c.drive(f"SRAM_A{i}", x) for i, x in enumerate(address[:19])]
    # Only enable memory outputs after address setup. Release on entry to
    # the hold state, a full CLK before the bank/address can change.
    read_phase = (
        active("FETCH_DATA", "R0", "R1") if fetch is None else Or(fetch, active("R0", "R1"))
    )
    rd = And(mem["ram_read"], read_phase)
    send = Or(program, And(write, mem["ram"]))
    access = Or(rd, send)
    enables = _write_strobes(c, mem, pulse, pipeline)
    c.section = "sram"
    output = _pulled(c, "DRAM_Q")
    for group in range(4):
        local = _pulled(c, f"SRAM_{group}_DQ_")
        select = c.eq(address[22:], group)
        _buffer(c, "74HC245", src, local, And(send, select))
        _buffer(c, "74HCT245", local, output, And(rd, select))
        for page in range(8):
            ce = And(access, select, c.eq(address[19:22], page))
            for lane in range(4):
                _ic(c, "SRAM512K", row, local[lane * 8 : lane * 8 + 8], ce, rd, enables[lane])
    for name in row:
        c.distribute(name)
    c.distribute(inv(rd))
