"""Two independent open-drain I²C lines for software clocking.

Word 0 is the command latch (bit 0 SCL, bit 1 SDA, 1 releases the line).
Word 1 reads the synchronized bus. Strap each *_OD output to its *_IN
sense pin at the cable header and provide an external pull-up per line.
Use a 5 V compatible bus or a bidirectional level translator.
"""

from hc_net import G, V


def build(c, db, wr, rd):
    prev, c.section = c.section, "i2c"
    command, levels, inputs, outputs = [], [], [], []
    for i, prefix in enumerate(("I2C_SCL", "I2C_SDA")):
        sense, pad = prefix + "_IN", prefix + "_OD"
        release = c.dff(prefix + "_RELEASE", db[i], wr[0], reset=V, preset="RESET_N")
        # A 245 with grounded inputs and fixed direction can only sink
        # or disconnect. Each line needs its own independent /OE.
        c.chip(
            "74HC245",
            {
                "DIR": V,
                "/OE": release,
                **{f"A{j}": G for j in range(1, 9)},
                "B1": pad,
                **{f"B{j}": f"NC_{prefix}_{j}" for j in range(2, 9)},
            },
        )
        # A released clock is not necessarily high. Sense it independently
        # to observe clock stretching. SDA likewise samples the slave ACK.
        first = c.dff(prefix + "_META", sense, "CLK", reset=V, preset="RESET_N")
        stable = c.dff(prefix + "_SYNC", first, "CLK", reset=V, preset="RESET_N")
        command.append(release)
        levels.append(c.and_(release, stable))
        inputs.append(sense)
        outputs.append(pad)
    c.section = prev
    return {0: command + [G] * 30, 1: levels + [G] * 30}, inputs, outputs
