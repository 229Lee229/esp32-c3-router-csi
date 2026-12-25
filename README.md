# ESP32-C3 路由器 Wi-Fi CSI、移动检测与网页升级

用一块 ESP32-C3 和一台普通 2.4 GHz 路由器观察无线信道变化。C3 用 ESP-IDF 独立运行，通过 J3 把信道状态信息（CSI）送到电脑。Python 上位机在本地判断是否有明显移动，并显示最近 10 秒的变化曲线、幅度波形、52 个子载波的瀑布图，以及帧率、RSSI、信道和序号。无需 AT 指令、第二块 ESP 或云服务。

```text
2.4 GHz 路由器   ⇄   ESP32-C3   ⇄   J3 / USB 转串口   ⇄   Python
    网关应答          接收端测量        460800 8N1          配网与显示
```

## 通过内置网页更新固件

本分支 `feature/web-ota` 在 C3 上运行 HTTPS 服务。电脑和设备处于同一可信局域网时，可以用浏览器上传本工程的 `.bin`、Intel `.hex` 或 `.fw` 应用。所有网页资源都编译进固件，运行时无需安装网页服务器。

1. **从单分区版本切换时，先按[迁移步骤](docs/OTA.md#第一课-准备工程)检查配置**，再通过 J3 完整烧录一次。此操作会更新引导程序和分区表。
2. 用新版上位机配网，点击 **网页升级**，复制地址。对照 J3 读出的 SHA-256 指纹核实设备证书，再输入管理密钥。
3. 从 `build/` 选择 `esp32c3_router_csi.fw` 或同名 BIN、HEX，核对版本后点击 **开始升级**。重启后，网页会核对运行分区、版本和镜像摘要。

**[跟着实验学习 OTA](docs/OTA.md)** · 从首次烧录、制作第二版固件、上传验证，到代码阅读、错误文件测试和模拟回滚。网页只更新 ESP32-C3 应用，不能升级外接 MCU。

## 先看演示

在仓库根目录运行。推荐 Python 3.10 或更高版本，需带 Tk。串口依赖只有 pyserial。

```powershell
python -m pip install -r pc/requirements.txt
python pc/csi_viewer.py --demo
```

Windows 也可以运行 `.\viewer.cmd --demo`。演示使用合成数据，静止与移动交替出现，判断逻辑和实测模式相同。点击 **重新校准** 可以从静止阶段开始观察。实测时点击 **刷新**，选择 J3 对应端口并点击 **连接**。

## ESP32-C3 的 J3 接线

**先断开电表和市电，子板使用隔离低压电源单独供电。** 使用 3.3 V 逻辑的 USB 转串口，板子已供电时只接 TX、RX、GND 三线。ESP32-C3-WROOM-02U 模组需要接好适用的 2.4 GHz 外置天线。

元件面朝上、U3 在上时，右侧两个插座选上方 **J3 / BOOT**。下方 J2 / DBUG 用于 STM32。请按实板丝印核对方向。

| J3 从上往下 | C3 端 | USB 转串口 |
| --- | --- | --- |
| 4 · R | GPIO20 / U0RXD | TXD |
| 3 · T | GPIO21 / U0TXD | RXD |
| 2 · G | GND | GND |
| 1 · V，靠白点 | 3.3 V | 留空，禁止接 5 V |

烧录和配网要接双向串口。已配网后只接 T 和 G 也可以查看波形。采用其他 ESP32-C3 开发板时，请确认 USB 桥接的是 UART0，原生 USB Serial/JTAG 不会收到本工程的 J3 数据。

## 编译与首次烧录

目标为 ESP32-C3，Flash 为 4 MiB、DIO、40 MHz。使用 ESP-IDF v5.5.7，在已激活的 ESP-IDF 终端运行下列命令。Windows 可把 `idf.py` 换成 `.\idf.cmd`，也可以在 VS Code 打开 `ESP32-C3-CSI.code-workspace`，按 Ctrl+Shift+B 编译。

```powershell
idf.py build
python pc/csi_viewer.py --list-ports
```

1. 写入会覆盖 C3 原固件，需要保留时请先备份。关闭串口监视器和波形窗口。
2. 将 K2 左侧 IO8 拨到 OFF，右侧 IO9 拨到 ON，按一下 K1（EN）。J3 需要手动进入下载模式。
3. 将 COM5 换成实际端口，运行 `idf.py -p COM5 flash` 或 VS Code 的 **ESP32-C3 CSI: Flash**。首次完整烧录包含引导程序、分区表、初始 OTA 数据和应用。
4. 写入校验完成后，将 K2 两侧都拨回 OFF，再按一下 K1。
5. 运行下列命令，或双击 Windows 下的 `viewer.cmd`，选择串口后连接。查看器和 IDF 监视器不能同时占用同一个端口。

```powershell
python pc/csi_viewer.py --port COM5 --baud 460800
```

## 连接路由器并观察波形

1. 等待窗口提示设备需要配网。点击 **配置 Wi-Fi**，输入有权使用的 2.4 GHz 网络名称和密码，点击 **发送并重启设备**。推荐 WPA2-Personal，开放网络可留空密码。名称按 UTF-8 计 1～32 字节，密码非空时为 8～63 字节。
2. 保存成功后 C3 自动重启。看到帧序号持续增加、帧率大于零时，说明电脑已收到 CSI。换网络或密码填错时可以再次配网。
3. 固定天线和路由器的位置。上位机收到数据后会自动校准，期间保持环境静止，等进度条走完。然后从天线和路由器之间走过并停下，观察移动提示的变化。

时间轴采用电脑接收时间。曲线和瀑布图的量程会自动调整，颜色越亮表示相对幅度越大。右上角可以切换有效子载波均值和单个子载波，此选项仅影响波形显示。

**凭据处理**　查看器通过 J3 发送配网参数，固件保存在 C3 的 NVS 中，断电保留。默认串口和 NVS 均未加密，Base64 只用于编码。请只连接可信设备，避免分享配网时的串口抓取文件和 Flash 备份。源代码、编译参数和查看器配置文件均无需填写密码。

## 如何使用移动检测

已有设备能正常发送 `CSI1` 帧时，只需更新并重启上位机。检测无需更换固件或安装额外依赖。

| 提示 | 含义与操作 |
| --- | --- |
| 静止校准中 | 收集约 5 秒有效的静止样本。期间如果有人走动，等环境稳定后点击 **重新校准**。 |
| 未检测到移动 | 信道变化低于持续触发条件。坐着或站着不动的人也可能得到这个结果。 |
| 疑似有人移动 | 多个子载波出现持续变化。风扇、宠物、门窗、天线晃动和无线干扰也会触发。 |
| 等待 CSI 数据 / 数据不足 | 暂停判断。检查接线、路由器应答和帧率，建议先以约 20 帧/秒测试。 |

先使用 **标准** 灵敏度观察静止环境，再沿相同路线往返几次。静止时频繁触发就选 **低**，走动时经常漏报就选 **高**。更换天线、移动设备或环境明显变化后，应重新校准。灵敏度越高，触发阈值越低。变化值是相对幅度变化指标，不能解释为有人移动的概率。

[检测逻辑](pc/motion.py) 使用 C3 的采样时间戳，将每帧的幅度按去掉两端极值后的均值归一化，并固定排除可能无效的 +1 子载波。在其余 51 个子载波上比较约 100 ms 和 200 ms 前的形状变化，取较大的变化值，再做 450 ms 窗口的中位数滤波。静止时的中位数和中位绝对偏差（MAD）决定触发阈值。

持续超过阈值约 0.3 秒后提示移动，持续低于较低的恢复阈值约 0.9 秒后解除。滤波还会增加少量延迟。短暂丢帧会清除旧的移动判断，保留校准数据。断流约 1 秒、换信道、设备时钟回退或重新连接时自动重新校准。自动化测试使用合成信号，现场效果需要在实际房间里验证。

## 没有波形时

| 窗口提示或现象 | 检查方法 |
| --- | --- |
| 找不到串口或无法打开 | 插拔 USB 转串口对比端口列表，检查驱动、数据线、端口占用。退出 IDF 监视器可按 Ctrl+]。 |
| 开机短暂乱码，之后没有状态 | ROM 启动信息可能使用其他速率。确认 K2 已恢复、按过 K1，检查 T 对 RXD、共地及 460800 8N1。 |
| 设备等待配网 / 配网无确认 | 检查 USB 的 TXD 是否接 J3 的 R，重试配网。 |
| 一直连接中 | 核对 SSID、密码、2.4 GHz、天线和路由器 DHCP。 |
| 已联网但未收到 CSI | 确认默认网关允许局域网 ping 应答，尝试 2.4 GHz 的 20 MHz 模式，检查天线和距离。 |
| 旧工程仍在输出 UART1 计数 | 检查 `sdkconfig` 中的诊断开关、CSI 开关及 UART0 速率。现有配置优先于 `sdkconfig.defaults`。 |

