"""Live PC status for the glass panels, plus voice on/off for Wi-Fi, Bluetooth and hotspot."""
import base64
import json
import logging
import os
import re
import subprocess
import threading
import time

import psutil

from tools.everyday import _powershell

log = logging.getLogger(__name__)

_WINRT = r"""
$ErrorActionPreference='SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$as=([System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function Wait-Op($op,$type){$t=$as.MakeGenericMethod($type).Invoke($null,@($op));$null=$t.Wait(5000);$t.Result}
$null=[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime]
$null=[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$null=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]
$null=[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$radios=Wait-Op ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$net=[Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
if($net){$hs=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($net)}
"""

_READ = _WINRT + r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$m=Wait-Op ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
while(Get-Process -Id PARENT){
$radios=Wait-Op ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$net=[Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
$hs=$null;if($net){$hs=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($net)}
$r=@{wifi=$false;bluetooth=$false;hotspot=$false;ssid='';clients=0;title='';artist='';playing=$false;brightness=$null}
foreach($x in $radios){if("$($x.Kind)" -eq 'WiFi'){$r.wifi="$($x.State)" -eq 'On'};if("$($x.Kind)" -eq 'Bluetooth'){$r.bluetooth="$($x.State)" -eq 'On'}}
if($net.IsWlanConnectionProfile){$r.ssid=$net.ProfileName}
if($hs){$r.hotspot="$($hs.TetheringOperationalState)" -eq 'On';$r.clients=$hs.ClientCount}
$r.brightness=(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness|select -First 1).CurrentBrightness
$b=Get-CimInstance -Namespace root/WMI -ClassName BatteryStatus|select -First 1
$f=Get-CimInstance -Namespace root/WMI -ClassName BatteryFullChargedCapacity|select -First 1
if($b){$r.remaining=$b.RemainingCapacity;$r.drain=$b.DischargeRate;$r.charge=$b.ChargeRate;$r.full=$f.FullChargedCapacity}
$s=$m.GetCurrentSession()
if($s){$p=Wait-Op ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
$r.title=$p.Title;$r.artist=$p.Artist;$r.playing="$($s.GetPlaybackInfo().PlaybackStatus)" -eq 'Playing'}
[Console]::WriteLine(($r|ConvertTo-Json -Compress))
Start-Sleep 2}
"""

_COMMAND = re.compile(r"(?:please )?(?:(?:turn|switch) (on|off) (?:the |my )?(wi ?-?fi|bluetooth|hot ?spot)"
                      r"|(?:(?:turn|switch) )?(?:the |my )?(wi ?-?fi|bluetooth|hot ?spot) (on|off))(?: please)?")


def command(text: str):
    """'turn off bluetooth' and friends. Returns Candy's reply, or None if it is something else."""
    match = _COMMAND.fullmatch(text.lower().strip(" .!?"))
    if not match:
        return None
    state = match.group(1) or match.group(4)
    name = re.sub(r"[ -]", "", match.group(2) or match.group(3))
    if name == "hotspot":
        verb = "Start" if state == "on" else "Stop"
        script = (f"$x=Wait-Op ($hs.{verb}TetheringAsync()) ([Windows.Networking.NetworkOperators."
                  "NetworkOperatorTetheringOperationResult]); if(\"$($x.Status)\" -ne 'Success'){exit 1}")
    else:
        kind = "WiFi" if name == "wifi" else "Bluetooth"
        script = (f"$d=$radios|?{{\"$($_.Kind)\" -eq '{kind}'}}|select -First 1; if(!$d){{exit 1}}; "
                  f"$x=Wait-Op ($d.SetStateAsync('{state.title()}')) ([Windows.Devices.Radios.RadioAccessStatus]); "
                  "if(\"$x\" -ne 'Allowed'){exit 1}")
    label = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "hotspot": "hotspot"}[name]
    try:
        ok = _powershell(_WINRT + script)[0] == 0
    except Exception:
        log.exception("radio command failed")
        ok = False
    return f"Okay, {label} is {state}." if ok else f"Sorry, I couldn't turn {state} the {label}."


def _volume():
    from ctypes import POINTER, cast
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    device = AudioUtilities.GetSpeakers()
    end = getattr(device, "EndpointVolume", None) or cast(
        device.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
    return 0 if end.GetMute() else round(end.GetMasterVolumeLevelScalar() * 100)


def _eta(data, plugged, fallback, rate):
    """Seconds until empty (or full), from a smoothed power draw so the figure doesn't jump around."""
    now = data.get("charge" if plugged else "drain") or 0
    left = data.get("remaining") or 0
    if 0 < now < 300000 and left:
        same = rate.get("plugged") == plugged
        rate["mw"] = rate["mw"] * 0.95 + now * 0.05 if same else now
        rate["plugged"] = plugged
        energy = (data.get("full") or 0) - left if plugged else left
        seconds = int(energy / rate["mw"] * 3600)
    else:
        seconds = 0 if plugged else (fallback or 0)
    return seconds if 60 <= seconds <= 86400 else None


def start(send):
    rate = {}
    slow = {}

    def poll_slow():                       # one PowerShell stays open and prints a line every 2 s
        script = _READ.replace("PARENT", str(os.getpid()))
        try:
            process = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                 base64.b64encode(script.encode("utf-16-le")).decode()],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for line in process.stdout:
                try:
                    slow.update(json.loads(line.decode("utf-8-sig")))
                except ValueError:
                    pass
        except OSError:
            log.exception("status reader failed")

    def poll_fast():
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception:
            pass
        while True:
            data = dict(slow, uptime=int(time.time() - psutil.boot_time()))
            try:
                data["volume"] = _volume()
            except Exception:
                data["volume"] = None
            battery = psutil.sensors_battery()
            if battery:
                data.update(battery=round(battery.percent), plugged=bool(battery.power_plugged),
                            eta=_eta(slow, bool(battery.power_plugged), battery.secsleft, rate))
            send({"type": "status", **data})
            time.sleep(1)

    for target in (poll_slow, poll_fast):
        threading.Thread(target=target, daemon=True).start()