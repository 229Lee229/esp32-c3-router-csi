"""Offline OTA control tests with a fake J3 connection and no network access."""

import base64
import unittest
from unittest.mock import Mock

from csi import Frame, LineReader, OTA_QUERY, OtaInfo
from csi_viewer import Viewer


URL = b"https://192.168.1.2"
KEY = b"ab01" * 8
FINGERPRINT = b"AB01" * 16
LINE = b",".join((b"OTA1,INFO", URL, KEY, FINGERPRINT)) + b"\r\n"
OFFLINE = b"OTA1,OFFLINE\n"


class OtaProtocolTests(unittest.TestCase):
    def test_split_response_mixed_with_other_frames(self):
        reader = LineReader()
        self.assertEqual(list(reader.feed(b"STAT,ONLINE\n" + LINE[:44])), [b"STAT,ONLINE"])
        packet = b"CSI1,4,10000,-50,6,0,128," + base64.b64encode(bytes(128)) + b"\n"
        info, frame, ack, offline = reader.feed(LINE[44:] + packet + b"WIFI1,OK\n" + OFFLINE)
        self.assertEqual(info, OtaInfo(URL.decode(), KEY.decode(), FINGERPRINT.decode()))
        self.assertNotIn(KEY.decode(), repr(info))
        self.assertNotIn(KEY.decode(), info.url)
        self.assertIsInstance(frame, Frame)
        self.assertEqual((ack, offline), (b"WIFI1,OK", b"OTA1,OFFLINE"))

    def test_reject_noncanonical_or_unsafe_reply(self):
        for url in (b"http://192.168.1.2", b"https://0.0.0.0", b"https://127.0.0.1",
                    b"https://224.0.0.1", b"https://192.168.001.2", b"https://10.0.0.256",
                    b"https://user@192.168.1.2", b"https://example.invalid", URL + b":443",
                    URL + b"/", URL + b"?token=", URL + b"#", URL + b"\0"):
            self.assertEqual(list(LineReader().feed(LINE.replace(URL, url))), [])
        for invalid in (LINE.replace(KEY, KEY.upper()), LINE.replace(KEY, KEY[:-1]),
                        LINE.replace(FINGERPRINT, FINGERPRINT.lower()),
                        LINE.replace(FINGERPRINT, FINGERPRINT + b"A"),
                        LINE.replace(KEY, b"\xff" * 32), LINE.replace(b"OTA1", b"OTA2"),
                        LINE[:-2] + b",extra\n", LINE[:-1] + b"\r\n", b" " + LINE,
                        b"OTA1,OFFLINE,\n", OTA_QUERY):
            self.assertEqual(list(LineReader().feed(invalid)), [])


class OtaRequestTests(unittest.TestCase):
    def setUp(self):
        self.viewer = v = Viewer.__new__(Viewer)
        v.serial = Mock()
        v.serial.write.return_value = len(OTA_QUERY)
        v.reader = LineReader()
        v.ota_deadline = 0
        v.waiting_ack = False
        v.dialog = None
        v.frames = []
        v.demo = False
        for name in ("message", "show_ota", "reset_motion", "toggle", "wifi",
                     "ota_button", "port", "baud", "refresh_button"):
            setattr(v, name, Mock())
        v.update_access_controls()

    def test_only_one_prompt_per_request(self):
        v = self.viewer
        v.receive(LINE + OFFLINE, 1)
        v.show_ota.assert_not_called()
        v.message.assert_not_called()
        v.ota_button.configure.assert_called_with(state="normal")
        v.request_ota()
        v.request_ota()
        v.serial.write.assert_called_once_with(b"\nOTA1,INFO\n")
        v.ota_button.configure.assert_called_with(state="disabled")
        v.wifi.configure.assert_called_with(state="disabled")
        v.receive(b"STAT,ONLINE\n" + LINE + LINE, v.ota_deadline - 1)
        v.show_ota.assert_called_once_with(OtaInfo(URL.decode(), KEY.decode(), FINGERPRINT.decode()))
        self.assertEqual(v.device_status[1], b"STAT,ONLINE")
        self.assertNotIn(KEY.decode(), str(v.message.call_args_list))
        self.assertEqual(v.ota_deadline, 0)
        v.ota_button.configure.assert_called_with(state="normal")

    def test_offline_cancels_request(self):
        v = self.viewer
        v.request_ota()
        v.receive(OFFLINE + LINE, v.ota_deadline - 1)
        v.show_ota.assert_not_called()
        self.assertIn("Wi-Fi", v.message.call_args.args[0])
        v.ota_button.configure.assert_called_with(state="normal")

    def test_malformed_then_timeout_and_late_reply(self):
        v = self.viewer
        v.request_ota()
        deadline = v.ota_deadline
        v.receive(LINE.replace(KEY, b"bad"), deadline - 1)
        self.assertEqual(v.ota_deadline, deadline)
        v.finish_ota(deadline)
        v.receive(LINE, deadline + 1)
        v.show_ota.assert_not_called()
        self.assertIn("超时", v.message.call_args.args[0])
        v.ota_button.configure.assert_called_with(state="normal")

    def test_disconnect_and_demo_drop_pending_response(self):
        v = self.viewer
        serial = v.serial
        v.request_ota()
        v.receive(LINE[:-2], v.ota_deadline - 1)
        v.stop()
        self.assertIsNone(v.reader)
        self.assertEqual(v.ota_deadline, 0)
        v.request_ota()
        v.ota_button.configure.assert_called_with(state="disabled")
        v.simulate()
        v.request_ota()
        v.ota_button.configure.assert_called_with(state="disabled")
        serial.write.assert_called_once()
        serial.close.assert_called_once()

    def test_failed_write_disconnects(self):
        v = self.viewer
        v.serial.write.return_value = 1
        v.request_ota()
        self.assertIsNone(v.serial)
        v.ota_button.configure.assert_called_with(state="disabled")
        self.assertIn("失败", v.message.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
