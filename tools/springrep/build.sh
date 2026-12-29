#!/bin/sh
# Build the springrep adapter. Run it in the checkout of springrep, .lupabench/springrep or
# .lupabench/springrep.before: that one is built in, its pinned toolchain applies, and the
# adapter is left there, in target/release. More options go to cargo.
set -eu
here=$(realpath "$(dirname "$0")")
# Two checkouts are compared with each other, so each gets a package of its own. The paths in
# Cargo.toml count from there.
package=target/adapter
mkdir -p "$package"
ln -sfn "$here/src" "$package/src"
cp "$here/Cargo.toml" "$package/Cargo.toml"
# Everything but springrep has the version that LupaBench locks. Springrep's own version is
# in a lockfile too, so this one is made anew for each build.
cp "$here/../../Cargo.lock" "$package/Cargo.lock"
rustup toolchain install
cargo build --release --manifest-path "$package/Cargo.toml" --target-dir target "$@"
