#!/usr/bin/env bash
set -e
. '{{ slurm_config_dir }}/shared/lib/log.sh'
# slurmd runs it with almost no environment (deepops_system_path).
export PATH={{ deepops_system_path }}

part_log slurm-prolog "START user=$SLURM_JOB_USER job=$SLURM_JOB_ID"  # never fails the job
# This job runs here from now on, for the epilog's question whether a user has another
# job on this node (shared/lib/job-records.sh). Never fails the job.
job_records_dir='{{ slurm_job_records_dir }}'
if [ -r '{{ slurm_config_dir }}/shared/lib/job-records.sh' ] && . '{{ slurm_config_dir }}/shared/lib/job-records.sh' \
   && job_record_add "${SLURM_JOB_ID-}" "${SLURM_JOB_UID-}"; then
    :
else
    part_log slurm-prolog "[WARN] could not record job ${SLURM_JOB_ID-} in $job_records_dir"
fi
{{ slurm_config_dir }}/shared/bin/run-parts.sh {{ slurm_config_dir }}/prolog.d
part_log slurm-prolog "END user=$SLURM_JOB_USER job=$SLURM_JOB_ID"
