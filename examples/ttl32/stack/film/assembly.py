"""Build a 3D assembly from the TTL32 board partition and physical LED samples.

Units in the scene are millimetres, Z up, board zero at Z=0. Geometry is
procedural. Package envelopes and lead models are for the film only.
"""

from collections import defaultdict
import csv
import hashlib
import json
from math import sin, cos, pi
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "results/idc"
CRT = ROOT / "results/stack/crt"
RUN = ROOT / "results/led-quick12"
WORK = ROOT / "results/idc-film"
fontdir = Path("/System/Library/Fonts")
mono = fontdir / "Menlo.ttc"
bold = fontdir / "Supplemental/DIN Condensed Bold.ttf"
sans = fontdir / "Supplemental/DIN Alternate Bold.ttf"
chinese = fontdir / "Hiragino Sans GB.ttc"


def font(size, fn=mono):
    return ImageFont.truetype(str(fn), size)


def read(p):
    return json.loads(p.read_bytes())


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


textures = []
objects = [[] for _ in range(5)]


def texture(img):
    idx = len(textures)
    textures.append(idx)
    raw = img.convert("RGBA").resize((1024, 1024), Image.Resampling.LANCZOS)
    (WORK / "tex" / f"{idx}.rgba").write_bytes(raw.tobytes())
    return idx


black = (0.020, 0.025, 0.032)
iron = (0.19, 0.235, 0.255)
alloy = (0.29, 0.321, 0.336)
gold = (0.406, 0.222, 0.059)
ink = (0.006, 0.044, 0.035)


def part(
    x,
    y,
    z,
    w,
    h,
    d,
    color=black,
    *,
    b=-1,
    kind=0,
    metal=0.06,
    rad=0,
    angle=0,
    st=-1,
    led=0,
    tex=0,
    fly=0,
    lod=0,
    mesh=0,
    tilt=0,
):
    objects[mesh or (1 if rad else 0)].append(
        (x, y, z, b, w, h, d, kind, *color, metal, rad, angle, st, led, tex, fly, lod, tilt)
    )


def stamp(lines):
    img = Image.new("L", (1024, 1024))
    g = ImageDraw.Draw(img)
    for x, y, size, s, typ in lines:
        g.text((x, y), s, font=font(size, typ), fill=255, anchor="mm")
    g.ellipse([64, 82, 119, 137], fill=140)
    return texture(img)


def circuit_diagram():
    # Follow the symbol, pins, wires and named end points from the same sheet.
    src = STACK / "routed/B24/B24.SchDoc"
    objects = read(src)["data"]["objects"]
    sym = next(p for p in objects if p["type"] == "component" and p["name"] == "U9")
    wires = {(p["x"], p["y"]): (p["x2"], p["y2"]) for p in objects if p["type"] == "wire"}
    labels = {(p["x"], p["y"]): p["name"] for p in objects if p["type"] in ("net_label", "power")}
    im = Image.new("RGBA", (2048, 2048), (2, 6, 10, 255))
    g = ImageDraw.Draw(im)
    scale = 36.0 / 1e6
    for j in range(-24, 25):
        p = 1024 + j * 1270000 * scale
        col = (5, 13, 20) if j % 4 else (8, 23, 29)
        g.line((p, 0, p, 2048), col, width=2)
        g.line((0, p, 2048, p), col, width=2)
    sea = (25, 145, 175)
    white = (178, 213, 219)
    gold_ink = (255, 133, 44)
    W, H = sym["w"] * scale / 2, sym["h"] * scale / 2
    g.rectangle((1024 - W, 1024 - H, 1024 + W, 1024 + H), fill=(3, 16, 23), outline=sea, width=5)
    g.text((1024, 972), sym["name"], font=font(114, sans), fill=white, anchor="mm")
    g.text((1024, 1080), sym["value"], font=font(54, sans), fill=gold_ink, anchor="mm")
    for pin in sym["pins"]:
        x, y = 1024 + pin["x"] * scale, 1024 - pin["y"] * scale
        x2, y2 = 1024 + pin["x2"] * scale, 1024 - pin["y2"] * scale
        end = wires[sym["x"] + pin["x"], sym["y"] + pin["y"]]
        ex = 1024 + (end[0] - sym["x"]) * scale
        ey = 1024 - (end[1] - sym["y"]) * scale
        sign = 1 if x > 1024 else -1
        g.line((x2, y2, x, y), white, 6)
        g.line((x, y, ex, ey), sea, 5)
        g.ellipse((x - 7, y - 7, x + 7, y + 7), fill=gold_ink)
        g.ellipse((ex - 6, ey - 6, ex + 6, ey + 6), fill=sea)
        g.text(
            (x2 - sign * 21, y2),
            pin["name"],
            font=font(41),
            fill=white,
            anchor="rm" if sign > 0 else "lm",
        )
        g.text(((x + x2) / 2, y - 24), pin["number"], font=font(29), fill=gold_ink, anchor="mm")
        g.text(
            (ex + sign * 16, ey),
            labels[end],
            font=font(40),
            fill=white,
            anchor="lm" if sign > 0 else "rm",
        )
    return texture(im)


