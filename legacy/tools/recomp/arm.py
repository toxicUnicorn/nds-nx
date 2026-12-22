"""ARM (32-bit) instruction lowering for the ARM946E-S (ARMv5TE) and ARM7TDMI (ARMv4T).

Each instruction becomes a few C statements over the guest state `Cpu *c` (see runtime/include/nds/cpu.h).
Control flow is written as placeholders that gen.py resolves:
  @B         jump to insn.branch (a goto when it is inside the function, a tail call otherwise)
  @CALL      call insn.call and check that it came back to the next instruction
Anything not handled yet becomes a call to the interpreter fallback, so a build never fails on it.
"""
from .common import COND, SHIFT, Insn, reg

DP_OPS = ["AND", "EOR", "SUB", "RSB", "ADD", "ADC", "SBC", "RSC",
          "TST", "TEQ", "CMP", "CMN", "ORR", "MOV", "BIC", "MVN"]


def _ror(v, n):
    n &= 31
    return ((v >> n) | (v << (32 - n))) & 0xFFFFFFFF if n else v


def _operand2(w, pc, want_carry):
    """Returns (C expression, carry expression or None)."""
    if w & (1 << 25):
        rot = ((w >> 8) & 0xF) * 2
        imm = _ror(w & 0xFF, rot)
        carry = ("%d" % (imm >> 31)) if rot else None
        return "0x%08Xu" % imm, carry
    rm = w & 0xF
    st = (w >> 5) & 3
    if w & 0x10:  # shift by register
        rs = (w >> 8) & 0xF
        rmv = reg(rm, pc + 4)  # the PC reads 12 ahead with a register shift
        if want_carry:
            return "nds_shift_reg_c(c, %s, %d, %s & 0xFF)" % (rmv, st, reg(rs, pc + 4)), "c->sc"
        return "nds_shift_reg(%s, %d, %s & 0xFF)" % (rmv, st, reg(rs, pc + 4)), None
    amt = (w >> 7) & 0x1F
    rmv = reg(rm, pc)
    if st == 0 and amt == 0:
        return rmv, None
    if want_carry:
        return "nds_shift_imm_c(c, %s, %d, %d)" % (rmv, st, amt), "c->sc"
    return "nds_shift_imm(%s, %d, %d)" % (rmv, st, amt), None


def _write_pc_dp(value):
    return ["nds_jump(c, %s);" % value, "return;"]


def _data_processing(w, addr, pc, ins):
    op = (w >> 21) & 0xF
    s = bool(w & (1 << 20))
    rn = (w >> 16) & 0xF
    rd = (w >> 12) & 0xF
    logical = op in (0, 1, 8, 9, 12, 13, 14, 15)
    b, carry = _operand2(w, pc, s and logical)
    a = reg(rn, pc + (4 if (w & 0x10 and not w & (1 << 25)) else 0))
    name = DP_OPS[op]
    out = []
    if s and logical and carry:
        out.append("{ uint32_t op2 = %s; uint32_t sc = %s;" % (b, carry))
        b = "op2"
    else:
        out.append("{ uint32_t op2 = %s;" % b)
        b = "op2"
    exprs = {
        "AND": "%s & %s" % (a, b), "EOR": "%s ^ %s" % (a, b), "ORR": "%s | %s" % (a, b),
        "BIC": "%s & ~%s" % (a, b), "MOV": b, "MVN": "~%s" % b,
        "TST": "%s & %s" % (a, b), "TEQ": "%s ^ %s" % (a, b),
    }
    if name in exprs:
        out.append("uint32_t res = %s;" % exprs[name])
        if s:
            out.append("c->n = res >> 31; c->z = res == 0;")
            if carry:
                out.append("c->c = sc;")
    else:
        fn = {"ADD": ("nds_add", a, b), "CMN": ("nds_add", a, b), "SUB": ("nds_sub", a, b),
              "CMP": ("nds_sub", a, b), "RSB": ("nds_sub", b, a), "ADC": ("nds_adc", a, b),
              "SBC": ("nds_sbc", a, b), "RSC": ("nds_sbc", b, a)}[name]
        out.append("uint32_t res = %s%s(c, %s, %s);" % (fn[0], "s" if s else "", fn[1], fn[2]))
    if name not in ("TST", "TEQ", "CMP", "CMN"):
        if rd == 15:
            if s:
                out.append("nds_restore_spsr(c);")
            out += _write_pc_dp("res")
            ins.ends = ins.cond is None
        else:
            out.append("c->r[%d] = res;" % rd)
    out.append("}")
    return out


