"""Machine/user CSR and trap registers for the 32-bit, single-hart HC board.

Inputs are LSB first. The controller supplies mutually exclusive positive
write, trap and mret strobes with all operands stable. Sample the old CSR
value before write, and the selected return address before mret. The trap
cause, fault value and faulting PC come from the exception controller.
"""

G, V = "GND", "VCC"


def _latest(c, name, select, cancel):
    # Separate clocked banks avoid using a strobe both as the active clock
    # edge and as a data selector. A later event clears the previous choice.
    clear = c.and_("RESET_N", c.not_(cancel))
    return c.dff(name, V, select, reset=clear)


def _word(c, name, data, write, low=0, trap=None, capture=None):
    # A 574 has no reset. A 74 masks its contents until a real write.
    written = c.dff(name + "_INIT", V, write)
    stored = c.reg(name + "_WR", data[low:], write)
    result = c.mux(written, c.const(0, len(stored)), stored)
    if capture is not None:
        saved = c.reg(name + "_TRAP", capture[low:], trap)
        pending = _latest(c, name + "_SAVED", trap, write)
        result = c.mux(pending, result, saved)
    return [G] * low + result


def _status(c, data, write, trap, mret, machine, linux):
    # The only supported MPP encodings are 00 and 11. Coerce unsupported
    # writes to 00. Trap entry saves the previous privilege and
    # enters M. MRET consumes MPP and resets it to the least privilege.
    reset, preset = ("RESET_N", V) if linux else (V, "RESET_N")
    sw_mpp = c.dff("CSR_SW_MPP", c.and_(data[11], data[12]), write, reset=reset, preset=preset)
    saved_mode = c.dff("CSR_TRAP_MPP", machine, trap)
    # On entry save MIE to MPIE and clear MIE. On MRET restore MIE
    # from MPIE and set MPIE to one.
    sw_ie = c.dff("CSR_SW_MIE", data[3], write)
    sw_pie = c.dff("CSR_SW_MPIE", data[7], write)
    saved = c.dff("CSR_TRAP_MPIE", "CSR_MIE", trap)
    restored = c.dff("CSR_RET_MIE", "CSR_MPIE", mret)
    entered = _latest(c, "CSR_ENTERED", trap, c.or_(mret, write))
    returned = _latest(c, "CSR_RETURNED", mret, c.or_(trap, write))
    status = c.const(0)
    mpp = c.sel(entered, c.sel(returned, sw_mpp, G), saved_mode)
    status[11] = status[12] = c.drive("CSR_MPP", mpp)
    status[3] = c.drive("CSR_MIE", c.sel(entered, c.sel(returned, sw_ie, restored), G))
    status[7] = c.drive("CSR_MPIE", c.sel(entered, c.sel(returned, sw_pie, V), saved))
    return status


def _linux_ids(c, address, writes, machine, old):
    # With no PMP regions all 16 pmpcfg and 64 pmpaddr words are tied
    # low. The board has no additional memory access checks in U mode.
    pmp = c.or_(*(c.eq(address[4:], group) for group in range(0x3A, 0x3F)))
    status_hi = c.eq(address, 0x310)
    ids = c.or_(*(c.eq(address, index) for index in range(0xF11, 0xF16)))
    misa = c.eq(address, 0x301)
    valid = c.and_(machine, c.or_(pmp, status_hi, misa, c.and_(ids, c.not_(writes))))
    # The RV32IMA hart implements U but neither S nor compressed instructions.
    features = (1 << 30) | (1 << 20) | (1 << 12) | (1 << 8) | 1
    return valid, c.mux(c.and_(machine, misa), old, c.const(features))


