"""Exercise the parallel NOR loader and SRAM banks through board pins only."""

import base64
import copy
import struct
import unittest

from check74 import Simulator, pins, word
from hc_audit import audit
from hc_bench import run
from hc_cpu import build
from test_hc_cpu import OFF, binary, imm, store

BASE = 0x80000000
DTB_ADDRESS = 0x83FFC000

# A flattened tree with a reserve-map terminator and an empty root node.
# The program examines the first word, the length byte and the final token.
TREE = (
    struct.pack(">10I", 0xD00DFEED, 72, 56, 72, 40, 17, 16, 0, 0, 16)
    + bytes(16)
    + struct.pack(">4I", 1, 0, 2, 9)
)


def lui(rd, address):
    return address | (rd << 7) | 0x37


def lw(rd, base, disp=0):
    return imm(rd, disp, base, 3, 2)


BOOT = [
    lw(12, 11),
    lw(13, 11, len(TREE) - 4),
    imm(14, 7, 11, 3, 4),  # LBU of big-endian totalsize low byte
    imm(15, 0, 10),
    lw(16, 11, 1),  # Unaligned load spanning two NOR-to-SRAM copies.
] + OFF


class Backplane(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = build(binary(BOOT), rx=True, dtb=TREE, scrub=False)

    def execute(self, board):
        audit(board)
        result = run(board)
        self.assertEqual(result["halt"], "poweroff", result["traps"])
        self.assertFalse(result["traps"])
        return result

    def test_boot_handoff(self):
        self.assertEqual(set(self.board["ports"]["inputs"]), {"CLK", "RESET_N", "RX"})
        self.assertFalse(self.board["ports"]["inout"])
        self.assertEqual(len(self.board["flash"]), 8)
        result = self.execute(self.board)
        count = len(BOOT) + len(TREE) // 4
        self.assertEqual(result["states"]["S_DMA_WRITE"], count)
        self.assertEqual(result["states"]["S_DMA_HOLD"], count)
        self.assertEqual(result["states"]["S_DMA_COUNT"], count - 1)
        self.assertEqual(result["states"]["S_ARG_WRITE"], 1)
        self.assertEqual(result["clock_edges"]["X11_CLK"], 2)
        self.assertEqual(result["retired"], len(BOOT))
        self.assertEqual(
            result["registers"][10:17],
            [0, DTB_ADDRESS, 0xEDFE0DD0, 0x09000000, len(TREE), 0, 0x00EDFE0D],
        )
        fetches = [b for b in result["trace"] if b["fetch"]]
        self.assertEqual([b["address"] for b in fetches], [BASE + i * 4 for i in range(len(BOOT))])
        self.assertEqual([b["data"] for b in fetches], BOOT)

    def test_all_sram_banks(self):
        # Fill before reading, so aliases between page or group selects fail.
        # Keep the row identical across all 32 banks, then toggle high row bits.
        addresses = [BASE + (i << 21) + 0x1000 for i in range(32)]
        addresses.extend(BASE + (1 << i) for i in range(13, 21))
        code = []
        for addr in addresses:
            code.extend([lui(1, addr), store(1)])
        for addr in addresses:
            code.extend([lui(1, addr), lw(2, 1)])
        result = self.execute(build(binary(code + OFF), rx=True, dtb=TREE, scrub=False))
        reads = [b for b in result["trace"] if not b["write"] and not b["fetch"]]
        self.assertEqual([b["address"] for b in reads], addresses)
        self.assertEqual([b["data"] for b in reads], addresses)
        self.assertEqual(result["registers"][2], addresses[-1])

    def test_split_across_groups(self):
        # Cross from bank 15 to 16. Unselected bytes must survive on both
        # local DQ buses, including the most significant byte of the high word.
        code = [
            lui(1, 0x82000000),
            lui(2, 0x5F321000),
            imm(2, 0x5A3, 2),
            store(2, disp=-4),
            store(2),
            lw(3, 11),
            store(3, disp=-1),
            lw(4, 1, -1),
            lw(5, 1, -4),
            lw(6, 1),
        ]
        result = self.execute(build(binary(code + OFF), rx=True, dtb=TREE, scrub=False))
        self.assertEqual(result["registers"][4:7], [0xEDFE0DD0, 0xD03215A3, 0x5FEDFE0D])
        self.assertEqual(result["bus"]["split"], 2)

    def test_execute_written_sram(self):
        # Write ADDI x9,x0,74 and JALR x0,x5 to the last bank, then call it.
        code = [
            lui(1, 0x83E00000),
            lui(2, 0x04A00000),
            imm(2, 0x493, 2),
            store(2),
            lui(2, 0x00028000),
            imm(2, 0x067, 2),
            store(2, disp=4),
            0x0000100F,  # FENCE.I
            imm(5, 0, 1, 0x67),
        ]
        result = self.execute(build(binary(code + OFF), rx=True, dtb=TREE, scrub=False))
        self.assertEqual(result["registers"][9], 74)
        fetches = [b["address"] for b in result["trace"] if b["fetch"]]
        self.assertEqual(fetches[len(code) : len(code) + 2], [0x83E00000, 0x83E00004])

    def test_fault_on_nor_address_pin(self):
        board = copy.deepcopy(self.board)
        # Pick the high NOR's first lane by the physical bytes at the start
        # of its last 16 KiB page, and force the adjacent word at A0.
        lane = [
            ref
            for ref, contents in board["flash"].items()
            if base64.b64decode(contents)[-4096] == 0xD0
        ]
        self.assertEqual(len(lane), 1)
        chip = next(c for c in board["chips"] if c["ref"] == lane[0])
        chip["pins"]["A0"] = "VCC"
        result = self.execute(board)
        self.assertEqual(result["registers"][12], 0xEDFE0D00)
        self.assertEqual(result["registers"][13], 0x09000000)

    def test_scrub_path_and_reset(self):
        # Exercise the full startup path just beyond the last image word.
        # Do not fast-forward the counter or inject data into SRAM.
        board = build(binary(BOOT), rx=True, dtb=TREE, scrub=True)
        sim = Simulator(board)
        sim.step(RX=1, RESET_N=1)
        for _ in range(200):
            sim.pulse("CLK")
            self.assertEqual(sim.v["S_FETCH_DATA"], 0)
            if not sim.v["S_DMA_WRITE"]:
                continue
            index = word([sim.v[n] for n in pins("DMA_COUNT_", 24)])
            if index == len(BOOT):
                break
        else:
            self.fail("did not see the first scrub word")
        self.assert_dma_write(board, sim, 0, 0)
        sim.step(RESET_N=0)
        self.assertEqual(sim.v["S_RESET"], 1)
        self.assertEqual(word([sim.v[n] for n in pins("DMA_COUNT_", 24)]), 0)

    def assert_dma_write(self, board, sim, group, data):
        # A pulled-down undriven bus must not count as a successful zero fill.
        bus = f"SRAM_{group}_DQ_"
        sim.drivers_on(bus, 15)
        self.assertEqual(sim.bus(bus), data)
        active = []
        for chip in board["chips"]:
            p = chip["pins"]
            if chip["model"] == "SRAM512K" and sim.v[p["/CE"]] == 0:
                self.assertEqual((sim.v[p["/WE"]], sim.v[p["/OE"]]), (0, 1))
                active.append(p["DQ0"])
        self.assertCountEqual(active, [bus + str(i) for i in (0, 8, 16, 24)])

    def test_scrub_boundary_decode(self):
        # Separate hardware fixtures swap PRE/CLR on selected count bits.
        # This tests the boundary equations without claiming a full sweep.
        for offset, expected in [(0x3FC000, 0), (0x3FFC000, 0xEDFE0DD0), (0x3FFFFFC, 0)]:
            board = build(binary(BOOT), rx=True, dtb=TREE, scrub=True)
            preset = {net for i, net in enumerate(pins("DMA_COUNT_", 24)) if offset & (4 << i)}
            for chip in board["chips"]:
                if chip["model"] != "74HC74":
                    continue
                p = chip["pins"]
                for half in ("1", "2"):
                    if p[half + "Q"] in preset:
                        pre, clr = f"/{half}PRE", f"/{half}CLR"
                        p[pre], p[clr] = p[clr], p[pre]
            sim = Simulator(board)
            sim.step(RX=1, RESET_N=1)
            for _ in range(120):
                sim.pulse("CLK")
                if sim.v["S_DMA_WRITE"]:
                    break
            self.assertEqual(sim.v["S_DMA_WRITE"], 1)
            self.assertEqual(word([sim.v[n] for n in pins("DMA_COUNT_", 24)]), offset // 4)
            self.assert_dma_write(board, sim, offset >> 24, expected)
            sim.pulse("CLK")
            self.assertEqual(sim.v["S_DMA_HOLD"], 1)
            sim.pulse("CLK")
            self.assertEqual(sim.v["S_ARG_ADDR" if offset == 0x3FFFFFC else "S_DMA_COUNT"], 1)

    def test_partition_bounds(self):
        for image, tree in (
            (b"", TREE),
            (b"x", b""),
            (b"x", bytes(16385)),
            (bytes(0x3FC001), TREE),
        ):
            with self.assertRaises(ValueError):
                build(image, rx=True, dtb=tree, scrub=False)


if __name__ == "__main__":
    unittest.main()
