// node tests/test_formats.js [build/esp32c3_router_csi.bin]
// With a path, also check the sibling .fw and .hex produced by pack_firmware.py.
"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { createHash, webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
if (!globalThis.crypto) globalThis.crypto = webcrypto;
require("../main/web/firmware.js");

const { prepare, maxFileBytes } = globalThis.Firmware;
const limit = 0x1f0000;
const hash = bytes => createHash("sha256").update(bytes).digest();

function fixture(idf = "v5.5.7") {
  // One aligned segment with esp_app_desc_t, checksum, then appended SHA-256.
  const body = Buffer.alloc(304);
  body.set([0xe9, 1]);
  body[12] = 5;
  body[23] = 1;
  body.writeUInt32LE(0x3c000020, 24);
  body.writeUInt32LE(256, 28);
  body.writeUInt32LE(0xabcd5432, 32);
  body.write("ota-1.0.0", 48);
  body.write("esp32c3_router_csi", 80);
  body.write(idf, 144);
  body[303] = body.subarray(32, 288).reduce((a, b) => a ^ b, 0xef);
  return Buffer.concat([body, hash(body)]);
}

function wrap(bin) {
  const header = Buffer.alloc(44);
  header.write("C3FW");
  header.writeUInt32LE(1, 4);
  header.writeUInt32LE(bin.length, 8);
  header.set(hash(bin), 12);
  return Buffer.concat([header, bin]);
}

function record(kind, offset, data = []) {
  const b = Buffer.from([data.length, offset >>> 8, offset, kind, ...data, 0]);
  b[b.length - 1] = -b.reduce((a, v) => a + v, 0);
  return ":" + b.toString("hex");
}

const bin = fixture();
const rows = [];
for (let i = 0; i < bin.length; i += 16) rows.push(record(0, i, bin.subarray(i, i + 16)));
const eof = ":00000001FF";
const hex = lines => Buffer.from(lines.join("\r\n") + "\r\n");

async function verify(name, bytes, expected, maxBytes = limit) {
  const result = await prepare(name, bytes, maxBytes);
  assert.ok(result.bytes instanceof Uint8Array);
  assert.deepEqual(Buffer.from(result.bytes), expected);
  assert.deepEqual(Buffer.from(result.bytes.buffer), expected);
  assert.equal(result.sha256, hash(expected).toString("hex"));
  assert.equal(result.version, expected.toString("ascii", 48, expected.indexOf(0, 48)));
  assert.ok(result.format);
}

test("BIN, legacy raw FW and C3FW v1 decode to the same application", async () => {
  await verify("a.BIN", bin, bin, bin.length);
  await verify("a.fw", bin, bin);
  const view = Buffer.concat([Buffer.alloc(3), wrap(bin)]).subarray(3);
  await verify("a.FW", view, bin, bin.length);
});

test("IDF version is build metadata, not a protocol requirement", async () => {
  const other = fixture("v5.4.1");
  await verify("other.bin", other, other);
});

test("Intel HEX supports all OTA bases, segment addressing and LF/CRLF", async () => {
  for (const upper of [0, 1, 32]) {
    const text = hex([record(4, 0, [0, upper]), ...rows, eof]);
    await verify("image.hex", text, bin, bin.length);
  }
  const lines = [record(2, 0, [0x10, 0]), ...rows, record(5, 0, [0, 0, 0, 0]), eof];
  await verify("image.HEX", Buffer.from(lines.join("\n")), bin);
});

test("reject malformed HEX before upload", async () => {
  for (const [lines, reason] of [
    [[...rows], /结束/],
    [[...rows, eof, eof], /结束/],
    [[...rows, eof, rows[0]], /结束/],
    [[rows[0], rows[0], eof], /重复/],
    [[rows[0], rows[2], eof], /连续/],
    [[rows[0].slice(0, -2) + "zz", eof], /字符/],
    [[...rows, ":0000000100"], /校验和/],
    [[record(4, 0, [0, 2]), ...rows, eof], /起始地址/],
    [[record(4, 0, [255, 255]), ...rows, eof], /越界/],
    [[record(4, 1, [0, 0]), ...rows, eof], /地址/],
    [[record(0, 65535, [1, 2]), eof], /越界/],
    [[record(6, 0), eof], /类型/],
    [[eof], /数据/],
  ]) await assert.rejects(prepare("image.hex", hex(lines), limit), reason);
  await assert.rejects(prepare("image.hex", hex([...rows, eof]), bin.length - 1), /容量/);
});

test("reject invalid metadata, malformed segments, checksum and SHA-256", async () => {
  for (const [offset, reason] of [
    [0, /固件/], [12, /芯片/], [23, /SHA-256/], [32, /描述/], [48, /ota-/],
    [80, /项目/], [144, /校验和/], [31, /分段/], [303, /校验和/], [335, /SHA-256/],
  ]) {
    const bad = Buffer.from(bin);
    bad[offset] ^= 1;
    await assert.rejects(prepare("bad.bin", bad, limit), reason);
  }
  await assert.rejects(prepare("bad.bin", Buffer.concat([bin, bin]), limit), /长度/);
  await assert.rejects(prepare("bad.bin", bin.subarray(2), limit), /固件/);
});

test("reject bad C3FW headers, length and outer digest", async () => {
  for (const [offset, reason] of [[0, /识别/], [4, /v1/], [8, /长度/], [12, /SHA-256/]]) {
    const bad = wrap(bin);
    bad[offset] ^= 1;
    await assert.rejects(prepare("bad.fw", bad, limit), reason);
  }
  await assert.rejects(prepare("bad.fw", Buffer.from("C3FW"), limit), /识别/);
});

test("reject excessive file sizes and unsupported names", async () => {
  assert.throws(() => maxFileBytes(0), /容量/);
  assert.throws(() => maxFileBytes(Number.MAX_SAFE_INTEGER), /容量/);
  await assert.rejects(prepare("big.bin", bin, bin.length - 1), /容量/);
  await assert.rejects(prepare("big.hex", Buffer.alloc(maxFileBytes(500) + 1), 500), /过大/);
  await assert.rejects(prepare("wrong.zip", bin, limit), /支持/);
});

if (process.argv[2]) {
  const path = process.argv[2];
  test("real application and both Python packages round-trip", async () => {
    assert.match(path, /\.bin$/i);
    const app = readFileSync(path);
    for (const ext of ["bin", "fw", "hex"]) {
      const file = path.replace(/bin$/i, ext);
      await verify(file, readFileSync(file), app);
    }
  });
}
