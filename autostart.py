"""Start Candy with Windows, and put a Candy icon on your Desktop.

    python autostart.py install      Candy starts quietly in the taskbar every time you sign in
    python autostart.py remove       undo that
    python autostart.py shortcut     Candy icon on your Desktop (double-click, no console window)

Run it with the same Python you use for Candy (your venv).
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ICON = ROOT / "candy.ico"
STARTUP = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
LAUNCHER = STARTUP / "Candy.vbs"


def _pythonw() -> Path:
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")           # pythonw = Python without a console window
    return pythonw if pythonw.exists() else python


def install():
    app = ROOT / "app.py"
    LAUNCHER.write_text(
        'Set sh = CreateObject("WScript.Shell")\n'
        f'sh.CurrentDirectory = "{ROOT}"\n'
        f'sh.Run """{_pythonw()}"" ""{app}"" --minimized", 0, False\n',
        encoding="utf-8",
    )
    print("Done. Candy will start quietly in the taskbar when you sign in.")


def remove():
    if LAUNCHER.exists():
        LAUNCHER.unlink()
        print("Auto-start removed.")
    else:
        print("Auto-start was not installed.")


def shortcut():
    home = Path(os.environ["USERPROFILE"])
    desktop = next((p for p in (home / "OneDrive" / "Desktop", home / "Desktop") if p.exists()), home / "Desktop")
    link = desktop / "Candy.lnk"
    script = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{link}');"
        f"$s.TargetPath = '{_pythonw()}'; $s.Arguments = '\"{ROOT / 'app.py'}\"'; $s.WorkingDirectory = '{ROOT}';"
        f"$s.IconLocation = '{ICON}'; $s.Description = 'Candy'; $s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
    print(f"Shortcut created: {link}")


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("This is only for Windows.")
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    {"install": install, "remove": remove, "shortcut": shortcut}.get(action, lambda: print(__doc__))()