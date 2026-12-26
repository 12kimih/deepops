#!/usr/bin/env bash
# Check and push this checkout's commits to origin's main; what is pushed is what was checked.
#   scripts/push.sh            rebase onto origin/main, run scripts/check.sh, push
#   scripts/push.sh --check    the rebase and the check alone: what it proves the push of the
#                              same tree does not run again (scripts/deepops/land.py: in a
#                              batch job, where the CPUs are)
#   (DEEPOPS_CONFIG_DIR: the site config checkout, checked at its origin's main; by
#   default the checkout's config/, else the clone's; none: check without a site config)
#
# Several checkouts of one clone (git worktrees) push to one main, one at a time and in
# the order they came: a push takes its place in a queue, and when it is first it holds
# the lock through its rebase onto origin/main, the full check and the push, so every
# push is checked once, on what it is pushed onto, with the machine to itself. Checking
# at the same time and pushing in turn made each push stale the checks of all the
# others: with two the later one always checked twice, and with ten each check starved
# the others and none ended (2026-12-06, a night of pushes that took hours each). A
# waiting push says behind whom; its place goes with the process however it ends.
# The pushes waiting behind the first ride with it (a train, DEEPOPS_PUSH_TRAIN of them at
# most, 0 for none): their commits are put on top of its own in a throwaway worktree,
# checked once together and pushed together, so ten waiting pushes cost one check, not
# ten in a row (2026-12-06: a dozen checkouts, forty minutes a check, hours of queue).
# A rider then finds its commits on origin and ends. A train whose check fails pushes
# nothing; the push at the head then carries half as many, and so on, so one bad push
# among eight costs a few checks, not nine, and when a train of one rider fails that
# rider is marked and checked alone, where its own check names it.
# A push made without this script still moves origin under a check: the rebase and the
# check then run again, so what is pushed is always what was checked.
set -euo pipefail

check_only=""
case "${1:-}" in
    "") ;;
    --check) check_only=1 ;;
    *) echo "push.sh: unknown argument ${1}; see its head" >&2; exit 2 ;;
esac
cd "$(git rev-parse --show-toplevel)"
remote=origin
# Every rebase here keeps merges (--rebase-merges): an integration branch that merged
# several topic branches rebases as it is, and onto an unchanged base each commit is
# kept as it is. A plain rebase flattened its 26 merges into one line of commits,
# replayed them one by one, and stopped on conflicts the merges had already resolved,
# though origin's main was an ancestor of the branch (2026-12-12).
branch=main
# Its check takes the check slot kept for pushes (scratch.sh check_slot_take): a push
# never waits behind commit hooks.
# It stops at its first failure (CHECK_FAIL_FAST): a failed push costs the queue that
# much, not every step.
check=(env DEEPOPS_CHECK_PRIORITY=push CHECK_FAIL_FAST=1 scripts/check.sh)
# DEEPOPS_PUSH_URGENT=1: an urgent push goes to the head of the queue (behind the push
# checking now and other urgent ones), carries no train and is checked alone.
urgent="${DEEPOPS_PUSH_URGENT:-}"

if [[ -n "$(git status --porcelain)" ]]; then
    echo "push.sh: the checkout has uncommitted changes; commit or remove them first" >&2
    exit 2
fi

lock="$(git rev-parse --git-common-dir)/deepops-push.lock"
queue="$(git rev-parse --git-common-dir)/deepops-push.queue"
# Fetches of several checkouts of one clone at once race for its refs: one at a time.
fetch() {
    (flock 8; git -C "$1" fetch -q "${remote}" "${branch}") 8>>"$(git -C "$1" rev-parse --path-format=absolute --git-common-dir)/deepops-fetch.lock"
}

# The site config the check reads: never the checkout itself, which a deploy may be
# running from (scripts/deepops/sync.py moves the shared ones only between runs). Its
# origin's main goes into a throwaway worktree with the checkout's own unpushed commits
# rebased on top (a private clone's half of a change pair), so a config change a peer
# landed with its deepops half is checked too; uncommitted edits are not read, as the
# config's own commit hook reads committed trees. A config that is no git checkout is
# read as it is. A worktree has no config/ of its own: it checks with the clone's, and
# with none at all the push is refused unless DEEPOPS_CONFIG_DIR=none says so (a check
# without the site's pages passed a change that left them stale, 2026-11-26).
#
# The site's pages carry blocks generated from deepops (scripts/docs/generate.py): a
# deepops change can make them stale. Their regenerated text is committed in the
# throwaway tree (its hook judging them by this very deepops, DEEPOPS_REV) and pushed
# to the config's origin right after deepops, so the pair lands together and no one's
# next check finds the config behind.
clone_config="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/config"
if [[ "${DEEPOPS_CONFIG_DIR:-}" == none ]]; then
    config=""
