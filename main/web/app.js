"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const hex = bytes => Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
  const size = bytes => (bytes / 1048576).toFixed(2) + " MiB";
  const key = $("key"), agree = $("agree"), bar = $("progress"), drop = $("drop");
  let device = null, prepared = null, busy = false;

  function message(text, tone = "") {
    $("message").textContent = text;
    $("message").dataset.tone = tone;
  }

  function controls(locked) {
    busy = locked;
    $("refresh").disabled = key.disabled = $("reveal").disabled = locked;
    $("file").disabled = drop.disabled = locked || !device;
    agree.disabled = locked || !prepared;
    $("submit").disabled = locked || !device || !prepared || !agree.checked ||
      !/^[a-f0-9]{32}$/i.test(key.value.trim());
  }

  function clearFile() {
    prepared = null;
    $("file").value = "";
    $("fileInfo").hidden = true;
    agree.checked = false;
    bar.hidden = true;
    $("confirmText").textContent = "确认固件来源可信，并允许设备自动重启";
  }

  function display(data) {
    device = data;
    $("status").textContent = data ? "设备在线" : "设备离线";
    $("status").toggleAttribute("data-off", !data);
    for (const name of ["slot", "next", "version"]) $(name).textContent = data ? data[name] : "—";
    $("limit").textContent = data ? size(data.limit) : "—";
  }

  async function readDevice() {
    const abort = new AbortController();
    const timeout = setTimeout(() => abort.abort(), 4800);
    try {
      const response = await fetch("/api/info", { cache: "no-store", signal: abort.signal });
      if (!response.ok) throw new Error("无法读取设备信息");
      const data = await response.json();
      if (data.project !== "esp32c3_router_csi" || !/^ota_[01]$/.test(data.slot) ||
          !/^ota_[01]$/.test(data.next) || data.next === data.slot ||
          !/^[0-9a-f]{64}$/.test(data.image) || !/^[0-9a-f]{8}$/.test(data.boot)) {
        throw new Error("设备信息格式错误");
      }
      Firmware.maxFileBytes(data.limit);
      return data;
    } finally {
      clearTimeout(timeout);
    }
  }

  async function refresh() {
    if (busy) return;
    clearFile();
    controls(true);
    try {
      display(await readDevice());
      message("已连接设备，请选择应用固件。");
    } catch {
      display(null);
      message("无法读取设备信息。请检查局域网连接、设备地址和证书。", "error");
    } finally {
      controls(false);
    }
  }

  async function choose(file) {
    if (busy || !device || !file) return;
    clearFile();
    controls(true);
    message("正在本地解析文件并校验镜像…");
    try {
      if (file.size > Firmware.maxFileBytes(device.limit)) throw new Error("文件过大，未读取文件内容。");
      const data = new Uint8Array(await file.arrayBuffer());
      prepared = await Firmware.prepare(file.name, data, device.limit);
      $("filename").textContent = file.name;
      $("details").textContent = [prepared.format, prepared.version, size(prepared.bytes.length)].join(" · ");
      $("digest").textContent = prepared.sha256;
      $("fileInfo").hidden = false;
      $("confirmText").textContent = "确认信任 " + prepared.version + "，写入 " + device.next + " 并重启";
      const same = hex(prepared.bytes.subarray(-32)) === device.image;
      message(same ? "所选镜像与当前固件相同，继续操作将重新安装。" : "文件已通过本地校验。请核对版本和来源。");
    } catch (err) {
      clearFile();
      message(err.message, "error");
    } finally {
      controls(false);
    }
  }

  function showKey(visible) {
    key.type = visible ? "text" : "password";
    $("reveal").textContent = visible ? "隐藏" : "显示";
    $("reveal").setAttribute("aria-pressed", String(visible));
  }

  function upload(image) {
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", "/api/update");
      request.timeout = 190000;
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.setRequestHeader("X-Image-SHA256", image.sha256);
      request.setRequestHeader("X-OTA-Key", key.value.trim().toLowerCase());
      key.value = "";
      showKey(false);
      request.upload.onprogress = e => {
        if (e.lengthComputable && e.total > 0) {
          bar.value = Math.floor(100 * e.loaded / e.total);
          message(bar.value < 100 ? "正在上传应用镜像 · " + bar.value + "%" : "上传完成，等待设备校验…");
        }
      };
      request.onload = () => {
        if (request.status === 202) resolve(true);
        else reject(new Error(request.responseText.slice(0, 240) || "设备拒绝了此次升级。"));
      };
      // The board may restart before the browser sees the final response.
      // Verify the running image even then. Never retry a POST automatically.
      request.onerror = request.ontimeout = () => resolve(false);
      request.send(image.bytes);
    });
  }

  async function install() {
    if (busy || $("submit").disabled) return;
    controls(true);
    const old = device;
    const expectedVersion = prepared.version;
    const expected = hex(prepared.bytes.subarray(-32));
    bar.value = 0;
    bar.hidden = false;
    message("正在连接设备…");
    try {
      const latest = await readDevice();
      if (latest.boot !== old.boot || latest.slot !== old.slot || latest.image !== old.image) {
        display(latest);
        clearFile();
        throw new Error("设备已发生变化，请重新选择文件并核对目标。");
      }
      const accepted = await upload(prepared);
      bar.removeAttribute("value");
      $("status").textContent = "等待重连";
      $("status").toggleAttribute("data-off", true);
      message(accepted ? "设备已完成写入，等待重启并核对镜像…" : "连接已中断，正在确认设备实际运行的版本…");
      const deadline = Date.now() + 75000;
      let current = null;
      while (Date.now() < deadline) {
        await delay(2500);
        try { current = await readDevice(); } catch { current = null; continue; }
        if (current.boot !== old.boot) break;
        if (!accepted && Date.now() > deadline - 62000) break;
      }
      display(current);
      clearFile();
      if (!current) throw new Error("无法确认升级结果。请从 J3 核对新地址和运行版本，切勿盲目重复上传。");
      if (current.boot === old.boot) throw new Error("尚未检测到重启。请稍后刷新状态，核对运行分区。");
      if (current.slot !== old.next || current.version !== expectedVersion || current.image !== expected) {
        throw new Error("未运行目标镜像，可能已回滚。当前版本为 " + current.version + "。");
      }
      message("升级成功 · 已在 " + current.slot + " 运行 " + current.version + "，镜像摘要一致。", "ok");
    } catch (err) {
      bar.hidden = true;
      agree.checked = false;
      message(err.message || "连接失败，请刷新状态。", "error");
    } finally {
      key.value = "";
      showKey(false);
      controls(false);
    }
  }

  drop.onclick = () => $("file").click();
  $("file").onchange = e => choose(e.target.files[0]);
  for (const type of ["dragover", "drop"]) {
    document.addEventListener(type, event => event.preventDefault());
  }
  drop.ondragover = () => { if (!drop.disabled) drop.classList.add("hot"); };
  drop.ondragleave = () => drop.classList.remove("hot");
  drop.ondrop = e => {
    drop.classList.remove("hot");
    if (!drop.disabled) choose(e.dataTransfer.files[0]);
  };
  $("reveal").onclick = () => showKey(key.type === "password");
  key.oninput = agree.onchange = () => controls(busy);
  $("refresh").onclick = refresh;
  $("submit").onclick = install;
  window.addEventListener("pagehide", () => { key.value = ""; });
  refresh();
})();
