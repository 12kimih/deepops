#!/usr/bin/env bash
# The site config's commit hook (scripts/setup.sh links it into config/.git/hooks): the
# settings checks of scripts/deepops/config_lint.py run on what is being committed, so
# a value a deploy would refuse (a retired setting, a removal the registry does not
# know, a setting nothing reads) never reaches the clone deploys run from; its roster
# must pass scripts/deepops/people.py check; and its pages' generated blocks (scripts/docs/generate.py) must match the settings committed,
# and its texts keep the Korean glossary (scripts/deepops/terms.py --site).
#
# Both sides are read as committed: the site at its staged tree, deepops in a throwaway
# worktree, so work in progress in either clone blocks no one's commit. The deepops is
# the one the pages describe: DEEPOPS_REV when the caller names it (scripts/push.sh
# commits the pages a deepops change regenerates, judged by that change), fetched from the
# checkout DEEPOPS_FROM where this clone has not got it (a push from another clone), else origin's
# main, fetched, which is what scripts/deepops/sync.py brings in. Never the clone's own
# HEAD: the shared clone is behind main until the owner syncs it, and judging by it
# refused every regenerated page while deepops' check, judging by main, demanded one
# (2026-11-26).
set -euo pipefail

tree="$(git write-tree)"
site="$(git rev-parse --show-toplevel)"
deepops="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
# shellcheck source=scripts/deepops/export-tree.sh
. "${deepops}/scripts/deepops/export-tree.sh"
# shellcheck source=scripts/deepops/scratch.sh
. "${deepops}/scripts/deepops/scratch.sh"
# The hook runs with this repository's GIT_DIR and index; the checks read deepops too.
clear_git_env

work=""
scratch_dir work config-hook
on_exit 'cd /; drop_tree "${deepops}" "${work}/deepops"; scratch_drop "${work}"'
rev="${DEEPOPS_REV:-}"
if [ -z "${rev}" ]; then
    git -C "${deepops}" fetch -q origin main \
        || echo "config hook: could not fetch deepops; judging the pages by its last fetched main" >&2
    rev="$(git -C "${deepops}" rev-parse origin/main)"
fi
has_rev() { git -C "${deepops}" cat-file -e "${rev}^{commit}" 2>/dev/null; }
if ! has_rev && [ -n "${DEEPOPS_FROM:-}" ]; then
    git -C "${deepops}" fetch -q --no-write-fetch-head "${DEEPOPS_FROM}" "${rev}" || true  # said below
fi
if ! has_rev; then
    echo "config hook: deepops ${rev} is not in ${deepops}; fetch it there first" >&2
    exit 1
fi
export_tree "${deepops}" "${rev}" "${work}/deepops"

cd "${work}/deepops"
export DEEPOPS_CONFIG_DIR="${site}" DEEPOPS_SITE_REV="${tree}"
# Every check, as scripts/check.sh runs them on the config it links: a list kept here
# let a value the full check refuses (machines) be committed to a site check.sh never
# links (2026-12-21).
"${deepops}/.venv/bin/python" scripts/deepops/config_lint.py
"${deepops}/.venv/bin/python" scripts/docs/generate.py --check --site
# The roster as staged, with the settings beside it: a UID a lab's group already has
# passed here and stopped the directory's deploy.
if git -C "${site}" cat-file -e "${tree}:people.yml" 2>/dev/null; then
    mkdir "${work}/site"
    git -C "${site}" archive "${tree}" | tar -x -C "${work}/site"
    "${deepops}/.venv/bin/python" scripts/deepops/people.py check "${work}/site/people.yml"
fi
# The Korean glossary over the site's own files as staged (deepops checks its own).
"${deepops}/.venv/bin/python" scripts/deepops/terms.py --site
