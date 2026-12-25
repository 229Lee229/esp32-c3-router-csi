// Local OTA preflight. Only the validated application image is sent to the device.
(function (root) {
  "use strict";

  const BASES = [0, 0x10000, 0x200000];
  const HEADER_SIZE = 44;
  const requireValid = (ok, message) => {
    if (!ok) throw new Error(message);
  };

  function maxFileBytes(maxBytes) {
    requireValid(Number.isSafeInteger(maxBytes) && maxBytes > 0 && maxBytes <= 0x1f0000,
      "设备返回的 OTA 分区容量无效，请重新连接。");
    // Room for ASCII HEX records, including normal line and address overhead.
    return 4 * maxBytes + 4096;
  }

  function unpackHex(input, maxBytes) {
    const output = new Uint8Array(maxBytes);
    const record = new Uint8Array(260); // count, address, type, 0..255 bytes, checksum
    let base = null, upper = 0, used = 0, eof = false, entry = false;
    let line = 0, pos = 0;

    function invalid(reason) {
      throw new Error("HEX 第 " + line + " 行" + reason + "。");
    }

    function nibble() {
      const c = input[pos++];
      if (c >= 48 && c <= 57) return c - 48;
      if (c >= 65 && c <= 70) return c - 55;
      if (c >= 97 && c <= 102) return c - 87;
      invalid("包含非十六进制字符或记录不完整");
    }

    // Parse bytes incrementally to bound allocations even on malformed, huge lines.
    while (pos < input.length) {
      line++;
      if (eof) invalid("在结束记录后仍有内容");
      if (input[pos++] !== 58) invalid("缺少起始符号");
      let sum = 0;
      for (let i = 0; i === 0 || i < record[0] + 5; i++) {
        record[i] = nibble() * 16 + nibble();
        sum += record[i];
      }
      if (sum % 256 !== 0) invalid("校验和错误");
      if (input[pos] === 13) pos++;
      if (pos < input.length && input[pos++] !== 10) invalid("记录长度或换行错误");

      const length = record[0], offset = record[1] * 256 + record[2], type = record[3];
      if (type !== 0 && offset !== 0) invalid("控制记录地址必须为零");
      if (type === 0) {
        if (length === 0 || offset + length > 0x10000) invalid("数据长度或地址越界");
        const address = upper + offset; // Do not truncate to signed 32 bits.
        if (base === null) {
          if (!BASES.includes(address)) invalid("起始地址须为 0、0x10000 或 0x200000");
          base = address;
        }
        if (address !== base + used) invalid("地址重复、乱序或不连续");
        if (used + length > maxBytes) invalid("数据超过 OTA 分区容量");
        output.set(record.subarray(4, 4 + length), used);
        used += length;
      } else if (type === 1) {
        if (length !== 0) invalid("结束记录格式错误");
        eof = true;
      } else if (type === 2 || type === 4) {
        if (length !== 2) invalid("扩展地址格式错误");
        upper = (record[4] * 256 + record[5]) * (type === 2 ? 16 : 65536);
        if (upper >= BASES[2] + maxBytes) invalid("扩展地址越界");
      } else if (type === 3 || type === 5) {
        // Execution addresses are metadata. The ESP image carries its own entry point.
        if (entry || length !== 4) invalid("入口地址重复或格式错误");
        entry = true;
      } else {
        invalid("记录类型不支持");
      }
    }
    requireValid(eof && used > 0, "HEX 缺少结束记录或应用数据。");
    return output.subarray(0, used);
  }

  function uint32(bytes, offset) {
    return new DataView(bytes.buffer, bytes.byteOffset + offset, 4).getUint32(0, true);
  }

  function descString(bytes, offset) {
    const field = bytes.subarray(offset, offset + 32);
    const end = field.indexOf(0);
    return String.fromCharCode(...field.subarray(0, end < 0 ? 32 : end));
  }

  async function sha256(bytes) {
    requireValid(root.crypto && root.crypto.subtle,
      "无法校验 SHA-256。请在支持 Web Crypto 的浏览器中通过 HTTPS 打开此页面。");
    return new Uint8Array(await root.crypto.subtle.digest("SHA-256", bytes));
  }

  function matches(hash, expected) {
    return hash.length === expected.length && hash.every((b, i) => b === expected[i]);
  }

  async function validateApp(bytes) {
    requireValid(bytes.length >= 336 && bytes[0] === 0xe9 && bytes[1] > 0 && bytes[1] <= 16,
      "请选择完整的 ESP32-C3 应用固件。");
    requireValid(bytes[12] === 5 && bytes[13] === 0, "固件的目标芯片必须是 ESP32-C3。");
    requireValid(bytes[23] === 1, "应用固件缺少追加的 SHA-256 校验值。");
    // 24-byte image header + 8-byte first segment header + esp_app_desc_t.
    requireValid(uint32(bytes, 28) >= 256 && uint32(bytes, 32) === 0xabcd5432,
      "未找到应用描述信息，请勿上传引导程序、分区表或合并镜像。");
    requireValid(descString(bytes, 80) === "esp32c3_router_csi", "固件项目名称不匹配。");
    const version = descString(bytes, 48);
    requireValid(/^ota-[0-9A-Za-z][0-9A-Za-z._-]{0,26}$/.test(version),
      "请选择支持网页升级的 ota- 版本固件。");

    const end = bytes.length - 32;
    let pos = 24, checksum = 0xef;
    for (let i = 0; i < bytes[1]; i++) {
      requireValid(pos + 8 <= end, "应用固件的分段头不完整。");
      const size = uint32(bytes, pos + 4);
      pos += 8;
      requireValid(size % 4 === 0 && pos + size < end, "应用固件的分段长度无效。");
      for (let j = 0; j < size; j++) checksum ^= bytes[pos++];
    }
    requireValid(Math.ceil((pos + 1) / 16) * 16 === end && checksum === bytes[end - 1],
      "应用长度或校验和错误，请重新选择原始应用镜像。");
    requireValid(matches(await sha256(bytes.subarray(0, end)), bytes.subarray(end)),
      "应用固件 SHA-256 校验失败，请重新获取文件。");
    return version;
  }

  async function prepare(filename, input, maxBytes) {
    requireValid(input instanceof Uint8Array && input.length > 0, "固件文件为空或读取失败。");
    requireValid(input.length <= maxFileBytes(maxBytes), "文件过大，请检查固件和 OTA 分区容量。");
    const extension = /\.(bin|hex|fw)$/i.exec(filename);
    requireValid(extension, "仅支持 .bin、.hex 或 .fw 固件。");
    let bytes = input, format = "BIN", expected;
    switch (extension[1].toLowerCase()) {
      case "hex":
        bytes = unpackHex(input, maxBytes);
        format = "Intel HEX";
        break;
      case "fw":
        if (input[0] === 0xe9) {
          format = "FW (BIN)";
          break;
        }
        requireValid(input.length >= HEADER_SIZE && uint32(input, 0) === 0x57463343,
          "无法识别 FW 文件，请使用 C3FW v1 或原始应用镜像。");
        requireValid(uint32(input, 4) === 1, "仅支持 C3FW v1 格式。");
        requireValid(uint32(input, 8) === input.length - HEADER_SIZE, "C3FW 文件长度不匹配。");
        expected = input.subarray(12, HEADER_SIZE);
        bytes = input.subarray(HEADER_SIZE);
        format = "C3FW v1";
        break;
    }
    // A .fw subview still points to its wrapper, a HEX subview to spare capacity.
    // Keep bytes.buffer safe to upload even if the caller uses the ArrayBuffer.
    requireValid(bytes.length <= maxBytes, "应用固件超过 OTA 分区容量。");
    if (bytes.byteOffset || bytes.buffer.byteLength !== bytes.length) {
      bytes = new Uint8Array(bytes);
    }
    const version = await validateApp(bytes);
    const digest = await sha256(bytes);
    requireValid(!expected || matches(digest, expected), "C3FW 文件 SHA-256 校验失败。");
    return { bytes, sha256: Array.from(digest, b => b.toString(16).padStart(2, "0")).join(""),
      version, format };
  }

  root.Firmware = Object.freeze({ prepare, maxFileBytes });
})(globalThis);
