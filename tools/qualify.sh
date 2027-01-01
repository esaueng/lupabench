#!/bin/bash
# Prepare, run and report the pools of one kernel in kernels.toml:
#
#   qualify.sh KERNEL [POOL...]
#
# Without a pool it runs the generated ones. `tools/kernel.py run` builds what it needs and calls it
# from the repository root.
# QUICK=true runs a fixed part of the generated pools and holds it to the same.
# FULL=true runs every Synthetic case. COUNT is the number of DeepCAD cases. To compare two
# builds, `tools/kernel.py run --against` sets BEFORE=true for the first one, which is only
# run, and then AGAINST to its results, to which the second one is held.
# SMALLER is how many seconds each pool has to cut down what fails now (docs/cut-down.md).
#
# One failing pool never hides the others, and any failure fails the run.
# There is no `set -e`: every stage returns its status and the loop collects it.
set -u
kernel=$1
shift
count=${COUNT:-1000}
if [[ ! $count =~ ^[0-9]+$ ]] || ((10#$count == 0)); then
  echo "COUNT must be a positive integer: $count" >&2
  exit 1
fi
count=$((10#$count))
root=$PWD
cli=target/release/lupabench
reader=target/occt-reference
summary=${GITHUB_STEP_SUMMARY:-/dev/stdout}
quick=
[[ ${QUICK:-} != true ]] || quick=quick/
side=()
[[ ${BEFORE:-} != true ]] || side=(--before)
adapter=$(python3 -B tools/kernel.py adapter "$kernel" "${side[@]}") || exit 1
found=$(python3 -B tools/kernel.py others "$kernel") || exit 1
others=()
while read -r other; do [[ -z $other ]] || others+=(--other "$other"); done <<< "$found"
pools=$(python3 -B tools/kernel.py pools "$kernel" "$@") || exit 1
sha=$(git -C ".lupabench/$kernel${side:+.before}" rev-parse HEAD) || exit 1
machine=$(. /etc/os-release && echo "$ID-${VERSION_ID:-}") || exit 1
out=$(python3 -B tools/kernel.py place "$kernel" "${side[@]}") || exit 1
mkdir -p cache "$out" || exit 1

logs=$out
. tools/pools.sh

# From the cache with a relative path, so that no path of this machine lands in the ledger.
deepcad() {
  rm -rf "$out/deepcad"
  (cd "$corpora" && "$root/$cli" run --corpus deepcad/data/cad_json --adapter "$root/$adapter" \
    --split dev --count "$count" --seed 1 --jobs 4 --output "$root/$out/deepcad") > /dev/null
}

campaign() {
  local options=() shards=4
  case $suite in
    deepcad)
      deepcad
      return
      ;;
    # On a busy machine the reader needs seven minutes for one file. A limit near that would
    # exclude different files from run to run (docs/same-result.md).
    arcade | zero) options=(--reference-adapter "$reader" --count 1000 --timeout-ms 1800000) ;;
    # A slow kernel still has an answer. How long it takes is in the report.
    larger) options=(--timeout-ms 1800000) ;;
    synthetic)
      options=(--reference-adapter "$reader")
      if [[ ${FULL:-} == true ]]; then shards=48; else options+=(--count 1000); fi
      ;;
  esac
  [[ -z $quick ]] || shards=1
  python3 -B tools/campaign.py --suite "cache/$quick$suite" --cli "$cli" --adapter "$adapter" \
    --environment "$machine/$kernel-$sha" --shards "$shards" --jobs 4 \
    --output "$out/$suite" "${options[@]}"
}

report() {
  if [[ $suite == deepcad ]]; then
    cat "$out/deepcad/summary.md" >> "$summary"
    return
  fi
  local strict=() status=0
  [[ $held != strict || -n ${AGAINST:-} ]] || strict=(--require-strict)
  rm -rf "$out/$suite/report"
  python3 -B tools/report.py --suite "cache/$quick$suite" --campaign "$out/$suite" --cli "$cli" \
    --output "$out/$suite/report" "${strict[@]}" >> "$summary" || status=1
  [[ $suite != larger ]] ||
    python3 -B tools/growth.py --suite "cache/$suite" --ledger "$(ledger "$out")" --adapter "$adapter" \
      --output "$out/$suite/growth.json" >> "$summary" || status=1
  return "$status"
}

# Where a build has its ledger of the pool in hand.
ledger() {
  if [[ $suite == deepcad ]]; then echo "$1/deepcad/ledger.json"; else echo "$1/$suite/combined/ledger.json"; fi
}