def _single_transfer(w, addr, pc, ins):
    load = bool(w & (1 << 20))
    wb = bool(w & (1 << 21))
    byte = bool(w & (1 << 22))
    up = bool(w & (1 << 23))
    pre = bool(w & (1 << 24))
    rn = (w >> 16) & 0xF
    rd = (w >> 12) & 0xF
    if w & (1 << 25):
        off, _ = _operand2(w & ~(1 << 25) & ~0x10, pc, False)
    else:
        off = "%du" % (w & 0xFFF)
    sign = "+" if up else "-"
    base = reg(rn, pc)
    out = ["{ uint32_t base = %s; uint32_t ea = base %s %s;" % (base, sign, off)]
    a = "ea" if pre else "base"
    if load:
        out.append("uint32_t v = %s;" % ("RD8(%s)" % a if byte else "RD32R(%s)" % a))
    else:
        out.append("%s(%s, %s);" % ("WR8" if byte else "WR32", a, reg(rd, pc + 4)))
    if (wb or not pre) and rn != 15:
        out.append("c->r[%d] = ea;" % rn)
    if load:
        if rd == 15:
            out += ["nds_bx(c, v);", "return;"]  # ARMv5: LDR pc interworks
            ins.ends = ins.cond is None
        else:
            out.append("c->r[%d] = v;" % rd)
    out.append("}")
    return out


def _halfword_transfer(w, addr, pc, ins):
    load = bool(w & (1 << 20))
    wb = bool(w & (1 << 21))
    imm = bool(w & (1 << 22))
    up = bool(w & (1 << 23))
    pre = bool(w & (1 << 24))
    rn = (w >> 16) & 0xF
    rd = (w >> 12) & 0xF
    sh = (w >> 5) & 3
    off = "%du" % (((w >> 4) & 0xF0) | (w & 0xF)) if imm else reg(w & 0xF, pc)
    out = ["{ uint32_t base = %s; uint32_t ea = base %s %s;" % (reg(rn, pc), "+" if up else "-", off)]
    a = "ea" if pre else "base"
    if load:
        rd_fn = {1: "RD16", 2: "(uint32_t)(int8_t)RD8", 3: "(uint32_t)(int16_t)RD16"}[sh]
        out.append("uint32_t v = %s(%s);" % (rd_fn, a))
    elif sh == 1:
        out.append("WR16(%s, %s);" % (a, reg(rd, pc + 4)))
    elif sh == 2:  # LDRD (ARMv5TE)
        out.append("c->r[%d] = RD32(%s); c->r[%d] = RD32(%s + 4);" % (rd, a, rd + 1, a))
    else:  # STRD
        out.append("WR32(%s, c->r[%d]); WR32(%s + 4, c->r[%d]);" % (a, rd, a, rd + 1))
    if (wb or not pre) and rn != 15:
        out.append("c->r[%d] = ea;" % rn)
    if load:
        out.append("c->r[%d] = v;" % rd)
    out.append("}")
    return out


