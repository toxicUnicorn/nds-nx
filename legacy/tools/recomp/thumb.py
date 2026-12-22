"""Thumb (16-bit) instruction lowering. Same conventions as arm.py."""
from .common import COND, Insn

ALU = ["AND", "EOR", "LSL", "LSR", "ASR", "ADC", "SBC", "ROR", "TST", "NEG", "CMP", "CMN", "ORR", "MUL", "BIC", "MVN"]


def _r(n, pc):
    return "0x%08Xu" % pc if n == 15 else "c->r[%d]" % n


def _nz(e="res"):
    return "c->n = %s >> 31; c->z = %s == 0;" % (e, e)


def decode(h, addr, next_half=None):
    """Lower one Thumb instruction. BL is a pair of halfwords: pass the second as next_half."""
    pc = (addr + 4) & 0xFFFFFFFF
    ins = Insn(addr, 2, True, [])
    top = h >> 11
    rd, rs = h & 7, (h >> 3) & 7

    if top <= 2:  # LSL/LSR/ASR imm
        amt = (h >> 6) & 0x1F
        ins.code = ["{ uint32_t res = nds_shift_imm_c(c, c->r[%d], %d, %d); c->r[%d] = res; %s if (%d || %d) c->c = c->sc; }"
                    % (rs, top, amt, rd, _nz(), top, amt)]
        return ins
    if top == 3:  # ADD/SUB reg/imm3
        imm = bool(h & 0x400)
        sub = bool(h & 0x200)
        b = "%du" % ((h >> 6) & 7) if imm else "c->r[%d]" % ((h >> 6) & 7)
        ins.code = ["c->r[%d] = nds_%ss(c, c->r[%d], %s);" % (rd, "sub" if sub else "add", rs, b)]
        return ins
    if 4 <= top <= 7:  # MOV/CMP/ADD/SUB imm8
        r = (h >> 8) & 7
        imm = h & 0xFF
        ins.code = [{4: "c->r[%d] = %du; c->n = 0; c->z = %d;" % (r, imm, imm == 0),
                     5: "nds_subs(c, c->r[%d], %du);" % (r, imm),
                     6: "c->r[%d] = nds_adds(c, c->r[%d], %du);" % (r, r, imm),
                     7: "c->r[%d] = nds_subs(c, c->r[%d], %du);" % (r, r, imm)}[top]]
        return ins
    if (h >> 10) == 0x10:  # ALU
        op = ALU[(h >> 6) & 0xF]
        d, s = "c->r[%d]" % rd, "c->r[%d]" % rs
        simple = {"AND": "&", "EOR": "^", "ORR": "|"}
        if op in simple:
            ins.code = ["{ uint32_t res = %s %s %s; %s = res; %s }" % (d, simple[op], s, d, _nz())]
        elif op in ("LSL", "LSR", "ASR", "ROR"):
            st = ["LSL", "LSR", "ASR", "ROR"].index(op)
            ins.code = ["{ uint32_t res = nds_shift_reg_c(c, %s, %d, %s & 0xFF); %s = res; %s if (%s & 0xFF) c->c = c->sc; }"
                        % (d, st, s, d, _nz(), s)]
        elif op == "TST":
            ins.code = ["{ uint32_t res = %s & %s; %s }" % (d, s, _nz())]
        elif op == "BIC":
            ins.code = ["{ uint32_t res = %s & ~%s; %s = res; %s }" % (d, s, d, _nz())]
        elif op == "MVN":
            ins.code = ["{ uint32_t res = ~%s; %s = res; %s }" % (s, d, _nz())]
        elif op == "MUL":
            ins.code = ["{ uint32_t res = %s * %s; %s = res; %s }" % (d, s, d, _nz())]
        elif op == "NEG":
            ins.code = ["%s = nds_subs(c, 0, %s);" % (d, s)]
        elif op == "CMP":
            ins.code = ["nds_subs(c, %s, %s);" % (d, s)]
        elif op == "CMN":
            ins.code = ["nds_adds(c, %s, %s);" % (d, s)]
        elif op == "ADC":
            ins.code = ["%s = nds_adcs(c, %s, %s);" % (d, d, s)]
        elif op == "SBC":
            ins.code = ["%s = nds_sbcs(c, %s, %s);" % (d, d, s)]
        return ins
    if (h >> 10) == 0x11:  # hi register ops / BX / BLX
        op = (h >> 8) & 3
        d = (h & 7) | ((h >> 4) & 8)
        s = (h >> 3) & 0xF
        if op == 3:
            if h & 0x80:  # BLX reg
                ins.code = ["{ uint32_t t = %s; c->r[14] = 0x%08Xu;" % (_r(s, pc), (addr + 2) | 1),
                            "nds_call_indirect(c, t, 0x%08Xu); if (c->r[15] != 0x%08Xu) return; }" % (addr + 2, addr + 2)]
            else:
                ins.code = ["nds_bx(c, %s);" % _r(s, pc), "return;"]
                ins.ends = True
            return ins
        if op == 1:
            ins.code = ["nds_subs(c, %s, %s);" % (_r(d, pc), _r(s, pc))]
            return ins
        val = "%s + %s" % (_r(d, pc), _r(s, pc)) if op == 0 else _r(s, pc)
        if d == 15:
            ins.code = ["nds_jump(c, (%s) | 1);" % val, "return;"]
            ins.ends = True
        else:
            ins.code = ["c->r[%d] = %s;" % (d, val)]
        return ins
    if top == 9:  # LDR pc-relative
        a = ((pc & ~3) + (h & 0xFF) * 4) & 0xFFFFFFFF
        ins.code = ["c->r[%d] = RD32(0x%08Xu);" % ((h >> 8) & 7, a)]
        ins.literal = a
        return ins
    if (h >> 12) == 5:  # load/store register offset
        ro = (h >> 6) & 7
        op = (h >> 9) & 7
        ea = "c->r[%d] + c->r[%d]" % (rs, ro)
        ins.code = [["WR32(%s, c->r[%d]);", "WR16(%s, c->r[%d]);", "WR8(%s, c->r[%d]);",
                     "c->r[%d] = (uint32_t)(int8_t)RD8(%s);", "c->r[%d] = RD32R(%s);", "c->r[%d] = RD16(%s);",
                     "c->r[%d] = RD8(%s);", "c->r[%d] = (uint32_t)(int16_t)RD16(%s);"][op]
                    % ((ea, rd) if op < 3 else (rd, ea))]
        return ins
    if 12 <= top <= 17:  # load/store imm offset (word, byte, halfword)
        imm = (h >> 6) & 0x1F
        load = bool(h & 0x800)
        kind = {12: ("32", 4), 13: ("32", 4), 14: ("8", 1), 15: ("8", 1), 16: ("16", 2), 17: ("16", 2)}[top]
        ea = "c->r[%d] + %du" % (rs, imm * kind[1])
        rdfn = "RD32R" if kind[0] == "32" else "RD" + kind[0]
        ins.code = ["c->r[%d] = %s(%s);" % (rd, rdfn, ea) if load else "WR%s(%s, c->r[%d]);" % (kind[0], ea, rd)]
        return ins
    if top in (18, 19):  # SP-relative
        r = (h >> 8) & 7
        ea = "c->r[13] + %du" % ((h & 0xFF) * 4)
        ins.code = ["c->r[%d] = RD32R(%s);" % (r, ea) if top == 19 else "WR32(%s, c->r[%d]);" % (ea, r)]
        return ins
    if top in (20, 21):  # ADD rd, pc/sp, imm
        r = (h >> 8) & 7
        imm = (h & 0xFF) * 4
        ins.code = ["c->r[%d] = 0x%08Xu;" % (r, ((pc & ~3) + imm) & 0xFFFFFFFF) if top == 20
                    else "c->r[%d] = c->r[13] + %du;" % (r, imm)]
        return ins
    if (h >> 8) == 0xB0:  # ADD/SUB sp, imm
        imm = (h & 0x7F) * 4
        ins.code = ["c->r[13] %s= %du;" % ("-" if h & 0x80 else "+", imm)]
        return ins
    if (h & 0xF600) == 0xB400:  # PUSH / POP
        pop = bool(h & 0x800)
        regs = [i for i in range(8) if h & (1 << i)]
        extra = bool(h & 0x100)
        if pop:
            all_regs = regs + ([15] if extra else [])
            out = ["{ uint32_t ea = c->r[13];"]
            for i, r in enumerate(all_regs):
                out.append("uint32_t v%d = RD32(ea + %d);" % (r, 4 * i))
            out.append("c->r[13] = ea + %d;" % (4 * len(all_regs)))
            for r in regs:
                out.append("c->r[%d] = v%d;" % (r, r))
            if extra:
                out += ["nds_bx(c, v15);", "return;"]  # ARMv5 POP {pc} interworks
                ins.ends = True
            out.append("}")
        else:
            all_regs = regs + ([14] if extra else [])
            out = ["{ uint32_t ea = c->r[13] - %d;" % (4 * len(all_regs))]
            for i, r in enumerate(all_regs):
                out.append("WR32(ea + %d, c->r[%d]);" % (4 * i, r))
            out.append("c->r[13] = ea; }")
        ins.code = out
        return ins
    if (h >> 12) == 0xC:  # LDMIA / STMIA
        rb = (h >> 8) & 7
        regs = [i for i in range(8) if h & (1 << i)]
        load = bool(h & 0x800)
        out = ["{ uint32_t ea = c->r[%d];" % rb]
        for i, r in enumerate(regs):
            out.append(("c->r[%d] = RD32(ea + %d);" % (r, 4 * i)) if load else ("WR32(ea + %d, c->r[%d]);" % (4 * i, r)))
        if not (load and rb in regs):
            out.append("c->r[%d] = ea + %d;" % (rb, 4 * len(regs)))
        out.append("}")
        ins.code = out
        return ins
    if (h >> 8) == 0xDF:  # SWI
        ins.code = ["nds_swi(c, 0x%02Xu, 0x%08Xu);" % (h & 0xFF, (addr + 2) | 1)]
        return ins
    if (h >> 12) == 0xD and ((h >> 8) & 0xF) < 14:  # conditional branch
        off = ((h & 0xFF) ^ 0x80) - 0x80
        ins.cond = COND[(h >> 8) & 0xF]
        ins.branch = (pc + off * 2) & 0xFFFFFFFF
        ins.code = ["@B"]
        return ins
    if top == 28:  # B
        off = ((h & 0x7FF) ^ 0x400) - 0x400
        ins.branch = (pc + off * 2) & 0xFFFFFFFF
        ins.code = ["@B"]
        ins.ends = True
        return ins
    if top == 30 and next_half is not None and (next_half >> 11) in (29, 31):  # BL / BLX pair
        hi = ((h & 0x7FF) ^ 0x400) - 0x400
        tgt = (pc + (hi << 12) + ((next_half & 0x7FF) << 1)) & 0xFFFFFFFF
        ins.size = 4
        ins.code = ["c->r[14] = 0x%08Xu;" % ((addr + 4) | 1), "@CALL"]
        if (next_half >> 11) == 29:  # BLX: to ARM
            ins.call, ins.call_thumb = tgt & ~3, False
        else:
            ins.call, ins.call_thumb = tgt, True
        return ins
    ins.unknown = True
    ins.code = ["nds_interp_thumb(c, 0x%08Xu, 0x%04Xu); if (c->r[15] != 0x%08Xu) return;" % (addr, h, addr + 2)]
    return ins
