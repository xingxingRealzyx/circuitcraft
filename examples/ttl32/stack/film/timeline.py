"""Camera path, edit and text plates for an audio-free 9:16 film."""

from assembly import WORK, texture, textures, read, font, chinese
from PIL import Image, ImageDraw
from math import sin, cos, pi
import numpy as np

FPS = 30
LENGTH = 56
scene = read(WORK / "scene.json")
textures.extend(range(scene["layers"]))


# Short, unnumbered part names. Let the actual CRT carry the entire boot sequence.
def caption(name):
    im = Image.new("RGBA", (1080, 1920))
    g = ImageDraw.Draw(im)
    typ = font(61 if "CPU" in name else 48, chinese)
    w = int(g.textlength(name, font=typ)) + 78
    for x in range(w + 300):
        fade = 1 - smoothstep((x - w) / 290)
        for y in range(1458, 1724, 3):
            a = round(185 * fade * (1 - abs(y - 1591) / 133) ** 1.5)
            g.line((x, y, x, y + 2), fill=(1, 7, 11, a))
    g.rectangle((72, 1570, 77, 1612), fill=(247, 118, 64))
    g.text((99, 1590), name, font=typ, fill=(241, 244, 238), anchor="lm")
    return texture(im)


def smoothstep(x):
    a = max(0, min(1, x))
    return a * a * (3 - 2 * a)


captions = [
    (4.48, 6.76, "运算板"),
    (12.14, 14.2, "牛角座"),
    (18.25, 19.91, "TTL32"),
    (20.15, 22.11, "灰排线"),
    (25.22, 28.23, "数据总线"),
    (29.05, 31.78, "寄存器组"),
    (37.88, 39.84, "VGA 终端"),
]
cues = [(lo, hi, caption(label)) for lo, hi, label in captions]


def subtitle(t):
    for lo, hi, index in cues:
        if lo < t < hi:
            return index + 0.5 * smoothstep(min(t - lo, hi - t) / 0.27)
    return -1


intro = [
    (0.22, 3.24, "用 74 系列逻辑门搭 CPU"),
    (3.60, 6.23, "与门 · 异或门 · 或门"),
    (6.65, 9.25, "异或门阵列"),
    (9.59, 12.53, "四位加法器"),
    (13.06, 15.95, "32 位进位链"),
]
start = [(lo, hi, caption(s)) for lo, hi, s in intro]


def intro_label(t):
    for lo, hi, tex in start:
        if lo < t < hi:
            return tex + 0.5 * smoothstep(min(t - lo, hi - t) / 0.22)
    return -1


(WORK / "textures.txt").write_text(str(len(textures)))


def blend(x, y, t):
    return np.array(x) * (1 - t) + np.array(y) * t


def slide(t, a, b):
    v = max(0, min(1, (t - a) / (b - a)))
    return v * 0.36 + 0.64 * smoothstep(v)


def orbit(angle, dist, z, target):
    return np.array(target) + np.array([dist * sin(angle), -dist * cos(angle), z])


