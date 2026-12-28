#!/bin/sh
# The settings a machine's firmware and cards hold, one "<of what>: <setting><TAB><value>"
# a line, for fleet_drift (plugins/filter/fleet.py): no package or file shows them, so a
# new machine of a known model differs unseen. Of the machine's model or the card's, as
# only those of one model are alike. Read-only.
cd / || exit
dmi=/sys/class/dmi/id
model=$(cat "$dmi/product_name" 2>/dev/null)
tab=$(printf '\t')
of_model() { [ -z "$model" ] || printf '%s: %s\t%s\n' "$model" "$1" "$2"; }

of_model "threads per core" "$(LC_ALL=C lscpu | sed -n 's/^Thread(s) per core: *//p')"
of_model "NUMA nodes" "$(find /sys/devices/system/node -maxdepth 1 -name 'node[0-9]*' | wc -l)"
# Of the CPU's model: lower than another's where the firmware has turbo off.
cpu=$(LC_ALL=C lscpu | sed -n 's/^Model name: *//p' | head -n 1)
clock=$(cat /sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq 2>/dev/null | sort -n | tail -n 1)
[ -z "$cpu" ] || [ -z "$clock" ] || printf '%s: highest clock\t%s MHz\n' "$cpu" "$((clock / 1000))"
groups=$(find /sys/kernel/iommu_groups -mindepth 1 -maxdepth 1 2>/dev/null | wc -l)
of_model "IOMMU" "$([ "$groups" -gt 0 ] && echo on || echo off)"
if command -v lspci >/dev/null; then
    acs=$(lspci -vvv 2>/dev/null | grep -c 'ACSCtl:.*SrcValid+')
    of_model "PCIe ACS" "$([ "$acs" -gt 0 ] && echo on || echo off)"
fi

# Supermicro's own command (roles/bmc/tasks/fan_mode.yml): other vendors' boards answer it
# with something else. Without ipmitool said so: silence would read as no difference.
if [ -e /dev/ipmi0 ] && grep -qi supermicro "$dmi/board_vendor" 2>/dev/null; then
    if command -v ipmitool >/dev/null; then
        case $(timeout 20 ipmitool -I open raw 0x30 0x45 0x00 2>/dev/null | tr -d ' ') in
        00) fan=standard ;; 01) fan=full ;; 02) fan=optimal ;; 04) fan=heavy_io ;;
        *) fan=unreadable ;;
        esac
    else
        fan="unread, no ipmitool"
    fi
    of_model "fan mode" "$fan"
fi

command -v nvidia-smi >/dev/null || exit 0
timeout 60 nvidia-smi --query-gpu=name,ecc.mode.current,ecc.mode.pending,power.limit,persistence_mode \
    --format=csv,noheader 2>/dev/null | sort -u |
    awk -F', ' -v tab="$tab" '
        function add(what, value,   key) {
            key = $1 ": " what
            if (seen[key, value]++) return
            all[key] = all[key] (all[key] == "" ? "" : ",") value
        }
        NF == 5 { add("ECC", $2); add("ECC after a reboot", $3); add("power limit", $4); add("persistence", $5) }
        END { for (key in all) print key tab all[key] }'
exit 0
