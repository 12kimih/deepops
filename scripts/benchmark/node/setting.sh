#!/bin/bash
# Change one setting of a running node for a measurement, as root on the node:
#   ssh <node> 'sudo bash -s <state>' < setting.sh      (README.md lists the states)
#   ssh <node> 'sudo bash -s restore' < setting.sh      puts back what the first call found
# Nothing here outlives a reboot. Each call ends with the state the node is really in.
set -euo pipefail
saved=/run/node-bench
sys=/sys/devices/system

acs_devices() { lspci -Dvv 2>/dev/null | awk '/^[0-9a-f]/ {d = $1} /ACSCtl:/ {print d}'; }
gpu_devices() { lspci -Dd 10de: | awk '/3D|VGA/ {print $1}'; }

# what each file and register held before the first change
save() {
    [ ! -e "${saved}/done" ] || return 0
    mkdir -p "${saved}"
    local f d
    for f in "${sys}"/cpu/cpu*/power/energy_perf_bias "${sys}"/cpu/cpu*/cpuidle/state*/disable \
        "${sys}"/cpu/intel_uncore_frequency/*/min_freq_khz /proc/sys/kernel/numa_balancing; do
        [ ! -e "${f}" ] || echo "${f} $(cat "${f}")"
    done >"${saved}/files"
    grep -o '\[.*\]' /sys/kernel/mm/transparent_hugepage/enabled | tr -d '[]' >"${saved}/thp"
    for d in $(acs_devices); do echo "${d} ECAP_ACS+6.w=$(setpci -s "${d}" ECAP_ACS+6.w)"; done >"${saved}/registers"
    for d in $(gpu_devices); do echo "${d} CAP_EXP+8.w=$(setpci -s "${d}" CAP_EXP+8.w)"; done >>"${saved}/registers"
    touch "${saved}/done"
}

restore() {
    local f value d register
    while read -r f value; do echo "${value}" >"${f}"; done <"${saved}/files"
    cat "${saved}/thp" >/sys/kernel/mm/transparent_hugepage/enabled
    while read -r d register; do setpci -s "${d}" "${register}"; done <"${saved}/registers"
}

# acs-on: what Linux sets while an IOMMU is on: source validation, request and completion
# redirect, upstream forwarding, as far as the device has them
acs_on() {
    local d has
    for d in $(acs_devices); do
        has=$(setpci -s "${d}" ECAP_ACS+4.w)
        setpci -s "${d}" "ECAP_ACS+6.w=$(printf %04x $((0x${has} & 0x1d)))"
    done
}
max_read() { # 2: 512 bytes, 5: 4096
    local d
    for d in $(gpu_devices); do
        setpci -s "${d}" "CAP_EXP+8.w=$(printf %04x $((0x$(setpci -s "${d}" CAP_EXP+8.w) & 0x8fff | $1 << 12)))"
    done
}
idle_off() { # NAME...: these idle states away
    local f
    for f in "${sys}"/cpu/cpu*/cpuidle/state*; do
        [[ " $* " != *" $(cat "${f}/name") "* ]] || echo 1 >"${f}/disable"
    done
}
write() { # VALUE FILE...
    local value=$1 f
    shift
    for f in "$@"; do echo "${value}" >"${f}"; done
}

save
case ${1:-} in
    acs-on) acs_on ;;
    max-read-512) max_read 2 ;;
    max-read-4096) max_read 5 ;;
    no-c6) idle_off C6 C6P ;;
    no-c1e) idle_off C1E C6 C6P ;;
    bias-0) write 0 "${sys}"/cpu/cpu*/power/energy_perf_bias ;;
    uncore-max) for d in "${sys}"/cpu/intel_uncore_frequency/*/; do cat "${d}max_freq_khz" >"${d}min_freq_khz"; done ;;
    no-numa-balancing) write 0 /proc/sys/kernel/numa_balancing ;;
    huge-pages-always) write always /sys/kernel/mm/transparent_hugepage/enabled ;;
    restore) restore ;;
    show) ;;
    *)
        echo "no such state: ${1:-}" >&2
        exit 2
        ;;
esac

on=0
for d in $(acs_devices); do [ "$(setpci -s "${d}" ECAP_ACS+6.w)" = 0000 ] || on=$((on + 1)); done
gpu=$(gpu_devices | head -1)
echo "$(hostname -s) ${1}: ACS on at ${on} ports;" \
    "largest read $((128 << (0x$(setpci -s "${gpu}" CAP_EXP+8.w) >> 12 & 7)));" \
    "idle states off $(cat "${sys}"/cpu/cpu0/cpuidle/state*/disable | grep -c 1 || true);" \
    "energy bias $(cat "${sys}"/cpu/cpu0/power/energy_perf_bias 2>/dev/null || echo none);" \
    "NUMA balancing $(cat /proc/sys/kernel/numa_balancing);" \
    "huge pages $(grep -o '\[.*\]' /sys/kernel/mm/transparent_hugepage/enabled)"
