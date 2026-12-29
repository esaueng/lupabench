#!/bin/sh
# smaller.sh LEVEL FROM TO: what wasm-opt makes of a program that Rust built. The program says itself
# which extensions of WebAssembly it uses.
set -eu
sdk=$(sh "$(dirname "$0")/sdk.sh")
"$sdk/upstream/bin/wasm-opt" "$1" --strip-debug --strip-producers "$2" -o "$3"
