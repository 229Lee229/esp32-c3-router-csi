"""Exercise the embedded OTA writer against a disposable QEMU flash image."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time


PROJECT = Path(__file__).resolve().parent
BUILD = PROJECT.parents[1] / "build-ota-test"


def prepare_flash():
    desc = json.loads((BUILD / "project_description.json").read_text(encoding="utf-8"))
    if (Path(desc["project_path"]).resolve() != PROJECT
            or desc["project_name"] != "esp32c3_simulator"
            or desc["project_version"] != "ota-test" or desc["target"] != "esp32c3"):
        raise RuntimeError("Expected a tests/device build for ESP32-C3, version ota-test")
    digest = hashlib.sha256((BUILD / desc["app_bin"]).read_bytes()).hexdigest()
    subprocess.run(
        [sys.executable, "-m", "esptool", "--chip=esp32c3", "merge_bin",
         "--output=qemu_flash.bin", "--fill-flash-size=4MB", "@flash_args"],
        cwd=BUILD, check=True, shell=False, timeout=60,
    )
    efuse = bytearray(1024)
    efuse[38] = 0x0C  # ESP32-C3 revision 0.3
    efuse[64] = 1
    # Simulated BLOCK3 follows two 6-word blocks and one 8-word block.
    efuse[80:96] = b"QEMU-OTA-TEST-v1"
    (BUILD / "qemu_efuse.bin").write_bytes(efuse)
    return digest


def read_output(pipe, lines):
    try:
        for raw in pipe:
            lines.put(raw.decode("utf-8", errors="replace").strip())
    finally:
        lines.put(None)


def run_emulator(qemu, digest, timeout):
    args = [
        qemu, "-M", "esp32c3",
        "-drive", "file=qemu_flash.bin,if=mtd,format=raw",
        "-drive", "file=qemu_efuse.bin,if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32c3.efuse,property=drive,value=efuse",
        "-global", "driver=timer.esp32c3.timg,property=wdt_disable,value=true",
        "-nic", "none", "-nographic", "-monitor", "none",
        "-serial", "stdio", "-serial", "null", "-no-reboot",
    ]
    expected = [
        "READY", "SOURCE " + digest, "BAD_HEADER", "BAD_SHA", "SHORT_READ",
        "TRUNCATED", "TRAILING", "HTTPS", "INSTALLED", "NEW",
        "READY", "PENDING_VERIFY",
        "READY", "PASS ROLLBACK ota_1 ABORTED ota_0 VALID",
    ]
    deadline = time.monotonic() + timeout
    index = 0
    # Each requested reset may exit QEMU. Reuse the same flash for all boots.
    for _ in range(3):
        lines = queue.Queue()
        proc = subprocess.Popen(args, cwd=BUILD, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                shell=False)
        reader = threading.Thread(target=read_output, args=(proc.stdout, lines), daemon=True)
        reader.start()
        try:
            while True:
                try:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise queue.Empty
                    line = lines.get(timeout=remaining)
                except queue.Empty:
                    raise TimeoutError(f"Waiting for OTA_TEST {expected[index]}") from None
                if line is None:
                    if (proc.wait(timeout=5) or not index
                            or expected[index - 1] not in {"NEW", "PENDING_VERIFY"}):
                        raise RuntimeError(f"QEMU stopped before OTA_TEST {expected[index]}")
                    break
                print(line, flush=True)
                if not line.startswith("OTA_TEST "):
                    continue
                event = line[len("OTA_TEST "):]
                if event != expected[index]:
                    raise RuntimeError(f"Expected {expected[index]}, received {event}")
                if event == "READY":
                    proc.stdin.write(b"RUN-QEMU-OTA\n")
                    proc.stdin.flush()
                index += 1
                if index == len(expected):
                    return
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            reader.join(timeout=2)
            proc.stdin.close()
            proc.stdout.close()
    raise RuntimeError("Missing final rollback verification")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", default=os.environ.get("QEMU_RISCV32", "qemu-system-riscv32"))
    parser.add_argument("--timeout", type=int, default=120, help="total emulation seconds")
    args = parser.parse_args()
    qemu = shutil.which(args.qemu)
    if not qemu:
        parser.error("Provide --qemu with the path to Espressif qemu-system-riscv32")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    run_emulator(str(Path(qemu).resolve()), prepare_flash(), args.timeout)


if __name__ == "__main__":
    main()
