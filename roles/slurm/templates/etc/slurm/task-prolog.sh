#!{{ slurm_task_shell }} sh
# Slurm's TaskProlog: runs as the job user before every task of every step. Each part
# in task-prolog.d prints `export NAME=value` (or `unset NAME`) lines, which Slurm
# applies to the task's environment, or a `print text` line, which Slurm writes to the
# task's output. Only those lines pass, and a failing part is skipped: a task prolog
# that fails cancels the task.
# https://slurm.schedmd.com/prolog_epilog.html
# In a Pyxis step it runs inside the container (slurmstepd runs it after Pyxis entered
# it), so it and its parts run with the static busybox they name on their #! line,
# whose applets (timeout, grep, id, ...) need nothing from the image; roles/slurm binds
# all three into every container (roles/pyxis, pyxis_task_prolog_mounts_file).
# The task's PATH is the user's; the parts get the system's.
export PATH={{ deepops_system_path }}
for part in '{{ slurm_config_dir }}'/task-prolog.d/*; do
    [ -x "$part" ] || continue
    lines=$(timeout 10 "$part" 2>/dev/null | grep -E '^(export [A-Za-z_][A-Za-z0-9_]*=|unset [A-Za-z_][A-Za-z0-9_]*$|print )') || continue
    printf '%s\n' "$lines"
    # The later parts see it too: the thread counts follow a rank's CPUs.
    while IFS= read -r line; do
        case $line in
            'export PATH='*) ;;
            'export '*) export "${line#export }" ;;
            'unset '*) unset "${line#unset }" ;;
        esac
    done <<EOF
$lines
EOF
done
exit 0