def make_board_texture(board, layer):
    # Both faces are in world coordinates. The underside has already been
    # mirrored by PCBCraft. Do not invent copper to bridge any airwires.
    im = Image.new("RGBA", (2400, 2400), (2, 15, 15, 28))
    g = ImageDraw.Draw(im)
    s = 24.0 / 1e6

    def dot(x, y, r, c):
        g.ellipse((x - r, y - r, x + r, y + r), fill=c)

    def objects(kind):
        return [
            o
            for o in board
            if o["type"] == kind and (kind == "via" or o.get("layer") == layer or o.get("drill", 0))
        ]

    for t in objects("track"):
        x, y = t["x"] * s, 2400 - t["y"] * s
        u, v = t["x2"] * s, 2400 - t["y2"] * s
        width = max(1, round(t["width"] * s))
        color = (7, 45, 34, 107)
        g.line((x, y, u, v), fill=color, width=width)
        for a, b in [(x, y), (u, v)]:
            dot(a, b, width / 2, color)
    for p in objects("pad"):
        x, y = p["x"] * s, 2400 - p["y"] * s
        w, h = p["w"] * s * 0.5, p["h"] * s * 0.5
        if p.get("rotation", 0) % 180:
            w, h = h, w
        c = (157, 92, 31, 231)
        r = min(w, h)
        if p["shape"] in ("circle", "oval"):
            g.rounded_rectangle((x - w, y - h, x + w, y + h), radius=r, fill=c)
        elif p["shape"] == "roundrect":
            g.rounded_rectangle((x - w, y - h, x + w, y + h), radius=r * 0.17, fill=c)
        else:
            g.rectangle((x - w, y - h, x + w, y + h), fill=c)
        if p.get("drill", 0):
            dot(x, y, p["drill"] * s * 0.5, (1, 6, 8, 10))
    for via in objects("via"):
        x, y = via["x"] * s, 2400 - via["y"] * s
        dot(x, y, via["diameter"] * s * 0.5, (34, 63, 42, 166))
        dot(x, y, via["drill"] * s * 0.5, (1, 5, 6, 16))
    return texture(im)


