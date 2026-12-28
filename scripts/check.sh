#!/usr/bin/env bash
# Every repository check, in one place: pre-commit, CI and people all run this.
#   scripts/check.sh          everything
#   scripts/check.sh --fast   the quick subset pre-commit runs on each commit (style,
#                             generated docs, linters, sensitive data, the unit tests
#                             the change reaches, ansible-lint of the roles and
#                             playbooks it changes); CI runs everything
#   scripts/check.sh --config the steps that judge the site config (config_step below):
#                             scripts/push.sh, for a tree that passed the full check with
#                             another commit of the config
#   scripts/check.sh --missing-tools   the packages of the tools it needs that are missing
#   scripts/check.sh --help   these lines
#
# The checks are independent, so they run in parallel (CHECK_JOBS at a time, default
# this run's share of the CPUs it may use: cluster_tools.cpus.usable(), which a login
# node's per-person CPU quota caps, divided among the checks this person runs at the same
# time): the run takes about as long as its slowest check, not their sum. Each check is
# one CPU's worth: the tools inside it are told so (PYTHON_CPU_COUNT, GOMAXPROCS,
# OMP_NUM_THREADS), and each runs in its own process group, which goes with the run
# however it ends.
# Each prints one line when it ends, with its time; a failed one then prints its
# output in full. CHECK_JOBS=1 runs them one by one. They run niced: the
# host may be a login node or the controller, whose users and services come first. No I/O
# priority: in the idle class each read waited up to 10 s on a busy disk, a `go vet` of
# seconds stood for half an hour (tests/background-priority).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Before anything runs: an argument it did not know once started the whole check.
usage() { sed -n '2,/^#$/s/^# \{0,1\}//p' scripts/check.sh; }
case "$#:${1:-}" in
    0:|1:--fast|1:--config|1:--missing-tools) ;;
    1:-h|1:--help) usage; exit 0 ;;
    *) echo "check.sh: unknown arguments: $*" >&2; usage >&2; exit 2 ;;
esac

# The commands the full check runs from outside .venv, as <command>:<Debian/Ubuntu
# package>:<RHEL-family package>, the provisioning machine being one of either
# (docs/deepops/platforms.md). scripts/setup.sh and CI install the missing ones
# (--missing-tools prints their packages, for this machine's family). Lua 5.4, the
# interpreter slurmctld embeds, is lua5.4 on Debian and Ubuntu and lua on the RHEL
# family (5.4 on Rocky Linux 9 and 10). strace is the step cache's tracer (below), and its
# tests' (without it every step runs, uncached).
# shellcheck source=/dev/null
os_family="$(. /etc/os-release && case " ${ID:-} ${ID_LIKE:-} " in *" rhel "*|*" fedora "*) echo rhel ;; *) echo debian ;; esac)"
if [ "${os_family}" = rhel ]; then lua=lua; else lua=lua5.4; fi
tools=("${lua}:lua5.4:lua" strace:strace:strace)
missing_tools() {
    local tool package seen=" "
    for tool in "${tools[@]}"; do
        command -v "${tool%%:*}" >/dev/null && continue
        package="${tool#*:}"
        if [ "${os_family}" = rhel ]; then package="${package#*:}"; else package="${package%%:*}"; fi
        [[ "${seen}" == *" ${package} "* ]] || { seen+="${package} "; echo "${package}"; }
    done
}
if [ "${1:-}" = "--missing-tools" ]; then missing_tools; exit 0; fi
fast=false
# DEEPOPS_CHECK_WHOLE (scripts/deepops/land.py): a commit's hook runs everything, so its pass
# is the push's too. DEEPOPS_CHECK_TREE: the tree object a hook's copy holds (pre-commit.sh),
# which its git status cannot say. DEEPOPS_CHECK_SUMMARY: a file told how the run went. All
# three are this run's, never a check's that a test of it starts.
if [ "${1:-}" = "--fast" ] && [ -z "${DEEPOPS_CHECK_WHOLE:-}" ]; then fast=true; fi
config_only=false
[ "${1:-}" = "--config" ] && config_only=true

# Run under uv, which first makes .venv match uv.lock, so the tools are always the
# pinned ones however this script was started.
if [ -z "${DEEPOPS_CHECK_UV:-}" ]; then
    command -v uv >/dev/null || { echo "uv is required; run scripts/setup.sh." >&2; exit 2; }
    # A worktree's .venv is a link to the environment of its uv.lock, shared with the
    # worktrees at the same lock: a changed lock moves the link first, so uv never
    # changes an environment under the others (scripts/deepops/worktree.py).
    # shellcheck source=scripts/deepops/scratch.sh
    . scripts/deepops/scratch.sh
    local_caches || exit 2  # before uv, whose cache is one of them
    if [ -L .venv ]; then python3 scripts/deepops/worktree.py env --quiet .; fi
    DEEPOPS_CHECK_UV=1 exec uv run --locked -- scripts/check.sh "$@"
fi
python=python3
checked_tree="${DEEPOPS_CHECK_TREE:-}" summary="${DEEPOPS_CHECK_SUMMARY:-}"
unset DEEPOPS_CHECK_WHOLE DEEPOPS_CHECK_TREE DEEPOPS_CHECK_SUMMARY

# No step needs the libraries a login's modules put first (Lmod's LD_LIBRARY_PATH): each
# program a step starts looked for its own in every one of those directories, three of four
# system calls of the epilog tests, each stopped by the step cache's tracer. Without them
# a step is also the same from a shell with modules and one without.
unset LD_LIBRARY_PATH

