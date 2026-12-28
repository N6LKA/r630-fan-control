#!/usr/bin/env python3
"""Dynamic fan control for LCARS-01 (Dell R630).
Keeps fans at a quiet manual speed when temps are low, hands control
back to iDRAC's automatic curve if CPU or GPU temps cross a safety threshold.
If an NVIDIA GPU is installed but its temperature can't be read, fans stay
on automatic.
"""

import glob
import re
import signal
import subprocess
import sys
import syslog
import time

MANUAL_SPEED_HEX = "0x0a"   # fan duty cycle when quiet (hex, 0x00-0x64 = 0-100%)
TEMP_HIGH_C = 65            # revert to automatic at/above this CPU temp
TEMP_RESUME_C = 55          # must drop back below this before resuming manual
GPU_TEMP_HIGH_C = 75        # revert to automatic at/above this GPU temp
GPU_TEMP_RESUME_C = 65      # GPU must drop below this before resuming manual
RESUME_SUSTAIN_POLLS = 5    # consecutive low readings required before resuming
POLL_INTERVAL_SEC = 30

CPU_TEMP_RE = re.compile(r"^Temp\s+\|\s+\w+\s+\|\s+ok\s+\|\s+[\d.]+\s+\|\s+(\d+)\s+degrees C", re.M)


def run_ipmi(args):
    return subprocess.run(["ipmitool"] + args, capture_output=True, text=True, timeout=10)


def set_manual(speed_hex):
    run_ipmi(["raw", "0x30", "0x30", "0x01", "0x00"])
    run_ipmi(["raw", "0x30", "0x30", "0x02", "0xff", speed_hex])


def set_automatic():
    run_ipmi(["raw", "0x30", "0x30", "0x01", "0x01"])


def read_max_cpu_temp():
    result = run_ipmi(["sdr", "type", "temperature"])
    temps = [int(t) for t in CPU_TEMP_RE.findall(result.stdout)]
    return max(temps) if temps else None


def gpu_present():
    """True if any NVIDIA display/3D device is on the PCI bus (works without a driver)."""
    for dev in glob.glob("/sys/bus/pci/devices/*"):
        try:
            with open(dev + "/vendor") as v, open(dev + "/class") as c:
                if v.read().strip() == "0x10de" and c.read().startswith("0x03"):
                    return True
        except OSError:
            continue
    return False


def read_max_gpu_temp():
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            return None
        return max(int(line) for line in result.stdout.split())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def main():
    syslog.openlog("r630-fan-control")
    # systemd stops us with SIGTERM; turn it into an exit so "finally" runs
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    # Start on automatic and only go quiet once the temps have been read
    set_automatic()
    manual_active, low_streak = False, RESUME_SUSTAIN_POLLS - 1

    try:
        while True:
            temp = read_max_cpu_temp()
            has_gpu = gpu_present()
            gpu = read_max_gpu_temp() if has_gpu else None
            readings = f"CPU {temp}C" + (f", GPU {gpu}C" if has_gpu else "")

            if temp is None or (has_gpu and gpu is None):
                if manual_active or low_streak:
                    syslog.syslog(syslog.LOG_WARNING, f"Could not read temps ({readings}) - automatic for safety")
                set_automatic()
                manual_active, low_streak = False, 0

            elif temp >= TEMP_HIGH_C or (has_gpu and gpu >= GPU_TEMP_HIGH_C):
                if manual_active:
                    syslog.syslog(syslog.LOG_WARNING, f"{readings} too hot - reverting to automatic")
                    set_automatic()
                manual_active, low_streak = False, 0

            elif not manual_active:
                if temp < TEMP_RESUME_C and (not has_gpu or gpu < GPU_TEMP_RESUME_C):
                    low_streak += 1
                    if low_streak >= RESUME_SUSTAIN_POLLS:
                        syslog.syslog(f"{readings} stable - setting manual {MANUAL_SPEED_HEX}")
                        set_manual(MANUAL_SPEED_HEX)
                        manual_active, low_streak = True, 0
                else:
                    low_streak = 0

            time.sleep(POLL_INTERVAL_SEC)
    finally:
        set_automatic()
        syslog.syslog("Shutting down - reverted to automatic fan control")


if __name__ == "__main__":
    main()
