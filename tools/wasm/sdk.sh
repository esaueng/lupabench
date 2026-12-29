#!/bin/sh
# Install Emscripten in .lupabench, and nowhere else, and print its folder. It compiles Open CASCADE
# for WebAssembly, and its wasm-opt makes the programs of the other kernels smaller.
set -eu
version=7.0.5
commit=5ae2b4675db7bf3f066f9b2c74f6e45837e2c0dd
folder=$(realpath "$(dirname "$0")/../..")/.lupabench/.sdk/emsdk-$version
if [ ! -e "$folder/.installed" ]; then
  rm -rf "$folder"
  mkdir -p "$folder"
  {
    git -C "$folder" init --quiet
    git -C "$folder" fetch --quiet --depth 1 https://github.com/emscripten-core/emsdk "$commit"
    git -C "$folder" checkout --quiet --detach FETCH_HEAD
    "$folder/emsdk" install "$version"
    "$folder/emsdk" activate --embedded "$version"
    rm -rf "$folder/downloads"
  } >&2
  touch "$folder/.installed"
fi
echo "$folder"