# The steps find programs where every shell's do: in the environment uv made, beside the
# tools this check names and uv, and in the system's own directories. What else a shell's
# PATH names (a module's programs, a person's own) would make a step another one, that
# neither the step cache nor the next shell knows: it is left out, and said. Kept in front:
#   - a directory of stand-ins for the system's commands (scripts alone, each named as one
#     of them): somebody put them there to watch or hold back what is run here, and what the
#     steps run is that too. They are no input of a step (scripts/deepops/check_cache.py),
#     for they run the command they stand for;
#   - the directories DEEPOPS_CHECK_PATH names (separated by colons), which are an input.
system_path=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin
stands_in() {  # whether the directory $1 holds such stand-ins and nothing else
    local file start
    for file in "$1"/*; do
        [ -f "${file}" ] && [ -x "${file}" ] && PATH="${system_path}" type -P "${file##*/}" >/dev/null || return 1
        IFS= read -r -n 2 start <"${file}" 2>/dev/null || true
        [ "${start}" = '#!' ] || return 1
    done
}
# Go is the pinned release's, no host's (scripts/deepops/go_tool.py).
steps_path="${PWD}/scripts/deepops/go:$(dirname -- "$(command -v "${python}")")"
for tool in "${tools[@]}" uv; do
    found="$(command -v "${tool%%:*}")" || continue
    [[ ":${steps_path}:${system_path}:" == *":${found%/*}:"* ]] || steps_path+=":${found%/*}"
done
wrappers="" left_out=""
IFS=: read -r -a shells_path <<<"${PATH}"
for dir in "${shells_path[@]}"; do
    [ -d "${dir}" ] || continue
    [[ ":${steps_path}:${system_path}:${wrappers}:${left_out}:${DEEPOPS_CHECK_PATH:-}:" != *":${dir}:"* ]] || continue
    if stands_in "${dir}"; then wrappers+="${wrappers:+:}${dir}"; else left_out+="${left_out:+:}${dir}"; fi
done
[ -z "${left_out}" ] || echo "Left out of the steps' PATH (DEEPOPS_CHECK_PATH=DIR:... keeps those it names): ${left_out//:/ }"
export DEEPOPS_CHECK_WRAPPERS="${wrappers}"
export PATH="${wrappers:+${wrappers}:}${DEEPOPS_CHECK_PATH:+${DEEPOPS_CHECK_PATH}:}${steps_path}:${system_path}"
# Each Python of a step asks the checkout for a module by its name (scripts/deepops/by_name).
export PYTHONPATH="${PWD}/scripts/deepops/by_name"
# Of a shell's variables they get those that name the account and its language, the check
# and its tools, and no other: what a step is given is what its pass is kept under, so a
# batch job's shell, a login's and a commit hook's give the same steps.
while IFS= read -r name; do
    case "${name}" in
        # How many at once is the check's to say (below): a batch job's shell has its own.
        UV_CONCURRENT_*|CARGO_BUILD_JOBS) export -n "${name?}" ;;
        HOME|USER|LOGNAME|SHELL|PATH|LANG|LANGUAGE|LC_*|TZ|TMPDIR|XDG_CONFIG_HOME|XDG_DATA_HOME|XDG_RUNTIME_DIR) ;;
        DEEPOPS_*|CHECK_*|CI|GITHUB_*|RUNNER_*|JUDGE_*|SETTING_COST_SAY|PROMTOOL|KPS_CHART_DIR) ;;
        UV_*|PIP_*|PYTHON*|PRE_COMMIT*|GO*|CGO_*|CARGO_*|RUSTUP_*|RUSTC_*) ;;
        # git's: none, as in a commit's hook, which clears them; CI's may be how git takes its
        # checkout for its own (safe.directory).
        GIT_*) [ -n "${CI:-}" ] || export -n "${name?}" ;;
        # What a container engine's command goes by: its daemon, its registries' logins, its
        # storage (docker(1); containers-common(5), podman).
        DOCKER_*|CONTAINER_*|CONTAINERS_*|REGISTRY_AUTH_FILE|STORAGE_DRIVER|STORAGE_OPTS) ;;
        *_proxy|*_PROXY|SSL_CERT_*|REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE) ;;
        *) export -n "${name?}" ;;
    esac
done < <(compgen -e)
while IFS= read -r name; do export -nf "${name?}"; done < <(declare -Fx | sed 's/^declare -[a-z]* //')
# The environment uv made, by the one variable that names it; a cache home of the check's
# own (scratch.sh local_caches moves the tools' own caches, by their variables).
UV_PROJECT_ENVIRONMENT="$(dirname -- "$(dirname -- "$(command -v "${python}")")")"

# The site config the checks read is named the same way however this was started: a commit
# hook's tree has it as config/, scripts/push.sh names one, and a step's command and
# environment are what its kept pass is found by (scripts/deepops/check_cache.py).
# shellcheck source=scripts/deepops/scratch.sh
. scripts/deepops/scratch.sh
XDG_CACHE_HOME="$(scratch_root)/cache/XDG_CACHE_HOME"
export UV_PROJECT_ENVIRONMENT XDG_CACHE_HOME
if [ -z "${DEEPOPS_CONFIG_DIR:-}" ] && [ -d config ]; then
    DEEPOPS_CONFIG_DIR="$(readlink -f config)"
    export DEEPOPS_CONFIG_DIR
