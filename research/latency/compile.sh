#!/bin/sh
# Use a disposable checkout of kakehashi v1.1.0. The product never links this driver.
set -eu
here=$(CDPATH='' cd -- "$(dirname "$0")" && pwd)
cd "$1"
: "${CARGO_TARGET_DIR:?set an absolute path for CARGO_TARGET_DIR}"
case $CARGO_TARGET_DIR in /*) ;; *) exit 2 ;; esac
src=src/bin/biro-latency.rs
test ! -e "$src"
(set -C; cat "$here/direct.rs" > "$src")
trap 'rm -f "$src"' EXIT
target=$CARGO_TARGET_DIR/release
cargo build --locked --release --bin kakehashi
cc -O2 -c "$here/query.c" -o "$target/query.o"
cargo rustc --locked --release --bin biro-latency -- \
    -C link-arg="$target/query.o" -C link-arg=-Wl,--wrap=ts_query_new
cp "$target/biro-latency" "$target/direct"
