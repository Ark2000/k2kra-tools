"""Test the player's playout core on the PC: resampler, buffer sizing, recovery
from stalls and gap concealment. Needs gcc or Zig, takes about ten seconds.

    python test_player.py [trace.bin]

A trace (usb_speaker_server.exe --trace=FILE) adds a case with real USB delays.
"""
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = range(11)


def main():
    if shutil.which("gcc"):
        cc = ["gcc"]
    else:
        from build import zig
        cc = [*zig(), "cc"]
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "test_jitter.exe"
        subprocess.check_call([*cc, "-O2", "-Wall", "-Wno-unused-function", "-o", exe, HERE / "test_jitter.c", "-lm"])

        def run(case):
            return subprocess.run([exe, str(case), *sys.argv[1:2]], capture_output=True, text=True)

        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(run, CASES))
    for r in results:
        print(r.stdout + r.stderr, end="")
    failed = sum(r.returncode != 0 for r in results)
    print(f"\n{failed} case(s) FAILED" if failed else "\nall passed")
    return failed != 0


if __name__ == "__main__":
    sys.exit(main())
