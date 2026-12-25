"""Pack an ESP-IDF application as C3FW v1 and contiguous Intel HEX."""

import argparse
from functools import reduce
from hashlib import sha256
from operator import xor
from pathlib import Path
import re
import struct


MAX_BYTES = 0x1F0000
BASES = (0, 0x10000, 0x200000)
HEADER = struct.Struct("<4sII32s")


def validate_app(image: bytes) -> str:
    """Check the ESP image header, first app descriptor, segments and trailer."""
    if not 336 <= len(image) <= MAX_BYTES or image[0] != 0xE9 or not 1 <= image[1] <= 16:
        raise ValueError("请提供完整且不超过 OTA 分区容量的应用镜像")
    if image[12:14] != b"\x05\x00" or image[23] != 1:
        raise ValueError("需要带追加 SHA-256 校验值的 ESP32-C3 应用")
    if (struct.unpack_from("<I", image, 28)[0] < 256
            or struct.unpack_from("<I", image, 32)[0] != 0xABCD5432):
        raise ValueError("未找到应用描述信息，请勿使用引导程序、分区表或合并镜像")
    if image[80:112].split(b"\0", 1)[0] != b"esp32c3_router_csi":
        raise ValueError("应用项目名称不匹配")
    version = image[48:80].split(b"\0", 1)[0]
    if not re.fullmatch(rb"ota-[0-9A-Za-z][0-9A-Za-z._-]{0,26}", version):
        raise ValueError("请选择支持网页升级的 ota- 版本固件")

    pos, checksum, end = 24, 0xEF, len(image) - 32
    for _ in range(image[1]):
        if pos + 8 > end:
            raise ValueError("应用分段头不完整")
        size = struct.unpack_from("<I", image, pos + 4)[0]
        pos += 8
        if size % 4 or pos + size >= end:
            raise ValueError("应用分段长度无效")
        checksum = reduce(xor, memoryview(image)[pos:pos + size], checksum)
        pos += size
    if (pos // 16 + 1) * 16 != end or checksum != image[end - 1]:
        raise ValueError("应用长度或校验和错误")
    if sha256(image[:end]).digest() != image[end:]:
        raise ValueError("应用 SHA-256 校验失败")
    return version.decode("ascii")


def record(kind: int, address: int, data: bytes = b"") -> bytes:
    fields = struct.pack(">BHB", len(data), address, kind) + data
    return b":" + fields.hex().upper().encode("ascii") + b"%02X\r\n" % (-sum(fields) & 255)


def intel_hex(image: bytes, base: int) -> bytes:
    """Write 32 bytes per data record, switching the upper address every 64 KiB."""
    if base not in BASES:
        raise ValueError("HEX 起始地址必须为 0、0x10000 或 0x200000")
    output = bytearray()
    for pos in range(0, len(image), 32):
        offset = (base + pos) & 0xFFFF
        if offset == 0:
            output.extend(record(4, 0, struct.pack(">H", (base + pos) >> 16)))
        output.extend(record(0, offset, image[pos:pos + 32]))
    output.extend(record(1, 0))
    return bytes(output)


def pack(source: Path, base: int = 0) -> str:
    if source.suffix.lower() != ".bin":
        raise ValueError("输入文件必须为 .bin 应用镜像")
    with source.open("rb") as file:
        image = file.read(MAX_BYTES + 1)
    version = validate_app(image)
    digest = sha256(image).digest()
    wrapped = HEADER.pack(b"C3FW", 1, len(image), digest) + image
    encoded = intel_hex(image, base)
    source.with_suffix(".fw").write_bytes(wrapped)
    source.with_suffix(".hex").write_bytes(encoded)
    return f"{version}   {len(image)} bytes   SHA-256 {digest.hex()}"


def main():
    parser = argparse.ArgumentParser(
        description="校验 OTA 应用，在同一目录生成或覆盖同名 .fw 和 .hex 文件。")
    parser.add_argument("bin", type=Path, help="ESP-IDF 构建的 esp32c3_router_csi.bin 应用文件")
    parser.add_argument("--base", type=lambda value: int(value, 0), default=0,
                        help="Intel HEX 起始地址，可选 0（默认）、0x10000 或 0x200000")
    args = parser.parse_args()
    try:
        print(pack(args.bin, args.base))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(args.bin.with_suffix(".fw"))
    print(args.bin.with_suffix(".hex"))


if __name__ == "__main__":
    main()
