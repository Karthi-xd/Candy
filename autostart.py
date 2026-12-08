"""Start Candy when you log in to Windows, and make a Desktop shortcut.

    python autostart.py install      start hidden in the tray at every login
    python autostart.py remove       undo that
    python autostart.py shortcut     put a "Candy" icon on your Desktop

Run it with the same Python you use for Candy. If you have built Candy.exe (see build.bat),
that is used automatically instead of Python.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXE = ROOT / "dist" / "Candy" / "Candy.exe"
ICON = ROOT / "candy.ico"
STARTUP = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
LAUNCHER = STARTUP / "Candy.vbs"


def _command(extra=""):
    """Returns (program, arguments) that start Candy without a console window."""
    if EXE.exists():
        return str(EXE), extra.strip()
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    program = pythonw if pythonw.exists() else python
    return str(program), f'"{ROOT / "app.py"}" {extra}'.strip()


def install():
    program, args = _command("--hidden")
    LAUNCHER.write_text(
        'Set sh = CreateObject("WScript.Shell")\n'
        f'sh.CurrentDirectory = "{ROOT}"\n'
        f'sh.Run """{program}"" {args.replace(chr(34), chr(34) * 2)}", 0, False\n',
        encoding="utf-8",
    )
    print("Done. Candy will start hidden in the tray when you log in.")


def remove():
    if LAUNCHER.exists():
        LAUNCHER.unlink()
        print("Auto-start removed.")
    else:
        print("Auto-start was not installed.")


def shortcut():
    program, args = _command()
    desktop = Path(os.environ["USERPROFILE"]) / "Desktop"
    if not desktop.exists():                                   # OneDrive moves the Desktop folder
        desktop = Path(os.environ["USERPROFILE"]) / "OneDrive" / "Desktop"
    link = desktop / "Candy.lnk"
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{link}');"
        "$s.TargetPath = '{program}'; $s.Arguments = '{args}'; $s.WorkingDirectory = '{root}';"
        "$s.IconLocation = '{icon}'; $s.Description = 'Candy'; $s.Save()"
    ).format(link=link, program=program, args=args.replace("'", "''"), root=ROOT, icon=ICON)
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)
    print(f"Shortcut created: {link}")


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("This is only for Windows.")
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    {"install": install, "remove": remove, "shortcut": shortcut}.get(action, lambda: print(__doc__))()