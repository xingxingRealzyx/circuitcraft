"""Schematic views of real gates and the carry chain, for the opening camera move."""

from math import pi, sin, cos
from PIL import Image, ImageDraw
import json

SEA = (26, 161, 190)
INK = (152, 215, 225)
WHITE = (194, 221, 220)
AMBER = (245, 120, 38)
FACE = (2, 12, 19)


def diagram():
    im = Image.new("RGB", (2048, 2048), (1, 5, 8))
    g = ImageDraw.Draw(im)
    for i in range(0, 2048, 40):
        tone = (7, 20, 28) if i % 200 else (14, 32, 42)
        g.line((0, i, 2048, i), tone, 2)
        g.line((i, 0, i, 2048), tone, 2)
    return im, g


def gate(g, name, x, y, k):
    """ANSI logic gate outline with terminals on the left and output on the right."""

    def stroke(pts):
        g.line(
            [(round(x + u * k), round(y + v * k)) for u, v in pts],
            INK,
            max(4, round(7 * k)),
            joint="curve",
        )

    if name == "74AC08":
        stroke(
            [(-149, 113), (-149, -113), (5, -113)]
            + [(5 + 119 * sin(t * pi / 80), -113 * cos(t * pi / 80)) for t in range(81)]
            + [(-149, 113)]
        )
    else:
        for sign in (-1, 1):
            stroke(
                [(-150 + 274 * t, sign * 113 * (1 - t**2.7)) for t in (j / 100 for j in range(101))]
            )
        for a in [-150, -178] if name == "74HC86" else [-150]:
            stroke([(a + 38 * (1 - (i / 113) ** 2), i) for i in range(-113, 114, 2)])
    for sign in (-1, 1):
        stroke([(-224, sign * 57), (-149 if name == "74AC08" else -122, sign * 57)])
    stroke([(123, 0), (216, 0)])


def load_logic(board, folder):
    parts = {c["ref"]: c for c in board["chips"]}
    refs = ["U1", "U25", "U33"] + ["U" + str(i) for i in range(9, 17)]
    # Check each logical pin against the actual PCB land and the editable sheet.
    for bid in ("B24", "B08"):
        objs = json.loads((folder / bid / (bid + ".SchDoc")).read_bytes())["data"]["objects"]
        components = {o["name"]: o for o in objs if o["type"] == "component"}
        wires = {(o["x"], o["y"]): (o["x2"], o["y2"]) for o in objs if o["type"] == "wire"}
        labels = {(o["x"], o["y"]): o["name"] for o in objs if o["type"] in ("net_label", "power")}
        lands = {
            o["name"]: o.get("net")
            for o in json.loads((folder / bid / (bid + ".PcbDoc")).read_bytes())["data"]["objects"]
            if o["type"] == "pad"
        }
        for ref in list(refs):
            if ref not in components:
                continue
            inst = components[ref]
            for p in inst["pins"]:
                physical = p["number"]
                pin = parts[ref]["physical"][int(physical) - 1]
                signal = parts[ref]["pins"][pin]
                end = wires[(inst["x"] + p["x"], inst["y"] + p["y"])]
                assert labels[end] == lands[ref + "-" + physical] == signal
            refs.remove(ref)
    assert not refs, refs
    for i in range(1, 5):
        assert parts["U1"]["pins"][f"{i}Y"] == parts["U9"]["pins"][f"B{i - 1}"]
    for i in range(9, 16):
        assert parts[f"U{i}"]["pins"]["COUT"] == parts[f"U{i + 1}"]["pins"]["CIN"]
    return parts