def _block_transfer(w, addr, pc, ins):
    load = bool(w & (1 << 20))
    wb = bool(w & (1 << 21))
    user = bool(w & (1 << 22))
    up = bool(w & (1 << 23))
    pre = bool(w & (1 << 24))
    rn = (w >> 16) & 0xF
    regs = [i for i in range(16) if w & (1 << i)]
    n = len(regs) or 16
    if up:
        start = "base + 4" if pre else "base"
        new = "base + %d" % (4 * n)
    else:
        start = "base - %d" % (4 * n) if pre else "base - %d" % (4 * n - 4)
        new = "base - %d" % (4 * n)
    out = ["{ uint32_t base = c->r[%d]; uint32_t ea = %s;" % (rn, start)]
    if user:
        out.append("nds_user_bank_hint(c);")
    for i, r in enumerate(regs):
        if load:
            out.append("uint32_t v%d = RD32(ea + %d);" % (r, 4 * i))
        else:
            out.append("WR32(ea + %d, %s);" % (4 * i, reg(r, pc + 4)))
    # ARMv5: writeback is skipped when Rn is in the loaded list
    if wb and not (load and rn in regs):
        out.append("c->r[%d] = %s;" % (rn, new))
    if load:
        for r in regs:
            if r != 15:
                out.append("c->r[%d] = v%d;" % (r, r))
        if 15 in regs:
            out += ["nds_bx(c, v15);", "return;"]
            ins.ends = ins.cond is None
    out.append("}")
    return out


