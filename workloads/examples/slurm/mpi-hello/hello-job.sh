#!/bin/bash
#SBATCH --job-name=mpi-hello
#SBATCH --ntasks=2
#SBATCH --time=0:10:00
#SBATCH --output=hello-job.out

srun ./mpi-hello