def loom(index, parts):
    # Parallel 50-conductor IDC pigtails. The opaque side channels contain the
    # proposed fan-out splices. No hidden point-to-point copper is simulated.
    for sign in (-1, 1):
        for y in (-21, 21):
            group = [
                p
                for p in parts
                if p["ref"].startswith("JX")
                and (p["x"] - 50) * sign > 0
                and abs(p["y"] - 50 - y) < 1
            ]
            if not group:
                continue
            part(sign * 73, y, 0, 6, 35.5, 5, black, b=index, rad=0.6, kind=10)
            part(sign * 73, y, -0.15, 6.12, 29, 1.3, iron, b=index, metal=0.22, kind=10)
        # Common split-wire sleeve mounted outside the flat sections.
        part(sign * 76.4, 0, 0, 7.1, 9, 32.0, (0.011, 0.015, 0.017), rad=1.2, b=index, kind=10)
        part(sign * 76.4, 0, 0, 7.6, 9.5, 2.2, iron, b=index, rad=0.7, kind=10, metal=0.64)
        part(sign * 76, 14, 0, 5.2, 92, 4.5, black, b=index, rad=0.85, kind=10)
        part(sign * 68, 69, 0, 32, 32, 32.0, (0.016, 0.019, 0.023), b=index, kind=10, rad=0.9)
        part(sign * 68, 69, 0, 32.6, 32.6, 2.6, iron, b=index, kind=10, rad=0.55, metal=0.66)
    if index % 15 == 14:
        for sign in (-1, 1):
            part(sign * 76.4, 28, -10, 7, 58, 8, black, b=index, kind=10, rad=1.4)
        if index == 14:
            part(90, 76, 7, 334, 44, 44, black, b=index, kind=10, rad=1.4)


def ribbon(index, lands, x, y, side, cable_path):
    # Connector envelope and strain relief use a clearance budget. The red
    # edge follows the precise location of pad 1, including reflected parts.
    assert len(lands) == 50
    pin1 = next(i for i in lands if int(i["number"]) == 1)
    edge = 1 if pin1["y"] * 1e-6 > y + 50 else -1
    sign = 1 if x > 0 else -1
    tower_x = -90 if index < 15 else 90
    plane_z = -32 * (index % 15)
    assert abs(cable_path["wire1_y_mm"] - y - edge * 24.5 * 0.635) < 1e-5
    assert abs(cable_path["start_x_mm"] - tower_x - x) < 1e-5
    assert abs(cable_path["start_z_mm"] - plane_z - side * 7.2) < 1e-5
    assert abs(cable_path["center_y_mm"] - y) < 1e-5

    def cable(u, d, l, h, t, color, **kw):
        part(sign * u, y, side * d, l, h, t, color, b=index, fly=side, **kw)

    def mould(u, d, l, h, t, color=black, r=0.16):
        cable(u, d, l, h, t, color, kind=11, rad=r)

    mould(abs(x), 4.94, 3.05, 34.25, 3.2)
    mould(abs(x), 6.76, 3.32, 35.94, 0.32, (0.039, 0.043, 0.046))
    mould(abs(x), 8.40, 3.4, 35.94, 1.08)
    for dy in (-17.4, 17.4):
        part(x, y + dy, side * 7.39, 3.51, 0.99, 2.6, black, b=index, kind=11, rad=0.12, fly=side)
    assert abs(cable_path["end_x_mm"] - tower_x - sign * 72.5) < 1e-5
    assert abs(cable_path["end_z_mm"] - plane_z - side * 1.16) < 1e-5
    part(
        0,
        y,
        0,
        sign,
        31.75,
        side,
        (0.255, 0.244, 0.215),
        b=index,
        kind=9,
        led=edge,
        fly=side,
        mesh=4,
    )


