//! The recompiler's core: a DS cartridge's programs to code for another machine.
//!
//! `rom` reads the cartridge, `arm` decodes its instructions, `discover` finds its functions, `ir`
//! says what each one does, `cpp` writes that as C++ against ndskit/runtime/arm.h, and `recompile`
//! puts it all together. A backend needs only `ir`.
//!
//! ndskit (Python) is the reference: asked to look no further than it does (`Options::rounds` = 1),
//! the core writes the same C++ byte for byte (`core/tests/compare.py`).
pub mod arm;
pub mod cpp;
pub mod discover;
pub mod ir;
pub mod locals;
pub mod memory;
pub mod recompile;
pub mod rom;
#[cfg(test)]
mod prop;
#[cfg(test)]
mod prop_tests;
