"""Offline tests. Run python -m unittest discover -s pc from the project root."""

import base64
import unittest

from csi import CONTROL, MAX_LINE, SUBCARRIERS, LineReader, demo_frame, parse_frame, wifi_command
from csi_viewer import MISSING, STATUS, WINDOW, waterfall


def packet(raw=bytes(128), invalid=0):
    return f"CSI1,42,123400,-58,11,{invalid},{len(raw)},".encode() + base64.b64encode(raw) + b"\r\n"


class FrameTests(unittest.TestCase):
    def test_signed_pairs_and_carrier_order(self):
        raw = bytearray(128)
        raw[:4] = bytes([127, 127, 253, 4])  # DC (excluded), +1 (-3,4)
        raw[52:56] = bytes([5, 12, 127, 127])  # +26 included, +27 excluded
        raw[76:78] = bytes([0, 128])  # -26, most negative int8
        raw[-2:] = bytes([8, 241])  # -1
        f = parse_frame(packet(raw))
        self.assertEqual((f.seq, f.time_us, f.rssi, f.channel), (42, 123400, -58, 11))
        self.assertEqual(len(f.amplitudes), 52)
        self.assertEqual((f.level(-26), f.level(-1), f.level(1), f.level(26)), (128, 17, 5, 13))
        self.assertAlmostEqual(f.level(), (128 + 17 + 5 + 13) / 52)

    def test_invalid_word_keeps_other_indices(self):
        raw = bytearray(128)
        raw[:6] = bytes([99, 99, 99, 99, 6, 8])
        f = parse_frame(packet(raw, invalid=1))
        self.assertIsNone(f.level(1))
        self.assertEqual(f.level(2), 10)
        self.assertEqual(f.level(-1), 0)
        self.assertAlmostEqual(f.level(), 10 / 51)
        self.assertNotIn(0, SUBCARRIERS)

    def test_reject_malformed(self):
        good = packet()
        for bad in (b"", b"boot", b"CSI1,1", packet(invalid=2), packet(bytes(127)),
                    good.replace(b",11,", b",15,"), good.replace(b",42,", b",-2,"),
                    good.replace(b",-58,", b",-129,"), good.replace(b"A", b"!"),
                    good.replace(b",42,", b",4294967296,"), good.replace(b"=", b"=="),
                    good.replace(b"128,", b"126,"), good[:-8] + b"\n", good + b","):
            with self.subTest(bad=bad[:50]):
                self.assertIsNone(parse_frame(bad))

    def test_split_and_concatenated_lines(self):
        reader = LineReader()
        p = packet()
        self.assertEqual(list(reader.feed(b"\xfflog\r\n" + p[:9])), [])
        self.assertEqual(list(reader.feed(p[9:] + p + b"STAT,ON")), [parse_frame(p)] * 2)
        self.assertEqual(list(reader.feed(b"LINE\r\n")), [b"STAT,ONLINE"])

    def test_resynchronize_on_oversize(self):
        reader = LineReader()
        self.assertEqual(list(reader.feed(b"x" * (MAX_LINE + 1))), [])
        self.assertEqual(reader.tail, b"")
        self.assertEqual(list(reader.feed(packet() + packet())), [parse_frame(packet())])


class ProvisionTests(unittest.TestCase):
    def test_open_network(self):
        self.assertEqual(wifi_command("test", ""), b"\nWIFI1,dGVzdA==,\n")

    def test_utf8_round_trip(self):
        name, password = "实验,WiFi ", " 测试,换行\n"
        command = wifi_command(name, password)
        prefix, enc_name, enc_password = command.strip().split(b",")
        self.assertEqual(prefix, b"WIFI1")
        self.assertEqual(base64.b64decode(enc_name).decode(), name)
        self.assertEqual(base64.b64decode(enc_password).decode(), password)
        self.assertEqual(command.count(b"\n"), 2)
        self.assertEqual(list(LineReader().feed(command)), [])

    def test_lengths_are_bytes(self):
        for ssid, password in (("", ""), ("测" * 11, ""), ("x", "short"),
                               ("x", "测" * 22), ("x\0", ""), ("x", "abcdefgh\0")):
            with self.assertRaises(ValueError):
                wifi_command(ssid, password)
        self.assertTrue(wifi_command("x" * 32, "测" * 21))
        self.assertTrue(wifi_command("a", "12345678"))

    def test_control_allowlist(self):
        data = b"\r\n".join((*CONTROL, b"STAT,unknown", b"WIFI1,test,test")) + b"\n"
        self.assertEqual(tuple(LineReader().feed(data)), CONTROL)
        self.assertEqual(set(STATUS), {s for s in CONTROL if s.startswith(b"STAT,")})


class RenderTests(unittest.TestCase):
    def test_waterfall_preserves_holes_and_gaps(self):
        f = parse_frame(packet(invalid=1))
        width = 100
        ppm = waterfall([(0, f), (WINDOW, demo_frame(3))], 0, width, 80)
        header, dims, maximum, pixels = ppm.split(b"\n", 3)
        self.assertEqual((header, dims, maximum), (b"P6", b"100 52", b"255"))
        self.assertEqual(len(pixels), 52 * width * 3)
        self.assertNotEqual(pixels[:3], MISSING)
        self.assertEqual(pixels[3:6], MISSING)
        offset = SUBCARRIERS.index(1) * width * 3
        self.assertEqual(pixels[offset:offset+3], MISSING)
        self.assertNotEqual(pixels[-3:], MISSING)


if __name__ == "__main__":
    unittest.main()