def motherboard(card, index, labels, harness):
    name = card["id"]
    src = STACK / "routed" / name / (name + ".PcbDoc")
    board = read(src)["data"]["objects"]
    meta = read(src.with_name("routes.json"))
    assert meta["routed_sha256"] == sha(src)
    fp = {o["name"]: o for o in board if o["type"] == "footprint"}
    pads = defaultdict(list)
    for o in board:
        if o["type"] == "pad" and "parent" in o:
            pads[o["parent"]].append(o)
    parts = list(card["parts"])
    for ref, p in fp.items():
        if not ref.startswith("JX"):
            continue
        assert p["value"].upper() == "X1270WVS-2X25A-9TV01" and p["rotation"] % 180 == 90
        parts.append(
            dict(
                ref=ref,
                x=p["x"] / 1e6,
                y=p["y"] / 1e6,
                w=6.30,
                h=38.05,
                rotation=p["rotation"],
                side="top" if p["layer"] == "Top Layer" else "bottom",
                model="IDC50",
            )
        )
    assert len(parts) == len(fp)
    loom(index, parts)
    face = len(textures)
    for layer in ("Top Layer", "Bottom Layer"):
        make_board_texture(board, layer)
    part(0, 0, 0, 100, 100, 1.6, ink, b=index, kind=1, rad=0.19, tex=face)
    for z in (-0.56, 0.56):
        part(0, 0, z, 100.01, 100.01, 0.045, (0.30, 0.18, 0.064), b=index, metal=0.65, lod=1)
    # M3 spacer columns. The top screws and bottom feet terminate the frame.
    for x in (-46, 46):
        for y in (-46, 46):
            post = 30.4 if index % 15 != 14 else 14.4
            part(x, y, -0.8 - post / 2, 4.7, 4.7, post, gold, b=index, metal=0.92, mesh=2)
            for z in (-1.05, 1.05):
                part(x, y, z, 5.62, 5.62, 0.5, iron, b=index, metal=0.8, mesh=2)
            if index % 15 == 0:
                part(x, y, 1.94, 4.62, 4.62, 1.4, alloy, b=index, metal=0.9, mesh=2)
                for a in (0, pi / 2):
                    part(x, y, 2.67, 3, 0.59, 0.2, black, b=index, angle=a)
    for p in parts:
        x, y, w, h = (p[k] for k in ("x", "y", "w", "h"))
        x -= 50
        y -= 50
        m, ref = p["model"], p["ref"]
        a = p["rotation"] * pi / 180
        if p["rotation"] % 180:
            w, h = h, w
        side = 1 if p["side"] == "top" else -1
        native = fp[ref]
        assert abs(x + 50 - native["x"] / 1e6) < 0.0001 and abs(y + 50 - native["y"] / 1e6) < 0.0001
        assert (native["layer"] == "Top Layer") == (side > 0)
        lands = pads[native["id"]]

        def local(pin):
            dx, dy = pin["x"] / 1e6 - x - 50, pin["y"] / 1e6 - y - 50
            return dx * cos(a) + dy * sin(a), dy * cos(a) - dx * sin(a)

        start = 0.1 + (0.38 * (x + 50) + 0.22 * (y + 50)) * 0.01
        if ref.startswith(("C", "R")):
            start -= 0.10
        offset = side * (34 + (x + 50) * 0.09)

        def piece(u, v, z, lx, ly, lz, color, **kw):
            part(
                x + u * cos(a) - v * sin(a),
                y + u * sin(a) + v * cos(a),
                side * (0.8 + z),
                lx,
                ly,
                lz,
                color,
                b=index,
                angle=a,
                st=start,
                fly=offset,
                **kw,
            )

        if m == "KT-0603R":
            key = int(ref[3:]) - 1
            piece(0, 0, 0.15, 1.65, 0.87, 0.30, (0.29, 0.23, 0.16), rad=0.065)
            piece(0, 0, 0.45, 1.47, 0.82, 0.46, (0.3, 0.01, 0.002), kind=4, led=key, rad=0.13)
            for s in (-1, 1):
                piece(s * 0.865, 0, 0.108, 0.45, 0.86, 0.21, alloy, metal=0.93, lod=1)
        elif m in ("100nF", "10k"):
            l, t = (1.58, 0.80) if m == "100nF" else (1.0, 0.51)
            dh = 0.71 if m == "100nF" else 0.37
            piece(
                0,
                0,
                dh * 0.51,
                l * 0.82,
                t,
                dh,
                (0.26, 0.14, 0.069) if m == "100nF" else black,
                rad=0.046,
                lod=1,
            )
            for s in (-1, 1):
                piece(
                    s * l * 0.42,
                    0,
                    dh * 0.51,
                    l * 0.29,
                    t + 0.02,
                    dh + 0.02,
                    alloy,
                    metal=0.88,
                    lod=1,
                )
        elif m == "1x6":
            piece(0, 0, 4.15, 15.28, 2.48, 8.3, black, rad=0.18)
            for j in range(6):
                xx = (j - 2.5) * 2.54
                piece(xx, 0, 8.32, 1.46, 1.46, 0.07, (0.002, 0.003, 0.004))
                piece(xx, 0, 8.36, 0.84, 0.38, 0.05, gold, metal=0.88)
                piece(xx, 0, -2.12, 0.49, 0.49, 3.5, alloy, metal=0.8)
        elif m == "IDC50":
            # 1.27 mm vertical box header. Lead positions follow the audited native pads.
            piece(0, 0, 0.83, 38.05, 5.50, 1.35, black, rad=0.16)
            for s in (-1, 1):
                piece(s * 18.23, 0, 3.36, 1.59, 5.6, 4.48, black, rad=0.14)
                piece(s * 9.4425, -2.36, 3.35, 15.985, 0.78, 4.34, black, rad=0.12)
            piece(0, 2.36, 3.35, 34.87, 0.78, 4.34, black, rad=0.12)
            for pin in lands:
                u, v = local(pin)
                piece(u, np.sign(v) * 0.635, 3.02, 0.394, 0.394, 3.65, gold, metal=0.91, lod=1)
                piece(u, v, 0.14, 0.43, 2.19, 0.24, alloy, metal=0.93, lod=1)
            ribbon(index, lands, x, y, side, harness.pop(ref))
        else:
            count = len(lands) // 2
            mem = m.endswith("512K")
            sm = m == "74ACT244"
            bw, bh, bz = (
                (12.5 if m.startswith("FLASH") else 11.8, 8.0, 1.04)
                if mem
                else (4.42, 6.35, 1.05)
                if sm
                else (7.52, 12.6, 2.3)
                if count == 10
                else (3.84, 9.87 if count == 8 else 8.58, 1.52)
            )
            if m == "OSC":
                bw, bh, bz = 3.2, 2.5, 0.98
            top = 0.19 + bz
            piece(
                0,
                0,
                top - bz * 0.5,
                bw,
                bh,
                bz,
                (0.012, 0.015, 0.021) if m != "OSC" else iron,
                kind=2,
                tex=labels[m],
                rad=0.16,
                metal=0.12 if m != "OSC" else 0.85,
            )
            pitch = 0.5 if mem else 0.65 if sm else 1.27
            for pin in lands:
                u, v = local(pin)
                if pin["number"] == "1":
                    piece(
                        np.sign(u) * bw * 0.32,
                        np.sign(v) * bh * 0.39,
                        top + 0.005,
                        0.4,
                        0.4,
                        0.025,
                        (0.35, 0.36, 0.31),
                        mesh=2,
                        lod=1,
                    )
                if m == "OSC":
                    piece(u, v, 0.11, 0.68, 0.69, 0.18, alloy, metal=0.85, lod=1)
                    continue
                sign = np.sign(u)
                leg = abs(u) - bw * 0.5
                assert leg > 0.12, (ref, u, bw)
                piece(u, v, 0.105, leg * 0.97, pitch * 0.45, 0.16, iron, metal=0.9, lod=1)
                piece(
                    sign * (bw / 2 + leg * 0.52),
                    v,
                    bz * 0.245 + 0.15,
                    leg * 0.21,
                    pitch * 0.38,
                    bz * 0.52,
                    alloy,
                    metal=0.94,
                    lod=2,
                )
                piece(
                    sign * (bw / 2 + leg * 0.25),
                    v,
                    bz * 0.5 + 0.15,
                    leg * 0.48,
                    pitch * 0.34,
                    0.12,
                    iron,
                    metal=0.88,
                    lod=2,
                )
    return dict(
        board=name,
        sch_sha256=sha(src.with_suffix(".SchDoc")),
        pcb_sha256=sha(src),
        **meta["objects"],
    )