fi

names=()
commands=()
# step NAME COMMAND...: one check; it runs later, with the others.
step() {
    if "${config_only}"; then return; fi
    names+=("$1"); shift
    commands+=("$(printf '%q ' "$@")")
}
# config_step NAME COMMAND...: one that reads the site config itself, run by --config too.
config_step() {
    local config_only=false
    step "$@"
}

step "ansible.cfg has only known settings" ansible-config validate
config_step "Galaxy collections and roles match roles/requirements.yml" "${python}" scripts/deepops/galaxy.py --check
step "style is normalized" "${python}" scripts/deepops/normalize-ansible-style.py --check .
# deepops' pages, and the site config's (DEEPOPS_CONFIG_DIR) when it has some.
config_step "generated docs are current" "${python}" scripts/docs/generate.py --check
config_step "README.md and README.ko.md say the same" "${python}" scripts/docs/readmes.py --site
step "generated dashboards are current" "${python}" scripts/dashboards/build.py --check
step "generated component playbook rules are current" "${python}" scripts/deepops/component_playbooks.py --check
# Each component users use names the user-path steps proving it, and every command in
# this repository's user pages has a step or a reason it cannot (scripts/validation).
step "every user-facing component and documented command has a user-path step" "${python}" scripts/validation/user_paths_coverage.py check
# Each external component's record of the documents read for its pinned version
# (docs/deepops/conformance.md): a moved pin, a dead anchor or an unnamed switch fails.
config_step "conformance records match the pins and the code" "${python}" scripts/deepops/conformance.py check
step "alert evidence annotations are what their macros say" "${python}" scripts/deepops/alert_evidence.py --check
step "the alert reference is what the rules say" "${python}" scripts/deepops/alert_reference.py --check
step "role templates parse as Jinja" "${python}" scripts/deepops/check-template-syntax.py
config_step "people rosters are valid (config.example, and config if present)" "${python}" scripts/deepops/people.py check
config_step "configs state only what differs, nothing set goes unread, docs name real paths and settings" "${python}" scripts/deepops/config_lint.py
# The user docs site's data file (scripts/docs/site_facts.py), when a checkout of it is
# named (DEEPOPS_DOCS_SITE).
if [ -n "${DEEPOPS_DOCS_SITE:-}" ]; then
    config_step "the user docs' data file matches the code and the site config" \
        "${python}" scripts/docs/site_facts.py --public "${DEEPOPS_DOCS_SITE}/data/site.json" --check
fi
# Linters judge the files git tracks, staged ones included (git add a new file to have it
# checked): what CI checks and what a commit contains, never another session's
# half-written file in a shared working tree. .gitignore keeps the rest out.
tracked() {
    local f
    while IFS= read -r -d '' f; do [ -f "$f" ] && printf '%s\0' "$f"; done < <(git ls-files -z --cached -- "$@")
}
mapfile -d '' yaml_files < <(tracked '*.yml' '*.yaml')
mapfile -d '' py_files < <(tracked '*.py' '*.pyi')
step "yamllint" yamllint --no-warnings "${yaml_files[@]}"
step "ruff" ruff check --force-exclude "${py_files[@]}"
step "ruff format (run: uv run ruff format)" ruff format --check --force-exclude "${py_files[@]}"
# The Rust port (rust/PORTING.md), only where rust/ differs from origin/main: a change of the
# Python asks nothing of it, and what the change touches runs in Python until its port follows.
step "Rust: map, tables, format, lints, unit tests, dependencies" rust/tools/check.sh lint
config_step "no secrets or site data in tracked files" "${python}" scripts/deepops/sensitive_guard.py tree

# Unit suites: the quick ones also run in --fast (the commit hook); a suite marks
# itself slow with a .slow file and then runs in --fast only where the change reaches
# what a test of it read in a full check here (test_scope.py, below). They run without
# the GIT_* variables a git hook exports, so a test that drives git in a temporary
# repository cannot reach this repository's index.
# Every GIT_* variable, not a list of names: GIT_CONFIG_PARAMETERS, GIT_CONFIG_COUNT and
# GIT_CONFIG_KEY_n carry `git -c` settings into every git the tests run.
isolated=(env)
while IFS= read -r name; do isolated+=(-u "${name}"); done < <(compgen -e | grep '^GIT_' || true)
# Each step's time in the last run in this clone (any worktree), kept in its shared git
# directory: what orders the steps, and which test files run as their methods
# (scripts/deepops/check_times.py). Outside a git checkout there are none.
git_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
times="${git_dir:+${git_dir}/deepops-check-times}"

# The tracked tests/<suite>/test_*.py, like every other check, one check per file so a
# slow suite's files run side by side; each runs from its suite directory, as discover
# would run it.
# Through tests/lib/strict_unittest.py: unittest that also fails on a ResourceWarning.
strict="$(pwd)/tests/lib/strict_unittest.py"
mapfile -d '' -t test_files < <(git ls-files -z -- 'tests/*/test_*.py')
if "${config_only}"; then test_files=(); fi
# A slow suite, or a file that took SPLIT_SECONDS or more last time, runs each test
# method as its own check, side by side (scripts/deepops/test_units.py); a file it cannot
# split runs whole. One call answers for every file (check_times.py units).
while IFS=$'\t' read -r test_file unit; do
    suite="${test_file%/*}" module="${test_file##*/}"
    module="${module%.py}"
    if [ -n "${unit}" ]; then
        step "unit tests (${suite}/${module}.${unit})" "${isolated[@]}" bash -c "cd '${suite}' && ${python} '${strict}' -q '${module}.${unit}'"
    else
        step "unit tests (${suite}/${module})" "${isolated[@]}" bash -c "cd '${suite}' && ${python} '${strict}' -q '${module}'"
    fi
