# r630-fan-control

![Version](https://img.shields.io/badge/version-1.2.0-blue)

Dynamic fan speed control for LCARS-01, a Dell R630 running Proxmox. Works around iDRAC pinning fans at an elevated baseline speed when it can't get thermal telemetry from a non-Dell NVMe adapter, while still protecting against overheating if load actually increases. It also watches an NVIDIA GPU if one is installed, and raises the fans gradually so passively cooled cards get airflow without the noise of iDRAC's automatic curve.

## What it does

- Puts the BMC's fan control into manual mode at a quiet speed via IPMI raw commands
- Polls CPU temperature, and NVIDIA GPU temperature if a card is present, on an interval
- Raises the fan speed a few percent at a time as temperatures climb, faster when they are high, up to a set maximum
- Lowers it again in small steps after temperatures have stayed cool
- Hands control to iDRAC's automatic curve only at the emergency limits, or if the CPU temperature can't be read
- Holds a moderate fixed speed if a GPU is installed but its temperature can't be read
- Returns the fans to automatic control if the service stops or crashes

## Files

- `r630-fan-control.py` — the control script
- `r630-fan-control.service` — systemd unit
- `nvidia-pstated.service` — optional unit that lowers an NVIDIA card's idle power

## Requirements

- `git` and `ipmitool` installed, with local IPMI access working (`ipmitool sdr type fan` should return sensor data)
- Python 3
- Optional: an NVIDIA GPU with its driver and `nvidia-smi`. Without a card, only CPU temps are used

On a bare Proxmox host, `git` usually isn't installed yet:

```bash
apt update && apt install -y git
```

## Manual install

Clone the repo onto the host (public repo, no credentials needed):

```bash
git clone https://github.com/N6LKA/r630-fan-control.git /opt/r630-fan-control
```

Install the script and service:

```bash
cp /opt/r630-fan-control/r630-fan-control.py /usr/local/bin/
cp /opt/r630-fan-control/r630-fan-control.service /etc/systemd/system/
chmod +x /usr/local/bin/r630-fan-control.py

systemctl daemon-reload
systemctl enable --now r630-fan-control.service
```

## Check status / logs

```bash
systemctl status r630-fan-control.service
journalctl -u r630-fan-control.service -f
```

## Checking fan speeds and temps

Useful for a manual spot-check any time, independent of the service:

```bash
ipmitool sdr type fan
ipmitool sdr type temperature
```

To track a trend over several checks, prefix with a timestamp:

```bash
date; ipmitool sdr type fan; ipmitool sdr type temperature
```

## Disable and revert fans to automatic

```bash
systemctl disable --now r630-fan-control.service
ipmitool raw 0x30 0x30 0x01 0x01
```

## Updating

```bash
cd /opt/r630-fan-control
git pull
cp r630-fan-control.py /usr/local/bin/
cp r630-fan-control.service /etc/systemd/system/
systemctl daemon-reload
systemctl restart r630-fan-control.service
```

## Tuning

Edit the constants at the top of `r630-fan-control.py`, then restart the service:

| Constant | Meaning |
|---|---|
| `MIN_SPEED` / `MAX_SPEED` | Quiet fan duty cycle, and the highest the script sets itself (percent) |
| `STEP_UP` / `STEP_UP_FAST` | Percent added per poll when warm, and when hot |
| `STEP_DOWN` | Percent removed after each cool period |
| `COOL_POLLS` | Consecutive cool polls before stepping down |
| `CPU_LIMITS` / `GPU_LIMITS` | Temperatures for: step down below, step up, step up fast, iDRAC automatic |
| `UNREADABLE_GPU_SPEED` | Fan speed when a card is installed but can't be read |
| `POLL_INTERVAL_SEC` | How often to check temps |

## Optional: lower GPU idle power

A data center card can stay in its full-power state while a process keeps a model loaded, even when idle. That heat is what the fans have to remove. [nvidia-pstated](https://github.com/sasha0552/nvidia-pstated) drops the card to a low-power state while idle and raises it when work arrives.

It is a third-party program, not part of this repo and not from NVIDIA or Proxmox. Check its README for supported cards, and test it on your own hardware first. It runs on the host, not in a container, and needs the `libnvidia-api1` package (match your driver version).

Download the release binary to `/usr/local/bin/nvidia-pstated`, make it executable, then:

```bash
cp /opt/r630-fan-control/nvidia-pstated.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now nvidia-pstated.service
```

The unit sets `-tt 85`, the temperature above which the tool forces low power. Set it to suit your card. Recheck after driver upgrades.

To undo: `systemctl disable --now nvidia-pstated.service`.