def serial_lead():
    """External serial terminal. Three leads on J1 fan into a round jacket."""
    path = STACK / "routed/B01/B01.PcbDoc"
    terminals = {
        p["net"]: p
        for p in read(path)["data"]["objects"]
        if p["type"] == "pad" and p["name"] in ("J1-3", "J1-5", "J1-6")
    }

    def curve(points, width, tint):
        old = np.array(points[0])
        for t in np.linspace(0, 1, 45)[1:]:
            w = 1 - t
            p = np.array([w**3, 3 * t * w * w, 3 * t * t * w, t**3]) @ np.array(points)
            d = p - old
            angle = np.arctan2(d[1], d[0])
            tilt = np.arctan2(np.linalg.norm(d[:2]), d[2])
            part(
                *((p + old) / 2),
                width,
                width,
                np.linalg.norm(d) + 0.1 * width,
                tint,
                b=-4,
                mesh=2,
                angle=angle,
                tilt=tilt,
                kind=12,
            )
            old = p

    neck = (-111, 73, 23)
    for n, col in [("GND", black), ("TX", (0.39, 0.111, 0.018)), ("RX", (0.023, 0.16, 0.12))]:
        p = terminals[n]
        x, y = p["x"] / 1e6 - 140, p["y"] / 1e6 - 50
        part(x, y, 12.4, 2.41, 2.4, 6.8, black, b=-4, rad=0.25)
        curve([(x, y, 15.8), (x, 46.5, 35), (x, 56, 27), neck], 1.52, col)
    jacket = (0.021, 0.022, 0.022)
    curve([neck, (-111, 125, 19), (-114, 119, -75), (-97, 128, -210)], 5.2, jacket)
    curve([(-97, 128, -210), (-68, 144, -437), (4, 170, -459), (147, 214, -459)], 5.2, jacket)
    curve([(147, 214, -459), (332, 263, -459), (296, 340, -342), (296, 253, -339)], 5.2, jacket)
    part(296, 264, -339, 24, 31, 12, iron, b=-4, rad=2)