def decode(w, addr, ram_read32=None):
    """Lower one ARM instruction at addr. Returns an Insn."""
    cond = w >> 28
    pc = (addr + 8) & 0xFFFFFFFF
    ins = Insn(addr, 4, False, [], COND[cond])

    if cond == 0xF:
        # unconditional space: BLX imm, PLD
        if (w & 0x0E000000) == 0x0A000000:
            off = ((w & 0xFFFFFF) ^ 0x800000) - 0x800000
            tgt = (pc + off * 4 + ((w >> 23) & 2)) & 0xFFFFFFFF
            ins.call, ins.call_thumb = tgt, True
            ins.code = ["c->r[14] = 0x%08Xu;" % (addr + 4), "@CALL"]
            return ins
        if (w & 0x0D70F000) == 0x0550F000:  # PLD
            ins.code = ["/* pld */"]
            return ins
        return _unknown(ins, w)

    ins.cond = COND[cond]
    if (w & 0x0FFFFFF0) == 0x012FFF10:  # BX
        rm = w & 0xF
        if rm == 14:
            ins.code = ["nds_bx(c, c->r[14]);", "return;"]
        else:
            ins.code = ["nds_bx(c, %s);" % reg(rm, pc), "return;"]
        ins.ends = ins.cond is None
        return ins
    if (w & 0x0FFFFFF0) == 0x012FFF30:  # BLX reg
        ins.code = ["{ uint32_t t = %s; c->r[14] = 0x%08Xu;" % (reg(w & 0xF, pc), addr + 4),
                    "nds_call_indirect(c, t, 0x%08Xu); if (c->r[15] != 0x%08Xu) return; }" % (addr + 4, addr + 4)]
        return ins
    if (w & 0x0E000000) == 0x0A000000:  # B / BL
        off = ((w & 0xFFFFFF) ^ 0x800000) - 0x800000
        tgt = (pc + off * 4) & 0xFFFFFFFF
        if w & (1 << 24):
            ins.call = tgt
            ins.code = ["c->r[14] = 0x%08Xu;" % (addr + 4), "@CALL"]
        else:
            ins.branch = tgt
            ins.code = ["@B"]
            ins.ends = ins.cond is None
        return ins
    if (w & 0x0F000000) == 0x0F000000:  # SWI
        ins.code = ["nds_swi(c, 0x%06Xu, 0x%08Xu);" % (w & 0xFFFFFF, addr + 4)]
        return ins
    if (w & 0x0FFF0FF0) == 0x016F0F10:  # CLZ
        ins.code = ["c->r[%d] = nds_clz(%s);" % ((w >> 12) & 0xF, reg(w & 0xF, pc))]
        return ins
    if (w & 0x0FC000F0) == 0x00000090:  # MUL / MLA
        rd, rn, rs, rm = (w >> 16) & 0xF, (w >> 12) & 0xF, (w >> 8) & 0xF, w & 0xF
        e = "c->r[%d] * c->r[%d]" % (rm, rs)
        if w & (1 << 21):
            e += " + c->r[%d]" % rn
        ins.code = ["c->r[%d] = %s;" % (rd, e)]
        if w & (1 << 20):
            ins.code.append("c->n = c->r[%d] >> 31; c->z = c->r[%d] == 0;" % (rd, rd))
        return ins
    if (w & 0x0F8000F0) == 0x00800090:  # UMULL/UMLAL/SMULL/SMLAL
        hi, lo, rs, rm = (w >> 16) & 0xF, (w >> 12) & 0xF, (w >> 8) & 0xF, w & 0xF
        signed = bool(w & (1 << 22))
        t = "int64_t" if signed else "uint64_t"
        ct = "int32_t" if signed else "uint32_t"
        e = "(%s)(%s)c->r[%d] * (%s)(%s)c->r[%d]" % (t, ct, rm, t, ct, rs)
        if w & (1 << 21):
            e += " + (%s)(((uint64_t)c->r[%d] << 32) | c->r[%d])" % (t, hi, lo)
        ins.code = ["{ uint64_t m = (uint64_t)(%s); c->r[%d] = (uint32_t)m; c->r[%d] = (uint32_t)(m >> 32);" % (e, lo, hi)]
        if w & (1 << 20):
            ins.code.append("c->n = (uint32_t)(m >> 63); c->z = m == 0;")
        ins.code.append("}")
        return ins
    if (w & 0x0F900090) == 0x01000080:  # SMULxy / SMLAxy and friends (ARMv5TE DSP)
        return _unknown(ins, w)
    if (w & 0x0FB00FF0) == 0x01000090:  # SWP / SWPB
        rn, rd, rm = (w >> 16) & 0xF, (w >> 12) & 0xF, w & 0xF
        b = bool(w & (1 << 22))
        ins.code = ["{ uint32_t a = c->r[%d]; uint32_t v = %s(a); %s(a, c->r[%d]); c->r[%d] = v; }" % (
            rn, "RD8" if b else "RD32R", "WR8" if b else "WR32", rm, rd)]
        return ins
    if (w & 0x0E000090) == 0x00000090 and (w & 0x60):  # LDRH/STRH/LDRSB/LDRSH/LDRD/STRD
        ins.code = _halfword_transfer(w, addr, pc, ins)
        return ins
    if (w & 0x0FBF0FFF) == 0x010F0000:  # MRS
        ins.code = ["c->r[%d] = %s;" % ((w >> 12) & 0xF, "nds_get_spsr(c)" if w & (1 << 22) else "nds_get_cpsr(c)")]
        return ins
    if (w & 0x0DB0F000) == 0x0120F000:  # MSR
        if w & (1 << 25):
            v = "0x%08Xu" % _ror(w & 0xFF, ((w >> 8) & 0xF) * 2)
        else:
            v = reg(w & 0xF, pc)
        ins.code = ["nds_msr(c, %d, 0x%Xu, %s);" % ((w >> 22) & 1, (w >> 16) & 0xF, v)]
        return ins
    if (w & 0x0F000010) == 0x0E000010:  # MCR/MRC (CP15: caches, TCM, protection unit)
        l = (w >> 20) & 1
        rd = (w >> 12) & 0xF
        key = "0x%04Xu" % (((w >> 16) & 0xF) << 12 | (w & 0xF) << 8 | ((w >> 21) & 7) << 4 | ((w >> 5) & 7))
        ins.code = ["c->r[%d] = nds_cp15_read(c, %s);" % (rd, key)] if l else ["nds_cp15_write(c, %s, %s);" % (key, reg(rd, pc + 4))]
        return ins
    if (w & 0x0C000000) == 0x00000000:
        ins.code = _data_processing(w, addr, pc, ins)
        return ins
    if (w & 0x0C000000) == 0x04000000:
        if (w & 0x02000010) == 0x02000010:
            return _unknown(ins, w)  # undefined
        ins.code = _single_transfer(w, addr, pc, ins)
        return ins
    if (w & 0x0E000000) == 0x08000000:
        ins.code = _block_transfer(w, addr, pc, ins)
        return ins
    return _unknown(ins, w)


def _unknown(ins, w):
    ins.unknown = True
    ins.code = ["nds_interp_arm(c, 0x%08Xu, 0x%08Xu); if (c->r[15] != 0x%08Xu) return;" % (ins.addr, w, ins.addr + 4)]
    return ins
