#!/bin/sh
# wasm.sh calls the compiler through this. The clang of Emscripten, 4.0.15 to 7.0.5, makes invalid
# jumps between nested exceptions in 2 of the 4,545 files. Only the reader of STEP files uses them, so
# they are compiled without their handlers. The program without the reader has nothing of this.
case "$*" in
  *ShapeUpgrade_ShapeDivide.cxx | *ShapeCustom_BSplineRestriction.cxx) set -- "$@" -fignore-exceptions ;;
esac
exec "$@"
