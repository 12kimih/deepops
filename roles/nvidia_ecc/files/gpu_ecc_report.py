"""Each NVIDIA GPU's ECC modes and memory bus width, one line per GPU, through NVML:

    index, current, pending, bus_width
    0, Enabled, Enabled, 5120

current and pending as nvidia-smi writes them (Enabled, Disabled, or [N/A] on a GPU
without ECC); bus_width in bits, 0 where NVML does not say. The width tells the memory:
an HBM stack has a 1024-bit interface (JEDEC JESD235), a GDDR device 32 bits, and no GDDR
board is wider than 512. nvidia-smi reports no width, so the role reads NVML itself,
from the library the driver installs. Standard library only: it runs on any node.
"""

import ctypes
import sys

NOT_SUPPORTED = 3
DRIVER_NOT_LOADED = 9


def main():
    try:
        nvml = ctypes.CDLL("libnvidia-ml.so.1")
    except OSError:
        return 0  # no driver, no GPU to report
    rc = nvml.nvmlInit_v2()
    if rc == DRIVER_NOT_LOADED:
        return 0  # the driver's files but no GPU (a CPU node from a GPU node's image)
    if rc != 0:
        print(f"NVML did not initialise (error {rc})", file=sys.stderr)
        return 1
    try:
        count = ctypes.c_uint()
        if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0:
            print("NVML did not count the GPUs", file=sys.stderr)
            return 1
        for index in range(count.value):
            handle = ctypes.c_void_p()
            if nvml.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(handle)) != 0:
                print(f"NVML did not open GPU {index}", file=sys.stderr)
                return 1
            current, pending = ctypes.c_int(), ctypes.c_int()
            rc = nvml.nvmlDeviceGetEccMode(handle, ctypes.byref(current), ctypes.byref(pending))
            if rc == NOT_SUPPORTED:
                modes = ["[N/A]", "[N/A]"]
            elif rc == 0:
                modes = ["Enabled" if m.value else "Disabled" for m in (current, pending)]
            else:
                print(f"NVML did not read GPU {index}'s ECC mode (error {rc})", file=sys.stderr)
                return 1
            width = ctypes.c_uint()
            if nvml.nvmlDeviceGetMemoryBusWidth(handle, ctypes.byref(width)) != 0:
                width.value = 0
            print(f"{index}, {modes[0]}, {modes[1]}, {width.value}")
        return 0
    finally:
        nvml.nvmlShutdown()


if __name__ == "__main__":
    sys.exit(main())