# Hold every case to its verdict in the baseline of the kernel. The candidate holds case
# ids, verdicts and grades only: commit it to refresh the baseline, or as the first one.
gate() {
  local status=0 other= found baseline=$held
  found=$(ledger "$out")
  # The quick check has too few cases for a baseline.
  [[ -n $quick ]] ||
    "$cli" baseline --ledger "$found" --output "$out/$suite/baseline-candidate.json" || status=1
  if [[ $held == report && -z ${AGAINST:-} ]]; then
    echo "Only reported: the kernel has no baseline for this pool." >> "$summary"
    [[ -n $quick ]] || return "$status"
    # The quick check has to say whether something broke, so silence would mislead.
    echo "So nothing says what broke: give the pool a baseline, or compare with a build by \`--against\`." >> "$summary"
    return 1
  fi
  # A smaller sample misses cases of the baseline, and a larger one has cases that it
  # never saw. Neither is a regression. A baseline of DeepCAD always has 1,000.
  case $suite in
    deepcad) ((count == 1000)) || other="$count cases" ;;
    synthetic) [[ ${FULL:-} != true ]] || other="every case" ;;
  esac
  if [[ -n $other && -z ${AGAINST:-} ]]; then
    echo "::warning::$suite: gate skipped, the baseline holds 1000 cases and this run has $other"
    echo "Gate skipped: the baseline holds 1000 cases, and this run has $other." >> "$summary"
    return "$status"
  fi
  if [[ -n ${AGAINST:-} ]]; then
    baseline=$out/$suite/before.json
    "$cli" baseline --ledger "$(ledger "$AGAINST")" --output "$baseline" || return 1
    held=$(ledger "$AGAINST")
  elif [[ -n $quick ]]; then
    baseline=$out/$suite/expected.json
    python3 -B tools/quick.py expect --baseline "$held" --whole "cache/$suite" \
      --part "cache/$quick$suite" --ledger "$found" --output "$baseline" || return 1
    held=$baseline
  fi
  "$cli" gate --ledger "$found" --baseline "$baseline" 2> "$out/$suite/gate.txt" || status=1
  if [[ $suite == deepcad ]]; then
    # A kernel's cause can hold coordinates of the part. It ends with its line, which the file keeps,
    # and the change report names it without numbers.
    sed -E 's/^(lupabench gate: [^ ]+: [a-z, -]+ -> [a-z, -]+) \(.*/\1/' "$out/$suite/gate.txt" >&2
  else
    cat "$out/$suite/gate.txt" >&2
  fi
  changes "$held" || status=1
  return "$status"
}

# Explain what is worse or better. The gate and the strict report decide whether that fails.
changes() {
  local cases=cache/$quick$suite options=()
  [[ $suite != deepcad ]] || cases=$corpora/deepcad/data/cad_json
  case $suite in
    # Case names and causes of these can name a file or repeat text from one.
    arcade | zero) options=(--reference-adapter "$reader" --counts-only) ;;
    synthetic) options=(--reference-adapter "$reader") ;;
  esac
  # What is not shown is not cut down either.
  [[ $suite == arcade || $suite == zero ]] || options+=(--smaller "${SMALLER:-120}" "${others[@]}")
  python3 -B tools/changes.py --cli "$cli" --before "$1" --after "$(ledger "$out")" --name "$suite" \
    --cases "$cases" --adapter "$adapter" --output "$out/$suite/changes" "${options[@]}" >> "$summary"
}

# Which of the two decides depends on how the pool is held. The rates on found files are only
# reported (docs/roadmap.md).
judged() {
  local status=0
  stage report || status=1
  if [[ $suite == arcade || $suite == zero ]]; then
    [[ -z ${AGAINST:-} ]] || changes "$(ledger "$AGAINST")" || status=1
  elif [[ $held == strict && -z ${AGAINST:-} ]]; then
    changes strict || status=1
  else
    gate || status=1
  fi
  return "$status"
}

echo "Kernel $kernel at \`$sha\`${BEFORE:+, to compare with}" >> "$summary"
failed=()
while read -r suite held <&3; do
  [[ ${BEFORE:-} == true ]] || echo "### $suite" >> "$summary"
  if ! stage prepare || { [[ -n $quick ]] && ! part; }; then
    echo "The pool could not be prepared." >> "$summary"
    failed+=("$suite")
  elif ! stage campaign; then
    echo "The campaign did not finish." >> "$summary"
    failed+=("$suite")
  elif [[ ${BEFORE:-} != true ]]; then
    judged || failed+=("$suite")
  fi
done 3<<< "$pools"
[[ -z $quick || ${BEFORE:-} == true ]] || echo "The quick check took $SECONDS seconds." >> "$summary"
if ((${#failed[@]})); then
  echo "::error::failed: ${failed[*]}"
  exit 1
fi
