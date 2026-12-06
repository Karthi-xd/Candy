"""Non-blocking 'was a key pressed?' so you can cut Candy off mid-sentence."""
import sys


def key_pressed() -> bool:
    """True if a key was pressed since the last call. The key is consumed (never reaches input())."""
    try:
        import msvcrt
    except ImportError:
        return _posix_pressed()
    pressed = False
    while msvcrt.kbhit():
        msvcrt.getwch()
        pressed = True
    return pressed


def _posix_pressed() -> bool:
    """On Linux/macOS the terminal is line-buffered, so this means 'Enter was pressed'."""
    try:
        import select

        if not sys.stdin.isatty():
            return False
        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if ready:
            sys.stdin.readline()
            return True
    except (OSError, ValueError):
        pass
    return False