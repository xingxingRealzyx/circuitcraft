"""Full-duplex mode 0 at CLK/2, using only registered 74xx outputs.

Offsets 0/4/8 are DATA (low byte), BUSY and active-low card select.
BUSY includes the start request, then eight high/low SCK pairs. Poll
until clear before reading the last complete byte or issuing a command.
Use a level-translating SD socket on a 5 V system, not a bare 3.3 V card.
"""

from hc_net import G, V


def build(c, db, wr, rd):
    """Attach to the word MMIO decoder. Reads have no side effects."""
    if len(db) != 32 or len(wr) != 4 or len(rd) != 4:
        raise ValueError("SPI needs a word bus and four decoded register strobes")
    previous, c.section = c.section, "spi"
    active, sck, cs = "SPI_ACTIVE", "SPI_SCK", "SD_CS_N"
    req, seen = "SPI_REQUEST", "SPI_SEEN"
    # Store pulses arrive during CLK low. A toggle and a separate holding
    # register carry the command to the next CPU rise without gating CLK.
    # A busy write cannot alter the running shifter or its chip select.
    start = c.xor(req, seen)
    busy = c.or_(start, active)
    c.dff(req, c.sel(busy, c.not_(req), req), wr[0])
    c.dff(seen, req, "CLK")
    holding = c.reg("SPI_HOLD_", db[:8], wr[0])
    c.dff(cs, c.sel(busy, db[0], cs), wr[2], reset=V, preset="RESET_N")

    # SCK is a flip-flop output, never a decoded counter bit. During the
    # low phase MISO has a whole CPU cycle to settle before sampling.
    rising = c.and_(active, c.not_(sck))
    falling = c.and_(active, sck)
    c.dff(sck, rising, "CLK")
    carry = falling
    for bit in c.bus("SPI_COUNT_", 3):
        c.dff(bit, c.xor(bit, carry), "CLK")
        carry = c.and_(carry, bit)
    done = carry  # last falling edge also rolls the counter back to zero
    c.dff(active, c.or_(start, c.and_(active, c.not_(done))), "CLK")

    # MSB first. Send idle ones between bytes and during card power-up.
    # The entire MOSI byte is preset high so even reset cannot select
    # an unknown bit from the uninitialized 574 holding register.
    tx = c.bus("SPI_TX_", 8)
    following = c.mux(falling, tx, [V] + tx[:-1])
    for name, data in zip(tx, c.mux(start, following, holding)):
        c.dff(name, data, "CLK", reset=V, preset="RESET_N")
    mosi = c.drive("SPI_MOSI", tx[-1])

    rx = c.bus("SPI_RX_", 8)
    c.reg("SPI_RX_", c.mux(rising, rx, ["SPI_MISO"] + rx[:-1]), "CLK")
    received = c.bus("SPI_DATA_", 8)
    for name, data in zip(received, c.mux(done, received, rx)):
        c.dff(name, data, "CLK")

    c.section = previous
    reads = {0: received + [G] * 24, 1: [busy] + [G] * 31, 2: [cs] + [G] * 31}
    return reads, ["SPI_MISO"], [mosi, sck, cs]
