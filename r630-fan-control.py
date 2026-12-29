#!/usr/bin/env python3
"""Dynamic fan control for LCARS-01 (Dell R630).
Holds fans at a quiet manual speed, raises it a few percent at a time when the
CPU or an NVIDIA GPU warms up, and lowers it again as they cool. iDRAC's
automatic curve is only used if temps reach the emergency limits or the CPU
temperature can't be read.
"""

import glob
import re
import signal
import subprocess
import sys
import syslog
import time

MIN_SPEED = 10              # quiet fan duty cycle, percent
MAX_SPEED = 60              # highest speed the script sets itself
STEP_UP = 2                 # percent added per poll while warm
STEP_UP_FAST = 10           # percent added per poll while hot
STEP_DOWN = 2               # percent removed after each cool period
COOL_POLLS = 3              # consecutive cool polls before stepping down
POLL_INTERVAL_SEC = 10
UNREADABLE_GPU_SPEED = 35   # card installed but temperature unavailable

# (step down below, step up at, step up fast at, emergency: iDRAC automatic)
CPU_LIMITS = (52, 60, 65, 70)
GPU_LIMITS = (72, 76, 80, 85)

CPU_TEMP_RE = re.compile(r"^Temp\s+\|\s+\w+\s+\|\s+ok\s+\|\s+[\d.]+\s+\|\s+(\d+)\s+degrees C", re.M)


def run_ipmi(args):
    return subprocess.run(["ipmitool"] + args, capture_output=True, text=True, timeout=10)


def set_speed(percent):
    run_ipmi(["raw", "0x30", "0x30", "0x01", "0x00"])
    run_ipmi(["raw", "0x30", "0x30", "0x02", "0xff", f"0x{percent:02x}"])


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


def next_speed(speed, cool_polls, cpu, gpu):
    """Return (speed, cool_polls) for one poll. gpu is None with no card."""
    readings = [(cpu, CPU_LIMITS)] + ([(gpu, GPU_LIMITS)] if gpu is not None else [])
    if any(t >= lim[2] for t, lim in readings):
        return min(speed + STEP_UP_FAST, MAX_SPEED), 0
    if any(t >= lim[1] for t, lim in readings):
        return min(speed + STEP_UP, MAX_SPEED), 0
    if all(t < lim[0] for t, lim in readings):
        cool_polls += 1
        if cool_polls >= COOL_POLLS:
            return max(speed - STEP_DOWN, MIN_SPEED), 0
        return speed, cool_polls
    return speed, 0


def main():
    syslog.openlog("r630-fan-control")
    # systemd stops us with SIGTERM; turn it into an exit so "finally" runs
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    speed, cool_polls = MIN_SPEED, 0
    applied = None          # last thing sent to iDRAC: a percent or "auto"
    emergency = False

    try:
        while True:
            cpu = read_max_cpu_temp()
            has_gpu = gpu_present()
            gpu = read_max_gpu_temp() if has_gpu else None
            readings = f"CPU {cpu}C" + (f", GPU {gpu}C" if has_gpu else "")

            if cpu is None:
                target = "auto"
            elif cpu >= CPU_LIMITS[3] or (gpu is not None and gpu >= GPU_LIMITS[3]):
                emergency, target = True, "auto"
            elif emergency and (cpu >= CPU_LIMITS[1] or (gpu is not None and gpu >= GPU_LIMITS[1])):
                target = "auto"
            else:
                if emergency:
                    emergency, speed, cool_polls = False, MAX_SPEED, 0
                speed, cool_polls = next_speed(speed, cool_polls, cpu, gpu)
                if has_gpu and gpu is None:
                    speed = max(speed, UNREADABLE_GPU_SPEED)
                target = speed

            if target != applied:
                if target == "auto":
                    set_automatic()
                    syslog.syslog(syslog.LOG_WARNING, f"{readings} - iDRAC automatic")
                else:
                    set_speed(target)
                    syslog.syslog(f"{readings} - fans {target}%")
                applied = target

            time.sleep(POLL_INTERVAL_SEC)
    finally:
        set_automatic()
        syslog.syslog("Shutting down - reverted to automatic fan control")


if __name__ == "__main__":
    main()
