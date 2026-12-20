"""Publish the local tracking module only after its regression suite passes."""
from pathlib import Path
import hashlib
import subprocess
import sys
import tempfile


def publish():
    root = Path(__file__).resolve().parent
    module = root / "tracking.py"
    digest = hashlib.sha256(module.read_bytes()).hexdigest()
    subprocess.run([sys.executable, "-X", "utf8", "-B", "-m", "unittest", "test_review"],
                   cwd=root, check=True)
    if hashlib.sha256(module.read_bytes()).hexdigest() != digest:
        raise RuntimeError("Source changed during tests")
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as f:
        f.write(digest.encode("ascii"))
    Path(f.name).replace(root / "tracking.release")


if __name__ == "__main__":
    publish()
