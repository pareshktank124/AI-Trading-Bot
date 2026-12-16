"""Single-instance guard: a named mutex on Windows, an flock elsewhere."""
import os
import sys


class AlreadyRunning(Exception):
    pass


_keep = []


def acquire(runtime_dir, name="AiBotRitishLabs"):
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.CreateMutexW(None, False, f"Local\\{name}")
        if k32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            raise AlreadyRunning("Another Ai Bot instance is already running.")
        _keep.append(h)
    else:
        import fcntl
        f = open(os.path.join(runtime_dir, "app.lock"), "w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AlreadyRunning("Another Ai Bot instance is already running.") from None
        _keep.append(f)
