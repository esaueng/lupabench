#!/bin/sh
# Build the adapter of Open CASCADE for WebAssembly with Emscripten, which Open CASCADE supports. Run it
# in the checkout of Open CASCADE, like kernel.sh. It makes two programs: the kernel alone, and one that
# reads STEP files too. The linker leaves out what a program does not use.
set -eu
here=$(realpath "$(dirname "$0")")
sdk=$(sh "$here/../wasm/sdk.sh")
export PATH="$sdk/upstream/emscripten:$PATH" EM_CONFIG="$sdk/.emscripten"
flags="-fwasm-exceptions"
# Open CASCADE uses a lock without naming its header. Other libraries bring it along.
CMAKE_CXX_COMPILER_LAUNCHER="sh;$here/wasm-compiler.sh" \
  CXXFLAGS="$flags -include mutex" CFLAGS="$flags" OCCT_CMAKE="emcmake cmake" \
  OCCT_BUILD=target/wasm-build OCCT_INSTALL=target/wasm-usr \
  sh "$here/kernel.sh" libraries
for part in kernel step; do
  step=
  [ $part = kernel ] || step=-DLUPABENCH_STEP
  # A program has eight megabytes of stack on the desktop as well.
  em++ -O2 -std=c++17 $flags -Wno-deprecated-declarations -DLUPABENCH_KERNEL $step \
    -isystem target/wasm-usr/include/opencascade -isystem target/include "$here/reader.cpp" \
    -o "target/occt-$part.wasm" -sSTANDALONE_WASM -sALLOW_MEMORY_GROWTH -sMAXIMUM_MEMORY=4GB -sSTACK_SIZE=8MB \
    -Wl,--start-group target/wasm-usr/lib/lib*.a -Wl,--end-group
done
