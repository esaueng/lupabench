# The pools of the scheduled runs. Sourced by qualify.sh and repeat.sh, which set
# $suite to the pool in hand and put their logs in $logs.

# The folder that `lupabench fetch` fills.
corpora=${LUPABENCH_CACHE:-$HOME/.cache/lupabench}

# macOS has a sha256sum with other options, or none.
[[ $(uname) != Darwin ]] || sha256sum() { shasum -a 256 "$@"; }

# Import output can name third-party files, and a kernel's message can repeat
# text from one, over several lines. The logs stay on this machine. A stage may
# show only lines that are known in advance: the checksums of pinned files, a
# curl exit code and the shard number. The reports hold counts only.
shown() {
  case $1 in
    prepare)
      grep -Fxf <(sed -E 's/^[0-9a-f]+  (.*)$/\1: OK\n\1: FAILED\nsources\/\1: OK\nsources\/\1: FAILED/' \
        baselines/import-*.sha256) "$2"
      grep -Eo '^curl: \([0-9]+\)' "$2"
      ;;
    campaign) grep -Ex 'running shard [0-9]+/[0-9]+' "$2" ;;
  esac
}

stage() {
  if [[ $suite != arcade && $suite != zero ]]; then
    "$1"
    return
  fi
  local log=$logs/$suite-$1.log status=0
  "$1" > "$log" 2>&1 || status=$?
  shown "$1" "$log"
  return "$status"
}

# Whether a pool, or with `quick/` its quick part, is the one that was published.
pinned() {
  (cd cache && grep -h "  ${1:-}$suite/" ../baselines/*-v*.sha256 | sha256sum --check)
}

# The quick check runs a fixed part of a generated pool.
part() {
  [[ -e cache/quick/$suite ]] ||
    python3 -B tools/quick.py select --suite "cache/$suite" --output "cache/quick/$suite" || return 1
  pinned quick/
}

prepare() {
  # A pool of an earlier run is used again.
  if [[ -e cache/$suite ]]; then
    # Files without a manifest that `lupabench` could check.
    pinned && { [[ $suite != abc ]] || (cd cache/abc && sha256sum --check --quiet files.sha256); }
    return
  fi
  case $suite in
    deepcad)
      # Only a tree that came with this receipt was fetched over HTTPS and verified.
      [[ -d $corpora/deepcad/data/cad_json && -e $corpora/deepcad/https-v1/data.sha256 ]] ||
        target/release/lupabench fetch deepcad --cache "$corpora"
      return
      ;;
    precision) python3 -B tools/suites.py precision --count 2000 --output cache/precision ;;
    boundary) python3 -B tools/precision.py --output cache/boundary ;;
    features) python3 -B tools/features.py --output cache/features ;;
    refusals) python3 -B tools/refusals.py --output cache/refusals ;;
    live) python3 -B tools/live.py --output cache/live ;;
    richer) python3 -B tools/richer.py --output cache/richer ;;
    larger) python3 -B tools/larger.py --output cache/larger ;;
    abc | abc-files)
      # The histories come from DeepCAD.
      (suite=deepcad && prepare) && python3 -B tools/abc_files.py "$corpora" cache
      ;;
    synthetic) python3 -B tools/suites.py synthetic --count 100000 --output cache/synthetic ;;
    *)
      # Checks its own pins.
      sh tools/imports.sh cache "$suite" target/import-venv/bin/python
      return
      ;;
  esac && pinned
}