def monitor():
    old = (0.37, 0.34, 0.28)
    warm = (0.22, 0.216, 0.18)
    dark = (0.046, 0.053, 0.047)
    cx, cy, cz = 365, 0, -294

    def box(x, y, z, w, h, d, c=old, r=2, **kw):
        part(cx + x, cy + y, cz + z, w, h, d, c, b=-2, rad=r, **kw)

    # A tapered rear housing and separate pressure-moulded front surround.
    box(0, 93, -2, 297, 185, 254, warm, 16)
    box(0, 184, -4, 244, 130, 211, warm, 21)
    box(0, 250, -6, 210, 26, 166, warm, 12)
    for x in (-1, 1):
        for j in range(17):
            box(148.4 * x, 66 + j * 5, 47, 1.2, 2, 78, black, 0.55)
    box(0, 34.5, 0, 335, 79, 284, old, 12)
    box(0, -7, 0, 334, 13, 283, dark, 6)
    box(0, -18, 0, 337, 24, 286, old, 9)
    box(0, -31, 13, 310, 12, 237, warm, 5)
    box(0, -38, 13, 289, 12, 222, dark, 5)
    box(0, -44, 13, 276, 8, 210, (0.012, 0.019, 0.019), 4)
    box(0, -60.5, 13, 268, 1, 201, black, 0, kind=7, mesh=3)
    label = stamp([(524, 478, 215, "C I R C U I T", sans)])
    box(-111, -30.8, -117, 59, 2.2, 12, dark, 0, kind=8, tex=label)
    for j in range(4):
        box(35 + j * 16, -31, -116, 12, 4, 6, warm, 1.1)
    box(127, -31, -116, 21, 6, 14, warm, 2.6)
    box(105, -31, -116, 5, 2.5, 2.7, (0.1, 2.1, 0.6), 0.6, kind=6)
    for j in range(25):
        box(-67 + j * 3.22, -30.38, -116, 1.2, 1.1, 12, black, 0.43)
    box(0, 70, -146, 185, 147, 22, dark, 6)
    box(0, 62, -161, 235, 204, 17, warm, 8)
    # Keyboard below the CRT face.
    box(0, -118, -159, 294, 112, 17, old, 6)
    box(0, -118, -150, 280, 102, 5, dark, 2)
    for r in range(5):
        for c in range(15):
            if r == 4 and 4 < c <= 9:
                continue
            lx = 108 if r == 4 and c == 4 else 16
            x = (c - 7) * 18.5 + (lx - 16) * 0.5
            box(x, -82 - r * 18, -144, lx, 16, 10, warm if c in (0, 14) else old, 1.7)
            if lx < 18:
                box(x - 3, -78 - r * 18, -138.93, 3, 1, 0.2, dark, 0)


