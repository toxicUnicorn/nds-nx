// The services for programs whose code is written over (tests/fuzz.py, a kept case with its calls written down;
// tests/optimisations.py): those of the tests without hardware, but what no module holds any more is interpreted,
// as a game's runtime does (machine.cpp). The other tests keep the strict ones: there it would be a fault.
#define arm_call_unknown stub_unknown
#define arm_bad_return stub_bad_return
#include "services_stub.cpp"
#undef arm_call_unknown
#undef arm_bad_return

void arm_call_unknown(ArmContext& c, uint32_t key) { arm_interpret(c, key); }
void arm_bad_return(ArmContext& c, uint32_t expected) {
    uint8_t there[4];
    if (nds_mem_read(c.cpu, c.pc & ~1u, there, sizeof there)) arm_interpret_to(c, c.pc, expected);
    if (c.pc != expected) stub_bad_return(c, expected);
}
