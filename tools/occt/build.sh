#!/bin/sh
# Build only this optional executable. No link to the Rust benchmark.
set -eu
prefix=$(realpath "${1:-/usr}")
out=${2:-target/occt-reference}
mkdir -p "$(dirname "$out")"
lib="$prefix/lib/$(gcc -print-multiarch)"
# GCC ignores a redundant -I /usr/include. Forcing it to the front with
# -isystem breaks the C++ <cmath> header's #include_next <math.h>.
g++ -O2 -std=c++17 -pthread -isystem "$prefix/include/opencascade" -I"$prefix/include" \
  "$(dirname "$0")/reader.cpp" -o "$out" -L"$lib" -Wl,--disable-new-dtags,-rpath,"$lib" \
  -lTKSTEP -lTKXSBase -lTKMesh -lTKBool -lTKBO -lTKPrim -lTKTopAlgo -lTKGeomAlgo -lTKBRep \
  -lTKG3d -lTKG2d -lTKGeomBase -lTKMath -lTKernel
if [ "${3:-}" = "--test-part" ] || [ "${3:-}" = "--probes" ]; then
  g++ -O2 -std=c++17 -isystem "$prefix/include/opencascade" \
    "$(dirname "$0")/test_part.cpp" -o "$(dirname "$out")/occt-test-part" \
    -L"$lib" -Wl,--disable-new-dtags,-rpath,"$lib" \
    -lTKSTEP -lTKXSBase -lTKBool -lTKBO -lTKPrim -lTKTopAlgo -lTKBRep \
    -lTKG3d -lTKG2d -lTKGeomBase -lTKMath -lTKernel
fi
if [ "${3:-}" = "--probes" ]; then
  # The kernel under test comes from its newest source (kernel.sh). Here the same adapter is
  # built with the installed release, so that its tests can run on every change.
  for program in probes kernel; do
    flag=$(echo "$program" | tr a-z A-Z)
    g++ -O2 -std=c++17 -pthread "-DLUPABENCH_$flag" -DLUPABENCH_STEP -isystem "$prefix/include/opencascade" -I"$prefix/include" \
      "$(dirname "$0")/reader.cpp" -o "$(dirname "$out")/occt-$program" -L"$lib" -Wl,--disable-new-dtags,-rpath,"$lib" \
      -lTKOffset -lTKFillet -lTKShHealing -lTKSTEP -lTKXSBase -lTKMesh -lTKBool -lTKBO -lTKPrim -lTKTopAlgo -lTKGeomAlgo -lTKBRep \
      -lTKG3d -lTKG2d -lTKGeomBase -lTKMath -lTKernel
  done
fi
