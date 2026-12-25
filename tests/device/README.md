# ESP32-C3 HTTPS 上传、分区写入和回滚实验

**仅限乐鑫 QEMU。禁止烧录实板，也不要把测试镜像上传到网页。** 测试项目名为 `esp32c3_simulator`，生产固件的网页升级会拒绝此镜像。测试程序会擦写另一应用分区，故意跳过启动确认。仅本测试配置关闭硬件栈保护。每次启动先检查模拟 eFuse 标志，再等待 UART0 握手。程序只读取 eFuse。

使用 ESP-IDF 5.5.7 终端，在仓库根目录运行以下 PowerShell 命令。需安装乐鑫的 RISC-V QEMU。若命令未加入 PATH，可在第二行末尾加 `--qemu "可执行文件的完整路径"`。

```powershell
idf.py -C tests/device -B "$PWD/build-ota-test" build
python tests/device/run_qemu.py
```

测试复用根目录的 [分区表](../../partitions.csv)、[安装器](../../main/ota_install.c)、[设备身份](../../main/ota_identity.c)、[HTTPS 服务](../../main/web_ota.c) 和网页资源。脚本在 `build-ota-test/` 生成一次 4 MiB 模拟 Flash，三次启动共用该文件。每次重新运行脚本均从新镜像开始。默认超时 120 秒，可用 `--timeout 240` 调整。

1. 在 `ota_0` 校验当前应用长度，对比设备和 Python 计算的整包 SHA-256。分别拒绝错误头、错误摘要、读取中断、截断及尾部附加字节，检查启动分区保持不变。截断测试会触发预期的镜像校验错误日志。
2. 创建模拟设备身份，再从 NVS 读回证书和密钥。使用 ESP-IDF 客户端与设备内置服务建立 TLS 连接。通过 `127.0.0.1` 访问，固定信任本次模拟生成的证书并验证证书名。读取网页、两个脚本和状态信息。未携带管理密钥的升级请求应返回 `403`，服务器主动关闭该会话，随后打印 `OTA_TEST HTTPS`。
3. 使用本次生成的管理密钥，经 HTTPS 发送模拟器当前应用，检查 `202` 和返回内容，确认 `ota_1` 状态为 `NEW`。重启后在 `ota_1` 确认状态为 `PENDING_VERIFY`，故意跳过确认并再次重启。
4. 回到 `ota_0`，确认其状态为 `VALID`，且 `ota_1` 已变为 `ABORTED`。成功标志为 `OTA_TEST PASS ROLLBACK ota_1 ABORTED ota_0 VALID`，脚本退出码为 0。

模拟器网卡已断开，HTTPS 仅通过 lwIP 本地回环运行。实验未覆盖实体 Wi-Fi、浏览器证书界面、J3 硬件或真实供电。模拟身份和 Flash 文件只用于本次实验，不要用于真实设备。
