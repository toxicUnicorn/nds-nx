"""Shared pieces of the ARM and Thumb lowerings."""

COND = ["c->z", "!c->z", "c->c", "!c->c", "c->n", "!c->n", "c->v", "!c->v",
        "(c->c && !c->z)", "(!c->c || c->z)", "(c->n == c->v)", "(c->n != c->v)",
        "(!c->z && c->n == c->v)", "(c->z || c->n != c->v)", None, None]

SHIFT = ["LSL", "LSR", "ASR", "ROR"]


def reg(n, pc_value):
    """C expression for reading register n; r15 reads as a constant."""
    return "0x%08Xu" % pc_value if n == 15 else "c->r[%d]" % n


class Insn:
    """One decoded instruction: its C body and its control-flow effects."""

    def __init__(self, addr, size, thumb, code, cond=None):
        self.addr = addr
        self.size = size
        self.thumb = thumb
        self.code = code            # list of C statements
        self.cond = cond            # C condition, or None for always
        self.branch = None          # direct branch target (B)
        self.call = None            # direct call target (BL/BLX), with mode in call_thumb
        self.call_thumb = False
        self.ends = False           # no fall-through (unconditional branch, return, indirect jump)
        self.unknown = False

    def lines(self):
        body = self.code
        if self.cond:
            return ["if (%s) {" % self.cond] + ["    " + l for l in body] + ["}"]
        return list(body)