def build(net, folder, part, stamp, texture, font, sans, mono):
    data = load_logic(net, folder)

    def label(g, x, y, msg, size=46, ink=WHITE, anchor="mm", face=mono):
        g.text((x, y), msg, font=font(size, face), fill=ink, anchor=anchor)

    def line(g, pts, color=SEA, width=6):
        g.line(pts, color, width=width, joint="curve")

    def dot(g, x, y, c=AMBER, r=10):
        g.ellipse((x - r, y - r, x + r, y + r), fill=c)

    def deck(im, b, w, kind):
        part(0, 0, -0.55, w, w, 1, FACE, b=b, kind=kind, tex=texture(im))

    refs = ["U25", "U1", "U33"]
    # Isolated SOIC-14 packages with the physical pitch and three-part gull wings.
    # Printed legends use the component and order code in the design.
    for ref, y in zip(refs, [8.4, 0, -8.4]):
        chip = data[ref]
        image = Image.new("L", (1024, 1024))
        ink = ImageDraw.Draw(image)
        ink.text((512, 408), chip["model"], anchor="mm", font=font(218, sans), fill=255)
        ink.text((512, 708), chip["mpn"], anchor="mm", font=font(110, mono), fill=205)
        tag = texture(image)
        part(
            0,
            y,
            1.02,
            8.65,
            3.9,
            1.50,
            (0.016, 0.022, 0.026),
            kind=2,
            rad=0.24,
            b=-5,
            tex=tag,
            metal=0.10,
        )
        part(-3.76, y - 1.24, 1.78, 0.48, 0.48, 0.046, (0.001, 0.007, 0.012), b=-5, mesh=2)
        for sign in (-1, 1):
            for i in range(7):
                x = 1.27 * (i - 3)
                for dy, z, w, l, h in (
                    (1.99, 0.88, 0.41, 0.64, 0.19),
                    (2.25, 0.54, 0.42, 0.18, 0.78),
                    (2.62, 0.16, 0.44, 0.84, 0.18),
                ):
                    part(
                        x,
                        y + sign * dy,
                        z,
                        w,
                        l,
                        h,
                        (0.39, 0.4, 0.405),
                        b=-5,
                        metal=0.94,
                        rad=0.048,
                    )
    im, g = diagram()
    deck(im, -5, 25.2, 13)

    # Parallel first channels. The U1 second input is a real control-tree output,
    # NOT A0. Its full net name is on the four-channel drawing below.
    im, g = diagram()
    for ref, y in zip(refs, [440, 1024, 1608]):
        p = data[ref]
        name = p["model"]
        pins = p["pins"]
        x = 1024
        gate(g, name, x, y, 1.22)
        for i, letter in enumerate(("A", "B")):
            yp = y + (2 * i - 1) * 70
            wire = pins["1" + letter]
            line(g, [(558, yp), (752, yp)])
            dot(g, 558, yp)
            if len(wire) < 8:
                label(g, 530, yp, wire, 57, WHITE, "rm")
        line(g, [(1285, y), (1456, y)])
        dot(g, 1456, y)
        label(g, 1485, y, pins["1Y"], 56, AMBER, "lm")
        label(g, x, y - 208, name, 78, WHITE, face=sans)
        label(g, x, y + 204, ref + ".1", 39, SEA)
    deck(im, -6, 158, 13)

    im, g = diagram()
    # Each B bit is XORed with the same control signal. Draw only the true
    # 4-bit slice connected to the B inputs of U9; A and carry pins come next.
    left = data["U1"]["pins"]
    right = data["U9"]["pins"]
    line(g, [(535, 445), (535, 1530)], AMBER, 6)
    label(g, 533, 390, left["1B"], 36, AMBER)
    g.rounded_rectangle((1280, 418, 1634, 1627), 23, fill=FACE, outline=INK, width=7)
    label(g, 1456, 350, "U9", 55, AMBER)
    label(g, 1456, 1695, "74HC283", 64, WHITE, face=sans)
    label(g, 801, 350, "U1", 55, AMBER)
    label(g, 801, 1695, "74HC86", 64, WHITE, face=sans)
    for i in range(4):
        y = 547 + i * 308
        gate(g, "74HC86", 810, y, 0.91)
        assert left[str(i + 1) + "B"] == left["1B"]
        line(g, [(416, y - 52), (608, y - 52)])
        label(g, 391, y - 52, left[str(i + 1) + "A"], 43, WHITE, "rm")
        line(g, [(535, y + 52), (608, y + 52)], AMBER, 6)
        dot(g, 535, y + 52)
        line(g, [(1006, y), (1280, y)])
        dot(g, 1280, y)
        label(g, 1136, y - 42, left[str(i + 1) + "Y"], 43)
        label(g, 1348, y, "B" + str(i), 40, INK)
        label(g, 1568, y, "S" + str(i), 40, INK)
        line(g, [(1634, y), (1726, y)])
        dot(g, 1634, y)
        label(g, 1756, y, right["S" + str(i)], 39, AMBER, "lm")
    deck(im, -7, 155, 13)

    im, g = diagram()
    for i in range(8):
        ref = f"U{9 + i}"
        p = data[ref]
        pins = p["pins"]
        y = 202 + i * 235
        g.rounded_rectangle((765, y - 69, 1283, y + 69), 18, fill=FACE, outline=INK, width=5)
        label(g, 855, y, ref, 48, AMBER)
        label(g, 1090, y, p["model"], 63, WHITE, face=sans)
        for k, bus in enumerate(["A", "B"]):
            yy = y - 32 + 64 * k
            line(g, [(634, yy), (765, yy)])
            label(
                g,
                615,
                yy,
                pins[bus + "0"].rstrip("0123456789") + f"[{4 * i + 3}:{4 * i}]",
                36,
                WHITE,
                "rm",
            )
        line(g, [(1283, y), (1410, y)])
        label(g, 1435, y, f"SUM[{4 * i + 3}:{4 * i}]", 39, INK, "lm")
        if i < 7:
            line(g, [(1024, y + 69), (1024, y + 166)], AMBER, 9)
            dot(g, 1024, y + 117, AMBER, 13)
            label(g, 1055, y + 117, pins["COUT"], 34, AMBER, "lm")
        else:
            line(g, [(1024, y + 69), (1024, 1984)], AMBER, 9)
            label(g, 1054, 1965, pins["COUT"], 37, AMBER, "lm")
    deck(im, -8, 157, 14)
    return {r: data[r]["mpn"] for r in [*refs] + ["U" + str(k) for k in range(9, 17)]}