done < <(if [ "${#test_files[@]}" -gt 0 ]; then printf '%s\n' "${test_files[@]}"; fi | "${python}" scripts/deepops/check_times.py units "${times}")

# ansible-lint in parts, side by side on a CPU each: a step for every role, every playbook
# and every other top directory (scripts/deepops/lint_paths.py), which together lint what
# one run over the tree lints and syntax-check every role and playbook (the whole deploys,
# scripts/deepops/repo_files.py DEPLOYS, with all they import, Kubespray's too).
# scripts/deepops/ansible_lint.py is ansible-lint, asking once for each playbook. The step
# cache keeps each by what it read, so a run lints again only what changed, and a push
# not what its commits' hooks passed. ansible-lint renders every template, which nothing
# else in --fast does: it lints the parts this branch changes (against main, and what is
# staged), the full check every part.
if ! "${config_only}"; then
    while IFS=$'\t' read -r -a lint_part; do
        step "ansible-lint (${lint_part[0]})" "${python}" scripts/deepops/ansible_lint.py "${lint_part[@]:1}"
    done < <(
        if "${fast}"; then
            base="$(git merge-base HEAD origin/main 2>/dev/null || git rev-parse HEAD)"
            { git diff --name-only "${base}" -- roles playbooks
              git diff --cached --name-only -- roles playbooks; } | "${python}" scripts/deepops/lint_paths.py steps --changed
        else
            "${python}" scripts/deepops/lint_paths.py steps
        fi
    )
fi

# scripts/validation's tests, one check per file side by side as for tests/ (together
# they took four minutes); the hook runs those its change reaches, as for tests/ (below).
if ! "${config_only}"; then
    mapfile -d '' -t validation_tests < <(git ls-files -z -- 'scripts/validation/tests/test_*.py')
    while IFS=$'\t' read -r test_file unit; do
        module="$(basename "${test_file}" .py)"
        if [ -n "${unit}" ]; then  # a slow one's methods, as for tests/
            step "unit tests (${test_file%.py}.${unit})" "${isolated[@]}" bash -c "cd scripts/validation/tests && ${python} '${strict}' -q '${module}.${unit}'"
        else
            step "unit tests (${test_file%.py})" "${isolated[@]}" "${python}" "${strict}" discover -s scripts/validation/tests -p "${module}.py" -q
        fi
    done < <(printf '%s\n' "${validation_tests[@]}" | "${python}" scripts/deepops/check_times.py units "${times}")
fi

if ! "${fast}" && ! "${config_only}"; then
    mapfile -t missing < <(missing_tools)
    if [ "${#missing[@]}" -gt 0 ]; then
        if [ "${os_family}" = rhel ]; then installer="dnf install"; else installer="apt-get install"; fi
        echo "Missing tools; run scripts/setup.sh, or: sudo ${installer} ${missing[*]}" >&2
        exit 2
    fi
    step "slurm epilog tests" bash tests/slurm-epilog/run-tests.sh
    # Named, never run here: which roles' scenarios show what this change does to them.
    step "molecule scenarios that stand on this change" "${python}" scripts/deepops/molecule.py reached
    # The judging itself is a batch job's, before the push (rust/tools/check.sh judge).
    # It refuses nothing: a program that is not judged runs in Python.
    step "Rust: which programs this leaves to the Python" rust/tools/check.sh ready
    # Fake helm and kubectl; about eight minutes, so the full check only.
    step "runai role tests" bash tests/runai/run-tests.sh
    step "job_submit.lua tests (Lua 5.4, as slurmctld runs it)" \
        bash -c 'set -euo pipefail; out=$(mktemp); trap "rm -f $out" EXIT
            "$1" roles/slurm/tests/render_job_submit.py roles/slurm/tests/job_submit_policy.yml > "$out"
            "$2" roles/slurm/tests/job_submit_test.lua "$out"' _ "${python}" "${lua}"
fi

