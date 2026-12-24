"""Retarget the FDT clock properties of the synchronous TTL32 Linux board.

The guest's 8250 driver interprets clock-frequency as a 16x reference.
The HC serial interface itself shifts one bit per CLK. The caller supplies
that bit rate and the *post-prescaler* machine timer frequency in Hz.
"""

import re
import struct

_HEADER = struct.Struct(">10I")
_CELL = struct.Struct(">I")
_EARLY = re.compile(rb"(?<!\S)earlycon=uart8250,mmio,(0x[0-9a-fA-F]+),([0-9]+)")


def _properties(raw):
    """Walk FDT v17 tokens and return property locations by absolute path."""
    if len(raw) < _HEADER.size:
        raise ValueError("truncated FDT header")
    magic, total, pos, names, reserve, version, compat, _, size_names, size_tree = (
        _HEADER.unpack_from(raw)
    )
    if magic != 0xD00DFEED or total > len(raw) or version < 17 or compat > 17:
        raise ValueError("invalid or unsupported FDT header")
    end = pos + size_tree
    names_end = names + size_names
    if (
        pos % 4
        or reserve % 8
        or min(reserve, names, pos) < _HEADER.size
        or not reserve + 16 <= pos < end <= names <= names_end <= total
    ):
        raise ValueError("invalid FDT block bounds")
    while reserve + 16 <= pos and raw[reserve : reserve + 16] != bytes(16):
        reserve += 16
    if reserve + 16 > pos:
        raise ValueError("unterminated FDT reservation map")
    stack = []
    props = {}
    root = False
    while pos + 4 <= end:
        token = _CELL.unpack_from(raw, pos)[0]
        pos += 4
        if token == 1:  # FDT_BEGIN_NODE
            stop = raw.find(b"\0", pos, end)
            if stop < 0 or (not stack and (root or stop != pos)):
                raise ValueError("invalid FDT node")
            stack.append(raw[pos:stop])
            root = True
            pos = (stop + 4) & ~3
        elif token == 2 and stack:  # FDT_END_NODE
            stack.pop()
        elif token == 3 and stack and pos + 8 <= end:  # FDT_PROP
            size, nameoff = struct.unpack_from(">II", raw, pos)
            pos += 8
            stop = raw.find(b"\0", names + nameoff, names_end)
            if stop < 0 or pos + size > end:
                raise ValueError("invalid FDT property bounds")
            key = (b"/".join(stack), raw[names + nameoff : stop])
            if key in props:
                raise ValueError("duplicate FDT property")
            props[key] = (pos, size)
            pos = (pos + size + 3) & ~3
        elif token == 4:  # FDT_NOP
            continue
        elif token == 9 and root and not stack and pos == end:  # FDT_END
            return props
        else:
            raise ValueError("malformed FDT structure")
    raise ValueError("missing FDT_END")


def retime(raw: bytes, timebase_hz: int, uart_hz: int) -> bytes:
    """Return a derived DTB. Keep the pinned image, other clocks and arguments intact."""
    for freq, maximum in ((timebase_hz, 0xFFFFFFFF), (uart_hz, 0xFFFFFFFF // 16)):
        if type(freq) is not int or not 1 <= freq <= maximum:
            raise ValueError("frequency must fit a positive 32-bit FDT clock cell")
    raw = bytes(raw)
    props = _properties(raw)
    out = bytearray(raw)

    def clock(path, name, hz):
        prop = props.get((path, name))
        if prop is None or prop[1] != 4:
            raise ValueError(f"missing or invalid clock cell {path!r}/{name!r}")
        _CELL.pack_into(out, prop[0], hz)

    clock(b"/cpus", b"timebase-frequency", timebase_hz)
    boot = props.get((b"/chosen", b"bootargs"))
    early = None
    if boot:
        pos, size = boot
        args = raw[pos : pos + size]
        if not args.endswith(b"\0") or b"\0" in args[:-1]:
            raise ValueError("invalid bootargs string")
        early = _EARLY.search(args)
    # Select the console by its unit address, leaving other UARTs alone.
    candidates = []
    for path, name in props:
        node = re.fullmatch(rb".*/(?:uart|serial)@([0-9a-fA-F]+)", path)
        if node and name == b"clock-frequency":
            if not early or int(node[1], 16) == int(early[1], 16):
                candidates.append(path)
    if len(candidates) != 1:
        raise ValueError("expected one UART clock matching the console")
    clock(candidates[0], b"clock-frequency", uart_hz * 16)
    if early:
        start, stop = early.span(2)
        data = args[:start] + str(uart_hz).encode("ascii") + args[stop:]
        padded = data + bytes(-len(data) % 4)
        old_len = (size + 3) & ~3
        out[pos : pos + old_len] = padded
        _CELL.pack_into(out, pos - 8, len(data))
        # A changed digit count may shift the strings block. Name offsets
        # are relative to that block and therefore remain unchanged.
        delta = len(padded) - old_len
        for offset in (4, 12, 36):  # totalsize, off_dt_strings, size_dt_struct
            _CELL.pack_into(out, offset, _CELL.unpack_from(raw, offset)[0] + delta)
    return bytes(out)