elif [[ -n "${DEEPOPS_CONFIG_DIR:-}" ]]; then
    config="$(readlink -f "${DEEPOPS_CONFIG_DIR}")"
elif [[ -e config ]]; then
    config="$(readlink -f config)"
elif [[ -e "${clone_config}" ]]; then
    config="$(readlink -f "${clone_config}")"
else
    echo "push.sh: no site config to check with (no config/ here or in the clone); set DEEPOPS_CONFIG_DIR, or DEEPOPS_CONFIG_DIR=none to check without one" >&2
    exit 2
fi
if [[ -n "${config}" && ! -e "${config}" ]]; then
    echo "push.sh: DEEPOPS_CONFIG_DIR ${config} does not exist" >&2
    exit 2
fi
python="${DEEPOPS_PYTHON:-.venv/bin/python}"
[[ -x "${python}" ]] || python=python3
config_pages=""
config_tree=""
config_base=""
config_scratch=""
# shellcheck source=scripts/deepops/export-tree.sh
. scripts/deepops/export-tree.sh  # and scratch.sh
drop_config_tree() {
    if [[ -n "${config_tree}" ]]; then
        scratch_worktree_remove "${config}" "${config_tree}"
        scratch_drop "${config_scratch}"
        config_tree=""
    fi
}
ticket=""
solo=""
self="$(readlink -f "${BASH_SOURCE[0]}")"
# A train's own push is told so by the push that made it; the check it runs, and any
# push.sh a test of the check starts, must not inherit that.
train_of="${DEEPOPS_PUSH_TRAIN_OF:-}"
unset DEEPOPS_PUSH_TRAIN_OF
train_tree=""
train_scratch=""
drop_train_tree() {
    if [[ -n "${train_tree}" ]]; then
        scratch_worktree_remove . "${train_tree}"
        git branch -q -D "push-train-$$" >/dev/null 2>&1 || true
        scratch_drop "${train_scratch}"
        train_tree=""
    fi
}
# The check reads a throwaway worktree of the commit it judges, never the checkout: an
# edit made in the checkout while its check ran was read by it, so a commit was judged by
# files it did not hold (2026-12-14: half-written changes failed a push's unit tests, and
# a fix on disk could as well have passed a commit without it).
check_tree=""
check_scratch=""
drop_check_tree() {
    if [[ -n "${check_tree}" ]]; then
        drop_tree . "${check_tree}"
        scratch_drop "${check_scratch}"
        check_tree=""
    fi
}
# check_commit COMMIT COMMAND...: COMMAND (the check) run in a worktree of COMMIT.
check_commit() {
    local commit="$1" rc=0
    shift
    drop_check_tree
    scratch_prune_worktrees .
    scratch_dir check_scratch check || return 1
    check_tree="${check_scratch}/tree"
    # As a commit hook's copy (export-tree.sh): what no commit holds linked from here, the
    # submodules too. A worktree made ready anew (worktree.py add) cloned Kubespray from its
    # origin each time, twenty seconds of every push and minutes where the network was slow
    # (2026-12-26). Its config/ is the config it is checked with: linked to the clone's, a
    # step that reads config/ judged another one, and no pass of the hook's was found.
    local linked=""
    [[ ! -d "${config_tree_dir:-}" ]] || linked="${config_tree_dir}"
    export_tree "${PWD}" "${commit}" "${check_tree}" "${linked}" || { drop_check_tree; return 1; }
    (cd "${check_tree}" && DEEPOPS_CHECK_TREE="$(git rev-parse "${commit}^{tree}")" "$@") || rc=$?
    drop_check_tree
    return "${rc}"
}
leave() {
    [[ -z "${ticket}" ]] || rm -f "${ticket}" "${solo}/${ticket##*/}"
    drop_config_tree
    drop_train_tree
    drop_check_tree
}
# A stop (INT, TERM) waits for the check running in the foreground, which a stop of the
# process group ends too, before its tree goes from under it.
on_exit leave
make_config_tree() {
    drop_config_tree
    config_pages=""
    if [[ -z "${config}" ]]; then
        config_tree_dir=none
        return 0
    fi
    if ! git -C "${config}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        config_tree_dir="${config}"
        return 0
    fi
    fetch "${config}"
    config_base="$(git -C "${config}" rev-parse "${remote}/${branch}")"
    scratch_dir config_scratch push
    config_tree="${config_scratch}/config"
    # A killed run's tree is swept with its directory (scratch.sh); its entry goes here.
    scratch_prune_worktrees "${config}"
    git -C "${config}" worktree add -q --lock --reason "$(scratch_worktree_reason)" --detach "${config_tree}" HEAD
    if ! git -C "${config_tree}" rebase -q --rebase-merges "${config_base}" >/dev/null 2>&1; then
        git -C "${config_tree}" rebase --abort >/dev/null 2>&1 || true
        echo "push.sh: the config checkout's unpushed commits do not rebase onto ${remote}/${branch}; rebase them there first" >&2
        return 1
    fi
    config_tree_dir="${config_tree}"
    regenerate_pages
}

