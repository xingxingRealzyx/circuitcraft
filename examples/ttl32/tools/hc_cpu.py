"""Elaborate the stand-alone TTL32 demonstrator. No instruction interpreter.

All decisions below create wires and ICs, including the next-state equations.
Nothing in this module runs during clock simulation.
"""

import hashlib
from collections import defaultdict

import hc_atomic
import hc_csr
import hc_memory
import hc_muldiv
from hc_audit import header, status_header
from hc_net import Circuit, G, V
from wave74 import joined_board


def _split_phase(c, low):
    """Feed small, equal-depth groups from separate inverters on the CLK tree."""
    from hc_clock import FANOUT

    taps = [
        (chip["pins"], pin)
        for chip in c.netlist["chips"]
        for pin, wire in chip["pins"].items()
        if wire == low and not pin.endswith("Y")
    ]
    if len(taps) <= FANOUT:
        return
    c.section = "phase_distribution"
    copies = c.bus("PHASE_N_", (len(taps) - 1) // FANOUT)
    c.gates("74HC04", ["CLK"] * len(copies), copies)
    for i, (pins, pin) in enumerate(taps[FANOUT:]):
        pins[pin] = copies[i // FANOUT]


def _dedicated_pc(c, inputs):
    """Move the original four PC packages to a private 32-bit input path."""
    wires = dict(zip(c.bus("PC"), inputs))
    for chip in c.netlist["chips"]:
        if chip["model"] == "74HC574" and chip["pins"]["CLK"] == "PC_CLK":
            p = chip["pins"]
            for lane in "12345678":
                p[lane + "D"] = wires.pop(p[lane + "Q"])
    if wires:
        raise ValueError("missing PC register terminals")


def _address_adder(c, a, b):
    """The load/store and JALR address is always A+B. Bypass the ALU result mux."""
    c.section = "address_adder"
    sums, _ = c.add(a, b)
    pending = dict(zip(c.bus("ADDR"), enumerate(sums)))
    for part in c.netlist["chips"]:
        if part["model"] != "74HC157":
            continue
        p = part["pins"]
        for lane in "1234":
            if p[lane + "Y"] in pending:
                bit, wire = pending.pop(p[lane + "Y"])
                if p[lane + "A"] != f"RESULT{bit}":
                    raise ValueError("unexpected address selector")
                p[lane + "A"] = wire
    if pending:
        raise ValueError("missing address mux terminals")


def build(
    image,
    rx=False,
    *,
    dtb=None,
    scrub=True,
    divider=None,
    fast=False,
    overlap=False,
    pipeline=False,
    expansion=False,
    leds=False,
):
    if leds and not pipeline:
        raise ValueError('LED panel requires the AC/ACT pipeline')
    if expansion and not (pipeline and rx and dtb is not None and divider is not None):
        raise ValueError("expansion requires the clocked pipeline, UART and SRAM")
    if pipeline and not fast:
        raise ValueError("parallel read ports need the AC/ACT distribution trees")
    overlap = overlap or pipeline
    linux = dtb is not None
    base, hashes = joined_board()
    c = Circuit(base)
    c.section = "controller"
    And, Or, inv, eq = c.and_, c.or_, c.not_, c.eq
    ir, pc, addr, a, b, rb, data = map(c.bus, ("IR", "PC", "ADDR", "A", "B", "RB", "D"))
    f, f7 = ir[12:15], ir[25:32]
    low = inv("CLK")
    inputs = set(base["ports"]["inputs"])

    def connect(pin, wire):
        inputs.remove(pin)
        return c.drive(pin, wire)

    def connect_bus(prefix, wires):
        for i, wire in enumerate(wires):
            connect(prefix + str(i), wire)

    # One-hot controller. A 74HC74 samples the next state at the rising
    # edge. Data strobes are generated in the following low half cycle.
    incoming = defaultdict(list)
    states = set()

    def state(name):
        states.add(name)
        return "S_" + name

    def active(*names):
        return Or(*(state(name) for name in names))

    def pulse(*names):
        return And(low, active(*names))

    def edge(src, dst, when=V):
        incoming[dst].append(And(state(src), when))

    def chain(*names):
        for src, dst in zip(names, names[1:]):
            edge(src, dst)

    def fork(src, cond, yes, no):
        edge(src, yes, cond)
        edge(src, no, inv(cond))

    # Power-up. The 574s have no reset: clock a real zero through every row.
    chain("RESET", "BOOT", "BOOT_OFF", "ZERO_ADDR", "ZERO_WRITE", "ZERO_NEXT")
    count = c.bus("ZERO_INDEX", 5)
    carry = state("ZERO_NEXT")
    for q in count:
        c.dff(q, c.xor(q, carry), "CLK")
        carry = And(q, carry)
    fork("ZERO_NEXT", And(*count), "DMA_WRITE" if linux else "IDLE", "ZERO_ADDR")
    if not overlap:
        c.tri(c.const(hc_memory.ROM_BASE), data, state("BOOT"))
    c.tri(c.const(0), data, state("ZERO_WRITE"))
    wsel = c.mux(active("ZERO_ADDR", "ZERO_WRITE", "ZERO_NEXT"), ir[7:12], count)
    requests = ["ZERO_ADDR", "OPA" if pipeline else "FETCH_END" if overlap else "WB_ADDR"]
    captures = ["ZERO_WRITE", "WB"]
    if linux:
        import hc_backplane

        wsel = c.mux(active("ARG_ADDR", "ARG_WRITE"), wsel, c.const(11, 5))
        c.tri(c.const(hc_backplane.DTB), data, state("ARG_WRITE"))
        requests.append("ARG_ADDR")
        captures.append("ARG_WRITE")
    connect_bus("WSEL", wsel)
    connect("WRITE_EN", active(*requests))
    connect("WADDR_CLK", pulse(*requests))
    if not pipeline:
        connect("WCLK", pulse(*captures))
    # The PC is stable throughout RETIRE. Stage that address before
    # enabling SRAM on PREFETCH, concurrently with interrupt arbitration.
    if overlap:
        fetch = active("FETCH_DATA", "PREFETCH")
        connect("IR_CLK", And(low, fetch))
        prepare = active("OPA" if pipeline else "FETCH_END", "RETIRE", "IDLE")
        connect("FETCH", Or(prepare, fetch))
    else:
        fetch = state("FETCH_DATA")
        connect("PC_CLK", pulse("BOOT", "ADV", "VECTOR"))
        connect("IR_CLK", pulse("FETCH_DATA"))
        connect("FETCH", active("FETCH_SET", "FETCH_DATA", "FETCH_END"))

    # Use the original decoder package outputs, including the low opcode bits.
    def op(x):
        return inv(f"OP{x:02X}_N")

    ld, fence, imm, auipc, st, amo, reg, lui, branch, jalr, jal, sys = map(
        op, (3, 15, 19, 23, 35, 47, 51, 55, 99, 103, 111, 115)
    )
    md = And(reg, eq(f7, 1))
    alu = Or(imm, And(reg, inv(md)))
    rshift = eq(f, 5)
    rs1 = c.mux(lui, ir[15:20], c.const(0, 5))
    if pipeline:
        import hc_dual

        # The IR is stable for the whole OPA cycle. Both read decoders
        # stay disabled while IR changes and while the rows are written.
        row = rs1
        rb = hc_dual.install(c, rs1, ir[20:25])
        c.section = "controller"
    elif overlap:
        # Change the row on a falling edge with the 138 decoders disabled.
        # This one 574 replaces separate hold and setup states for rs2.
        row = c.mux(state("FETCH_END"), ir[20:25], rs1)
        row = c.reg("RSEL_Q", row, pulse("FETCH_END", "RS_GAP"))
    else:
        row = c.mux(active("RS1_SET", "OPA", "RS1_END"), ir[20:25], rs1)
    connect_bus("RSEL", row)
    # Read the second operand only while selected. A, B and the store
    # source are held by separate registers across multi-cycle operations.
    connect("READ_EN", state("OPA") if pipeline else active("OPA", "OPB"))
    connect("A_CLK", pulse("OPA"))
    if pipeline:
        connect("B_CLK", pulse("OPA"))
    elif overlap:
        # The B register still needs a capture even for immediate operands.
        # A store or AMO also needs rs2 for STORE_SRC, so keep its second read.
        single = Or(ld, imm, lui, auipc, jalr, jal, sys, fence)
        connect("B_CLK", And(low, Or(state("OPB"), And(state("OPA"), single))))
    else:
        connect("B_CLK", pulse("OPB"))
    source = c.reg("STORE_SRC", rb, "B_CLK")
    connect("ASRC_PC", auipc)
    connect("BSRC_IMM", Or(imm, auipc, lui, jalr, ld, st, amo))
    i_disp = ir[20:] + [ir[31]] * 20
    s_disp = ir[7:12] + ir[25:] + [ir[31]] * 20
    u_disp = [G] * 12 + ir[12:]
    offset = c.mux(Or(lui, auipc), c.mux(st, i_disp, s_disp), u_disp)
    connect_bus("IMM", c.mux(amo, offset, c.const(0)))
    connect_bus("OP", [And(alu, f[0]), And(alu, f[1]), And(alu, f[2], inv(rshift))])
    connect("SUB", Or(branch, And(alu, eq(f[1:], 1)), And(reg, ir[30], eq(f, 0))))
    connect("LEFT", eq(f, 1))
    connect("ARITH", And(rshift, ir[30]))

    if pipeline:
        _address_adder(c, a, b)
    c.section = "next_pc"
    plus4, _ = c.add(pc, c.const(4))
    j_disp = [G] + ir[21:31] + [ir[20]] + ir[12:20] + [ir[31]] * 12
    b_disp = [G] + ir[8:12] + ir[25:31] + [ir[7]] + [ir[31]] * 20
    target, _ = c.add(pc, c.mux(jal, b_disp, j_disp))
    same = inv(Or(*(c.xor(x, y) for x, y in zip(a, b))))
    cond = c.xor(f[0], c.sel(f[2], same, c.sel(f[1], "SLT", "SLTU")))
    jump = Or(jal, And(branch, cond))
    dest = c.mux(jalr, c.mux(jump, plus4, target), [G] + addr[1:])
    wfi = eq(ir, 0x10500073)
    mret = eq(ir, 0x30200073)
    ecall, ebreak = eq(ir, 0x73), eq(ir, 0x100073)

    c.section = "muldiv"
    product, done = hc_muldiv.build(
        c, a, b, f, pulse("M_START"), pulse("M_TICK"), active("M_START", "M_GAP")
    )
    c.section = "atomic"
    prior = c.bus("LOAD_Q")
    lr = And(amo, eq(ir[27:], 2))
    atomic = hc_atomic.build(
        c,
        ir,
        # RETIRE can already put PC on ADDR when LR saves its reservation.
        c.bus("RESULT") if overlap else addr,
        source,
        prior,
        And(state("RETIRE"), lr),
        Or(active("TRAP", "MRET"), And(state("RETIRE"), Or(st, And(amo, inv(lr))))),
    )
    sc = atomic["sc"]
    store_value = c.mux(amo, source, atomic["value"])

    c.section = "memory"
    read = active("R0_SET", "R0", "R0_END", "R1_SET", "R1", "R1_END")
    write = active("W0_SET", "W0", "W0_END", "W1_SET", "W1", "W1_END")
    second = active("R1_SET", "R1", "R1_END", "W1_SET", "W1", "W1_END")
    sample = pulse("R0", "R1", "W0", "W1")
    mem = hc_memory.build(
        c,
        image,
        fetch,
        read,
        write,
        second,
        sample,
        f,
        store_value,
        rx="RX" if rx else V,
        linux=linux,
        pipeline=pipeline,
        expansion=expansion,
        timer_bits=0 if divider is not None or overlap else None,
    )
    if linux:
        hc_backplane.connect(
            c,
            image,
            dtb,
            mem,
            write,
            (state, active, pulse, chain, fork),
            scrub,
            fetch=fetch if overlap else None,
            pipeline=pipeline,
        )
        c.section = "memory"
    for p, x in zip(prior, mem["load_result"]):
        c.drive(p, x)
    connect("DIR", Or(write, active("W_DIR", "W_CHECK", "W_OFF")))
    for i, lane in enumerate(mem["lanes"]):
        connect(f"OE{i}_N", inv(Or(fetch, And(write, lane))))
    connect("STORE_OE_N", V)
    connect("PC_OE_N", V)

    c.section = "exceptions"
    # Latch cause and value on the transition to TRAP, while address,
    # instruction and fault qualifiers still belong to the faulting stage.
    illegal = state("BAD")
    bad_target = state("BAD_TARGET")
    bad_atom = state("BAD_ATOM")
    read_fault = Or(read, And(active("BAD_ATOM", "UNMAPPED_ATOM"), lr))
    write_fault = Or(write, And(active("BAD_ATOM", "UNMAPPED_ATOM"), inv(lr)))
    # IRQ is recognized at an instruction boundary, with PC already advanced.
    interrupt = active("IDLE", "PREFETCH") if overlap else state("IDLE")
    cause = c.const(1)
    for condition, code in [
        (illegal, 2),
        (bad_target, 0),
        (read_fault, 5),
        (write_fault, 7),
        (bad_atom, None),
        (state("BREAK"), 3),
        (interrupt, 7),
    ]:
        code_bits = (
            c.const(code, 4) if code is not None else c.mux(lr, c.const(6, 4), c.const(4, 4))
        )
        cause = c.mux(condition, cause[:4], code_bits) + [G] * 28
    cause = c.mux(state("CALL"), cause[:4], ["PRIV_M", "PRIV_M", G, V])
    fault_address = c.mux(Or(read_fault, write_fault), pc, addr)
    fault_address = c.mux(bad_target, fault_address, dest)
    fault_address = c.mux(illegal, fault_address, ir)
    fault_address = c.mux(Or(state("CALL"), interrupt), fault_address, c.const(0))
    code = c.reg("CAUSE_Q", cause + [interrupt], "CLK")
    cause_q = code[:4] + [G] * 27 + code[4:]
    tval_q = c.reg("TVAL_Q", fault_address, "CLK")
    csr = hc_csr.build(
        c,
        ir,
        pc,
        a,
        pulse("CSR_WRITE"),
        pulse("TRAP"),
        cause_q,
        tval_q,
        pulse("MRET"),
        sample=pulse("WB") if pipeline else None,
        timer_irq=mem["timer_irq"],
        time=mem["time"],
        linux=linux,
    )
    c.drive("PRIV_M", csr["machine"])
    next_pc = c.mux(mret, dest, csr["epc"])
    load_commit = G
    if pipeline:
        # R0/R1 latched data and metadata on the preceding falling edge.
        # Hold the address for a full release cycle. DB is isolated from D,
        # so write the final ordinary load during this otherwise idle cycle.
        load_commit = And(ld, Or(And(state("R0_END"), inv(mem["split"])), state("R1_END")))
        connect("WCLK", And(low, Or(active(*captures), load_commit)))
    if overlap:
        link = Or(jal, jalr)
        c.section = "pc_input"
        pc_input = c.mux(state("VECTOR"), next_pc, csr["vector"])
        pc_input = c.mux(state("BOOT"), pc_input, c.const(hc_memory.ROM_BASE))
        _dedicated_pc(c, pc_input)
        # Link writes still need the old PC + 4, and CSR changes must finish
        # before the next instruction. Store outputs turn off in W_OFF.
        parallel_pc = Or(
            load_commit, And(state("WB"), inv(Or(link, sys))), And(state("W_OFF"), inv(amo))
        )
        connect("PC_CLK", And(low, Or(active("BOOT", "ADV", "VECTOR"), parallel_pc)))
    else:
        c.tri(next_pc, data, state("ADV"))
        c.tri(csr["vector"], data, state("VECTOR"))
    c.section = "writeback"
    if not overlap:
        link = Or(jal, jalr)
    special = Or(link, ld, amo, md, sys)
    connect("ALU_OE_N", inv(And(state("WB"), inv(special))))
    c.tri(plus4, data, And(state("WB"), link))
    c.tri(product, data, And(state("WB"), md))
    c.tri(
        c.mux(sc, prior, [inv(atomic["sc_ok"])] + [G] * 31),
        data,
        Or(load_commit, And(state("WB"), Or(ld, amo))),
    )
    # CSRR* writes rd before changing the CSR, even when rs1 == rd.
    c.tri(csr["value"], data, And(state("WB"), sys))

    c.section = "sequencer"
    valid_imm = And(imm, Or(And(inv(eq(f, 1)), inv(rshift)), eq(f7, 0), And(rshift, eq(f7, 32))))
    valid_reg = And(reg, Or(eq(f7, 0), eq(f7, 1), And(eq(f7, 32), Or(eq(f, 0), rshift))))
    valid = Or(
        valid_imm,
        valid_reg,
        lui,
        auipc,
        jal,
        And(jalr, eq(f, 0)),
        And(branch, inv(eq(f[1:], 1))),
        And(ld, Or(inv(f[1]), eq(f, 2))),
        And(st, Or(eq(f, 0), eq(f, 1), eq(f, 2))),
        And(fence, eq(f[1:], 0)),
        And(amo, atomic["valid"]),
        And(sys, Or(csr["valid"], ecall, ebreak, And(csr["machine"], Or(mret, wfi)))),
    )
    edge("IDLE", "IDLE", mem["busy"])
    edge("IDLE", "TRAP", And(inv(mem["busy"]), csr["irq"]))
    edge("IDLE", "FETCH_DATA" if overlap else "FETCH_SET", And(inv(mem["busy"]), inv(csr["irq"])))
    decode = "OPA" if pipeline else "FETCH_END"
    if overlap:
        # Only normal RAM/ROM addresses reach this state. A newly pending
        # IRQ discards the fetched word. The PC stays at its restart address.
        fork("PREFETCH", csr["irq"], "TRAP", decode)
    else:
        chain("FETCH_SET", "FETCH_DATA")
    fork("FETCH_DATA", mem["fault"], "TRAP", decode)
    wb = "WB" if overlap else "WB_ADDR"
    if pipeline:
        # The address latch and operand registers are speculative only.
        # Invalid encodings cannot start a memory or architectural write.
        edge("OPA", "BAD", inv(valid))
        edge("OPA", "R0_SET", And(valid, ld))
        edge("OPA", "W_DIR", And(valid, st))
        edge("OPA", wb, And(valid, Or(alu, lui, auipc)))
        edge("OPA", "EXEC", And(valid, Or(jalr, jal, sys, fence, branch, md, amo)))
    elif overlap:
        fork("FETCH_END", valid, "OPA", "BAD")
        edge("OPA", "RS_GAP", inv(single))
        edge("OPA", "R0_SET", ld)
        edge("OPA", wb, Or(imm, lui, auipc))
        edge("OPA", "EXEC", Or(jalr, jal, sys, fence))
        chain("RS_GAP", "OPB")
        edge("OPB", wb, And(reg, inv(md)))
        edge("OPB", "W_DIR", st)
        edge("OPB", "EXEC", Or(branch, md, amo))
    else:
        fork("FETCH_END", valid, "RS1_SET", "BAD")
        chain("RS1_SET", "OPA", "RS1_END", "RS2_SET", "OPB", "EXEC")
    # Disjoint decisions. Misalignment is checked before any side effect.
    bad_pc = And(Or(jump, jalr, mret), next_pc[1])
    # Only SRAM supports atomic words. Reject MMIO and ROM before reading
    # any byte, including an SC with no matching reservation.
    ram_shift = hc_memory.RAM_BYTES.bit_length() - 1
    in_ram = mem["ram"] if linux else eq(addr[ram_shift:], hc_memory.RAM_BASE >> ram_shift)
    misaligned = Or(addr[0], addr[1])
    atom_bad = Or(misaligned, inv(in_ram))
    edge("EXEC", "BAD_TARGET", bad_pc)
    edge("EXEC", "BAD_ATOM", And(amo, misaligned))
    edge("EXEC", "UNMAPPED_ATOM", And(amo, inv(misaligned), inv(in_ram)))
    edge("EXEC", "CALL", ecall)
    edge("EXEC", "BREAK", ebreak)
    edge("EXEC", "MRET", And(mret, inv(bad_pc)))
    edge("EXEC", "M_START", md)
    edge("EXEC", "R0_SET", Or(G if overlap else ld, And(amo, inv(sc), inv(atom_bad))))
    edge("EXEC", "W_DIR", Or(G if overlap else st, And(atomic["sc_ok"], inv(atom_bad))))
    edge("EXEC", "ADV", Or(fence, wfi, And(branch, inv(bad_pc))))
    edge(
        "EXEC",
        wb,
        Or(
            G if overlap else alu,
            G if overlap else lui,
            G if overlap else auipc,
            And(link, inv(bad_pc)),
            And(sc, inv(atomic["sc_ok"]), inv(atom_bad)),
            And(sys, csr["valid"]),
        ),
    )
    chain("M_START", "M_GAP", "M_TICK")
    fork("M_TICK", done, wb, "M_TICK")
    for x in ("R", "W"):
        for i in ("0", "1"):
            beat = x + i
            fork(beat + "_SET", mem["fault"], "TRAP", beat)
            chain(beat, beat + "_END")
            if overlap:
                # Keep the full hold state. Change address only after both
                # memory and CPU drivers have been released on a split beat.
                split = mem["split"] if i == "0" else G
                end = beat + "_END"
                if i == "0":
                    edge(end, x + "_CHECK", split)
                if x == "R":
                    modify = And(amo, inv(lr))
                    edge(end, "W_DIR", And(inv(split), modify))
                    if pipeline:
                        edge(end, "RETIRE", And(inv(split), ld))
                        edge(end, wb, And(inv(split), lr))
                    else:
                        edge(end, wb, And(inv(split), inv(modify)))
                else:
                    edge(end, "W_OFF", inv(split))
            else:
                edge(beat + "_END", x + ("_CHECK" if i == "0" else "_OFF"))
        if overlap:
            chain(x + "_CHECK", x + "1_SET")
        else:
            fork(x + "_CHECK", mem["split"], x + "1_SET", x + "_OFF")
    chain("W_DIR", "W0_SET")
    if overlap:
        fork("W_OFF", amo, wb, "RETIRE")
        edge("WB", "CSR_WRITE", sys)
        edge("WB", "ADV", link)
        edge("WB", "RETIRE", inv(Or(sys, link)))
    else:
        fork("R_OFF", And(amo, inv(lr)), "W_DIR", wb)
        fork("W_OFF", amo, wb, "ADV")
        chain("WB_ADDR", "WB", "WB_OFF")
        fork("WB_OFF", sys, "CSR_WRITE", "ADV")
    chain("CSR_WRITE", "ADV")
    chain("MRET", "ADV")
    chain("ADV", "RETIRE")
    halt = Or(mem["poweroff"], mem["reboot"])
    edge("RETIRE", "STOP", halt)
    wait = And(wfi, csr["mtie"])
    edge("RETIRE", "SLEEP", And(inv(halt), wait))
    resume = And(inv(halt), inv(wait))
    if overlap:
        # Avoid speculative I/O. Fetch the resolved PC, never PC+4 before
        # a jump/store has committed. There is no persistent instruction cache.
        bits = (
            hc_memory.LINUX_RAM_BYTES.bit_length() - 1
            if linux
            else max(7, (len(image) - 1).bit_length())
        )
        legal = And(eq(pc[:2], 0), eq(pc[bits:], hc_memory.ROM_BASE >> bits))
        ready = And(legal, inv(mem["busy"]), inv(csr["irq"]))
        edge("RETIRE", "PREFETCH", And(resume, ready))
        edge("RETIRE", "IDLE", And(resume, inv(ready)))
    else:
        edge("RETIRE", "IDLE", resume)
    fork("SLEEP", csr["wake"], "IDLE", "SLEEP")
    edge("STOP", "STOP")
    for s in ("BAD", "BAD_TARGET", "BAD_ATOM", "UNMAPPED_ATOM", "CALL", "BREAK"):
        edge(s, "TRAP")
    fork("TRAP", eq(csr["vector"], 0), "UNHANDLED", "VECTOR")
    chain("VECTOR", "IDLE")
    edge("UNHANDLED", "UNHANDLED")
    if states != set(incoming) | {"RESET"}:
        raise ValueError("incomplete sequencer")
    for s in sorted(states):
        if s == "RESET":
            c.dff(state(s), G, "CLK", reset=V, preset="RESET_N")
        else:
            c.dff(state(s), Or(*incoming[s]), "CLK")
    if inputs:
        raise ValueError(f"unconnected datapath controls {sorted(inputs)}")
    outputs = []
    for key, wire in (
        ("TX", mem["tx"]),
        ("TX_BUSY", mem["busy"]),
        ("POWER_OFF", mem["poweroff"]),
        ("REBOOT", mem["reboot"]),
        ("FAULT", state("UNHANDLED")),
        ("HALTED", state("STOP")),
    ):
        outputs.append(c.drive(key, wire))
    if linux:
        outputs.append(c.drive("RX_READY", mem["rx_ready"]))
    onboard = divider is not None
    if overlap:
        _split_phase(c, low)
    if not onboard:
        c.distribute("CLK")
    for net in ("RESET_N", "IR31", "IR14"):
        c.distribute(net)
    if onboard:
        from hc_clock import install

        install(c, divider)
    if leds:
        import hc_led

        hc_led.install(c, dict(address=mem["address"], lanes=mem["lanes"], fetch=fetch,
                               read=read, write=write, second=second))
    if fast:
        from hc_fast import install as install_fast

        install_fast(c, overlap=overlap)
    inputs = (["RESET_N"] if onboard else ["CLK", "RESET_N"]) + (["RX"] if rx else [])
    board = c.finish(inputs, outputs)
    board["connectors"] = [header(rx, onboard=onboard)]
    board.update(
        rom_sha256=hashlib.sha256(image).hexdigest(),
        rom_bytes=len(image),
        source_sha256=hashes,
        datapath_inputs=base["ports"]["inputs"],
        opcode_outputs=[n for n in base["ports"]["outputs"] if n.startswith("OP")],
        states=sorted(state(s) for s in states),
        probes=dict(
            address=mem["address"],
            lanes=mem["lanes"],
            sample=sample,
            read=read,
            write=write,
            fetch=fetch,
            second=second,
            cause=cause_q,
            fault=mem["fault"],
        ),
    )
    if pipeline:
        board["pipeline"] = True
        board["probes"].update(load_commit=load_commit, read2=rb)
    if overlap:
        board["overlap"] = True
        board["probes"].update(pc_input=pc_input, irq=csr["irq"])
    if linux:
        board["connectors"].append(status_header())
        board["probes"]["rx_ready"] = "RX_READY"
    if expansion:
        import hc_io

        board["expansion"] = True
        board["ports"]["inputs"].extend(hc_io.INPUTS)
        board["ports"]["outputs"].extend(hc_io.OUTPUTS)
        board["ports"]["inout"] = hc_io.GPIO[:]
        board["connectors"].extend(hc_io.headers())
    return board
