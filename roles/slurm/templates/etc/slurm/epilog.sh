#!/usr/bin/env bash
set -e
. '{{ slurm_config_dir }}/shared/lib/log.sh'
# slurmd runs it with almost no environment (deepops_system_path).
export PATH={{ deepops_system_path }}

part_log slurm-epilog "START user=$SLURM_JOB_USER job=$SLURM_JOB_ID"  # never fails the job
# This job's record goes before the parts ask whether another job of the user is
# here (shared/lib/job-records.sh). Never fails the job.
job_records_dir='{{ slurm_job_records_dir }}'
if [ -r '{{ slurm_config_dir }}/shared/lib/job-records.sh' ] && . '{{ slurm_config_dir }}/shared/lib/job-records.sh' \
   && job_record_drop "${SLURM_JOB_ID-}"; then
    :
else
    part_log slurm-epilog "[WARN] could not drop the record of job ${SLURM_JOB_ID-} in $job_records_dir"
fi
{{ slurm_config_dir }}/shared/bin/run-parts.sh {{ slurm_config_dir }}/epilog.d
part_log slurm-epilog "END user=$SLURM_JOB_USER job=$SLURM_JOB_ID"
