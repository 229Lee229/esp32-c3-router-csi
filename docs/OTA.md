# ESP32-C3 网页升级实操课

用一次看得见的版本变化学会 OTA。先用 J3 安装 `ota-1.0.0`，再用浏览器将 `ota-1.0.1` 发给设备。实验结束时应能回答三个问题。

- 网页文件存在哪里，为什么电脑不用运行 Web 服务？
- 为什么上传 HEX 和 FW，设备收到的却是同一份 BIN？
- 如果只传了一半，或新程序刚启动就崩溃，下次会运行哪个版本？

**范围**　适用于本工程的 4 MiB ESP32-C3，更新对象只有 C3 应用。整个操作在可信局域网内进行。保留一条可用的 J3 串口连接作为恢复手段。不能上传其他 MCU 固件、整片 Flash 备份或任意厂商的 FW 包。

```text
浏览器         选择文件 → 解包 → 校验 → HTTPS 上传 → 等待设备重新上线
                      ↑            ↓                     ↑
ESP32-C3     内置 HTML/JS      写入备用应用分区       返回新版本和摘要
                                   ↓                     ↑
引导程序                      切换启动目标 → 重启 → 本地自检与确认
```

## 第一课 准备工程

准备 ESP-IDF v5.5.7、带 Tk 的 Python 3.10 或更高版本、3.3 V USB 转串口和 2.4 GHz 路由器。以下命令在 Windows 的 ESP-IDF PowerShell 中运行。已激活环境时也可以把 `.\idf.cmd` 换成 `idf.py`。

**已经在本分支的用户**　运行 `git branch --show-current` 确认显示 `feature/web-ota`，然后直接检查配置。

**从主分支开始的用户**　可在干净的工作区执行以下命令。先保存自己的改动。

```powershell
git fetch origin
git switch feature/web-ota
```

如果原来用过单分区固件，旧 `sdkconfig` 的优先级高于 [sdkconfig.defaults](../sdkconfig.defaults)。仅在需要迁移旧配置时执行下方备份命令，保留原配置以便后续对照。如果已有同名备份，另选文件名。

```powershell
Rename-Item -LiteralPath .\sdkconfig -NewName sdkconfig.before-web-ota
```

也可以直接在新目录用 `git clone -b feature/web-ota https://github.com/229Lee229/esp32-c3-router-csi.git esp32-c3-ota`，然后进入 `esp32-c3-ota`。新目录无需备份配置。

**第一次编译**　在有 [CMakeLists.txt](../CMakeLists.txt) 和 `idf.cmd` 的工程根目录运行。

```powershell
python -m pip install -r pc/requirements.txt
.\idf.cmd -D OTA_VERSION=1.0.0 reconfigure build
Get-Content .\build\flash_args
Select-String -Path .\sdkconfig -Pattern '^CONFIG_(PARTITION_TABLE_CUSTOM|BOOTLOADER_APP_ROLLBACK_ENABLE|ESP_HTTPS_SERVER_ENABLE)=y$'
```

**验收**　看到 `ota-1.0.0`、打包输出和三个配置均为 `y`。`flash_args` 应列出下列四个写入目标。少了任一项，请先核查配置和编译结果。

| 地址 | 文件 | 用途 |
| --- | --- | --- |
| `0x0` | `bootloader/bootloader.bin` | 选择可启动的应用，执行回滚 |
| `0x8000` | `partition_table/partition-table.bin` | 定义各分区地址和大小 |
| `0x10000` | `esp32c3_router_csi.bin` | 第一次运行的应用位于 `ota_0` |
| `0x3f0000` | `ota_data_initial.bin` | 初始化启动选择信息 |

