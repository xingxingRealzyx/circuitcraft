"""Optional 32-bit expansion registers and physical 1x6 backplane headers."""

from check74 import check
from hc_net import G, V

BASE = 0x12000000
GPIO = [f"GPIO{i}" for i in range(32)]
INPUTS = ["SPI_MISO", "I2C_SCL_IN", "I2C_SDA_IN", "PS2_CLK", "PS2_DATA"]
OPEN_DRAIN = ["I2C_SCL_OD", "I2C_SDA_OD"]
VIDEO = [f"VGA_P{i}" for i in range(16)] + ["VGA_WR", "VGA_EN"]
OUTPUTS = ["SPI_MOSI", "SPI_SCK", "SD_CS_N", *OPEN_DRAIN, *VIDEO]
# Register numbers (not byte offsets). A bad direction also raises an access fault.
SLOTS = {
    "gpio": ((0, 1, 2), (1, 2)),
    "spi": ((0, 1, 2), (0, 2)),
    "i2c": ((0, 1), (0,)),
    "ps2": ((0, 1), (2,)),
    "vga": ((0, 2), (0, 1, 2)),
}


def headers():
    from hc_audit import header

    groups = [GPIO[i : i + 4] for i in range(0, 32, 4)]
    groups.extend(
        [
            ["SD_CS_N", "SPI_SCK", "SPI_MOSI", "SPI_MISO"],
            ["I2C_SCL_OD", "I2C_SCL_IN", "I2C_SDA_OD", "I2C_SDA_IN"],
            ["PS2_CLK", "PS2_DATA", G, G],
        ]
    )
    groups.extend([VIDEO[i : i + 4] for i in range(0, 16, 4)])
    groups.append(["VGA_WR", "VGA_EN", G, G])
    return [
        dict(
            header(),
            ref=f"J{j}",
            section="expansion",
            pins={str(i + 1): name for i, name in enumerate([V, G, *names])},
        )
        for j, names in enumerate(groups, 3)
    ]


def check_ports(board):
    ports = board["ports"]
    check(
        board.get("pipeline") and "clock" in board and "flash" in board,
        "expansion requires a clocked pipeline",
    )
    check(
        ports["inout"] == GPIO and set(ports["inputs"]) == set(INPUTS + ["RX", "RESET_N"]),
        "unexpected expansion input",
    )
    check(
        set(ports["outputs"])
        == set(OUTPUTS + ["TX", "TX_BUSY", "POWER_OFF", "REBOOT", "FAULT", "HALTED", "RX_READY"]),
        "unexpected expansion output",
    )
    check(board.get("connectors", [])[2:] == headers(), "expansion header wiring")
    return set(INPUTS + GPIO)


def gpio(c, db, wr, rd):
    """Each pad gets an independent tri-state driver and two sampling stages."""
    from hc_backplane import _pulled

    old, c.section = c.section, "gpio"
    pads = _pulled(c, "GPIO")
    # Buffered strobe roots keep all 32 clock pins at matched depth.
    output_clk = c.drive("GPIO_DATA_CLK", wr[1])
    dir_clk = c.drive("GPIO_DIR_CLK", wr[2])
    output = [c.dff(f"GPIO_DATA_{i}", d, output_clk) for i, d in enumerate(db)]
    direction = [c.dff(f"GPIO_DIR_{i}", d, dir_clk) for i, d in enumerate(db)]
    for i, pad in enumerate(pads):
        c.chip(
            "74HC245",
            {
                "DIR": V,
                "/OE": c.not_(direction[i]),
                "A1": output[i],
                "B1": pad,
                **{f"A{k}": G for k in range(2, 9)},
                **{f"B{k}": f"NC_GPIO_{i}_{k}" for k in range(2, 9)},
            },
        )
    meta = c.reg("GPIO_META_", pads, "CLK")
    sampled = c.reg("GPIO_INPUT_", meta, "CLK")
    c.section = old
    return {0: sampled, 1: output, 2: direction}, [], []


def decode(c, addr, aligned):
    # Match all upper bits. No aliases in the unused part of each 256-byte page.
    region = c.and_(aligned, c.eq(addr[11:], BASE >> 11), c.eq(addr[4:8], 0))
    hits = []
    for bank in range(len(SLOTS)):
        page = c.and_(region, c.eq(addr[8:11], bank))
        hits.append([c.and_(page, c.eq(addr[2:4], i)) for i in range(4)])

    def valid(d):
        return c.or_(*(row[k] for row, slot in zip(hits, SLOTS.values()) for k in slot[d]))

    return hits, valid(0), valid(1)


def attach(c, db, hits, load, store, sample):
    import hc_i2c
    import hc_ps2
    import hc_spi
    import hc_vga

    inputs, outputs, words = [], [], []
    old, c.section = c.section, "expansion"
    for row, (name, (readable, writable)), device in zip(
        hits, SLOTS.items(), (gpio, hc_spi.build, hc_i2c.build, hc_ps2.build, hc_vga.build)
    ):
        # SET precedes the sample state by one rise. A fault cannot issue a
        # strobe and an address change cannot glitch a peripheral clock.
        def strokes(op, access, slots):
            nodes = [G] * 4
            for k in slots:
                armed = c.dff(f"IO_{name}_{op}{k}", c.and_(access, row[k]), "CLK")
                nodes[k] = c.and_(sample, armed)
            return nodes

        wr = strokes("W", store, writable)
        # PS/2 DATA is the only destructive read.
        rd = strokes("R", load, (0,) if name == "ps2" else ())
        reads, ins, outs = device(c, db, wr, rd)
        check(
            set(reads) == set(readable) and all(len(x) == 32 for x in reads.values()),
            name + " read wiring",
        )
        inputs.extend(ins)
        outputs.extend(outs)
        words.extend((row[k], bits) for k, bits in reads.items())
    check(inputs == INPUTS and outputs == OUTPUTS, "expansion terminal mismatch")
    data = [c.or_(*(c.and_(hit, word[i]) for hit, word in words)) for i in range(32)]
    c.section = old
    return data
