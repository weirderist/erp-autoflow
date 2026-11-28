"""Write a file so that a power cut leaves either the old or the new content, never half of it."""
import os


def write_text(path, text, encoding="utf-8"):
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding=encoding, newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