# Run them: each in the background with its own log, at most CHECK_JOBS at once.
# nproc counts the CPUs a process may run on, never a quota: 48 steps in an 8-CPU login
# slice throttled the whole slice, its owner's shell included. usable is the CPUs this
# account may use (cpus.py: the cgroup v2 cpu.max quotas up to the root, the affinity).
# A run first takes one of the account's check slots (scratch.sh check_slot_take): one
# per CHECK_SLOT_CPUS (4) usable CPUs, the last of them kept for commit hooks (--fast), at
# least one for any check, and one more kept for push.sh's: three on eight CPUs. A run
# that finds them all held waits its turn, saying for whom.
# The push's check has two shares of the CPUs: a whole queue waits on it. Then it takes its share of
# the CPUs among the slots held, again before each step: at most a few checks share
# them, each with whole CPUs, rather than every check on one CPU's share or less.
# What a full pass would be recorded under, read before any step runs (a commit made
# meanwhile is not what was checked).
pass_key="$(check_pass_key . "${DEEPOPS_CONFIG_DIR:-config}" "${checked_tree}" || true)"
usable="$("${python}" roles/cluster_tools_lib/files/cluster_tools/cpus.py)"
# Never more than the host has cores: a step on each hardware thread runs little faster
# in all, and whatever else the host does, niced against or not, shares its core with
# one (a deploy beside a check took twice as long, 2026-12-17).
cores="$(lscpu -p=CORE,SOCKET 2>/dev/null | grep -v '^#' | sort -u | wc -l || true)"
if [ "${cores:-0}" -gt 0 ] && [ "${usable}" -gt "${cores}" ]; then usable="${cores}"; fi
general=$((usable / ${CHECK_SLOT_CPUS:-4} - 1))
kind=check
if "${fast}"; then kind=hook; fi
check_slot_take slot_fd $((general > 0 ? general : 1)) "${kind}" || exit 2
running="$(check_slots_held)"
share=$((usable * check_slot_shares / (running > 0 ? running : 1)))
jobs_max="${CHECK_JOBS:-$((share > 0 ? share : 1))}"
# The share is taken again before each step: a run that began beside others kept their
# share long after they had ended (2026-12-06).
jobs_now() {
    [ -z "${CHECK_JOBS:-}" ] || { echo "${CHECK_JOBS}"; return; }
    local alive now
    alive="$(check_slots_held)"
    now=$((usable * check_slot_shares / (alive > 0 ? alive : 1)))
    echo $((now > 0 ? now : 1))
}
export PYTHON_CPU_COUNT=1 GOMAXPROCS=1 OMP_NUM_THREADS=1 CARGO_BUILD_JOBS=1
logs=""
scratch_dir logs check
# End every process started with MARK (VARIABLE=value) in its environment: TERM, after 5 s
# KILL, until none is left; 1 when one stays 15 s (waiting on a disk). Not a process
# group: Ansible's workers have their own, outlive a KILL of the step's, and go on with
# the stand-ins for the host's commands deleted from PATH, so with the host's own.
end_marked() {
    local mark="$1" round=0 found file
    while mapfile -t found < <(env -u "${mark%%=*}" grep -lzxF -- "${mark}" /proc/[0-9]*/environ 2>/dev/null) &&
        [ "${#found[@]}" -gt 0 ]; do
        [ "${round}" -lt 75 ] || return 1
        for file in "${found[@]}"; do
            file="${file#/proc/}"
            kill "-$([ "${round}" -lt 25 ] && echo TERM || echo KILL)" "${file%/environ}" 2>/dev/null || true
        done
        sleep 0.2
        round=$((round + 1))
    done
}
stop_steps() {
    [ ! -d "${logs}/host-guard" ] || end_marked "DEEPOPS_HOST_GUARD=${logs}/host-guard"
}
watcher=""
# What passed is kept however the run ends: a failed or stopped one is run again.
publish_passes() {
    [ ! -e "${logs}/cache/state.json" ] || nice -n 10 "${python}" scripts/deepops/check_cache.py publish "${logs}/cache" || true
}
on_exit '[ -z "${watcher}" ] || kill "${watcher}" 2>/dev/null; if stop_steps; then publish_passes; scratch_drop "${logs}"; fi'
# The test playbooks are not runs to keep: no callback plugin directory, no ARA record;
# and they need no site secret: a throwaway vault password file for the one ansible.cfg
# names, so the checks run where no site config is (scripts/deepops/unrecorded.py, the
# same for a test run on its own).
# What the checks and their tools leave in a temporary directory goes with the run too:
# theirs is under this run's own (a killed run's is swept with it), Ansible's included,
# whose ansible.cfg names /tmp for both ends of a local connection.
mkdir "${logs}/tmp" "${logs}/ansible"
export TMPDIR="${logs}/tmp" ANSIBLE_LOCAL_TEMP="${logs}/ansible" ANSIBLE_REMOTE_TEMP="${logs}/ansible"
# The deploy and checkouts locks of the plays the tests run (plugins/callback/run_lock.py)
# are the run's own: never an operator's, whose sync.py they would hold back or meet.
mkdir -m 0700 "${logs}/run-locks" "${logs}/shared-locks"
export DEEPOPS_RUN_LOCKS="${logs}/run-locks" DEEPOPS_SHARED_LOCKS="${logs}/shared-locks"
DEEPOPS_SCRATCH_ROOT="$(scratch_root)"
export DEEPOPS_SCRATCH_ROOT
mkdir "${logs}/no-callbacks"
export ANSIBLE_CALLBACK_PLUGINS="${logs}/no-callbacks"
(umask 077 && od -An -N16 -tx1 /dev/urandom | tr -d ' \n' >"${logs}/vault-pass")
export ANSIBLE_VAULT_PASSWORD_FILE="${logs}/vault-pass"
# Facts cached in the run's own directory: ansible.cfg names the operator's ~/.cache, where one
# checkout's test wrote its own interpreter for localhost and every later localhost play
# in another checkout failed once it was gone ("The module interpreter ... was not
# found": the runai role tests, 2026-11-24).
mkdir -m 0700 "${logs}/facts"
export ANSIBLE_CACHE_PLUGIN_CONNECTION="${logs}/facts"
# What a task started in the background leaves (async), in ~/.ansible_async otherwise.
mkdir -m 0700 "${logs}/async"
export ANSIBLE_ASYNC_DIR="${logs}/async"
# No step acts on this host, which may be a live controller: the host's docker, systemctl,
# scontrol and the like are refused, the Docker socket is not named (tests/lib/host_guard.py).
# A refused call is written to the step's .host file and fails it.
mkdir "${logs}/host-guard"
while IFS= read -r line; do export "${line?}"; done < <("${python}" tests/lib/host_guard.py "${logs}/host-guard")
[ -n "${DEEPOPS_HOST_GUARD:-}" ] || { echo "tests/lib/host_guard.py gave no guard; nothing is run" >&2; exit 2; }
# The steps run in sessions of their own, out of reach of a stop of this run's process
# group: its EXIT trap ends them, which a run ended outright (SIGKILL: a timeout, the
# out-of-memory killer) never runs. A guard in a session of its own, without the mark it
# looks for, ends them once this shell is gone, however it went.
env -u DEEPOPS_HOST_GUARD setsid bash -c "$(declare -f end_marked)"'
    tail --pid="$1" -f /dev/null 2>/dev/null; end_marked "DEEPOPS_HOST_GUARD=$2"' guard "$$" "${DEEPOPS_HOST_GUARD}" \
    </dev/null >/dev/null 2>&1 &
