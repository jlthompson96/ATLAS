# Desktop PowerShell: bring the desktop side of the core link up

The commands for the Windows desktop end of ATLAS: the WireGuard tunnel, LM Studio, `atlas-hostd` and its helper, and the firewall. `atlas-core` on the Pi needs all four to answer with the model and to show HOST correctly. Background and first-time setup: [wireguard.md](wireguard.md), [core-link.md](core-link.md), [hostd/README.md](../../hostd/README.md).

Fixed values (contracts/services.md §2): Pi `10.77.0.1`, desktop `10.77.0.2`, WireGuard UDP `51820`, LM Studio TCP `1234`, `atlas-hostd` TCP `8770`, helper `127.0.0.1:8771`.

Never paste the LM Studio token or a WireGuard key into a command line, a chat or this repository.

## 0. Open the right shell

Most of this needs an **administrator** PowerShell (Start → type PowerShell → Run as administrator). Windows PowerShell 5.1 is enough.

```powershell
cd <your ATLAS clone>\hostd\scripts
```

## 1. Bring-up, in order

Run these after a reboot or when the HUD shows the link or host as down. Each step has a check; don't move on until it passes.

### 1.1 WireGuard tunnel `atlas`

```powershell
Get-Service 'WireGuardTunnel$atlas'                 # Status should be Running (single quotes: $ is literal)
Start-Service 'WireGuardTunnel$atlas'               # if it was Stopped
& "$env:ProgramFiles\WireGuard\wg.exe" show atlas   # "latest handshake: … ago" once the Pi has sent something
Get-NetIPAddress -IPAddress 10.77.0.2               # the tunnel adapter holds the desktop address
```

