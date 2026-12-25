// Run with node tests/test_web.js. No browser, network or physical device needed.
"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync } = require("node:fs");
const { randomBytes, createHash } = require("node:crypto");
const { join } = require("node:path");
const vm = require("node:vm");

const web = name => readFileSync(join(__dirname, "../main/web", name), "utf8");
const script = new vm.Script(web("app.js"));
const ids = [...web("index.html").matchAll(/\bid="([^"]+)"/g)].map(match => match[1]);
const tick = () => new Promise(resolve => setImmediate(resolve));
const original = {
  project: "esp32c3_router_csi", limit: 0x1f0000, boot: "00000001",
  version: "ota-1.0", slot: "ota_0", next: "ota_1", image: "0".repeat(64),
};
// The running image reports the appended ESP digest. POST uses the full BIN hash.
const bin = Buffer.concat([Buffer.alloc(304, 0xe9), Buffer.alloc(32, 0xab)]);
const target = {
  ...original, boot: "00000002", version: "ota-2.0", slot: "ota_1", next: "ota_0",
  image: bin.subarray(-32).toString("hex"),
};
const wrapped = Buffer.concat([Buffer.alloc(44), bin]);
const sha256 = createHash("sha256").update(bin).digest("hex");

async function page({ reply = 202, before = original, reboot = [target] } = {}) {
  const key = "AB" + randomBytes(15).toString("hex").toUpperCase();
  const el = Object.fromEntries(ids.map(id => [id, {
    value: "", type: "password", dataset: {}, checked: false,
    toggleAttribute() {}, setAttribute() {}, removeAttribute() {},
  }]));
  const posts = [], reads = [];
  let time = 0;
  async function fetch(url, options) {
    const index = reads.length;
    reads.push({ url, options, tone: el.message.dataset.tone });
    const data = index === 0 ? original : index === 1 ? before :
      reboot[Math.min(index - 2, reboot.length - 1)];
    if (!data) throw new Error("offline");
    return { ok: true, json: async () => data };
  }
  class Request {
    headers = {};
    upload = {};
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader(name, value) { this.headers[name] = value; }
    send(body) {
      posts.push({
        method: this.method, url: this.url, body: Buffer.from(body),
        type: this.headers["Content-Type"], digest: this.headers["X-Image-SHA256"],
        authorized: this.headers["X-OTA-Key"] === key.toLowerCase(),
        locked: el.submit.disabled && el.file.disabled && !el.key.value,
      });
      this.upload.onprogress({ lengthComputable: true, loaded: body.length, total: body.length });
      if (typeof reply === "string") return this[reply]();
      this.status = reply;
      this.responseText = reply === 202 ? "" : "设备拒绝升级";
      this.onload();
    }
  }
  script.runInNewContext({
    document: { getElementById: id => el[id], addEventListener() {} },
    window: { addEventListener() {} }, fetch, AbortController, XMLHttpRequest: Request,
    Date: { now: () => time },
    setTimeout: (fn, ms) => setImmediate(() => { time += ms; fn(); }),
    clearTimeout: clearImmediate,
    // File format checks have their own tests. Supply the parser's actual contract.
    Firmware: {
      maxFileBytes: n => 4 * n + 4096,
      async prepare(name, bytes, max) {
        assert.equal(name, "update.fw");
        assert.equal(max, original.limit);
        assert.deepEqual(Buffer.from(bytes), wrapped);
        return { bytes: bytes.slice(44), format: "C3FW v1", version: target.version, sha256 };
      },
    },
  });
  await tick();
  const select = file => el.file.onchange({ target: { files: [file] } });
  await select({ name: "update.fw", size: wrapped.length,
    arrayBuffer: async () => Uint8Array.from(wrapped).buffer });
  assert.equal(el.digest.textContent, sha256);
  function authorize(agree = true, value = key) {
    el.key.value = value;
    el.key.oninput();
    el.agree.checked = agree;
    el.agree.onchange();
  }
  authorize();
  assert.equal(el.submit.disabled, false);
  return { el, posts, reads, authorize, select, install: () => el.submit.onclick() };
}

test("confirmation and a valid key are both required", async () => {
  const { el, posts, authorize, install } = await page();
  for (const args of [[false], [true, ""], [true, "a".repeat(31)], [true, "x".repeat(32)]]) {
    authorize(...args);
    assert.equal(el.submit.disabled, true);
    await install();
  }
  assert.equal(posts.length, 0);
});

test("oversized replacement is rejected before reading and clears the previous selection", async () => {
  const { el, select, install, posts } = await page();
  let read = false;
  await select({ size: 100_000_000, arrayBuffer() { read = true; } });
  await install();
  assert.equal(read, false);
  assert.ok(el.submit.disabled && !el.agree.checked && el.fileInfo.hidden);
  assert.equal(posts.length, 0);
});

test("send only the BIN once and wait for reconnect and matching boot metadata", async () => {
  const { el, posts, reads, install } = await page({ reboot: [original, null, target] });
  await Promise.all([install(), install()]);
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0], { method: "POST", url: "/api/update", body: bin,
    type: "application/octet-stream", digest: sha256, authorized: true, locked: true });
  assert.equal(reads.length, 5);
  assert.ok(reads.every(r => r.url === "/api/info" && r.options.cache === "no-store" && r.tone !== "ok"));
  assert.equal(el.message.dataset.tone, "ok");
  assert.ok(el.message.textContent.includes(target.version) && el.message.textContent.includes(target.slot));
  assert.ok(!el.key.value && !el.agree.checked && el.submit.disabled);
});

test("device changing during confirmation cancels the upload", async () => {
  const { el, posts, install } = await page({ before: target });
  await install();
  assert.equal(posts.length, 0);
  assert.equal(el.message.dataset.tone, "error");
  assert.ok(el.fileInfo.hidden);
});

for (const [name, changed] of [
  ["rollback to the old slot", { slot: original.slot, next: original.next }],
  ["wrong running digest", { image: sha256 }],
  ["wrong running version", { version: original.version }],
]) {
  test("no success after reboot with " + name, async () => {
    const { el, posts, install } = await page({ reboot: [{ ...target, ...changed }] });
    await install();
    assert.equal(posts.length, 1);
    assert.equal(el.message.dataset.tone, "error");
    assert.match(el.message.textContent, /回滚|未运行目标|不一致/);
  });
}

for (const [name, reply, device, tone] of [
  ["server rejection", 403, target, "error"],
  ["no reboot", 202, { ...target, boot: original.boot }, "error"],
  ["lost response with verified reboot", "onerror", target, "ok"],
  ["timeout with offline device", "ontimeout", null, "error"],
]) {
  test(name + " never retries POST", async () => {
    const { el, posts, reads, install } = await page({ reply, reboot: [device] });
    await install();
    assert.equal(posts.length, 1);
    assert.equal(el.message.dataset.tone, tone);
    if (reply === 403) assert.equal(reads.length, 2);
    assert.ok(!el.key.value && !el.agree.checked && el.submit.disabled);
  });
}