# The site's pages regenerated from this deepops, committed in the throwaway tree when
# they changed: config_pages is then that commit, pushed after deepops. The checkout's
# own unpushed commits go with it, so they must already sit on the config's origin
# (pushed as they are, the checkout stays level with its origin).
regenerate_pages() {
    [[ -f scripts/docs/generate.py ]] || return 0
    DEEPOPS_CONFIG_DIR="${config_tree}" "${python}" scripts/docs/generate.py --site >/dev/null
    [[ -n "$(git -C "${config_tree}" status --porcelain)" ]] || return 0
    if ! git -C "${config}" merge-base --is-ancestor "${config_base}" HEAD; then
        echo "push.sh: this change regenerates the site config's pages, and the config checkout has unpushed commits behind ${remote}/${branch}; rebase or push them first" >&2
        return 1
    fi
    git -C "${config_tree}" add -A
    DEEPOPS_REV="$(git rev-parse HEAD)" git -C "${config_tree}" commit -q \
        -m "docs: regenerate the pages from deepops $(git rev-parse --short=12 HEAD)"
    config_pages="$(git -C "${config_tree}" rev-parse HEAD)"
    echo "push.sh: the site config's pages change with this push: $(git -C "${config_tree}" diff --name-only HEAD~1 | tr '\n' ' ')" >&2
}

config_origin() {  # the config's origin main now ("" for a config that is no checkout)
    if [[ -n "${config}" ]] && git -C "${config}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        fetch "${config}"
        git -C "${config}" rev-parse "${remote}/${branch}"
    fi
}

# The push guards (scripts/deepops/pre-push.sh, the pre-push hook: no silent reversal,
# the message standard, no site data) on what a push of commit $1 sends now, before any
# check: they read only the commits, and a refusal at the push itself came after a full
# check of 13 minutes, twice in one day (2026-12-15).
push_guards() {
    printf 'HEAD %s refs/heads/%s %s\n' "$1" "${branch}" "$(git rev-parse "${remote}/${branch}")" |
        scripts/deepops/pre-push.sh
}

