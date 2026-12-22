"""Build the Android player (arm64) without the NDK.

Needs the Zig compiler, used here as a C cross compiler:  pip install ziglang==0.16.0
The result, player/usbspeaker, is checked in, so this is only needed after
changing the player. Run install.ps1 afterwards to embed it in the server.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TARGET = ["-target", "aarch64-linux-android"]


def zig():
    if os.environ.get("ZIG"):
        return [os.environ["ZIG"]]
    if shutil.which("zig"):
        return ["zig"]
    try:
        import ziglang  # noqa: F401
    except ImportError:
        sys.exit("Zig not found. Install it with:  pip install ziglang==0.16.0")
    return [sys.executable, "-m", "ziglang"]


def main():
    cc = zig() + ["cc", *TARGET, "-w", "-nostdlib"]
    names = re.findall(r"^(?:[\w ]+[ *]+)(\w+)\([^;]*\)[^;]*;", (HERE / "android.h").read_text("utf-8"), re.M)
    libs = {"aaudio": [], "dl": ["dlsym"], "m": ["sin"], "c": ["__libc_init"]}
    for name in names:
        if name.startswith("AAudio"):
            libs["aaudio"].append(name)
        elif name not in ("dlsym", "sin"):
            libs["c"].append(name)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        stubs = []
        for lib, symbols in libs.items():    # only names matter, the phone has the real libraries
            (tmp / f"{lib}.c").write_text("".join(f"void {s}(void) {{}}\n" for s in symbols))
            out = tmp / f"lib{lib}.so"
            subprocess.check_call([*cc, "-fno-builtin", "-shared", "-fPIC", f"-Wl,-soname,lib{lib}.so", "-o", out, tmp / f"{lib}.c"])
            stubs.append(out)
        exe = tmp / "usbspeaker"
        subprocess.check_call([
            *cc, "-O2", "-ffreestanding", "-fno-stack-protector", "-fno-sanitize=all", "-fPIE", "-pie", "-rdynamic", "-s",
            "-Wl,--dynamic-linker=/system/bin/linker64", "-Wl,-z,max-page-size=16384",
            "-o", exe, HERE / "start.c", HERE / "player.c", *stubs])
        shutil.copyfile(exe, HERE / "usbspeaker")
    print("built", HERE / "usbspeaker", (HERE / "usbspeaker").stat().st_size, "bytes")


if __name__ == "__main__":
    main()
