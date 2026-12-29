#!/bin/sh
# Fetch the pinned training shards of one import source and extract its pool:
# imports.sh CACHE arcade|zero [PYTHON]. PYTHON needs PyArrow
# (requirements-import.txt). ARCADE is about 2.1 GB, Zero-to-CAD 0.4 GB. The
# files are third-party data (docs/suites.md has the credits): never commit or
# upload them.
set -eu
pins=$(realpath "$(dirname "$0")/../baselines")
tools=$(realpath "$(dirname "$0")")
name=$2
python=${3:-python3}
hub=https://huggingface.co/datasets
case $name in
  arcade) dataset=DeCoDELab/ARCADE revision=594e865b40b30e4e17ddfcfd566e4f2c6dda870d ;;
  zero) dataset=ADSKAILab/Zero-To-CAD-100k revision=48bcf0a8c6fbfb47a27f5662007c24dff8d754ae ;;
  *) echo "unknown source: $name" >&2; exit 1 ;;
esac
# A relative interpreter must survive the change of folder. Do not resolve its
# links: a virtual environment is one.
case $python in
  /*) ;;
  */*) python=$PWD/$python ;;
esac
mkdir -p "$1/sources"
cd "$1"
if [ -e "$name" ]; then
  echo "$name already exists in the cache" >&2
  exit 1
fi

# Shards are read, and the pool appears under its name, only once checked.
work=$(mktemp -d "$PWD/.import-XXXXXX")
trap 'rm -rf "$work"' EXIT
while read -r sum path; do
  case $path in "$name"/*) ;; *) continue ;; esac
  file=sources/$path
  if [ ! -e "$file" ]; then
    mkdir -p "$(dirname "$file")"
    curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
      --retry 5 --retry-all-errors --output "$file.part" "$hub/$dataset/resolve/$revision/${path#*/}"
    mv "$file.part" "$file"
  fi
  echo "$sum  $file" | sha256sum --check
  mkdir -p "$work/$(dirname "$file")"
  ln -s "$PWD/$file" "$work/$file"
done < "$pins/import-sources.sha256"

"$python" -B "$tools/suites.py" external --input "$work/sources/$name" --source "$name" \
  --revision "$revision" --count 1200 --output "$work/$name"
(cd "$work" && grep "  $name/" "$pins/import-v1.sha256" | sha256sum --check)
mv "$work/$name" .
