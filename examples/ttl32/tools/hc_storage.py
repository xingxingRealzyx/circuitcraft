"""Four-state package models for parallel AS6C4008 SRAM and read-only SST39SF040.

The evaluator consumes settled pin levels in each delta cycle. It does not
model analog thresholds, propagation times, or setup/hold intervals.
"""

import base64
from array import array
from pathlib import Path

from check74 import X, Z

STORAGE = Path(__file__).resolve().parents[1] / "models/hc_storage.json"
SIZE = 1 << 19
UNKNOWN = (X,) * 8
RELEASED = (Z,) * 8
BYTES = tuple(tuple((n >> i) & 1 for i in range(8)) for n in range(256))


def _address(bits):
    if max(bits) > 1:
        return None
    return sum(bit << i for i, bit in enumerate(bits))


def _flash(chip, board):
    ref = chip["ref"]
    if chip["pins"].get("/WE") != "VCC":
        raise ValueError(f"{ref} flash requires /WE tied high")
    try:
        content = base64.b64decode(board["flash"][ref], validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{ref} missing or invalid base64 flash image") from exc
    if len(content) != SIZE:
        raise ValueError(f"{ref} flash requires exactly {SIZE} bytes")

    def read(v):
        ce, oe, we = v[19:22]
        if we == 0:
            raise ValueError(f"{ref} flash programming is not supported")
        if ce == 1 or oe == 1:
            return RELEASED
        if ce != 0 or oe != 0 or we != 1:
            return UNKNOWN
        addr = _address(v[:19])
        return UNKNOWN if addr is None else BYTES[content[addr]]

    return read


def _sram(ref):
    # One packed word per address: high byte = known bits, low byte = values.
    # Allocate only on a real write, with every location initially unknown.
    cells = None
    pending = None

    def invalidate(bits):
        """An ambiguous write may affect any address matching the known bits."""
        nonlocal cells
        if cells is None:
            return
        known = sum(1 << i for i, b in enumerate(bits) if b < 2)
        target = sum(1 << i for i, b in enumerate(bits) if b == 1)
        if not known:
            cells = None
            return
        # Enumerate just the submasks of the indeterminate address lines.
        free = (SIZE - 1) ^ known
        subset = free
        while True:
            cells[target | subset] = 0
            if not subset:
                break
            subset = (subset - 1) & free

    def evaluate(v):
        nonlocal cells, pending
        ce, oe, we = v[19:22]
        if ce == we == 0:
            # The board uses the output-disabled write cycle, AS6C4008 p. 6.
            if oe != 1:
                raise ValueError(f"{ref} expected /OE high during SRAM write")
            bits = tuple(v[:19])
            if pending is not None and pending != bits:
                raise ValueError(f"{ref} address changed during SRAM write")
            pending = bits
            return RELEASED

        if ce != 1 and we != 1:
            # May have written, but no definite closing edge can be observed.
            if pending is not None:
                invalidate(pending)
                pending = None
            invalidate(v[:19])
        elif pending is not None:
            # The first rising /CE or /WE ends the overlap. Sample resolved
            # DQ now, converting each floating data pin to an unknown bit.
            addr = _address(pending)
            if addr is None:
                invalidate(pending)
            else:
                if cells is None:
                    cells = array("H", [0]) * SIZE
                packed = 0
                for i, bit in enumerate(v[22:30]):
                    if bit < 2:
                        packed |= (0x100 | bit) << i
                cells[addr] = packed
            pending = None

        if ce == 1 or oe == 1 or we == 0:
            return RELEASED
        if ce != 0 or oe != 0 or we != 1 or cells is None:
            return UNKNOWN
        addr = _address(v[:19])
        if addr is None:
            return UNKNOWN
        packed = cells[addr]
        bits = BYTES[packed & 255]
        if packed >= 0xFF00:
            return bits
        return tuple(bit if packed & (0x100 << i) else X for i, bit in enumerate(bits))

    return evaluate


def storage_function(chip, board):
    """Return ordered input and output pin names and a per-package evaluator."""
    inputs = [f"A{i}" for i in range(19)] + ["/CE", "/OE", "/WE"]
    dq = [f"DQ{i}" for i in range(8)]
    if chip["model"] == "FLASH512K":
        return inputs, dq, _flash(chip, board)
    if chip["model"] == "SRAM512K":
        return inputs + dq, dq, _sram(chip["ref"])
    raise ValueError(f"unsupported memory {chip['model']}")
