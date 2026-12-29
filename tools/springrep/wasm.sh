#!/bin/sh
# Build the springrep adapter for WebAssembly, like build.sh: once as the kernel alone, and once with
# its reader of STEP files.
set -eu
here=$(realpath "$(dirname "$0")")
target=wasm32-wasip1
rustup toolchain install
rustup target add "$target"
for part in kernel step; do
  only=
  [ $part = step ] || only=--no-default-features
  sh "$here/build.sh" --target "$target" $only
  sh "$here/../wasm/smaller.sh" -O3 "target/$target/release/springrep-lupabench-adapter.wasm" "target/springrep-$part.wasm"
done
