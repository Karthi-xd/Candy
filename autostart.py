"""Start Candy automatically when you log in to Windows.

    python autostart.py install     (run it with the same Python you use for Candy)
    python autostart.py remove

It puts a tiny launcher in your Startup folder that runs `pythonw app.py --hidden`,
so Candy starts silently in the tray, with no console window.
"""
import os
import sys
from pathlib import Path

STARTUP = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
LAUNCHER = STARTUP / "Candy.vbs"


def install():
    root = Path(__file__).resolve().parent
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    if not pythonw.exists():
        pythonw = python

    LAUNCHER.write_text(
        'Set sh = CreateObject("WScript.Shell")\n'
        f'sh.CurrentDirectory = "{root}"\n'
        f'sh.Run """{pythonw}"" ""{root / "app.py"}"" --hidden", 0, False\n',
        encoding="utf-8",
    )
    print(f"Done. Candy will start hidden when you log in.\nLauncher: {LAUNCHER}")


def remove():
    if LAUNCHER.exists():
        LAUNCHER.unlink()
        print("Auto-start removed.")
    else:
        print("Auto-start was not installed.")


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("Auto-start is only set up for Windows.")
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    {"install": install, "remove": remove}.get(action, lambda: print(__doc__))()