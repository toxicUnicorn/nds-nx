#!/usr/bin/env bash
# The core, from Linux or WSL: core/bin/nds-core, and nds-core.exe for Windows with it.
#   Needs Rust (https://rustup.rs). For Windows, Rust's own import libraries are fetched, from static.rust-lang.org.
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:$PATH"
keep="${XDG_CACHE_HOME:-$HOME/.cache}/nds-nx"; export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$keep/core}"
mkdir -p bin "$keep"
cargo build --release
install -m 755 "$CARGO_TARGET_DIR/release/nds-core" bin/

version=$(rustc --version | cut -d' ' -f2) target=x86_64-pc-windows-gnu
name="rust-mingw-$version-$target"
if [ ! -d "$keep/$name" ]; then
    (cd "$keep"; for f in "$name.tar.xz" "$name.tar.xz.sha256"; do curl -sSfO "https://static.rust-lang.org/dist/$f"; done
     sha256sum -c "$name.tar.xz.sha256" && tar xf "$name.tar.xz")
fi
rustup target add $target 2>/dev/null
libs=$(dirname "$(find "$keep/$name" -name libkernel32.a | head -1)")
start="$(rustc --print sysroot)/lib/rustlib/$target/lib/self-contained/crt2.o"
flags="-C linker-flavor=ld.lld -C target-feature=+crt-static -C strip=symbols -L native=$libs -C link-arg=$start"
for l in --start-group -lmingw32 -lmingwex -lmsvcrt -lgcc_eh -lgcc -lpthread -lkernel32 -luser32 -ladvapi32 --end-group; do
    flags="$flags -C link-arg=$l"
done
CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER=rust-lld CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS="$flags" cargo build --release --target $target
install -m 755 "$CARGO_TARGET_DIR/$target/release/nds-core.exe" bin/
ls -l bin
