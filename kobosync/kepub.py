"""EPUB to KEPUB with kepubify (https://pgaskin.net/kepubify/), when it is installed."""
import os
import shutil
import subprocess

PLACES = ("/opt/homebrew/bin/kepubify", "/usr/local/bin/kepubify")


def kepubify():
    """Path to the kepubify binary, or None."""
    found = shutil.which("kepubify")
    if found:
        return found
    return next((p for p in PLACES if os.access(p, os.X_OK)), None)


def convert(src, dest):
    """Write a KEPUB of src to dest. Raises RuntimeError with kepubify's message."""
    tool = kepubify()
    if not tool:
        raise RuntimeError("kepubify is not installed")
    # kepubify treats an output ending in .kepub.epub as a file, so keep the ending
    tmp = os.path.join(os.path.dirname(dest), "partial-" + os.path.basename(dest))
    try:
        r = subprocess.run([tool, "--output", tmp, src], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"kepubify failed: {e}")
    if r.returncode != 0 or not os.path.isfile(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError("kepubify failed: " + (msg[-1] if msg else f"exit {r.returncode}"))
    os.replace(tmp, dest)
    return dest