disown "$!"  # no step: neither counted nor waited for
# End a step that runs past its limit (limits, from its own last times: check_times.py)
# and has stopped working, so one waiting for what never comes does not hold a check slot
# or the push queue. Its log then says what each of its processes was waiting on (the
# kernel's wchan). A step still using CPU is slow, not stuck: on a loaded host a lint
# took five times its usual time at a quarter of a CPU, and ending it failed the commit.
# So past its limit a step ends once its CPU time has stood still for STALL_SECONDS, or
# at STEP_HARD_LIMIT seconds whatever it does (a loop that never ends).
# CHECK_STEP_LIMIT=SECONDS is every step's limit instead; 0 for none.
STALL_SECONDS=60 STEP_HARD_LIMIT=3600
# The CPU seconds the session GROUP has used: its live processes' own and that of the
# children they have reaped (/proc/PID/stat utime, stime, cutime, cstime), so a step's
# finished subprocesses count too.
session_cpu() {
    local group="$1" pid ticks=0 stat
    local -a f
    for pid in $(pgrep -s "${group}" 2>/dev/null); do
        stat="$(cat "/proc/${pid}/stat" 2>/dev/null)" || continue
        stat="${stat##*) }"  # past the command name, which may hold spaces
        read -r -a f <<<"${stat}"
        ticks=$((ticks + f[11] + f[12] + f[13] + f[14]))
    done
    echo $((ticks / $(getconf CLK_TCK)))
}
watch_steps() {
    local file i group age cpu
    while sleep "${1:-5}"; do
        for file in "${logs}"/*.pid; do
            i="$(basename "${file}" .pid)"
            age=$(($(date +%s) - $(stat -c %Y "${file}" 2>/dev/null || date +%s)))
            if [ ! -e "${file}" ] || [ "${limits[$i]}" -eq 0 ] || [ "${age}" -le "${limits[$i]}" ]; then continue; fi
            group="$(cat "${file}" 2>/dev/null)" || continue
            [ ! -e "${logs}/${i}.late" ] || continue
            # Past the limit: the CPU time it had when it was last seen working, and since when.
            cpu="$(session_cpu "${group}")"
            if [ ! -e "${logs}/${i}.cpu" ] || [ "${cpu}" -gt "$(cut -f1 "${logs}/${i}.cpu")" ]; then
                printf '%s\t%s\n' "${cpu}" "$(date +%s)" >"${logs}/${i}.cpu"
            fi
            if [ "${age}" -le "${STEP_HARD_LIMIT}" ] &&
                [ $(($(date +%s) - $(cut -f2 "${logs}/${i}.cpu"))) -lt "${STALL_SECONDS}" ]; then
                continue
            fi
            {
                printf '\ncheck.sh: ended after %ss, past its limit of %ss, its CPU time still for %ss. Its processes, with state, CPU time and\n' \
                    "${age}" "${limits[$i]}" "$(($(date +%s) - $(cut -f2 "${logs}/${i}.cpu")))"
                printf 'what each waited on in the kernel (WCHAN; D: waiting for a disk or a file server):\n'
                ps -o pid,stat,etime,time,wchan:24,args -s "${group}"
            } >"${logs}/${i}.late" 2>&1 || true
            end_marked "DEEPOPS_HOST_GUARD_LOG=${logs}/${i}.host" || true
        done
    done
}
run_one() {
    local i="$1" start=${SECONDS} status=ok pid began="${EPOCHREALTIME:-}" wrap=()
    # A step the cache may keep runs under the tracer, which logs what it reads.
    if [ "${cache_mode[$i]:-plain}" = trace ]; then
        wrap=("${tracer[@]}" "${logs}/${i}.trace")
        (shopt -s dotglob; printf '%s\0' /etc/*) >"${logs}/${i}.trace.etc"  # check_cache.py SAME_NAMES
    fi
    # Its own session and process group (setsid): stop_steps ends the step and all it
    # started, a test's ansible-playbook or container among them.
    DEEPOPS_HOST_GUARD_LOG="${logs}/${i}.host" setsid nice -n 10 "${wrap[@]}" bash -c "${commands[$i]}" >"${logs}/${i}" 2>&1 </dev/null &
    pid=$!
    echo "${pid}" >"${logs}/${i}.pid"
    wait "${pid}" || status=FAILED
    if [ -s "${logs}/${i}.host" ]; then
        status=FAILED
        { echo "It reached for this host:"; cat "${logs}/${i}.host"; } >>"${logs}/${i}"
    fi
    rm -f "${logs}/${i}.pid"
    # Ended by a fail-fast stop, not by a fault of its own: no result, no time kept.
    if [ "${status}" = FAILED ] && [ -e "${logs}/stopped" ]; then status=stopped; fi
    if [ -e "${logs}/${i}.late" ]; then cat "${logs}/${i}.late" >>"${logs}/${i}"; fi
    local took=$((SECONDS - start)) kept=""
    # A pass is kept with what it read; why it could not be is said on its line (a
    # recording that fails costs the cache, never the step).
    if [ "${status}" = ok ] && [ "${#wrap[@]}" -gt 0 ] && [ -n "${began}" ] && [ ! -e "${logs}/${i}.late" ]; then
        kept="$(nice -n 10 "${python}" scripts/deepops/check_cache.py record "${logs}/cache" "${i}" "${logs}/${i}.trace" "${began}" 2>&1 | head -1)" || true
    fi
    rm -f "${logs}/${i}.trace" "${logs}/${i}.trace.etc"
    echo "${status}" >"${logs}/${i}.status"
    [ "${status}" = stopped ] || [ -e "${logs}/${i}.late" ] || printf '%s\t%s\n' "${took}" "${names[$i]}" >"${logs}/${i}.time"
    printf '%-6s %4ss  %s%s\n' "${status}" "${took}" "${names[$i]}" "${kept:+  (${kept})}"
}
# --fast (the commit hook) runs the unit tests this branch's change can reach (against
# main, staged and untracked files too): by what each read when it last ran traced here
# (scripts/deepops/test_scope.py), every quick one when the change touches what every
# test stands on or CHECK_ALL_TESTS is set. The full check at push runs every one.
if "${fast}"; then
    scope_base="$(git merge-base HEAD origin/main 2>/dev/null || git rev-parse HEAD)"
    { git diff --name-only "${scope_base}"; git diff --cached --name-only
      git ls-files --others --exclude-standard; } | sort -u >"${logs}/changed"
    mapfile -t reached < <(printf '%s\n' "${names[@]}" |
        "${python}" scripts/deepops/test_scope.py --base "${scope_base}" --changed "${logs}/changed" \
            ${CHECK_ALL_TESTS:+--all})
    kept_names=() kept_commands=()
    for i in "${!names[@]}"; do
        if [ "${reached[$i]:-run}" = run ]; then kept_names+=("${names[$i]}") kept_commands+=("${commands[$i]}"); fi
    done
    echo "Steps this change reaches: ${#kept_names[@]} of ${#names[@]} (CHECK_ALL_TESTS=1: every quick test)"
    names=("${kept_names[@]}") commands=("${kept_commands[@]}")
fi
# CHECK_SHARD=K/N (CI's parallel jobs): this run takes the steps whose place in the
# declared list is K modulo N (1 <= K <= N); N runs of 1/N..N/N run every step once.
if [ -n "${CHECK_SHARD:-}" ]; then
    shard_k="${CHECK_SHARD%/*}" shard_n="${CHECK_SHARD#*/}"
    if ! [[ "${shard_k}" =~ ^[0-9]+$ && "${shard_n}" =~ ^[0-9]+$ ]] || ((shard_k < 1 || shard_k > shard_n)); then
        echo "CHECK_SHARD is K/N with 1 <= K <= N, not ${CHECK_SHARD}" >&2
        exit 2
    fi
    kept_names=() kept_commands=()
    for i in "${!names[@]}"; do
        if (((i % shard_n) + 1 == shard_k)); then kept_names+=("${names[$i]}"); kept_commands+=("${commands[$i]}"); fi
    done
    echo "Shard ${CHECK_SHARD}: ${#kept_names[@]} of ${#names[@]} steps"
    names=("${kept_names[@]}") commands=("${kept_commands[@]}")
