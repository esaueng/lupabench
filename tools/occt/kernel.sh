#!/bin/sh
# Build the adapter of Open CASCADE as a kernel under test. Run it in the checkout of Open
# CASCADE. It needs CMake.
#
# Only the parts that build, blend and mesh a solid are compiled, and those that read and write
# STEP files, which a job needs. They are linked into the adapter.
#
# `kernel.sh libraries` stops before the adapter. wasm.sh builds them for WebAssembly that way.
set -eu
here=$(realpath "$(dirname "$0")")
export CMAKE_BUILD_PARALLEL_LEVEL="${CMAKE_BUILD_PARALLEL_LEVEL:-$(nproc)}"
only=${1:-}
set --
for module in ApplicationFramework DataExchange Draw FoundationClasses ModelingAlgorithms \
  ModelingData Visualization; do
  set -- "$@" "-DBUILD_MODULE_$module=OFF"
done
# A release build leaves out the checks that turn an error into an exception, unless asked.
build=${OCCT_BUILD:-target/build}
${OCCT_CMAKE:-cmake} -S . -B "$build" "$@" "-DBUILD_ADDITIONAL_TOOLKITS=TKFillet;TKOffset;TKMesh;TKDESTEP" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_RELEASE_DISABLE_EXCEPTIONS=OFF -DBUILD_LIBRARY_TYPE=Static \
  -DBUILD_DOC_Overview=OFF -DUSE_FREETYPE=OFF -DUSE_TK=OFF -DUSE_OPENGL=OFF -DUSE_XLIB=OFF \
  -DINSTALL_DIR="$PWD/${OCCT_INSTALL:-target/usr}"
cmake --build "$build" --target install
# The one other thing that the adapter includes. A copy from an earlier build will do.
json=target/include/nlohmann/json.hpp
pinned() {
  echo "9bea4c8066ef4a1c206b2be5a36302f8926f7fdc6087af5d20b417d0cf103ea6  $json" | sha256sum --check "$@"
}
if ! pinned --status 2> /dev/null; then
  mkdir -p "$(dirname "$json")"
  curl --fail --silent --show-error --location --proto '=https' --retry 3 --output "$json" \
    https://github.com/nlohmann/json/releases/download/v3.11.3/json.hpp
  pinned --quiet
fi
[ "$only" != libraries ] || exit 0
# Many names in the adapter are old ones, because the reference is built with an older release.
g++ -O2 -std=c++17 -pthread -Wno-deprecated-declarations -DLUPABENCH_KERNEL -DLUPABENCH_STEP \
  -isystem target/usr/include/opencascade -isystem target/include "$here/reader.cpp" -o target/occt-lupabench-adapter \
  -Wl,--start-group target/usr/lib/lib*.a -Wl,--end-group -lpthread -ldl