No handshake is normal until the Pi sends a packet. The Pi starts one whenever `atlas-core` talks to the desktop (there's no keepalive on purpose).

### 1.2 LM Studio and the model

LM Studio runs in your signed-in session. Its CLI lives under your profile:

```powershell
$lms = "$env:USERPROFILE\.lmstudio\bin\lms.exe"
& $lms server status
& $lms server start                                              # if it isn't running
& $lms ps                                                        # loaded models
& $lms load google/gemma-4-e4b --context-length 16384 -y         # if gemma isn't listed (ADR 0004)
```

Check the server answers and still requires its token:

```powershell
curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:1234/v1/models   # 401 = up, authentication on
Get-NetTCPConnection -LocalPort 1234 -State Listen | Select LocalAddress, LocalPort
```

`401` is the right answer here. `200` means **Require Authentication** is off: turn it back on in LM Studio's Developer tab. Nothing listening means the server isn't started, or **Serve on Local Network** is off (then it listens only on `127.0.0.1`, and the Pi can't reach it).

Unloading frees the GPU: `& $lms unload --all`. `atlas-core` then reports the model as not ready until you load it again.

### 1.3 `atlas-hostd` and the helper

Both run from Task Scheduler (installed once by `desktop-hostd.ps1 -Apply`, section 4).

```powershell
Get-ScheduledTask -TaskName 'ATLAS-hostd','ATLAS-hostd-helper' | Select TaskName, State   # both Running
Get-ScheduledTaskInfo -TaskName 'ATLAS-hostd' | Select LastRunTime, LastTaskResult
Get-ScheduledTaskInfo -TaskName 'ATLAS-hostd-helper' | Select LastRunTime, LastTaskResult

Start-ScheduledTask -TaskName 'ATLAS-hostd'          # start (or restart: Stop-ScheduledTask first)
Start-ScheduledTask -TaskName 'ATLAS-hostd-helper'   # runs in your session; you must be signed in

Get-NetTCPConnection -LocalPort 8770,8771 -State Listen | Select LocalAddress, LocalPort
# expect 10.77.0.2:8770 (hostd) and 127.0.0.1:8771 (helper listener)
```

hostd answers only the Pi. A probe from the desktop itself must get **403**:

```powershell
curl.exe -s -i http://10.77.0.2:8770/v1/health      # HTTP/1.1 403 … FORBIDDEN_SOURCE = correct
```

A connection error instead means hostd isn't listening: read its log.

```powershell
Get-Content C:\ProgramData\ATLAS\hostd\logs\hostd.log -Tail 50
Get-Content C:\ProgramData\ATLAS\hostd\logs\helper.log -Tail 50
Get-Content C:\ProgramData\ATLAS\hostd\logs\hostd.log -Tail 20 -Wait     # follow live; Ctrl+C stops
```

If the log ends with `waiting for the WireGuard tunnel`, hostd is running but `10.77.0.2` doesn't exist yet: fix the tunnel (1.1) and hostd starts listening within about 2 seconds.

hostd starts at boot as SYSTEM; the helper starts when you sign in. At the sign-in screen hostd still answers, with `helper_connected: false`.

### 1.4 Firewall

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi LAN IP>
```

Without `-Apply` it changes nothing and ends with `The ATLAS rules match this plan.` or a list of differences. If they differ (or after a cleanup):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi LAN IP> -Apply
# prints "Applied (read back and checked)." only if the live rules match
```

The script touches only its own group, `ATLAS`. Temporary rules made by hand during debugging (named `ATLAS-TEMP…`) are outside it; remove them yourself:

```powershell
Get-NetFirewallRule -Group ATLAS | Select DisplayName, Enabled, Action, Direction
Get-NetFirewallRule -DisplayName 'ATLAS-TEMP*' -ErrorAction SilentlyContinue | Select DisplayName, Action
Get-NetFirewallRule -DisplayName 'ATLAS-TEMP*' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
```

## 2. Check from the Pi

Only the `atlas-core` user may use the tunnel; your own login on the Pi is blocked by design, so a plain `curl` from it always fails. Use `runuser`:

```sh
sudo wg show wg0 latest-handshakes                                   # a recent time, not 0
sudo runuser -u atlas-core -- curl -s -m 5 http://10.77.0.2:8770/v1/health    # {"status":"ok","api_version":"1.1.0",…}
sudo runuser -u atlas-core -- curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://10.77.0.2:1234/v1/models   # 401: LM Studio up, wants its key
sudo journalctl -u atlas-core --since -15min --no-pager | grep -i -E 'host|link|unreach' | tail -20
```

Don't test the tunnel with `ping`. The desktop's `ATLAS` rules allow only WireGuard and TCP 1234 and 8770, and Windows drops incoming echo requests, so `ping 10.77.0.2` fails even when everything works (seen 2026-12-11, after the `ATLAS-TEMP` rules were removed). The two `curl` lines are the check.

## 3. When the HUD shows a problem

| HUD | Likely cause | Check, on the desktop unless noted |
|---|---|---|
| **HOST: UNKNOWN** | hostd not running, tunnel down, or the desktop asleep | 1.1 (`wg show`), 1.3 (tasks, 403 probe, `hostd.log`), then section 2 from the Pi |
| **LINK DOWN** / `llm_unreachable` | LM Studio server stopped, model not loaded, or the tunnel is down | 1.2 (`server status`, `ps`, `401` check), then 1.1 |
| CORE: READY but replies time out | Model unloaded or still loading; GPU busy with something else | `& $lms ps`; Task Manager → GPU; `nvidia-smi` |
| Desktop never wakes | Wake-on-LAN settings (section 5), or it's fully off with Fast Startup on | section 5 |
| Desktop wakes by itself | Wake on pattern match, or a wake timer | `powercfg /lastwake`, section 5 |

## 4. One-time setup scripts

Run from `hostd\scripts` in an administrator PowerShell. Each prints a plan without its `-Apply`.

```powershell
# hostd + helper tasks, config at C:\ProgramData\ATLAS\hostd\config.toml, Fast Startup off, NIC pattern-wake off
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-hostd.ps1            # show plan
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-hostd.ps1 -Apply     # install and start
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-hostd.ps1 -Apply -ForceConfig   # also reset config.toml
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-hostd.ps1 -Remove    # stop and unregister both tasks

# Firewall (section 1.4)
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi LAN IP> -Apply
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi LAN IP> -Remove

# Read-only inventory (review before sharing; it leaves out names, MACs, IPs and serials)
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-inventory.ps1 -PiAddress <Pi LAN IP> -OutFile inventory.md
```

`desktop-hostd.ps1` looks for Python 3.13+ itself; if it can't find it, add `-PythonPath C:\path\to\python.exe`.

## 5. Wake and sleep settings

```powershell
powercfg /a                                    # sleep states; ATLAS wants S3 (no Modern Standby)
powercfg /requests                             # what is keeping the PC awake now (hostd leases show as python, SYSTEM)
powercfg /lastwake                             # what woke it last
powercfg /devicequery wake_armed               # devices allowed to wake it (the wired NIC should be listed)
Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' -Name HiberbootEnabled   # 0 = Fast Startup off
Get-NetAdapterPowerManagement | Select Name, WakeOnMagicPacket, WakeOnPattern   # wired NIC: magic packet Enabled, pattern Disabled
```

`desktop-hostd.ps1 -Apply` sets Fast Startup off and pattern wake off; rerun it if a Windows update turned them back on. To time a wake from the Pi: `wol.py` in [hostd/README.md](../../hostd/README.md#wake-on-lan-test-tool).

## 6. Development checks on Windows

From your ATLAS clone, with the backend venv built from the dev lock:

```powershell
cd backend
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m mypy --platform linux
cd ..\hostd
..\backend\.venv\Scripts\python.exe -m pytest -q
..\backend\.venv\Scripts\python.exe -m mypy
```
