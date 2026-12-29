#!/bin/sh
# Build the Remus adapter for WebAssembly. Run it in the checkout of Remus, which stays as it is: the build
# uses a copy. It makes two programs: the kernel alone, and one that reads STEP files too.
#
# An adapter without the feature `step` does not compile for WebAssembly, so the copy gets wasm.patch.
#
# The settings are those of the package that Remus ships for browsers (xtask/src/wasm.rs and
# crates/wasm/Cargo.toml there).
set -eu
here=$(realpath "$(dirname "$0")")
target=wasm32-wasip1
copy=target/wasm-source
rm -rf "$copy"
mkdir -p "$copy"
# With the times of the commit and of the patch, so that a second build compiles nothing again.
git archive HEAD | tar x -C "$copy"
if ! grep -q '^step = ' "$copy/tools/lupabench-adapter/Cargo.toml"; then
  patch --quiet --fuzz=0 --strip=1 --directory="$copy" < "$here/wasm.patch"
  sed -n 's|^+++ b/||p' "$here/wasm.patch" | while read -r file; do
    touch --reference="$here/wasm.patch" "$copy/$file"
  done
fi
flags=$(printf -- '-C\037target-feature=+simd128')
for part in kernel step; do
  features=remus-math/wasm-fused-arithmetic
  [ $part = kernel ] || features=$features,step
  (
    cd "$copy"
    rustup toolchain install
    rustup target add "$target"
    CARGO_ENCODED_RUSTFLAGS=$flags cargo build --release --locked -p remus-lupabench-adapter \
      --no-default-features --features "$features" --target "$target" --target-dir ../wasm
  )
  sh "$here/../wasm/smaller.sh" -Oz "target/wasm/$target/release/remus-lupabench-adapter.wasm" "target/remus-$part.wasm"
done
