#!/usr/bin/env bash
# The Rust workspace's own checks, as scripts/check.sh runs them.
#   rust/tools/check.sh lint     format, lints, unit tests, dependencies and their licences
#   rust/tools/check.sh judge [PROGRAM...]   the release binary beside the Python: the cases of these
#                                programs, or of each that is not judged as it is now, the shared
#                                functions, and the Python tests that call a command; records what
#                                differed nowhere (rust/tools/judged.py): a batch job, sbatch -c 16
#   rust/tools/check.sh whole    the same for every program
#   rust/tools/check.sh ready    says which programs run in Python by what differs from origin/main,
#                                and warns of one the site runs in Rust; refuses nothing: seconds
#   rust/tools/check.sh far [SECONDS [PROGRAM...]]   what no check runs, for a batch job (sbatch -c 48,
#                                half an hour and SECONDS): the cases of these programs, or of each that
#                                is judged as it is, with other values and in other zones, and the readers
#                                fuzzed so long (900); records nothing, a find becomes a case
# Where the host has no Rust toolchain a check says so and passes: the Python is what runs,
# and CI has one. The toolchain is cargo on PATH, else the one DEEPOPS_RUST_TOOLCHAIN names (a
# directory with rustup/ and cargo/ in it), by default ~/.cache/rust-toolchain.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
root="$(cd .. && pwd)"
# Whoever changes no Rust waits for none of this: main's rust/ was held to it when it came.
if [ "${1:-}" = lint ]; then
    main="$(git merge-base HEAD origin/main 2>/dev/null || true)"
    if [ -n "${main}" ] && git diff --quiet "${main}" -- . && [ -z "$(git ls-files --others --exclude-standard -- .)" ]; then
        echo "summary: nothing under rust/ differs from origin/main"
        exit 0
    fi
fi
if [ "${1:-}" = ready ]; then  # it reads git and the record alone
    [ ! -d "${root}/.venv/bin" ] || export PATH="${root}/.venv/bin:${PATH}"
    exec python3 tools/judged.py ready
fi
own="${DEEPOPS_RUST_TOOLCHAIN:-${HOME}/.cache/rust-toolchain}"
if ! command -v cargo >/dev/null && [ -x "${own}/cargo/bin/cargo" ]; then
    export RUSTUP_HOME="${own}/rustup" CARGO_HOME="${own}/cargo" PATH="${own}/cargo/bin:${PATH}"
fi
if ! command -v cargo >/dev/null; then
    echo "summary: skipped, no Rust toolchain on this host (rust/PORTING.md, Decisions)"
    exit 0
fi
# On the scratch root's own disk, never beside the sources, which may be on shared storage:
# a build writes thousands of files. The runs of one account take turns in it, to their end: cargo's
# own lock is held while it builds alone, and two checkouts give their crates the same file names, so
# the tests of one could run, or miss, what the other had just built.
if [ -z "${CARGO_TARGET_DIR:-}" ]; then
    # shellcheck source=scripts/deepops/scratch.sh
    . "${root}/scripts/deepops/scratch.sh"
    private_dir "$(scratch_root)"
    CARGO_TARGET_DIR="$(scratch_root)/rust-target"
    export CARGO_TARGET_DIR
    exec 9>"${CARGO_TARGET_DIR}.lock"
    flock 9
fi
export CARGO_TERM_COLOR=never CARGO_BUILD_WARNINGS=deny
# One CPU's worth in scripts/check.sh, as every step of it is told in the same variable.
[ -z "${GOMAXPROCS:-}" ] || export CARGO_BUILD_JOBS="${GOMAXPROCS}"