def frame(t):
    pitch = 32
    assembly = 1.2
    drop = 1
    lights = -1
    panel = 0
    power = -3
    exposure = 1.06
    focus = 0.9
    sweep = 2
    tilt = 0
    lo, hi, mask, detail = 0, 29, 1, 1
    if t < 4.0:
        s = slide(t, 0, 4)
        lo, hi, mask = 1, 0, 4
        tar = blend((-31, 15, -1), (0, 0, -1), s)
        eye = orbit(-0.33 + 0.38 * s, 25 + s * 5, 39 + 99 * s, tar)
        zoom = 0.77
        sweep = 0.205 + 0.60 * s
        focus = 0.4
    elif t < 7:
        s = slide(t, 4, 7)
        lo = hi = 23
        mask = 0
        detail = 2
        tar = [0, 0, 0]
        eye = orbit(0.18 - 0.65 * s, 30 + 28 * s, 142 - 86 * s, tar)
        assembly = -0.5
        zoom = 0.72
        sweep = 1.7 * s - 0.23
    elif t < 12:
        s = slide(t, 7, 12)
        lo = hi = 23
        mask = 0
        detail = 2
        tar = blend([-22, -19, 9], [12, 4, 1], s)
        eye = orbit(-0.85 + 1.7 * s, 58 - 19 * s, 69 - 52 * s, tar)
        assembly = 0.14 + 0.87 * s
        zoom = 0.56
        focus = 1.15
    elif t < 16:
        s = slide(t, 12, 16)
        lo = hi = 23
        mask = 0
        detail = 2
        tar = blend([44.7, -25, 7], [60, -21, 3.8], s)
        eye = orbit(0.45 + 1.57 * s, 32 + s * 22, 12 + s * 22, tar)
        zoom = 0.62
        tilt = 0.15 * sin(s * pi)
        focus = 0.82
    elif t < 20:
        s = slide(t, 16, 20)
        tar = [0, 0, -267 + 42 * s]
        eye = orbit(-0.80 + 1.01 * s, 628 - 39 * s, 249 - 156 * s, tar)
        drop = 0.06 + 1.04 * s
        zoom = 0.60
        focus = 1
    elif t < 22.15:
        s = slide(t, 20, 22.15)
        tar = [-146, -21, -280 + 155 * s]
        eye = orbit(-1.72 + 0.82 * s, 110 - 58 * s, 42 - 22 * s, tar)
        zoom = 0.65
        focus = 1.05
        detail = 2
    elif t < 25:
        s = slide(t, 22.15, 25)
        tar = [-90 * s, -16, -224 + 199 * s * s]
        eye = orbit(0.15 - 0.28 * s, 607 - 489 * s * s, 85 - 50 * s, tar)
        lights = int(s * 3)
        zoom = 0.61
    elif t < 28.5:
        s = slide(t, 25, 28.5)
        lo = 0
        hi = 2
        detail = 2
        mask = 0
        tar = [-90 - 30 + 68 * (1 - (1 - s) ** 1.45), -47.95, 1.36]
        eye = orbit(-0.84 + 0.94 * s, 15 + 5 * s, 5 + 3 * s, tar)
        zoom = 0.47
        lights = 3 + int(s * 17)
        focus = 1.7
    elif t < 33.5:
        s = slide(t, 28.5, 33.5)
        lo = 9
        hi = 14
        mask = 0
        detail = 2
        z = -32 * 12 + 12
        eye = [-90 - 19 + 38 * s, -64 + 128 * s, z + sin(s * pi * 2) * 4]
        tar = [eye[0] + 9 * cos(s * pi), eye[1] + 21, z - 9 * cos(s * 3 * pi)]
        zoom = 0.84
        tilt = -0.21 + 0.51 * sin(s * pi * 2)
        focus = 0.7
        lights = 20 + int(s * 2.99)
    elif t < 36.5:
        s = slide(t, 33.5, 36.5)
        tar = blend([-90, 22, -371], [0, 0, -223], s)
        eye = orbit(3.14 + 2.56 * s, 63 + s * 570, 15 + s * 213, tar)
        zoom = 0.66
        lights = 22
    elif t < 40:
        s = slide(t, 36.5, 40)
        mask = 3
        tar = blend([48, 5, -225], [365, -10, -277], s)
        eye = orbit(-0.59 + 0.35 * s, 835 - 413 * s, 289 - 244 * s, tar)
        zoom = 0.78
        lights = 22
        power = t - 39.55
    elif t < 53.25:
        s = slide(t, 40, 53.25)
        mask = 3
        lights = 22 if s < 0.41 else 24 if s < 0.65 else 27
        push = smoothstep((t - 43.9) / 1.42) * (1 - smoothstep((t - 47.99) / 1.46))
        cursor = slide(t, 46.29, 48.21)
        tar = [365 - (57 - 21 * cursor) * push, -55, -281 + 59 * push]
        eye = orbit(-0.24 + 0.30 * s, 375 - 58 * s - (136 - 42 * cursor) * push, 38 - 31 * s, tar)
        zoom = 0.82 - 0.085 * push
        power = t - 39.55
        focus = 0.28
    else:
        s = slide(t, 53.25, LENGTH)
        mask = 3
        lights = 28
        tar = [178, 0, -217]
        eye = orbit(-0.32 + 0.26 * s, 968 + 61 * s, 160 + 56 * s, tar)
        zoom = 0.69
        power = 14
    if t >= 36.5:
        mask |= 8
    elapsed = t - 40
    for duration, image, stage in scene["screen"]:
        panel = image
        elapsed -= duration
        if elapsed <= 0:
            break
    return [
        *eye,
        0,
        *tar,
        zoom,
        t,
        pitch,
        assembly,
        drop,
        lights,
        panel,
        power,
        subtitle(t),
        exposure,
        focus,
        sweep,
        tilt,
        lo,
        hi,
        mask,
        detail,
    ]


def sequence(t):
    if t >= 16:
        return frame(t - 12)
    if 9.4 <= t < 12.8:
        original = frame((t - 9.4) * 4 / 3.4)
        original[15] = intro_label(t)
        return original
    focus = 0.35
    if t < 3.4:
        s = slide(t, 0, 3.4)
        mask = 16
        tar = blend([-0.9, -0.55, 1.45], [0, 0, 0.55], s)
        eye = orbit(-0.40 + 0.46 * s, 8.6 - 4 * s, 6.5 + 18.3 * s, tar)
        zoom = 0.56
        roll = 0.13 - 0.21 * s
        sweep = 0.12 + 0.99 * s
        focus = 1.3
    elif t < 6.4:
        s = slide(t, 3.4, 6.4)
        mask = 32
        tar = blend([0, 33, 0], [0, -28, 0], s)
        eye = orbit(-0.06 + 0.13 * s, 19, 117 + 10 * s - 7 * sin(pi * s), tar)
        zoom = 0.76
        roll = -0.035 + 0.071 * s
        sweep = s
    elif t < 9.4:
        s = slide(t, 6.4, 9.4)
        mask = 64
        tar = blend([-21, 7, 0], [19, -4, 0], s)
        eye = orbit(-0.18 + 0.26 * s, 25, 108 + 34 * sin(pi * s), tar)
        zoom = 0.75
        roll = -0.04 + 0.14 * s
        sweep = s
    else:
        s = slide(t, 12.8, 16)
        mask = 128
        tar = blend([0, 54, 0], [0, 0, 0], s)
        eye = orbit(-0.2 + 0.29 * s, 24 + 16 * s, 65 + 90 * s, tar)
        zoom = 0.8
        roll = 0.10 - 0.18 * s
        sweep = s
    return [
        *eye,
        0,
        *tar,
        zoom,
        t,
        32,
        1.2,
        1,
        -1,
        0,
        -1,
        intro_label(t),
        1.03,
        focus,
        sweep,
        roll,
        1,
        0,
        mask,
        1,
    ]


np.array([sequence(i / FPS) for i in range(FPS * (LENGTH + 12))], dtype="float32").tofile(
    WORK / "frames.bin"
)