# Rebase onto origin/main and run the full check there, with the config tree; base and
# config_base are what was checked. Exits when origin already holds HEAD.
passed_tree=""  # the tree this run's own full check passed on
check_on_origin() {
    fetch .
    base="$(git rev-parse "${remote}/${branch}")"
    if git merge-base --is-ancestor HEAD "${base}"; then
        echo "push.sh: nothing to push; ${remote}/${branch} already holds HEAD"
        exit 0
    fi
    git rebase -q --rebase-merges "${base}"
    checked="$(git rev-parse HEAD)"
    if [[ "${checked}" == "${base}" ]]; then  # a train carried them, or a peer landed the same changes
        echo "push.sh: nothing to push; ${remote}/${branch} already holds this checkout's changes"
        exit 0
    fi
    if ! push_guards "${checked}"; then
        echo "push.sh: the push guards refuse what this push sends (above); not pushed" >&2
        exit 1
    fi
    make_config_tree || exit 2
    local key tree
    key="$(check_pass_key . "${config_tree_dir}" || true)"
    if [[ -n "${key}" && -e "$(check_pass_file "${key}")" ]]; then
        echo "push.sh: this tree passed the full check with this config ($(cat "$(check_pass_file "${key}")")); not checking it again" >&2
        return 0
    fi
    # The site's config is not this repository's: a commit landed there does not undo a
    # full pass of this very tree. Only the steps that judge the config run on it (two
    # passes of half an hour were thrown away for config pushes, 2026-12-07).
    tree="$(git rev-parse 'HEAD^{tree}')"
    if [[ "${tree}" == "${passed_tree}" ]] || compgen -G "$(check_pass_file "${tree}")-*" >/dev/null; then
        echo "push.sh: this tree passed the full check with another commit of the site config; running only the steps that judge the config (check.sh --config)" >&2
        check_commit "${checked}" env DEEPOPS_CONFIG_DIR="${config_tree_dir}" "${check[@]}" --config
        if [[ -n "${key}" ]]; then
            mkdir -p "$(dirname "$(check_pass_file "${key}")")"
            date -Is > "$(check_pass_file "${key}")"
        fi
        return 0
    fi
    check_commit "${checked}" env DEEPOPS_CONFIG_DIR="${config_tree_dir}" "${check[@]}"
    passed_tree="${tree}"
}

# The check and the push, again while origin moves under the check. What is pushed is the
# commit that was checked, by name: a commit made in the checkout during the check stays
# behind and is said.
check_and_push() {
    local now config_now
    while :; do
        check_on_origin
        fetch .
        now="$(git rev-parse "${remote}/${branch}")"
        config_now="$(config_origin)"
        if [[ "${now}" == "${base}" && "${config_now}" == "${config_base}" ]]; then
            git push -q "${remote}" "${checked}:${branch}"
            echo "push.sh: pushed $(git log --oneline -1 "${checked}")"
            if [[ "$(git rev-parse HEAD)" != "${checked}" ]]; then
                echo "push.sh: the checkout moved during the check; what came after ${checked:0:12} is not pushed" >&2
            fi
            # The Rust of the programs for what is live next (rust/SWITCH.md): a push that
            # changed the Python starts the job that builds and judges it, where the clone is
            # set up for that. The push stands whatever comes of it: hosts run the Python then.
            if [[ -f rust/tools/release_build.py ]]; then
                "${python}" rust/tools/release_build.py pushed "${checked}" ||
                    echo "push.sh: the job that builds and judges the Rust did not start (above); hosts run the Python until it has" >&2
            fi
            if [[ -n "${config_pages}" ]]; then
                if ! git -C "${config_tree}" push -q "${remote}" "HEAD:${branch}"; then
                    echo "push.sh: deepops is pushed but the site config's pages are not; push them: git -C ${config} push ${remote} ${config_pages}:${branch}" >&2
                    exit 1
                fi
                echo "push.sh: pushed the site config's pages $(git -C "${config_tree}" log --oneline -1 HEAD)"
            fi
            exit 0
        fi
        if [[ "${now}" != "${base}" ]]; then
            echo "push.sh: deepops' origin moved since the check (${base:0:12} -> ${now:0:12}); rebasing and checking again" >&2
        else
            echo "push.sh: only the site config's origin moved since the check (${config_base:0:12} -> ${config_now:0:12}); the full check stands" >&2
        fi
    done
}

# The pushes behind this one that can ride with it: alive, of a push.sh that knows trains
# (the ticket's second line: train <commit> <config>), checked with the same site config,
# and not left by a train that failed.
train_max="${DEEPOPS_PUSH_TRAIN:-8}"
riders() {
    local other n=0
    for other in "${queue}"/*; do
        [[ "${other}" > "${ticket}" && -d "/proc/${other##*-}" && ! -e "${solo}/${other##*/}" ]] || continue
        [[ "$(sed -n 2p "${other}" 2>/dev/null)" == "train "?*" ${config:-none}" ]] || continue
        echo "${other}"
        ((++n < $1)) || break
    done
}