case "${1:-}" in
lint)
    [ ! -d "${root}/.venv/bin" ] || export PATH="${root}/.venv/bin:${PATH}"
    python3 tools/port_map.py check
    python3 tools/shared_tables.py check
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
judge | whole)
    # The tools and the tests run by the checkout's own Python, as in scripts/check.sh.
    [ ! -d "${root}/.venv/bin" ] || export PATH="${root}/.venv/bin:${PATH}"
    if [ -z "${JUDGE_PYTHON:-}" ] && ! /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info[:2] != (3, 9))' 2>/dev/null; then
        # uv has every version of Python; the reference is one it may fetch.
        JUDGE_PYTHON="$(uv python find 3.9 2>/dev/null || { uv python install --quiet 3.9 && uv python find 3.9; })"
        export JUDGE_PYTHON
    fi
    python="${JUDGE_PYTHON:-/usr/bin/python3}"
    names=("${@:2}")
    if [ "$1" = judge ] && [ "${#names[@]}" = 0 ]; then
        open="$(python3 tools/judged.py open)"
        if [ -z "${open}" ]; then
            echo "summary: every program is judged as it is"
            exit 0
        fi
        mapfile -t names <<<"${open}"
    fi
    # Most cases wait more than they compute.
    export JUDGE_JOBS="${JUDGE_JOBS:-$((3 * $(nproc)))}"
    run="$(mktemp -d)"
    trap 'rm -rf "${run}"' EXIT
    python3 tools/judged.py begin "${names[@]}" | tee "${run}/told"
    cargo build --release --locked --quiet
    export CLUSTER_TOOLS_BINARY="${CARGO_TARGET_DIR}/release/cluster-tools"
    {
        "${python}" tools/unicode_tables.py | cmp - crates/ct-text/src/unicode.rs
        "${python}" judge/test_host.py
        "${python}" judge/test_judge.py
        python3 judge/test_judged.py
        "${python}" judge/test_shadow.py
        # What differs is left out of the record below; the rest stands.
        "${python}" judge/judge.py run "${names[@]}" --told "${run}/cases.json" || [ -s "${run}/cases.json" ]
        # A shared function that differs (3) keeps back who loads its module, nobody else.
        for seed in 1 2 3; do "${python}" judge/judge.py probe --seed "${seed}" || [ $? = 3 ]; done
        # The Python tests that call a program from outside, for those the binary has.
        for program in $("${CLUSTER_TOOLS_BINARY}" --list); do
            if [ -e "${root}/tests/cluster-tools/test_${program}.py" ] && [[ "${#names[@]}" = 0 || " ${names[*]} " = *" ${program} "* ]]; then
                (cd "${root}/tests/cluster-tools" && python3 ../lib/strict_unittest.py -q "test_${program}")
            fi
        done
    } 2>&1 | tee -a "${run}/told"
    python3 tools/judged.py record "${run}"
    ;;
far)
    python="${JUDGE_PYTHON:-/usr/bin/python3}"
    export JUDGE_JOBS="${JUDGE_JOBS:-$((3 * $(nproc)))}"
    # Another day, other values; FAR_SHIFT makes those of a day again.
    shift_by="${FAR_SHIFT:-$(($(date +%s) / 86400))}"
    echo "far: the values of FAR_SHIFT=${shift_by}"
    names=("${@:3}")
    if [ "${#names[@]}" = 0 ]; then
        # One whose port is behind its Python differs by that, which is known.
        open="$([ ! -d "${root}/.venv/bin" ] || export PATH="${root}/.venv/bin:${PATH}"; python3 tools/judged.py open)"
        for path in judge/cases/[a-z]*.py; do
            name="$(basename "${path}" .py)"
            grep -qxF "${name}" <<<"${open}" || names+=("${name}")
        done
        echo "far: ${#names[@]} programs that are judged as they are; not these: ${open//$'\n'/ }"
        if [ "${#names[@]}" = 0 ]; then
            echo "far: nothing to run: judge them first (tools/check.sh judge), or name those to run" >&2
            exit 2
        fi
    fi
    cargo build --release --locked --quiet
    export CLUSTER_TOOLS_BINARY="${CARGO_TARGET_DIR}/release/cluster-tools"
    failed=0
    "${python}" judge/judge.py run "${names[@]}" --shift "${shift_by}" || failed=1
    # One zone with a summer time behind UTC, and one with quarters of an hour ahead of it.
    for zone in America/New_York Pacific/Chatham; do
        "${python}" judge/judge.py run "${names[@]}" --zone "${zone}" || failed=1
    done
    for seed in $(seq "${shift_by}" $((shift_by + 20))); do
        "${python}" judge/judge.py probe --seed "${seed}" || failed=1
    done
    if cargo fuzz --version >/dev/null 2>&1; then
        "${python}" fuzz/run.py "${CARGO_TARGET_DIR}/fuzz" "${2:-900}" || failed=1
        "${python}" judge/judge.py probe --corpus "${CARGO_TARGET_DIR}/fuzz/corpus" || failed=1
    else
        echo "summary: nothing fuzzed, no cargo-fuzz on this host (cargo install cargo-fuzz --locked)"
    fi
    exit "${failed}"
    ;;
*)
    sed -n '2,15s/^# \{0,1\}//p' tools/check.sh >&2
    exit 2
    ;;
esac