## 采集与协议

- [固件入口](main/app_main.c) 默认运行 [router_csi.c](main/router_csi.c)。C3 通过 DHCP 获取网关，每 50 ms 发一次 ICMP Echo 请求。CSI 由 C3 在接收无线帧时测量，路由器无需提供 CSI 接口。仅保留来自当前连接 BSSID 的 128 字节 LLTF 数据。实际帧率取决于应答、其他下行流量和无线环境，固件输出上限为 100 帧/秒。
- Wi-Fi 回调将样本复制到有界队列，主任务编码和发送。时间戳为本次启动后回调取样时的微秒数。队列满时不阻塞 Wi-Fi 任务，丢帧可能导致序号跳变。
- [配网实现](main/provision.c) 与 [Python 协议解析](pc/csi.py) 使用按行分隔的 ASCII 消息。配网命令前可发一个空行以恢复同步。

```text
PC  → C3    WIFI1,<base64(SSID)>,<base64(password)>
C3  → PC    WIFI1,OK  /  WIFI1,ERR
C3  → PC    STAT,NEED_WIFI  /  STAT,CONNECTING  /  STAT,ONLINE  /  STAT,NO_CSI
C3  → PC    OTA1,URL,<https_url>
PC  → C3    OTA1,INFO
C3  → PC    OTA1,INFO,<https_url>,<key>,<cert_sha256>  /  OTA1,OFFLINE
C3  → PC    CSI1,<seq>,<time_us>,<rssi>,<channel>,<first_word_invalid>,128,<base64>
```

