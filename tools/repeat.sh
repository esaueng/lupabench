#!/bin/bash
# Test that the benchmark gives the same result twice, for one kernel in kernels.toml
# (docs/same-result.md).
#
#   repeat.sh KERNEL here              two runs of each pool on this machine
#   repeat.sh KERNEL elsewhere FOLDER  one run, beside the first run of another machine
#
# Each leaves its first run in results/repeat/KERNEL/share, which is the FOLDER for the
# other machine. Run it from the repository root, with LupaBench, the reader and the
# kernel (tools/kernel.py build) built from the same commits on both. It runs the pools that the kernel has. IMPORTS=true adds the STEP imports.
# Without target/occt-reference only the pools that need no reader are run.
#
# DeepCAD and the imports are third-party data. Only case ids and verdicts of those
# leave the machine, and the output of the imports is counts.
set -u
kernel=$1 mode=$2 theirs=${3:-}
cli=target/release/lupabench
reader=target/occt-reference
summary=${GITHUB_STEP_SUMMARY:-/dev/null}
adapter=$(python3 -B tools/kernel.py adapter "$kernel") || exit 1
source=$kernel@$(git -C ".lupabench/$kernel" rev-parse HEAD) || exit 1
out=results/repeat/$kernel
logs=$out
share=$out/share
mkdir -p cache "$share/pools" || exit 1
. tools/pools.sh

third_party() { [[ $suite == deepcad || $suite == arcade || $suite == zero ]]; }

# The options that select the cases of a pool.
choose() {
  case $suite in
    deepcad)
      cases=(--corpus "$corpora/deepcad/data/cad_json" --count 1000 --seed 1)
      ;;
    # Far more than the slowest file needs, as in qualify.sh.
    arcade | zero) cases=(--suite "cache/$suite" --count 1000 --timeout-ms 1800000) ;;
    synthetic) cases=(--suite cache/synthetic --count 1000) ;;
    *) cases=(--suite "cache/$suite") ;;
  esac
  cases+=(--jobs 4)
}

run() {
  local adapters=(--adapter "$adapter")
  case $suite in
    synthetic | arcade | zero) adapters+=(--reference-adapter "$reader") ;;
  esac
  python3 -B tools/repeat.py run --cli "$cli" "${adapters[@]}" --source "$source" \
    --output "$out/$1/$suite" -- "${cases[@]}"
}
first() { run first; }
second() { run second; }

compared() {
  local text=$logs/$suite.md log=$logs/$suite-compare.log status=0
  third_party && set -- "$@" --private
  python3 -B tools/repeat.py compare --name "$suite" --output "$out/report/$suite" \
    "$@" > "$text" 2> "$log" || status=$?
  case $suite in
    # Only the counts of an import may be shown.
    arcade | zero) grep -E '^(### |[0-9,]+ (cases\.|results )|The judge ran )' "$text" ;;
    *)
      cat "$text"
      cat "$log" >&2
      ;;
  esac | tee -a "$summary"
  return "$status"
}

hand_over() {
  if third_party; then
    "$cli" baseline --ledger "$out/first/$suite/ledger.json" --output "$share/$suite.json"
    return
  fi
  # The Synthetic pool is large, and needs a reader, which only Linux machines have.
  [[ $suite == synthetic ]] || cp -R "cache/$suite" "$share/pools/" || return
  mv "$out/first/$suite" "$share/$suite"
}

# A hosted machine has too little room for the import pools and all their answers. Nothing
# reads a pool again after its comparison.
make_room() {
  [[ ${GITHUB_ACTIONS:-} == true ]] || return 0
  rm -rf "$out/first/$suite" "$out/second/$suite" "cache/sources/$suite"
  [[ $suite != deepcad ]] || rm -rf "$corpora/deepcad"
  echo "$suite: done, $(df -Pk . | awk 'NR == 2 { printf "%.1f GB", $4 / 1e6 }') free"
}

# The generators use the math functions of the machine. Where those give other last
# digits, the pool of the first machine is used.
ready() {
  stage prepare && return
  [[ $mode == elsewhere && -d $theirs/pools/$suite ]] || return
  echo "$suite: generated differently here, so copied from the first machine" | tee -a "$summary"
  rm -rf "cache/$suite" && cp -R "$theirs/pools/$suite" cache/ && pinned
}

twice() {
  stage first && stage second || return
  local status=0
  compared "$out/first/$suite" "$out/second/$suite" --same-machine || status=1
  hand_over || status=1
  return "$status"
}

beside() {
  stage first || return
  local status=0
  if third_party; then
    compared "$theirs/$suite.json" "$out/first/$suite" || status=1
  else
    compared "$theirs/$suite" "$out/first/$suite" --cli "$cli" -- "${cases[@]}" || status=1
  fi
  hand_over || status=1
  return "$status"
}

case $mode in
  here) work=twice ;;
  elsewhere) work=beside ;;
  *)
    echo "here or elsewhere?" >&2
    exit 2
    ;;
esac
suites=(precision boundary features refusals live richer deepcad)
if [[ -x $reader ]]; then
  suites+=(synthetic)
  [[ ${IMPORTS:-} != true ]] || suites+=(imports)
fi
pools=$(python3 -B tools/kernel.py pools "$kernel" "${suites[@]}") || exit 1
failed=()
while read -r suite _ <&3; do
  choose
  if ! ready; then
    failed+=("$suite (could not be prepared)")
  elif ! "$work"; then
    failed+=("$suite")
  fi
  make_room
done 3<<< "$pools"
if ((${#failed[@]})); then
  printf 'Failed: %s\n' "${failed[@]}" >> "$summary"
  echo "::error::failed: ${failed[*]}"
  exit 1
fi