def generate():
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "tex").mkdir(exist_ok=True)
    report = read(RUN / "report.json")
    assert (
        report["passed"]
        and report["leds_sha256"] == sha(RUN / "leds.csv")
        and report["board_sha256"] == sha(RUN / "board.json")
    )
    net = read(RUN / "board.json")
    cards = read(STACK / "layout.json")["boards"]
    assert len(cards) == 30
    rownames = [r["name"] for r in net["leds"]["rows"]]
    log = list(csv.DictReader((RUN / "leds.csv").open()))
    assert all(int(log[-1]["x" + str(i)], 16) == v for i, v in enumerate(report["registers"]))
    np.array([[int(frame[n], 16) for n in rownames] for frame in log], dtype="uint32").tofile(
        WORK / "leds.bin"
    )
    assert set(p["ref"] for card in cards for p in card["parts"]) == {
        p["ref"] for k in ["chips", "connectors", "passives"] for p in net[k]
    }
    labels = {}
    for p in net["chips"]:
        m = p["model"]
        if m not in labels:
            labels[m] = stamp(
                [
                    (508, 372, 132, m, sans),
                    (512, 554, 82, p["mpn"][:15], mono),
                    (512, 725, 58, "TTL  /  32", mono),
                ]
            )
    paths = STACK / "interconnect/exits.json"
    harness = {x["ref"]: x for x in read(paths)["cables"]}
    sources = [motherboard(card, i, labels, harness) for i, card in enumerate(cards)]
    assert not harness
    part(0, 0, -469, 4000, 4000, 11, (0.013, 0.018, 0.022), b=-1, kind=3, metal=0.23)
    part(0, 0, -2, 160, 160, 2, (0.003, 0.009, 0.014), b=-3, kind=5, tex=circuit_diagram())
    import logic

    featured = logic.build(net, STACK / "routed", part, stamp, texture, font, sans, mono)
    monitor()
    serial_lead()
    for i, group in enumerate(objects):
        np.array(group, dtype="float32").tofile(WORK / (str(i) + ".bin"))
    screen = []
    for fr in read(CRT / "manifest.json")["frames"]:
        file = CRT / fr["file"]
        assert sha(file) == fr["sha256"]
        screen.append([fr["duration"], texture(Image.open(file)), fr["stage"]])
    (WORK / "scene.json").write_text(
        json.dumps(
            dict(
                screen=screen,
                featured=featured,
                layers=len(textures),
                sources=sources,
                harness_sha256=sha(paths),
                layout_sha256=sha(STACK / "layout.json"),
                report_sha256=sha(RUN / "report.json"),
                led_sha256=sha(RUN / "leds.csv"),
                led_clocks=[int(d["clock"]) for d in log],
            ),
            indent=2,
        )
    )
    print("Instance counts", list(map(len, objects)), "textures", len(textures))


if __name__ == "__main__":
    generate()