`WIFI1,OK` 表示保存完成，联网结果见后续状态。CSI 的 Base64 载荷解码后是 64 组有符号 8 位数据，每组依次为虚部和实部。HT20 的 LLTF 索引顺序为 0…31、−32…−1。查看器对 −26…−1、+1…+26 计算 `sqrt(im² + re²)`。首字无效时屏蔽前四字节，显示中的 +1 保持空缺，其余位置不移动。

管理密钥仅在 J3 主动查询后返回。请勿分享查询记录。运行 `idf.py menuconfig`，在 **ESP32-C3 Router CSI** 中可调整 ping 间隔。也可切换到 STM32 UART1 诊断模式，仅统计接收字节数。诊断模式没有网页服务，请只通过串口安装。默认 CSI 模式不初始化 UART1。

```powershell
python -m unittest discover -s pc -v
```

实现参考[乐鑫路由器 CSI 示例](https://github.com/espressif/esp-csi/tree/master/examples/get-started/csi_recv_router)、[ESP-IDF 的 ESP32-C3 CSI 数据布局](https://docs.espressif.com/projects/esp-idf/en/release-v5.5/esp32c3/api-guides/wifi.html#wi-fi-channel-state-information)和[下载模式说明](https://docs.espressif.com/projects/esptool/en/latest/esp32c3/advanced-topics/boot-mode-selection.html)。
