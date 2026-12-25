"""Run python csi_viewer.py --demo or python csi_viewer.py --port COM5."""

import argparse
from collections import deque
import sys
import time

from csi import Frame, LineReader, N_BINS, OTA_QUERY, OtaInfo, SUBCARRIERS, demo_frame, wifi_command
from motion import CALIBRATION_US, SENSITIVITY, MotionDetector


WINDOW = 10
OTA_TIMEOUT = 4
BG, PANEL, GRID = "#091322", "#111f33", "#233851"
TEXT, SUB, MINT, AMBER = "#edf6ff", "#a5b9d3", "#59e2c3", "#ffcd77"
FONT = "Microsoft YaHei UI" if sys.platform == "win32" else "sans"
STATUS = {
    b"STAT,NEED_WIFI": "设备等待配网。点击「配置 Wi-Fi」写入 2.4 GHz 网络。",
    b"STAT,CONNECTING": "设备正在连接路由器。长时间未连接时，请检查 2.4 GHz 网络和密码。",
    b"STAT,ONLINE": "已连接路由器，等待 CSI 数据。",
    b"STAT,NO_CSI": "已联网但未收到 CSI，请检查路由器应答和无线信号。",
}


def color(level):
    stops = [(27, 43, 80), (32, 97, 161), (27, 201, 182), (255, 224, 107)]
    step, part = divmod(level * 3, 256)
    return bytes(a + (b - a) * part // 256 for a, b in zip(stops[step], stops[step + 1]))


PALETTE = [color(i) for i in range(256)]
MISSING = bytes.fromhex(BG[1:])


def waterfall(frames, start, width, scale):
    """Render active carriers vertically, with newest received sample per time bin."""
    columns = [None] * width
    for stamp, frame in frames:
        x = int((stamp - start) / WINDOW * width)
        if 0 <= x <= width:
            columns[min(x, width - 1)] = frame.amplitudes
    pixels = bytearray(MISSING * (width * N_BINS))
    # Fill up to 100 ms between samples. Longer gaps stay visibly blank.
    span = max(1, round(width * 0.1 / WINDOW))
    following = width
    for x in range(width - 1, -1, -1):
        values = columns[x]
        if values is None:
            continue
        run = min(span, following - x)
        following = x
        for i, value in enumerate(values):
            if value is not None:
                offset = 3 * (i * width + x)
                pixels[offset:offset + 3 * run] = PALETTE[min(255, int(value * 255 / scale))] * run
    return f"P6\n{width} {N_BINS}\n255\n".encode() + pixels


def list_ports():
    from serial.tools import list_ports as ports
    return sorted(ports.comports())


class Viewer:
    def __init__(self, root, args):
        import tkinter as tk
        from tkinter import ttk

        self.root = root
        self.tk = tk
        self.serial = None
        self.demo = False
        self.dialog = None
        self.notice_until = 0
        self.waiting_ack = False
        self.ota_deadline = 0
        self.frames: deque[tuple[float, Frame]] = deque(maxlen=2500)
        self.detector = MotionDetector()
        self.activity = deque(maxlen=2500)
        self.redraw_at = 0
        root.title("ESP32-C3  |  Wi-Fi CSI  ·  移动检测")
        root.configure(bg=BG)
        root.geometry("1024x740")
        root.minsize(860, 685)
        root.protocol("WM_DELETE_WINDOW", self.close)

        def bar():
            box = tk.Frame(root, bg=BG)
            box.pack(fill="x", padx=20, pady=(12, 0))
            return box

        def label(box, text, size=10, fg=SUB):
            item = tk.Label(box, text=text, font=(FONT, size), bg=BG, fg=fg)
            item.pack(side="left", padx=(0, 10))
            return item

        def button(box, text, command, primary=False):
            item = tk.Button(box, text=text, command=command, relief="flat", bd=0,
                             padx=12, pady=4, cursor="hand2", font=(FONT, 10),
                             bg=MINT if primary else GRID, fg=BG if primary else TEXT,
                             activebackground=TEXT, activeforeground=BG)
            item.pack(side="left", padx=(0, 8))
            return item

        title = bar()
        label(title, "Wi-Fi CSI", 18, MINT)
        label(title, "ESP32-C3    /    J3", 11)
        self.ota_button = button(title, "网页升级", self.request_ota)
        self.stats = tk.Label(title, font=(FONT, 11), fg=TEXT, bg=BG)
        self.stats.pack(side="right")

        controls = bar()
        label(controls, "串口")
        self.port = ttk.Combobox(controls, width=11, font=(FONT, 10))
        self.port.pack(side="left", padx=(0, 8))
        self.port.set(args.port or "")
        self.refresh_button = button(controls, "刷新", self.refresh)
        self.baud = ttk.Combobox(controls, values=(115200, 230400, 460800, 921600),
                                 width=8, font=(FONT, 10))
        self.baud.set(args.baud)
        self.baud.pack(side="left", padx=(0, 8))
        self.toggle = button(controls, "连接", self.connect, True)
        self.wifi = button(controls, "配置 Wi-Fi", self.configure_wifi)
        self.update_access_controls()
        button(controls, "演示", self.simulate)
        self.pick = ttk.Combobox(controls, width=12, state="readonly", font=(FONT, 10),
                                 values=["有效均值"] + [f"子载波 {i:+d}" for i in SUBCARRIERS])
        self.pick.current(0)
        self.pick.pack(side="right")
        tk.Label(controls, text="波形  ", font=(FONT, 10), bg=BG, fg=SUB).pack(side="right")

        self.status = tk.Label(root, anchor="w", bg=BG, fg=SUB, font=(FONT, 10))
        self.status.pack(fill="x", padx=20, pady=(9, 7))
        motion = tk.Frame(root, bg=PANEL)
        motion.pack(fill="x", padx=20, pady=(0, 8))
        settings = tk.Frame(motion, bg=PANEL)
        settings.pack(side="right", padx=(4, 10))
        tk.Label(settings, text="灵敏度", font=(FONT, 10), bg=PANEL, fg=SUB).pack(side="left", padx=6)
        self.sensitivity = ttk.Combobox(settings, state="readonly", width=5,
                                        font=(FONT, 10), values=list(SENSITIVITY))
        self.sensitivity.set(self.detector.sensitivity)
        self.sensitivity.pack(side="left", padx=(0, 12))
        self.sensitivity.bind("<<ComboboxSelected>>", self.change_sensitivity)
        self.calibrate = button(settings, "重新校准", self.recalibrate)
        self.indicator = tk.Canvas(motion, bg=PANEL, height=78, highlightthickness=0)
        self.indicator.pack(side="left", fill="x", expand=True)
        tk.Label(root, bg=BG, fg=SUB, font=(FONT, 9),
                 text="移动提示来自信道变化。风扇、宠物和设备晃动也可能触发。未检测到移动时，房间里仍可能有人。"
                 ).pack(side="bottom", anchor="w", padx=20, pady=9)
        self.canvas = tk.Canvas(root, bg=PANEL, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=20)
        if args.demo:
            self.simulate()
        elif args.port:
            self.connect()
        else:
            self.refresh()
        self.tick()

    def message(self, text, fg=SUB):
        self.status.configure(text=text, fg=fg)

    def change_sensitivity(self, event=None):
        self.detector.set_sensitivity(self.sensitivity.get())
        self.activity.clear()

    def reset_motion(self):
        self.detector.reset()
        self.activity.clear()

    def recalibrate(self):
        self.reset_motion()
        if self.demo:
            # Replay a quiet interval so a demonstration can always be calibrated.
            self.frames.clear()
            self.origin = time.monotonic()
            self.seq = 0

    def accept_frame(self, stamp, frame):
        self.frames.append((stamp, frame))
        result = self.detector.update(frame)
        if result.state in ("moving", "quiet"):
            self.activity.append((stamp, result.score))
        else:
            self.activity.clear()

    def refresh(self):
        try:
            ports = [p.device for p in list_ports()]
        except (ImportError, OSError) as exc:
            self.message(f"无法枚举串口，请检查 pyserial 安装和驱动。{exc}", AMBER)
            return
        self.port.configure(values=ports)
        if not self.serial and not self.demo:
            if ports and self.port.get() not in ports:
                self.port.set(ports[0])
            self.message("选择 J3 对应的串口后点击连接。" if ports else "没有发现串口，请连接 USB 转串口后刷新。")

    def stop(self):
        self.dismiss_dialog()
        if self.serial is not None:
            try:
                self.serial.close()
            except OSError:
                pass
        self.serial = None
        self.reader = None
        self.demo = False
        self.notice_until = 0
        self.waiting_ack = False
        self.ota_deadline = 0
        self.frames.clear()
        self.reset_motion()
        for control in (self.port, self.baud, self.refresh_button):
            control.configure(state="normal")
        self.update_access_controls()
        self.toggle.configure(text="连接")
        self.message("已断开连接。")

    def close(self):
        self.stop()
        self.root.destroy()

    def connect(self):
        if self.serial is not None:
            self.stop()
            return
        self.stop()
        name = self.port.get().strip()
        if not name:
            self.refresh()
            return
        try:
            import serial
            self.serial = serial.Serial(port=None, baudrate=int(self.baud.get()), timeout=0,
                                        write_timeout=0.5)
            self.serial.port = name
            self.serial.rts = self.serial.dtr = False
            self.serial.open()
        except (ImportError, ValueError, OSError, AttributeError) as exc:
            self.stop()
            self.message(f"无法打开 {name}，请检查 pyserial、端口占用和波特率。{exc}", AMBER)
            return
        self.reader = LineReader()
        self.opened = time.monotonic()
        self.device_status = None
        for control in (self.port, self.baud, self.refresh_button):
            control.configure(state="disabled")
        self.update_access_controls()
        self.toggle.configure(text="断开")
        self.message(f"{name} 已打开，正在等待 CSI1 数据…")

    def dismiss_dialog(self):
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None

    def update_access_controls(self):
        ready = self.serial is not None and not self.ota_deadline and not self.waiting_ack
        for control in (self.wifi, self.ota_button):
            control.configure(state="normal" if ready else "disabled")

    def request_ota(self):
        if self.serial is None or self.dialog is not None or self.ota_deadline or self.waiting_ack:
            return
        try:
            if self.serial.write(OTA_QUERY) != len(OTA_QUERY):
                raise OSError
        except OSError:
            self.stop()
            self.message("查询失败，请检查 J3 串口连接。", AMBER)
            return
        self.ota_deadline = self.notice_until = time.monotonic() + OTA_TIMEOUT
        self.update_access_controls()
        self.message("正在通过 J3 查询网页升级信息…")

    def finish_ota(self, now, reply=None):
        if not self.ota_deadline:
            return
        expired = now >= self.ota_deadline
        self.ota_deadline = 0
        self.update_access_controls()
        self.notice_until = now + 5
        if expired:
            self.message("升级信息查询超时，请检查 J3 收发接线及当前固件是否支持网页升级。", AMBER)
        elif isinstance(reply, OtaInfo):
            self.message("已收到网页升级信息，请先核对证书指纹。", MINT)
            self.show_ota(reply)
        else:
            self.message("网页升级服务未就绪，请确认设备已连接 Wi-Fi 后重试。", AMBER)

    def show_ota(self, info):
        from tkinter import ttk

        dialog = self.dialog = self.tk.Toplevel(self.root, padx=20, pady=16)
        dialog.title("网页升级")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", self.dismiss_dialog)
        dialog.bind("<Escape>", lambda _: self.dismiss_dialog())
        ttk.Label(dialog, text="网页升级", font=(FONT, 14)).pack(anchor="w")
        ttk.Label(dialog, text="仅在可信局域网内使用。将地址复制到浏览器，核对证书 SHA-256 指纹完全一致后再输入密钥。"
                  ).pack(anchor="w", pady=(6, 12))
        feedback = ttk.Label(dialog)
        copied_key = False

        def copy(entry, secret):
            nonlocal copied_key
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(entry.get())
            except self.tk.TclError:
                feedback.configure(text="无法复制，请稍后重试。")
                return
            copied_key = secret
            feedback.configure(text="已复制密钥，请在关闭窗口前粘贴。" if secret else "已复制。")

        def cleanup(event):
            if event.widget is dialog and copied_key:
                try:
                    if self.root.clipboard_get() == info.key:
                        self.root.clipboard_clear()
                except self.tk.TclError:
                    pass

        dialog.bind("<Destroy>", cleanup)

        def add_field(label, value, secret=False):
            ttk.Label(dialog, text=label).pack(anchor="w")
            row = ttk.Frame(dialog)
            row.pack(fill="x", pady=(3, 10))
            entry = ttk.Entry(row, width=66, font="TkFixedFont", exportselection=False,
                              show="*" if secret else "")
            entry.insert(0, value)
            entry.configure(state="readonly")
            entry.pack(side="left", fill="x", expand=True)
            if secret:
                def toggle():
                    masked = bool(entry.cget("show"))
                    entry.configure(show="" if masked else "*")
                    reveal.configure(text="隐藏" if masked else "显示")

                reveal = ttk.Button(row, text="显示", width=6, command=toggle)
                reveal.pack(side="left", padx=(6, 0))
                entry.bind("<<Copy>>", lambda _: copy(entry, True) or "break")
            ttk.Button(row, text="复制", width=6, command=lambda: copy(entry, secret)
                       ).pack(side="left", padx=(6, 0))

        add_field("升级地址", info.url)
        add_field("证书指纹  /  SHA-256", info.fingerprint)
        add_field("管理密钥", info.key, True)
        ttk.Label(dialog, foreground="#ad352e",
                  text="请勿截图、分享或上传密钥。复制前请关闭剪贴板历史和云同步。").pack(anchor="w")
        feedback.pack(side="left", pady=(12, 0))
        ttk.Button(dialog, text="关闭", command=self.dismiss_dialog).pack(side="right", pady=(12, 0))
        dialog.grab_set()

    def configure_wifi(self):
        from tkinter import ttk
        if self.serial is None or self.ota_deadline or self.waiting_ack:
            return
        dialog = self.dialog = self.tk.Toplevel(self.root, padx=20, pady=16)
        dialog.title("配置 Wi-Fi")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", self.dismiss_dialog)
        dialog.bind("<Escape>", lambda _: self.dismiss_dialog())
        ttk.Label(dialog, text="连接 2.4 GHz 网络", font=(FONT, 13)).pack(anchor="w")
        ttk.Label(dialog, text="凭据经 J3 发送给设备，串口未加密。请仅连接可信设备。").pack(pady=10)
        ttk.Label(dialog, text="网络名称  /  SSID").pack(anchor="w")
        ssid = ttk.Entry(dialog, width=44)
        ssid.pack(fill="x", pady=(3, 10))
        ttk.Label(dialog, text="密码  /  开放网络留空").pack(anchor="w")
        key = ttk.Entry(dialog, show="*", width=44)
        key.pack(fill="x", pady=(3, 8))
        error = ttk.Label(dialog, foreground="#ad352e")
        error.pack(anchor="w")

        def send(event=None):
            try:
                command = wifi_command(ssid.get(), key.get())
            except ValueError as exc:
                error.configure(text=str(exc))
                return
            key.delete(0, "end")
            self.dismiss_dialog()
            try:
                if self.serial.write(command) != len(command):
                    raise OSError
            except OSError:
                self.stop()
                self.message("写入失败，请检查 J3 串口连接。", AMBER)
                return
            self.notice_until = time.monotonic() + 4
            self.waiting_ack = True
            self.update_access_controls()
            self.message("已发送配置，等待设备确认。", AMBER)

        ttk.Button(dialog, text="发送并重启设备", command=send).pack(side="right", pady=8)
        ttk.Button(dialog, text="取消", command=self.dismiss_dialog).pack(side="right", padx=8)
        dialog.bind("<Return>", send)
        dialog.grab_set()
        ssid.focus_set()

    def receive(self, chunk, now):
        for item in self.reader.feed(chunk):
            if isinstance(item, Frame):
                self.accept_frame(now, item)
                self.device_status = None
            elif isinstance(item, OtaInfo) or item == b"OTA1,OFFLINE":
                self.finish_ota(now, item)
            elif item == b"WIFI1,OK":
                self.waiting_ack = False
                self.update_access_controls()
                self.frames.clear()
                self.reset_motion()
                self.device_status = None
                self.opened = now
                self.notice_until = now + 3
                self.message("配置成功，设备正在重启。", MINT)
            elif item == b"WIFI1,ERR":
                self.waiting_ack = False
                self.update_access_controls()
                self.notice_until = now + 5
                self.message("配置失败，请检查网络名称和密码后重试。", AMBER)
            elif item == b"STAT,ONLINE" and self.frames and now - self.frames[-1][0] < 2:
                self.device_status = None
            else:
                if item in (b"STAT,NEED_WIFI", b"STAT,CONNECTING", b"STAT,NO_CSI"):
                    self.reset_motion()
                self.device_status = (now, item)

    def simulate(self):
        self.stop()
        self.demo = True
        self.origin = time.monotonic() - WINDOW
        self.seq = 0
        self.message("演示模式   /   合成数据模拟静止与移动交替，未连接设备", AMBER)

    def tick(self):
        now = time.monotonic()
        if self.demo:
            self.seq = max(self.seq, int((now - self.origin - WINDOW) * 20))
            while self.origin + self.seq / 20 <= now:
                self.accept_frame(self.origin + self.seq / 20, demo_frame(self.seq))
                self.seq += 1
        elif self.serial is not None:
            if self.ota_deadline and now >= self.ota_deadline:
                self.finish_ota(now)
            try:
                count = min(16384, self.serial.in_waiting)
                if count:
                    self.receive(self.serial.read(count), now)
            except OSError as exc:
                self.stop()
                self.message(f"串口已断开，请重新连接。{exc}", AMBER)
        while self.frames and self.frames[0][0] < now - WINDOW:
            self.frames.popleft()
        while self.activity and self.activity[0][0] < now - WINDOW:
            self.activity.popleft()
        if self.detector.reading.state != "waiting" and (
                not self.frames or now - self.frames[-1][0] > 1):
            self.reset_motion()
        if now >= self.redraw_at:
            if self.serial is not None and now >= self.notice_until:
                last = self.frames[-1][0] if self.frames else self.opened
                if self.waiting_ack:
                    self.waiting_ack = False
                    self.update_access_controls()
                    self.notice_until = now + 5
                    self.message("未收到配网确认，请检查 USB 转串口的 TX 是否连接到 J3 的 RX。", AMBER)
                elif self.device_status and now - self.device_status[0] < 5:
                    self.message(STATUS[self.device_status[1]], AMBER)
                elif now - last > 2:
                    self.message("超过 2 秒未收到有效 CSI1 帧。请检查 Wi-Fi、J3 接线、波特率和路由器应答。", AMBER)
                elif self.frames:
                    self.message(f"接收中   /   {self.serial.port}   ·   {self.serial.baudrate} bps", MINT)
            self.draw_motion(now)
            self.draw(now)
            self.redraw_at = now + 0.08
        self.root.after(15, self.tick)

    def draw_motion(self, now):
        c = self.indicator
        c.delete("all")
        result = self.detector.reading
        self.calibrate.configure(state="disabled" if result.state == "waiting" else "normal")
        right = max(430, c.winfo_width() - 18)
        left = 265
        tone = SUB
        if result.state == "waiting":
            title, detail = "等待 CSI 数据", "收到数据后自动校准"
        elif result.state == "insufficient":
            title, detail, tone = "数据不足", "请检查帧率、天线和信号", AMBER
        elif result.state == "calibrating":
            seconds = (1 - result.progress) * CALIBRATION_US / 1_000_000
            title, detail, tone = "静止校准中", f"请保持环境静止，约剩 {seconds:.1f} 秒", AMBER
        else:
            active = result.state == "moving"
            title = "疑似有人移动" if active else "未检测到移动"
            tone = AMBER if active else MINT
            detail = f"变化值  {result.score:.2f}     触发阈值  {result.threshold:.2f}"
        c.create_oval(21, 20, 31, 30, fill=tone, outline="")
        c.create_text(42, 24, text=title, font=(FONT, 14, "bold"), fill=tone, anchor="w")
        c.create_text(20, 55, text=detail, font=(FONT, 9), fill=SUB, anchor="w")
        if result.state == "calibrating":
            c.create_rectangle(left, 36, right, 42, fill=GRID, outline="")
            c.create_rectangle(left, 36, left + (right-left) * result.progress, 42,
                               fill=AMBER, outline="")
            return
        if not self.activity:
            c.create_line(left, 39, right, 39, fill=GRID)
            return
        c.create_text(left, 15, text="近 10 秒信道变化", fill=SUB, font=(FONT, 9), anchor="w")
        c.create_text(right, 15, text="虚线为触发阈值", fill=SUB, font=(FONT, 9), anchor="e")
        scale = max(result.threshold * 1.6, max(v for _, v in self.activity) * 1.05)
        line_y = 66 - 37 * result.threshold / scale
        c.create_line(left, line_y, right, line_y, fill=SUB, dash=(4, 4))
        points = []
        for stamp, score in self.activity:
            points.extend((right - (now - stamp) / WINDOW * (right - left), 66 - 37 * score / scale))
        if len(points) >= 4:
            c.create_line(*points, fill=tone, width=2)

    def draw(self, now):
        c = self.canvas
        c.delete("all")
        x0 = 64
        width = max(660, c.winfo_width() - x0 - 28) // 3
        x1 = x0 + width * 3
        height = max(330, c.winfo_height())
        top, bottom = 51, int(height * 0.44)
        row = max(1, (height - bottom - 96) // N_BINS)
        end = height - 35
        base = end - row * N_BINS
        start = now - WINDOW

        def text(x, y, s, color=SUB, anchor="w", size=9):
            c.create_text(x, y, text=s, fill=color, anchor=anchor, font=(FONT, size))

        index = self.pick.current() - 1
        carrier = SUBCARRIERS[index] if index >= 0 else None
        points = [(t, f.level(carrier)) for t, f in self.frames]
        levels = [v for _, v in points if v is not None]
        fps = sum(t > now - 1 for t, _ in self.frames)
        fresh = self.frames and now - self.frames[-1][0] < 2
        info = "RSSI  —      CH  —"
        if fresh:
            f = self.frames[-1][1]
            info = f"RSSI  {f.rssi} dBm      CH  {f.channel}      #{f.seq}"
        self.stats.configure(text=f"{fps} 帧/秒      {info}")
        text(20, 23, "相对幅度   /   " + self.pick.get(), TEXT, size=11)
        value = points[-1][1] if fresh else None
        text(x1, 23, "当前   " + (f"{value:.2f}" if value is not None else "—"), MINT, "e", 11)
        lo, hi = (min(levels), max(levels)) if levels else (0, 50)
        pad = max(1, (hi - lo) * 0.12)
        lo, hi = max(0, lo - pad), hi + pad
        for i in range(5):
            y = top + (bottom - top) * i / 4
            c.create_line(x0, y, x1, y, fill=GRID)
            text(x0 - 10, y, f"{hi - (hi-lo) * i / 4:.1f}", anchor="e")
        for i in range(6):
            x = x0 + (x1 - x0) * i / 5
            c.create_line(x, top, x, bottom, fill=GRID)
            text(x, end + 17, f"{i * 2 - WINDOW} s", anchor="center")

        def trace(coords):
            if len(coords) >= 4:
                c.create_line(*coords, fill=MINT, width=2)
            elif coords:
                x, y = coords
                c.create_oval(x-2, y-2, x+2, y+2, fill=MINT, outline="")

        segment = []
        prev = start
        for stamp, v in points:
            if v is None or stamp - prev > 0.5:
                trace(segment)
                segment = []
            if v is not None:
                segment.extend((x0 + (stamp-start) / WINDOW * (x1-x0),
                                bottom - (v-lo) / (hi-lo) * (bottom-top)))
            prev = stamp
        trace(segment)
        if not levels:
            text((x0+x1)/2, (top+bottom)/2, "该子载波没有有效值" if points else "等待数据",
                 TEXT, "center", 11)

        scale = max((v for _, f in self.frames for v in f.amplitudes if v is not None), default=1)
        scale = max(10, int(scale / 10 + 1) * 10)
        text(20, base-29, "幅度瀑布图   /   LLTF 子载波", TEXT, size=11)
        text(x1-160, base-29, "0", anchor="e")
        for i in range(32):
            x = x1-150 + i * 3
            c.create_rectangle(x, base-34, x+3, base-24, fill="#" + PALETTE[8*i].hex(), outline="")
        text(x1-45, base-29, str(scale))
        data = waterfall(self.frames, start, width, scale)
        self.image = self.tk.PhotoImage(master=self.root, data=data, format="PPM").zoom(3, row)
        c.create_image(x0, base, anchor="nw", image=self.image)
        for i in (0, 13, 25, 38, 51):
            text(x0 - 10, base + (i+0.5)*row, f"{SUBCARRIERS[i]:+}", anchor="e")


def main():
    parser = argparse.ArgumentParser(description="ESP32-C3 Wi-Fi CSI 实时波形")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--port", help="J3 串口，如 COM5 或 /dev/ttyUSB0")
    source.add_argument("--demo", action="store_true", help="显示离线合成数据")
    source.add_argument("--list-ports", action="store_true", help="列出可用的串口并退出")
    parser.add_argument("--baud", type=int, default=460800, help="串口波特率，默认 460800")
    args = parser.parse_args()
    if args.list_ports:
        try:
            ports = list_ports()
        except (ImportError, OSError) as exc:
            parser.error(f"请安装 pyserial 并检查驱动。{exc}")
        for p in ports:
            print(f"{p.device}\t{p.description}")
        if not ports:
            print("未发现串口。")
        return
    try:
        import tkinter as tk
    except ImportError:
        parser.error("此 Python 未安装 Tk，请安装 tkinter 支持。")
    root = tk.Tk()
    Viewer(root, args)
    root.mainloop()


if __name__ == "__main__":
    main()