def build(
    c,
    ir,
    pc,
    rs1,
    write,
    trap,
    cause,
    tval,
    mret,
    *,
    timer_irq=G,
    time=None,
    linux=False,
    sample=None,
):
    """Return CSR decode/data, trap addresses, privilege, timer IRQ and wake.

    The controller issues mret only in M mode. The timer input is a pending
    level. WFI may wake even while the global interrupt-enable bit is clear.
    """
    if any(len(bits) != 32 for bits in (ir, pc, rs1, cause, tval)):
        raise ValueError("expected 32-bit CSR instruction, PC, source, cause and tval")
    if time is None:
        time = c.const(0, 64)
    if len(time) != 64:
        raise ValueError("expected a 64-bit timer bus")
    address = ir[20:]
    operand = ir[15:20]
    f0, modify, immediate = ir[12:15]
    csr = c.and_(c.eq(ir[:7], 0x73), c.or_(f0, modify))
    # CSRRS/C suppress writes when the rs1 *field* or uimm is zero.
    # CSRRW always writes, even when the operand or rd is x0.
    writes = c.or_(c.not_(modify), c.or_(*operand))
    mutable = (0x300, 0x304, 0x305, 0x306, 0x340, 0x341, 0x342, 0x343)
    hit = {i: c.eq(address, i) for i in mutable}
    # MTIP is driven by the timer, unaffected by writes to MIP. MHARTID
    # is zero and rejects attempted writes.
    mip = c.eq(address, 0x344)
    hart = c.and_(c.eq(address, 0xF14), c.not_(writes))
    active = c.or_(mip, *hit.values())
    user = c.dff("CSR_USER", c.not_("CSR_MPP"), mret, reset=c.and_("RESET_N", c.not_(trap)))
    machine = c.not_(user)
    access = c.and_(machine, c.or_(active, hart))
    clocks = {i: c.and_(write, csr, writes, machine, match) for i, match in hit.items()}

    data = c.bus("CSR_D")
    status = _status(c, data, clocks[0x300], trap, mret, machine, linux)
    mie = c.const(0)
    mie[7] = c.dff("CSR_MTIE", data[7], clocks[0x304])
    enable = c.const(0)
    if linux:
        # Match the direct-boot board: U starts with access to all three
        # counters. The kernel may withdraw access one counter at a time.
        for index, name in enumerate(("CY", "TM", "IR")):
            enable[index] = c.dff(
                "CSR_" + name, data[index], clocks[0x306], reset=V, preset="RESET_N"
            )
    else:
        enable[1] = c.dff("CSR_TM", data[1], clocks[0x306])
    time_addr = c.or_(c.eq(address, 0xC01), c.eq(address, 0xC81))
    read_time = c.and_(time_addr, c.not_(writes), c.or_(machine, enable[1]))
    valid = c.and_(csr, c.or_(access, read_time))
    wake = c.and_(timer_irq, mie[7])
    irq = c.and_(wake, c.or_(status[3], user))
    # IALIGN=32. Only direct-mode mtvec is implemented.
    vector = _word(c, "CSR_VEC", data, clocks[0x305], low=2)
    scratch = _word(c, "CSR_SCRATCH", data, clocks[0x340])
    epc = _word(c, "CSR_EPC", data, clocks[0x341], low=2, trap=trap, capture=pc)
    reason = _word(c, "CSR_CAUSE", data, clocks[0x342], trap=trap, capture=cause)
    fault = _word(c, "CSR_TVAL", data, clocks[0x343], trap=trap, capture=tval)

    # Only the decoded registers can reach the read port. All write data
    # derives from this same port, including reads with rd=x0.
    setup = c.mux(address[2], status, c.mux(address[1], c.mux(address[0], mie, vector), enable))
    state = c.mux(address[1], c.mux(address[0], scratch, epc), c.mux(address[0], reason, fault))
    pending = c.const(0)
    pending[7] = timer_irq
    state = c.mux(address[2], state, pending)
    old = c.mux(c.and_(active, machine), c.const(0), c.mux(address[6], setup, state))
    old = c.mux(read_time, old, c.mux(address[7], time[:32], time[32:]))
    if linux:
        extra, old = _linux_ids(c, address, writes, machine, old)
        valid = c.or_(valid, c.and_(csr, extra))
    source = c.mux(immediate, rs1, operand + c.const(0, 27))
    # Freeze the same old word that was written to rd. The following
    # CSR_WRITE edge can change the status/trap mux selects asynchronously.
    before = c.reg("CSR_BEFORE_", old, sample) if sample else old
    for dest, prev, src in zip(data, before, source):
        changed = c.sel(f0, c.or_(prev, src), c.and_(prev, c.not_(src)))
        c.drive(dest, c.sel(modify, src, changed))
    return {
        "valid": valid,
        "value": old,
        "vector": vector,
        "epc": epc,
        "machine": machine,
        "irq": irq,
        "wake": wake,
        "mtie": mie[7],
    }