fi
# The step cache (scripts/deepops/check_cache.py): a step whose inputs (what it read, as
# the tracer logged it when it passed, and its command and environment) are as they were
# is reported cached and not run; the others run under the tracer, and a pass is kept.
# CHECK_NO_CACHE=1 runs every step, untraced; so does CI (the CI variable), the backstop.
cache_mode=()
tracer=()
if [ -z "${CHECK_NO_CACHE:-}" ] && [ -z "${CI:-}" ]; then
    mapfile -t tracer < <("${python}" scripts/deepops/check_cache.py tracer)
fi
if [ "${#tracer[@]}" -gt 0 ]; then
    mapfile -t cache_mode < <(for i in "${!names[@]}"; do printf '%s\0%s\0' "${names[$i]}" "${commands[$i]}"; done |
        "${python}" scripts/deepops/check_cache.py plan "${logs}/cache")
fi
cached=0
for i in "${!names[@]}"; do
    [ "${cache_mode[$i]:-}" = cached ] || continue
    cached=$((cached + 1))
    # What its pass said (warning: and summary: lines), said again below.
    cp "${logs}/cache/notes/${i}" "${logs}/${i}"
    echo cached >"${logs}/${i}.status"
    printf '%-6s %4s   %s\n' cached - "${names[$i]}"
