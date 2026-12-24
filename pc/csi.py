"""CSI1 serial framing and amplitude extraction. No GUI or serial dependencies."""

import base64
import binascii
from dataclasses import dataclass
import math
import struct


SUBCARRIERS = (*range(-26, 0), *range(1, 27))
N_BINS = len(SUBCARRIERS)
MAX_LINE = 256
CONTROL = (b"WIFI1,OK", b"WIFI1,ERR", b"STAT,NEED_WIFI", b"STAT,CONNECTING",
           b"STAT,ONLINE", b"STAT,NO_CSI")


@dataclass(frozen=True)
class Frame:
    seq: int
    time_us: int
    rssi: int
    channel: int
    amplitudes: tuple[float | None, ...]

    def level(self, carrier: int | None = None) -> float | None:
        if carrier is not None:
            return self.amplitudes[SUBCARRIERS.index(carrier)]
        valid = [v for v in self.amplitudes if v is not None]
        return sum(valid) / len(valid) if valid else None


def parse_frame(line: bytes) -> Frame | None:
    """Ignore boot messages, damaged frames and unknown protocol versions."""
    if len(line) > MAX_LINE or not line.startswith(b"CSI1,"):
        return None
    try:
        _, seq, us, rssi, channel, invalid, length, data = line.rstrip(b"\r\n").split(b",")
        if not all(v.isdigit() for v in (seq, us, channel, length)):
            return None
        if not rssi.removeprefix(b"-").isdigit() or invalid not in (b"0", b"1"):
            return None
        if length != b"128" or len(data) != 172:
            return None
        if int(seq) >= 2**32 or int(us) >= 2**63:
            return None
        if not (1 <= int(channel) <= 14 and -128 <= int(rssi) <= 127):
            return None
        payload = base64.b64decode(data, validate=True)
        if len(payload) != 128:
            return None
    except (ValueError, binascii.Error):
        return None
    # HT20 LLTF pairs are signed, imaginary first, ordered 0..31, -32..-1.
    # Exclude DC and nulls. An invalid first word covers DC and carrier +1.
    samples = tuple(math.hypot(im, re) for im, re in struct.iter_unpack("bb", payload))
    values = tuple(None if invalid == b"1" and k == 1 else samples[k] for k in SUBCARRIERS)
    return Frame(int(seq), int(us), int(rssi), int(channel), values)


def wifi_command(ssid: str, password: str) -> bytes:
    """Only use this command over a trusted local link. Base64 is not encryption."""
    name, key = ssid.encode("utf-8"), password.encode("utf-8")
    if not 1 <= len(name) <= 32 or b"\0" in name:
        raise ValueError("SSID 的 UTF-8 长度需为 1 至 32 字节，且不能包含空字符。")
    if key and (not 8 <= len(key) <= 63 or b"\0" in key):
        raise ValueError("密码的 UTF-8 长度需为 8 至 63 字节，无密码的网络请留空。")
    return b"\nWIFI1," + base64.b64encode(name) + b"," + base64.b64encode(key) + b"\n"


class LineReader:
    """Reassemble short reads and resynchronize after an oversized line."""

    def __init__(self):
        self.tail = b""
        self.skipping = False

    def feed(self, chunk: bytes):
        lines = (self.tail + chunk).split(b"\n")
        self.tail = lines.pop()
        for line in lines:
            if not self.skipping:
                line = line.rstrip(b"\r")
                if line in CONTROL:
                    yield line
                else:
                    frame = parse_frame(line)
                    if frame is not None:
                        yield frame
            self.skipping = False
        if self.skipping or len(self.tail) > MAX_LINE:
            self.skipping = True
            self.tail = b""


def demo_frame(seq: int) -> Frame:
    """Synthetic 20 Hz link, alternating quiet and changing intervals."""
    t = seq / 20
    phase = t % 14
    envelope = max(0, min(1, (phase - 7) * 3, (12 - phase) * 3))
    a = tuple(38 + 9 * math.sin(i * 0.16) + 4 * math.cos(i * 0.28)
              + 0.45 * math.sin(21 * t + i * 1.31) + 0.25 * math.cos(7 * t)
              + envelope * (10 * math.sin(i * 0.19 + 6 * t)
                            + 6 * math.cos(i * 0.10 - 9 * t) + 4 * math.sin(5 * t))
              for i in range(N_BINS))
    return Frame(seq, seq * 50_000, round(-51 + 3 * math.sin(t)), 6, a)