打开 [partitions.csv](../partitions.csv)。`ota_0` 从 `0x10000` 开始，`ota_1` 从 `0x200000` 开始。两者各有 `0x1f0000` 字节，即 2,031,616 字节，约 1.94 MiB。`otadata` 用于记录启动选择和状态。NVS 仍位于 `0x9000`，大小 `0x6000`。详见[乐鑫分区表说明](https://docs.espressif.com/projects/esp-idf/en/release-v5.5/esp32c3/api-guides/partition-tables.html)。

## 第二课 首次安装与身份核对

1. **先断开市电，把子板单独用隔离低压电源供电**。按 [J3 接线表](../README.md#esp32-c3-的-j3-接线) 连接 TX、RX、GND，接好外置天线。不要向 J3 接入 5 V。首次烧录会替换原固件，需要保留时先备份。
2. 运行 `python pc/csi_viewer.py --list-ports` 查端口。关闭占用串口的程序。K2 左侧 IO8 拨到 OFF、右侧 IO9 拨到 ON，按一下 K1。
3. 将 `COM5` 换成实际端口，运行 `.\idf.cmd -p COM5 flash`。从旧版迁移必须完整烧录一次。只写 `app-flash` 会沿用旧引导程序和分区表。无需整片擦除。
4. 校验结束后，将 K2 两侧拨回 OFF，按一下 K1。运行 `.\viewer.cmd`，选择端口后连接。点击 **配置 Wi-Fi** 接入自己的路由器。若已联网可跳过配网。
5. 点击上位机 **网页升级**。弹窗给出升级地址、证书 SHA-256 指纹和管理密钥。电脑与设备应在可互访的局域网内。把完整的 `https://` 地址复制到支持 Web Crypto 的浏览器。
6. 在浏览器的证书详情中查看**设备证书的 SHA-256 指纹**，忽略大小写和分隔符，逐位与弹窗比对。设备使用自签名证书，证书名为 `esp32c3.local`，按 IP 访问会出现信任或名称警告。指纹不一致或无法核实就停止。不要全局关闭证书检查。

**验收**　页面显示“设备在线”、当前版本 `ota-1.0.0`、运行分区 `ota_0` 和写入分区 `ota_1`。此时不用输入密钥。也可以在设备地址后加 `/api/info`，观察 `version`、`slot`、`next`、`image` 和本次启动标识 `boot`。

**动手追踪**　从 [上位机](../pc/csi_viewer.py) 的 `request_ota` 看起。它向 J3 发送 `OTA1,INFO`。[串口处理](../main/provision.c) 调用 `web_ota_serial_info` 返回设备身份信息。设备平时只在取得 IP 后输出地址，网页信息接口不返回密钥。只接 RX 或在演示模式下无法主动查询。

## 第三课 制作并上传第二版

保持板子运行第一版。下面的命令只在电脑上编译。第二次实验不执行串口烧录。

```powershell
.\idf.cmd -D OTA_VERSION=1.0.1 reconfigure build
Get-ChildItem .\build\esp32c3_router_csi.* | Select-Object Name,Length
Get-FileHash .\build\esp32c3_router_csi.bin -Algorithm SHA256
```

普通 `build` 也会生成三种文件。`OTA_VERSION` 缓存在当前构建目录中，下次改版本时再次传入 `-D OTA_VERSION=…`，前缀 `ota-` 会自动添加。可使用 1 至 27 个字母、数字、点、下划线或短横线，首字符须为字母或数字。

| 文件 | 适合的实验 | 浏览器如何处理 |
| --- | --- | --- |
| `esp32c3_router_csi.bin` | 观察原始 ESP-IDF 应用 | 验证镜像头、芯片、工程、版本、分段长度、校验和及镜像尾摘要 |
| `esp32c3_router_csi.hex` | 学习 Intel HEX | 核对每行校验和、地址连续性和结束记录，再还原应用 |
| `esp32c3_router_csi.fw` | 推荐第一次使用 | 解析本工程的 C3FW v1 包，核对长度和应用摘要，再取出应用 |

1. 依次拖入三种文件，每次展开 **应用 SHA-256**，与上面 `Get-FileHash` 对 BIN 的结果比较。三个摘要应一致。选择文件只触发本地检查，不写 Flash。
2. 保留 FW 作为最后一次选择。核实版本为 `ota-1.0.1`，目标为 `ota_1`。从 J3 弹窗复制 32 位管理密钥，在关闭弹窗前粘贴到网页。勾选来源和重启确认，再点击 **开始升级**。
3. 写入期间保持供电，暂停配网。J3 的 CSI 帧会暂时停发。上传条走到 100% 后，设备还要校验、选择启动分区并重启。
4. 等页面自动重连，通常留出约 75 秒。成功条件是启动标识已更新，实际分区、版本和镜像摘要均与预期一致。若地址改变，重新用 J3 查询并核实。

**验收**　确认网页显示 `ota-1.0.1` 正在 `ota_1` 运行，写入分区变为 `ota_0`。再检查上位机帧序号重新增长，等待静止校准。以后已知可信地址、指纹和密钥时，正常升级只需浏览器。

**练习**　把 [网页](../main/web/index.html) 的页脚改成自己的实验标记，编译 `1.0.2` 后用 HEX 升级。成功后刷新网页，确认新页脚出现，且运行分区回到 `ota_0`。网页通过 [EMBED_TXTFILES](../main/CMakeLists.txt) 编译进应用，更新应用也会更新网页。

## 第四课 读懂数据从文件到 Flash 的路径

每次只跟踪一个函数，用刚才的实验记录对照。先读网页，再读 C 代码。

| 顺序 | 打开文件 | 观察点 |
| --- | --- | --- |
| 1 | [firmware.js](../main/web/firmware.js) 的 `prepare` | 根据扩展名读取文件，最终返回同一个应用字节数组、版本和完整 BIN 的 SHA-256 |
| 2 | [app.js](../main/web/app.js) 的 `install` 和 `upload` | 提交前复查设备状态，通过 `POST /api/update` 发送二进制，随后轮询 `GET /api/info` |
| 3 | [web_ota.c](../main/web_ota.c) 的 `update` | 检查管理密钥、类型和摘要，与串口配网互斥，将读取请求体的函数交给安装器 |
| 4 | [ota_install.c](../main/ota_install.c) 的 `ota_install` | 选择备用分区，先验 288 字节头，再以 4096 字节为一块写入，同时计算 SHA-256 |
| 5 | [router_csi.c](../main/router_csi.c) 的 `router_csi_run` | 主循环执行延迟重启。新应用启动后调用 `web_ota_check_boot`，决定是否确认新分区 |

### 包格式和网络协议

[打包工具](../tools/pack_firmware.py) 使用 Python 标准库。以下命令可手动重建同名的 HEX 和 FW，覆盖同目录下已有的这两份文件。

```powershell
python tools/pack_firmware.py build/esp32c3_router_csi.bin --base 0x10000
```

- **HEX** 默认起点为 0，也接受 `0x10000`、`0x200000`。数据须升序连续，无重复、空洞或混入其他分区。地址用于还原应用，实际写入位置由 C3 根据当前运行分区选择。
- **FW** 没有统一的行业封装。本项目的 C3FW v1 采用 44 字节包头，依次为 ASCII `C3FW`、小端 uint32 版本号 1、小端 uint32 应用长度、32 字节应用 SHA-256。之后是完整 BIN。也兼容内容就是原始应用的 `.fw`。未知封装会被拒绝。
- **HTTPS** 请求体类型为 `application/octet-stream`，内容为纯应用 BIN。`X-OTA-Key` 携带设备管理密钥，`X-Image-SHA256` 携带完整 BIN 的 64 位小写十六进制摘要。设备独立验证镜像、芯片、项目名、`ota-` 版本标记、长度和摘要。只有写入、校验及启动分区设置全部成功才返回 `202`。

**为什么有不同的 SHA-256？** 浏览器证书指纹对应设备证书。上传摘要覆盖整个 BIN，包括末尾 32 字节。运行状态的 `image` 对应 ESP 镜像尾部自带的摘要，它覆盖追加摘要之前的内容。三者的输入不同。可以用下面的只读命令确认最后一种值，成功升级后与 `/api/info` 比对。

```powershell
python -c "from pathlib import Path; print(Path('build/esp32c3_router_csi.bin').read_bytes()[-32:].hex())"
```

### 切换和回滚

1. `esp_ota_begin` 和 `esp_ota_write` 只改备用应用。传输中断、摘要不符或校验失败时，原应用仍是启动目标。备用分区中上一次的内容可能已被覆盖。
2. `esp_ota_end` 校验应用，代码再检查实际镜像长度，最后调用 `esp_ota_set_boot_partition`。启动状态进入 `NEW`。
3. 下次启动时，引导程序把新分区标为 `PENDING_VERIFY`。新应用完成本地初始化后调用 `esp_ota_mark_app_valid_cancel_rollback`，状态变为 `VALID`。
4. 启动自检失败会请求回滚。若确认前就异常复位，且存在可用的旧版本，引导程序下次会放弃待确认版本。首次串口安装没有预装的第二份可用应用。详见[乐鑫 OTA 与回滚机制](https://docs.espressif.com/projects/esp-idf/en/release-v5.5/esp32c3/api-reference/system/ota.html)。

本地自检覆盖已保存的配网信息、Wi-Fi 驱动启动、分区检测、设备身份和 HTTPS 服务注册。它不等待路由器应答、DHCP、真实浏览器握手或 CSI 数据。自检通过后发生的联网故障不会触发自动回滚。页面的重连确认用于告知操作者结果，关闭浏览器不会撤销已确认的升级。

## 第五课 安全地复现失败

**先在电脑上测试**。需要 Python 和 Node.js，验证时使用 Node.js 24。运行网页本身无需 Node.js。

```powershell
python -B -m unittest discover -s pc -v
python -B -m unittest discover -s tests -v
node tests/test_formats.js build/esp32c3_router_csi.bin
node tests/test_web.js
```

前两行测试上位机、串口和打包。第三行把真实构建的三种文件都交给网页解析器，并逐字节比较。最后一行模拟浏览器和设备交互，覆盖上传前设备变化、拒绝更新、响应丢失、版本或摘要错误、回滚和重连超时。

**再做一个只在浏览器中发生的错误**。使用下面的命令生成缺少最后一个字节的练习包，保留原文件。把 `broken.fw` 拖入网页，观察长度错误和禁用的升级按钮。此实验无需输入密钥。

```powershell
python -c "from pathlib import Path; p=Path('build/esp32c3_router_csi.fw'); p.with_name('broken.fw').write_bytes(p.read_bytes()[:-1])"
```

**最后进入[QEMU 回滚实验](../tests/device/README.md)**。模拟器使用独立的 Flash 文件，先向真实安装函数输入错误数据，再通过本机回环 HTTPS 写入有效测试镜像。通过故意省略启动确认，观察 `ota_1` 从 `PENDING_VERIFY` 进入 `ABORTED`，`ota_0` 仍为 `VALID`。不要把模拟器固件烧到实板，也无需在实板上拔电做故障实验。

## 常见问题与恢复

| 现象 | 处理 |
| --- | --- |
| 无法查询升级信息 | 确认使用本分支上位机和固件，J3 双向连接，460800 8N1，未开启 UART1 诊断模式。`OTA1,OFFLINE` 表示未取得可用的服务地址 |
| 地址打不开 | 核实 HTTPS、当前 IP 和路由器的客户端隔离设置。首次生成证书需要时间。重新查询 J3，检查无线连接状态和启动日志 |
| 无法计算摘要 | 使用支持 Web Crypto 的现代浏览器，通过设备 HTTPS 地址打开页面。不要双击本地 HTML |
| `403` 或连接被关闭 | 核对设备指纹后重新读取密钥。请求可能在服务器拒绝时中断，先刷新确认运行状态 |
| `409`、`413` 或 `422` | 依次检查设备忙或分区状态、解包后的容量、应用头和摘要。确认选择了本工程的 OTA 应用 |
| 卡在等待重连 | IP 可能改变。用 J3 查新地址，重新核实证书，再查 `/api/info`。页面不会自动重发升级请求 |
| 设备无法恢复联网或启动 | 先尝试 J3 重新配网。若仍无法启动，使用已验证的版本按第二课完整串口烧录。此操作会重新初始化启动选择。保留 NVS，避免随意擦除整片 Flash |

## 使用边界

每台设备在 Wi-Fi 启动后自行生成自签名证书、私钥和 128 位随机管理密钥，保存在 NVS，正常升级沿用原身份。实现见 [ota_identity.c](../main/ota_identity.c) 和[乐鑫 HTTPS 服务文档](https://docs.espressif.com/projects/esp-idf/en/release-v5.5/esp32c3/api-reference/protocols/esp_https_server.html)。J3 和默认 NVS 未加密。请限制物理访问，关闭剪贴板同步，勿分享串口记录、网络请求头、Flash 备份或管理密钥。

当前方案面向可信局域网开发，勿将端口映射到公网。摘要可识别数据损坏，无法证明发布者身份。持有管理密钥者可以安装满足格式要求的自制固件，也允许重装或降级。工程未启用签名验证、Secure Boot、Flash 加密或防降级。进入量产前，先阅读[乐鑫安全指南](https://docs.espressif.com/projects/esp-idf/en/release-v5.5/esp32c3/security/security.html)，单独规划签名、密钥管理、版本策略和恢复流程。
