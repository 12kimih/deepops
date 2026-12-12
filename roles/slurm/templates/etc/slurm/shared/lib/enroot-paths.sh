# shellcheck shell=bash
# Sourced by the enroot prolog and epilog and the podman prolog. Each tool's own
# configuration is the one place its per-user paths are set; reading it here at job time
# (container_conf.py beside this file, which reads it as the tool does) keeps the parts
# in step with it whichever play wrote it.
# Its messages go through part_log (log.sh), loaded here so every part that sources
# this library has it.
. '{{ slurm_config_dir }}/shared/lib/log.sh'

enroot_conf=/etc/enroot/enroot.conf
podman_conf=/etc/containers/storage.conf
container_conf='{{ slurm_config_dir }}/shared/lib/container_conf.py'

# container_user_path TOOL CONF [KEY]: the job user's path in TOOL's configuration,
# expanded by their bash as enroot expands it ("$(id -u)", "${HOME}", "$UID"). Fails when
# nothing sets it: the tool's built-in default is then in use, which it manages itself. A
# configuration that cannot be read is logged too.
container_user_path() {
    local value rc=0
    value=$(python3 -I "$container_conf" "$@") || rc=$?
    [ "$rc" -le 1 ] || part_log "slurm-$1" "cannot read $2 (exit $rc)"
    [ "$rc" = 0 ] || return 1
    # shellcheck disable=SC2016 # expanded by the user's shell
    value=$(runuser -u "$SLURM_JOB_USER" -- bash -c 'eval echo "$1"' _ "$value") || {
        part_log "slurm-$1" "cannot expand $2's path as $SLURM_JOB_USER"
        return 1
    }
    # Never a path that could reach beyond the user's own directory.
    case "$value" in
        /*/*) ;;
        *) return 1 ;;
    esac
    printf '%s\n' "$value"
}

# enroot_user_path KEY: the job user's value of KEY (ENROOT_RUNTIME_PATH, ...).
enroot_user_path() {
    container_user_path enroot "$enroot_conf" "$1"
}

# container_make_dir PATH: make PATH, the job user's, mode 0700. Only as root and only
# under enroot_root_only_parent.
container_make_dir() {
    install -d -m 0700 -o "$SLURM_JOB_UID" -g "$(id -g -- "$SLURM_JOB_USER")" -- "$1" 2>/dev/null
}

# enroot_owned_dir PATH: PATH is a real directory (not a symlink) owned by the job user.
enroot_owned_dir() {
    [ -d "$1" ] && [ ! -L "$1" ] && [ "$(stat -c %u -- "$1")" = "$SLURM_JOB_UID" ]
}

# enroot_root_owned_above PATH: every directory above PATH is a real directory root owns,
# so no user can redirect PATH (a symlinked parent would turn `rm` into removing
# whatever root-owned directory it points into).
enroot_root_owned_above() {
    local dir
    dir=$(dirname -- "$1")
    while :; do
        [ -d "$dir" ] && [ ! -L "$dir" ] && [ "$(stat -c %u -- "$dir")" = 0 ] || return 1
        [ "$dir" = / ] && return 0
        dir=$(dirname -- "$dir")
    done
}

# enroot_root_only_parent PATH: PATH's parent no one but root may write to (roles/enroot
# makes the parents so), and every directory above is root's: nobody can put anything
# in PATH's place, so root may make it for the job user.
enroot_root_only_parent() {
    enroot_root_owned_above "$1" && [ $(( 0$(stat -c %a -- "$(dirname -- "$1")") & 022 )) -eq 0 ]
}

# enroot_clear PATH: remove what is at PATH without following a symlink or crossing a
# mount (a user's FUSE mount left inside). Under a root-owned parent whatever is there
# may be another user's plant (made while the parent was world-writable, as roles/enroot
# made it before), so root removes it, and only when every directory above is root's.
# Anywhere else (a ${HOME} path) the job user removes it, which can reach nothing they
# could not remove themselves.
enroot_clear() {
    if enroot_root_owned_above "$1"; then
        rm -rf --one-file-system -- "$1"
    else
        runuser -u "$SLURM_JOB_USER" -- rm -rf --one-file-system -- "$1"
    fi
}

# enroot_empty PATH: remove what the job user's directory PATH holds and keep PATH
# (roles/enroot_defaults: enroot outside a job needs it there). Root empties it where no
# user can put anything in PATH's place (enroot_root_only_parent), the job user
# elsewhere. Never across a mount: a mount point inside is left and reported.
enroot_empty() {
    if enroot_root_only_parent "$1"; then
        find "$1" -xdev -mindepth 1 -delete
    else
        runuser -u "$SLURM_JOB_USER" -- find "$1" -xdev -mindepth 1 -delete
    fi
}

enroot_log() {
    part_log slurm-enroot "$*"
}
