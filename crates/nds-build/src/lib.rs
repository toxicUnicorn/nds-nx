//! A DS cartridge to a Switch homebrew: what tools/build.py did, for the program a player runs.
pub mod build;
pub mod buildid;
pub mod icon;
pub mod nro;
pub mod report;
pub mod rominfo;
pub mod send;
pub mod toolchain;
#[cfg(test)]
#[path = "../../../core/src/prop.rs"]
mod prop;
#[cfg(test)]
mod testing;
