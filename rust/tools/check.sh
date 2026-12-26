#!/usr/bin/env bash
# The Rust workspace's own checks, as scripts/check.sh runs them.
#   rust/tools/check.sh lint     format, lints, unit tests, dependencies and their licences
#   rust/tools/check.sh judge    the release binary beside the Python: every case, the shared
#                                functions, and the Python tests that call a command
# Where the host has no Rust toolchain a check says so and passes: the Python is what runs,
# and CI has one. The toolchain is cargo on PATH, else the one DEEPOPS_RUST_TOOLCHAIN names (a
# directory with rustup/ and cargo/ in it), by default ~/.cache/rust-toolchain.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
root="$(cd .. && pwd)"
own="${DEEPOPS_RUST_TOOLCHAIN:-${HOME}/.cache/rust-toolchain}"
if ! command -v cargo >/dev/null && [ -x "${own}/cargo/bin/cargo" ]; then
    export RUSTUP_HOME="${own}/rustup" CARGO_HOME="${own}/cargo" PATH="${own}/cargo/bin:${PATH}"
fi
if ! command -v cargo >/dev/null; then
    echo "summary: skipped, no Rust toolchain on this host (rust/PORTING.md, Decisions)"
    exit 0
fi
# On the scratch root's own disk, never beside the sources, which may be on shared storage:
# a build writes thousands of files. The runs of one account take turns in it.
if [ -z "${CARGO_TARGET_DIR:-}" ]; then
    # shellcheck source=scripts/deepops/scratch.sh
    . "${root}/scripts/deepops/scratch.sh"
    private_dir "$(scratch_root)"
    CARGO_TARGET_DIR="$(scratch_root)/rust-target"
    export CARGO_TARGET_DIR
fi
export CARGO_TERM_COLOR=never CARGO_BUILD_WARNINGS=deny
# One CPU's worth in scripts/check.sh, as every step of it is told in the same variable.
[ -z "${GOMAXPROCS:-}" ] || export CARGO_BUILD_JOBS="${GOMAXPROCS}"

case "${1:-}" in
lint)
    cargo fmt --check
    cargo clippy --workspace --all-targets --locked --quiet
    cargo test --workspace --locked --quiet
    if cargo deny --version >/dev/null 2>&1; then
        # The advisories need the network: "cargo deny check advisories", by hand.
        cargo deny --offline check bans licenses sources
    else
        echo "summary: dependencies not judged, no cargo-deny on this host"
    fi
    ;;
judge)
    if [ -z "${JUDGE_PYTHON:-}" ] && ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 9))' 2>/dev/null; then
        # uv has every version of Python; the reference is one it may fetch.
        JUDGE_PYTHON="$(uv python find 3.9 2>/dev/null || { uv python install --quiet 3.9 && uv python find 3.9; })"
        export JUDGE_PYTHON
    fi
    cargo build --release --locked --quiet
    export CLUSTER_TOOLS_BINARY="${CARGO_TARGET_DIR}/release/cluster-tools"
    python="${JUDGE_PYTHON:-/usr/bin/python3}"
    "${python}" tools/unicode_tables.py | cmp - crates/ct-text/src/unicode.rs
    "${python}" judge/test_host.py
    "${python}" judge/test_judge.py
    "${python}" judge/test_shadow.py
    "${python}" judge/judge.py run
    "${python}" judge/judge.py probe
    cd "${root}/tests/cluster-tools"
    # Every program the binary has whose Python tests call it from outside.
    for program in $("${CLUSTER_TOOLS_BINARY}" --list); do
        [ ! -e "test_${program}.py" ] || python3 ../lib/strict_unittest.py -q "test_${program}"
    done
    ;;
*)
    sed -n '2,5s/^# \{0,1\}//p' "${BASH_SOURCE[0]}" >&2
    exit 2
    ;;
esac
