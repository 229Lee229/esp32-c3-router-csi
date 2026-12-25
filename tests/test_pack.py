"""Run python -B -m unittest discover -s tests -v from the project root."""

from hashlib import sha256
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.pack_firmware import pack, validate_app


def fixture(version=b"ota-1.0.0", idf=b"v5.5.7") -> bytes:
    # Cross a 64 KiB boundary, with a partial final HEX record.
    size = 65536
    body = bytearray(32 + size + 16)
    body[0:2] = b"\xe9\x01"
    body[12] = 5
    body[23] = 1
    struct.pack_into("<III", body, 24, 0x3C000020, size, 0xABCD5432)
    struct.pack_into("32s32s", body, 48, version, b"esp32c3_router_csi")
    struct.pack_into("32s", body, 144, idf)
    body[288:32 + size] = bytes(range(256)) * 255
    body[-1] = 0xEF
    for value in body[32:32 + size]:
        body[-1] ^= value
    return bytes(body) + sha256(body).digest()


class PackTests(unittest.TestCase):
    def test_packages_round_trip(self):
        image = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "app.bin"
            source.write_bytes(image)
            for base in (0, 0x10000, 0x200000):
                with self.subTest(base=base):
                    pack(source, base)
                    fw = source.with_suffix(".fw").read_bytes()
                    self.assertEqual(struct.unpack("<4sII32s", fw[:44]),
                                     (b"C3FW", 1, len(image), sha256(image).digest()))
                    self.assertEqual(fw[44:], image)
                    lines = source.with_suffix(".hex").read_bytes().splitlines()
                    self.assertEqual(lines.pop(), b":00000001FF")
                    rebuilt = bytearray()
                    upper = 0
                    for line in lines:
                        self.assertTrue(line.startswith(b":"))
                        record = bytes.fromhex(line[1:].decode("ascii"))
                        self.assertEqual(sum(record) % 256, 0)
                        n, offset, kind = struct.unpack(">BHB", record[:4])
                        self.assertEqual(n, len(record) - 5)
                        if kind == 4:
                            self.assertEqual((n, offset), (2, 0))
                            upper = int.from_bytes(record[4:-1], "big") << 16
                        else:
                            self.assertEqual(kind, 0)
                            self.assertEqual(upper + offset, base + len(rebuilt))
                            rebuilt.extend(record[4:-1])
                    self.assertEqual(rebuilt, image)
                    self.assertEqual(source.read_bytes(), image)

    def test_other_idf_version(self):
        self.assertEqual(validate_app(fixture(idf=b"v5.4.1")), "ota-1.0.0")

    def test_version_boundaries(self):
        for version in (b"ota-a", b"ota-1.2.3-rc_1", b"ota-" + b"b" * 27):
            self.assertEqual(validate_app(fixture(version)), version.decode("ascii"))
        for version in (b"", b"v1.0", b"ota-", b"ota-.1", b"ota-a b", b"ota-" + b"b" * 28):
            with self.assertRaises(ValueError):
                validate_app(fixture(version))

    def test_reject_invalid_image(self):
        original = fixture()
        for index in (0, 12, 23, 28, 32, 80, 144, 302, -1):
            with self.subTest(index=index):
                image = bytearray(original)
                image[index] ^= 1
                with self.assertRaises(ValueError):
                    validate_app(image)


if __name__ == "__main__":
    unittest.main()