done
# Longest first, from each step's time in the last run in this clone (any worktree):
# the run then ends about when its work per CPU does (scripts/deepops/check_times.py).
# Outside a git checkout there are no times, and the order is the declared one.
mapfile -t order < <(printf '%s\n' "${names[@]}" | "${python}" scripts/deepops/check_times.py order "${times}")
echo "Running $((${#names[@]} - cached)) checks, ${cached} cached, ${jobs_max} at a time for now (${usable} usable CPUs, ${check_slot_shares} of ${running} shares held)"
started=${SECONDS}
mapfile -t limits < <(printf '%s\n' "${names[@]}" | "${python}" scripts/deepops/check_times.py limits "${times}")
if [ -n "${CHECK_STEP_LIMIT:-}" ]; then limits=("${limits[@]/*/${CHECK_STEP_LIMIT}}"); fi
watch_steps &
watcher=$!
disown "${watcher}"  # no step: neither counted nor waited for
# CHECK_FAIL_FAST (scripts/push.sh sets it): the first failed step ends the run, the
# others stopped or never started; a failed check of a push costs its first failure,
# not all of its steps (one failed at 10 s and the run went on for minutes).
failing() { [ -n "${CHECK_FAIL_FAST:-}" ] && grep -qx FAILED "${logs}"/*.status 2>/dev/null; }
# The share is read again at most every SHARE_SECONDS: reading it locks every slot file
# in turn, some 50 ms on a loaded host, and a run of a thousand short steps spent minutes
# in it between steps while CPUs stood idle.
SHARE_SECONDS=2
share_at=-${SHARE_SECONDS}
for i in "${order[@]}"; do
    [ "${cache_mode[$i]:-}" != cached ] || continue
    while :; do
        if [ $((SECONDS - share_at)) -ge "${SHARE_SECONDS}" ]; then share_now="$(jobs_now)" share_at=${SECONDS}; fi
        [ "$(jobs -rp | wc -l)" -ge "${share_now}" ] || break
        wait -n || true
    done
    failing && break
    run_one "${i}" &
done
if failing; then
    : >"${logs}/stopped"
    stop_steps || true
fi
wait
if [ -n "${times}" ]; then
    cat "${logs}"/*.time 2>/dev/null | "${python}" scripts/deepops/check_times.py record "${times}"
fi

# What a step that passes says still (a "warning: " or "summary: " line: a conformance
# requirement past its date in a component this change does not touch, the parked ones).
for i in "${!names[@]}"; do
    if [[ "$(cat "${logs}/${i}.status" 2>/dev/null)" =~ ^(ok|cached)$ ]]; then
        grep -E '^(warning|summary): ' "${logs}/${i}" | sed "s|^|${names[$i]}: |" || true
    fi
done

failed=()
for i in "${!names[@]}"; do
    if [ -e "${logs}/stopped" ] && [ "$(cat "${logs}/${i}.status" 2>/dev/null || echo stopped)" = stopped ]; then
        continue  # never ran to its end: the run stopped at the first failure
    fi
    if ! [[ "$(cat "${logs}/${i}.status" 2>/dev/null)" =~ ^(ok|cached)$ ]]; then
        failed+=("${names[$i]}")
        printf '\n==> %s: FAILED\n' "${names[$i]}"
        cat "${logs}/${i}"
    fi
done

# What no step ran here for want of a package, a daemon or a right of this host, by its
# reason: a test skipped on every host fails for days without anybody seeing it.
sed -nE 's/^summary: skipped on this host: //p' "${logs}"/[0-9]* | sed 's/); /)\n/g' |
    awk '{n = $1; sub(/^[0-9]+ /, ""); count[$0] += n} END {for (why in count) printf "  %4d %s\n", count[why], why}' |
    sort -k1,1nr -k2 >"${logs}/skipped"
if [ -n "${summary}" ]; then
    # seconds, steps run, steps cached, failed ones, the longest step that ran, why they ran,
    # tests skipped
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${SECONDS}" "$((${#names[@]} - cached))" "${cached}" "${#failed[@]}" \
        "$(cat "${logs}"/*.time 2>/dev/null | sort -rn | head -1 | tr '\t' ' ')" \
        "$(cat "${logs}/cache/why" 2>/dev/null || true)" \
        "$(awk '{n += $1} END {print n + 0}' "${logs}/skipped")" >>"${summary}"
fi
if [ "${#failed[@]}" -gt 0 ]; then
    printf 'Failed: %s\n' "${failed[@]}" >&2
    [ ! -e "${logs}/stopped" ] || echo "Stopped at the first failure (CHECK_FAIL_FAST); the other steps did not run to their end." >&2
    exit 1
fi
if [ -s "${logs}/skipped" ]; then
    echo "Tests skipped on this host, by reason:"
    cat "${logs}/skipped"
    ! grep -q '(a filesystem that answers nothing' "${logs}/skipped" ||
        echo "scripts/deepops/guest_tests.py runs those of a filesystem that answers nothing, in a virtual machine."
fi
echo "All checks passed ($((SECONDS - started))s): $((${#names[@]} - cached)) ran, ${cached} cached."
# A full pass on a committed tree is recorded (scratch.sh check_pass_key): push.sh lets
# only such a commit into its queue, and checks again only what changed since.
if ! "${fast}" && ! "${config_only}" && [ -n "${pass_key}" ] && [ "${pass_key}" = "$(check_pass_key . "${DEEPOPS_CONFIG_DIR:-config}" "${checked_tree}" || true)" ]; then
    pass_file="$(check_pass_file "${pass_key}")"
    mkdir -p "$(dirname "${pass_file}")"
    date -Is >"${pass_file}"
fi