# This push with at most $1 riders on top, checked once and pushed together. 0: all of
# it is on origin. 1: no train was made (nobody to carry, nothing of them applied).
# 2: its check failed; train_carried is how many it carried, and a single rider is marked
# to be checked alone.
train_carried=0
train() {
    local -a others=() carried=()
    local other sha onto tip
    mapfile -t others < <(riders "$1")
    ((${#others[@]} > 0)) || return 1
    fetch .
    onto="$(git rev-parse "${remote}/${branch}")"
    ! git merge-base --is-ancestor HEAD "${onto}" || return 1
    scratch_prune_worktrees .
    scratch_dir train_scratch train || return 1
    train_tree="${train_scratch}/tree"
    if [[ -f scripts/deepops/worktree.py ]]; then  # with the links and the environment the check reads
        python3 scripts/deepops/worktree.py add "${train_tree}" "push-train-$$" --from "${onto}" --lock "$(scratch_worktree_reason)" >/dev/null
    else
        git worktree add -q --lock --reason "$(scratch_worktree_reason)" -b "push-train-$$" "${train_tree}" "${onto}"
    fi || { drop_train_tree; return 1; }
    if ! git -C "${train_tree}" rebase -q --rebase-merges --onto "${onto}" "${onto}" "$(git rev-parse HEAD)" >/dev/null 2>&1; then
        git -C "${train_tree}" rebase --abort >/dev/null 2>&1 || true
        drop_train_tree
        return 1  # the push alone says what does not rebase
    fi
    tip="$(git -C "${train_tree}" rev-parse HEAD)"
    for other in "${others[@]}"; do
        sha="$(sed -n 2p "${other}" 2>/dev/null | cut -d' ' -f2)"
        git cat-file -e "${sha}^{commit}" 2>/dev/null || continue
        if git -C "${train_tree}" rebase -q --rebase-merges --onto "${tip}" "${onto}" "${sha}" >/dev/null 2>&1 \
            && [[ "$(git -C "${train_tree}" rev-parse HEAD)" != "${tip}" ]]; then
            tip="$(git -C "${train_tree}" rev-parse HEAD)"
            carried+=("${other}")
        else  # it does not apply on the ones before it, or brings nothing: it waits its turn
            git -C "${train_tree}" rebase --abort >/dev/null 2>&1 || true
            git -C "${train_tree}" checkout -q --detach "${tip}"
        fi
    done
    if ((${#carried[@]} == 0)); then
        drop_train_tree
        return 1
    fi
    git -C "${train_tree}" checkout -q -B "push-train-$$" "${tip}" || { drop_train_tree; return 1; }
    echo "push.sh: carrying ${#carried[@]} waiting push(es), one check for all: $(for other in "${carried[@]}"; do sed -n 1p "${other}" 2>/dev/null | cut -d, -f3; done | tr '\n' ' ')" >&2
    # A push of its own in the train's tree, under this one's lock and place: a failed
    # check ends it as it ends any push (as a function called in a condition, the same
    # steps would run on past a failure).
    if (cd "${train_tree}" && DEEPOPS_PUSH_TRAIN_OF=$$ DEEPOPS_CONFIG_DIR="${config:-none}" exec bash "${self}"); then
        drop_train_tree
        return 0
    fi
    drop_train_tree
    train_carried=${#carried[@]}
    if ((train_carried == 1)); then
        mkdir -p "${solo}"
        : > "${solo}/${carried[0]##*/}"
        echo "push.sh: the check with the one waiting push failed (above); each of the two is now checked alone, this one first" >&2
    else
        echo "push.sh: the check of the pushes together failed (above); trying with half of them" >&2
    fi
    return 2
}


# The train's own push runs under the lock and the place of the push that made it.
if [[ -n "${train_of}" ]]; then
    check_and_push
fi

# Only a commit whose tree passed the full check takes a place in the queue: one that
# fails would otherwise fail there, with every push behind it waiting (an urgent push
# is checked at the head instead). The check runs here, in a slot of the commit hooks'.
# DEEPOPS_PUSH_GATE=0 queues without it (the queue's own tests, whose stub check counts);
# DEEPOPS_PUSH_GATE=passed checks nothing here: a tree with no pass ends it (status 75), for
# land.py to have it checked elsewhere.
if [[ -n "${check_only}" || ( -z "${urgent}" && "${DEEPOPS_PUSH_GATE:-1}" != 0 ) ]]; then
    # Rebased first: a conflict with main is found now, not at the head of the queue
    # after a whole check (2026-12-07), and the tree checked is the one to be pushed.
    fetch .
    if git merge-base --is-ancestor HEAD "${remote}/${branch}"; then
        echo "push.sh: nothing to push; ${remote}/${branch} already holds HEAD"
        exit 0
    fi
    if ! git rebase -q --rebase-merges "${remote}/${branch}"; then
        git rebase --abort >/dev/null 2>&1 || true
        echo "push.sh: this branch does not rebase onto ${remote}/${branch} (above); rebase it first; not queued" >&2
        exit 1
    fi
    if ! push_guards "$(git rev-parse HEAD)"; then
        echo "push.sh: the push guards refuse what this push sends (above); not queued" >&2
        exit 1
    fi
    tree="$(git rev-parse 'HEAD^{tree}')"
    passed="$(ls "$(dirname "$(check_pass_file x)")/${tree}-"* 2>/dev/null | head -1 || true)"
    if [[ -n "${passed}" ]]; then
        echo "push.sh: this tree passed the full check at $(cat "${passed}"); $([[ -n "${check_only}" ]] && echo nothing to check || echo queueing)" >&2
    elif [[ "${DEEPOPS_PUSH_GATE:-1}" == passed ]]; then
        echo "push.sh: no full check has passed on this tree; not queued" >&2
        exit 75
    else
        echo "push.sh: no full check has passed on this tree; checking it before it joins the queue" >&2
        # With the config the queue's check reads (its origin's main and the checkout's
        # own commits), never the checkout as it stands: that lags its origin until
        # sync.py moves it, and a config change landed with its deepops half failed here
        # on lines it had already deleted (2026-12-15).
        make_config_tree || exit 2
        # A hook's slot, never the one kept for the push at the queue's head.
        if ! check_commit HEAD env DEEPOPS_CHECK_PRIORITY="" DEEPOPS_CONFIG_DIR="${config_tree_dir}" CHECK_FAIL_FAST=1 scripts/check.sh; then
            echo "push.sh: the check failed (above); not queued" >&2
            exit 1
        fi
        drop_config_tree
    fi
    [[ -z "${check_only}" ]] || exit 0
fi

# This push's place in the queue: a ticket named by when it came, so the oldest is first
# (an urgent one's name sorts before every other's). A ticket whose process is gone is
# taken away by whoever waits behind it.
mkdir -p "${queue}"
solo="${queue}.solo"
ticket="${queue}/${urgent:+0}$(date +%s%N)-$$"
printf 'pid %s, %s, %s, since %s\ntrain %s %s\n' "$$" "$(id -un)" "${PWD}" "$(date -Is)" \
    "$(git rev-parse HEAD)" "${config:-none}" > "${ticket}"
ahead() {
    local other
    for other in "${queue}"/*; do
        [[ "${other}" < "${ticket}" ]] || continue
        if [[ -d "/proc/${other##*-}" ]]; then
            echo "${other}"
        else
            rm -f "${other}" "${solo}/${other##*/}"
        fi
    done
}
said=""
while mapfile -t before < <(ahead) && ((${#before[@]} > 0)); do
    if [[ "${before[0]}" != "${said}" ]]; then
        echo "push.sh: waiting in the queue behind ${#before[@]} push(es); the first is $(sed -n 1p "${before[0]}" 2>/dev/null || echo 'ending')" >&2
        said="${before[0]}"
    fi
    sleep 2
done
exec 9>>"${lock}"
if ! flock -n 9; then
    echo "push.sh: waiting to check and push for $(cat "${lock}" 2>/dev/null || echo 'another checkout')" >&2
    flock 9
fi
printf 'pid %s, %s, %s, since %s\n' "$$" "$(id -un)" "${PWD}" "$(date -Is)" > "${lock}"
carry="${train_max}"
[[ -z "${urgent}" ]] || carry=0
while ((carry > 0)); do
    train "${carry}" && made=0 || made=$?
    if ((made == 0)); then
        fetch .
        git rebase -q --rebase-merges "${remote}/${branch}"  # this checkout's commits are on origin now
        exit 0
    fi
    ((made == 2)) || break
    carry=$((train_carried / 2))
done
check_and_push
