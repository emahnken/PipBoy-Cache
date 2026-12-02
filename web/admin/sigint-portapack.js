// PrepperCache
// Copyright (c) 2026 Aaron Morris / A2ThreeD.
// Settings > Sigint > PortaPack: status, SD card copies, clock, GPS, frequency lists, and aircraft import (receive only).
(() => {
  const POLL_MS = 5000;
  const JOB_POLL_MS = 1000;
  const QUICK_FOLDERS = ["CAPTURES", "AUDIO", "LOGS", "SCREENSHOTS", "FREQMAN"];
  const FREQ_NAME = /^[A-Za-z0-9_-]{1,32}$/;
  const FREQ_MAX_BYTES = 64 * 1024;
  const JOB_STATES = { running: "Running", done: "Done", failed: "Failed", canceled: "Canceled" };
  const STYLE = `
    #sigint-portapack-root [hidden] { display: none !important; }
    #sigint-portapack-root h3 { margin: 16px 0 4px; }
    #sigint-portapack-root .sp-error { color: var(--status-error, #b02020); }
    #sigint-portapack-root .sp-notice { margin: 12px 0 0; padding: 12px 14px; border: 1px solid var(--status-warning, #916000); }
    #sigint-portapack-root dl { margin: 0; }
    #sigint-portapack-root dt { font-weight: 700; margin-top: 12px; }
    #sigint-portapack-root dd { margin: 4px 0; overflow-wrap: anywhere; }
    #sigint-portapack-root p, #sigint-portapack-root li { overflow-wrap: anywhere; }
    #sigint-portapack-root .sp-badge { display: inline-block; margin-left: 8px; padding: 0 8px; border: 1px solid var(--accent, #006e68); border-radius: 999px; font-size: .85rem; white-space: nowrap; }
    #sigint-portapack-root .sp-form label:not(.sp-check) { display: block; margin-top: 12px; }
    #sigint-portapack-root .sp-form :is(input:not([type="checkbox"]), textarea) { display: block; width: 100%; max-width: 420px; margin: 6px 0 12px; box-sizing: border-box; }
    #sigint-portapack-root .sp-form textarea { max-width: 100%; min-height: 160px; resize: vertical; padding: 12px 14px; font: .9rem/1.4 ui-monospace, monospace; color: var(--text); background: var(--bg-secondary, #fff); border: 1px solid var(--border); }
    #sigint-portapack-root .sp-check { display: flex; align-items: center; gap: 8px; margin: 12px 0; cursor: pointer; }
    #sigint-portapack-root .sp-check input { margin: 0; }
    #sigint-portapack-root .sp-row { display: flex; flex-wrap: wrap; gap: 0 16px; }
    #sigint-portapack-root .sp-row > div { flex: 1 1 140px; min-width: 0; }
    #sigint-portapack-root .sp-table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    #sigint-portapack-root table { width: 100%; min-width: 520px; border-collapse: collapse; }
    #sigint-portapack-root th, #sigint-portapack-root td { padding: 8px; text-align: left; vertical-align: middle; border-bottom: 1px solid var(--border); }
    #sigint-portapack-root td { overflow-wrap: anywhere; }
    #sigint-portapack-root td.sp-nowrap { white-space: nowrap; }
    #sigint-portapack-root td .button { margin: 2px 4px 2px 0; }
    #sigint-portapack-root .sp-link { padding: 2px 0; font: inherit; text-align: left; color: var(--accent, #006e68); background: none; border: 0; text-decoration: underline; cursor: pointer; overflow-wrap: anywhere; }
    #sigint-portapack-root .sp-crumbs { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; margin: 12px 0; }
    #sigint-portapack-root .sp-crumbs [aria-current] { color: var(--text); font-weight: 700; text-decoration: none; cursor: default; }
    #sigint-portapack-root .sp-progress { display: block; width: 100%; height: 18px; margin: 8px 0; }
    #sigint-portapack-root .sp-list { margin: 8px 0; padding-left: 20px; }
  `;

  let built = false;
  let active = false;
  let ui = {};
  let status = null;
  let job = null;
  let freqFiles = [];
  let currentPath = "/";
  let filesSeq = 0;
  let pollTimer = null;
  let polling = false;
  let lastStatus = 0;
  let lastConnected = null;
  let settingsLoaded = false;
  let copiesLoaded = false;
  let freqLoaded = false;
  let filesLoaded = false;
  let aircraftLoadError = "";
  const busy = new Set();

  function make(tag, props, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (key === "text") node.textContent = value;
      else if (key === "className") node.className = value;
      else if (key === "hidden" || key === "disabled" || key === "checked") node[key] = !!value;
      else if (key === "value") node.value = value;
      else node.setAttribute(key, value);
    }
    for (const child of children || []) node.append(child);
    return node;
  }
  function field(id, label, input) {
    return [make("label", { for: id, text: label }), input];
  }
  function button(text, onClick, className) {
    const node = make("button", { className: className || "button", type: "button", text });
    if (onClick) node.addEventListener("click", onClick);
    return node;
  }

  function build(root) {
    if (!document.getElementById("sigint-portapack-style")) {
      document.head.append(make("style", { id: "sigint-portapack-style", text: STYLE }));
    }
    const id = (name) => "sigint-pp-" + name;
    ui = {
      notice: make("p", { className: "sp-notice", role: "alert", hidden: true }),
      pageError: make("p", { className: "sp-error", role: "alert", hidden: true }),
      connection: make("strong", { "aria-live": "polite", text: "Checking the PortaPack…" }),
      simulate: make("span", { className: "sp-badge", hidden: true, text: "Simulation: no real PortaPack" }),
      connectionHint: make("p", { className: "muted", hidden: true }),
      firmware: make("dd", { text: "Unknown" }),
      uptime: make("dd", { text: "Unknown" }),
      clock: make("dd", { text: "Unknown" }),
      lastError: make("dd", { text: "None" }),
      setClock: button("Set clock", setClock),
      screenshot: button("Take screenshot", takeScreenshot),
      actionStatus: make("p", { className: "status", role: "status" }),
      enabled: make("input", { id: id("enabled"), type: "checkbox" }),
      serial: make("input", { id: id("serial"), type: "text", autocomplete: "off", spellcheck: "false", maxlength: "200", value: "auto" }),
      save: make("button", { className: "button", type: "submit", disabled: true, text: "Save" }),
      settingsStatus: make("p", { className: "status", role: "status" }),
      crumbs: make("nav", { className: "sp-crumbs", "aria-label": "SD card folder" }),
      up: button("Up", () => openFolder(parentPath(currentPath))),
      refresh: button("Refresh", () => openFolder(currentPath)),
      filesStatus: make("p", { className: "status", role: "status" }),
      filesBody: make("tbody"),
      jobSummary: make("p", { text: "No copies or uploads yet." }),
      progress: make("progress", { className: "sp-progress", max: "100", value: "0", hidden: true, "aria-label": "Transfer progress" }),
      jobBytes: make("p", { className: "muted", hidden: true }),
      jobState: make("p", { hidden: true }),
      jobError: make("p", { className: "sp-error", hidden: true }),
      cancel: button("Cancel", cancelJob),
      jobStatus: make("p", { className: "status", role: "status" }),
      copiesBody: make("tbody"),
      copiesStatus: make("p", { className: "status", role: "status" }),
      freqList: make("ul", { className: "sp-list" }),
      freqName: make("input", { id: id("freq-name"), type: "text", autocomplete: "off", spellcheck: "false", maxlength: "32", pattern: "[A-Za-z0-9_\\-]{1,32}", placeholder: "MYLIST" }),
      freqText: make("textarea", { id: id("freq-text"), spellcheck: "false", placeholder: "f=146520000,m=NFM,d=Calling" }),
      freqUpload: make("button", { className: "button", type: "submit", text: "Upload" }),
      freqStatus: make("p", { className: "status", role: "status" }),
      gpsMesh: button("Send mesh radio position", sendMeshPosition),
      lat: make("input", { id: id("lat"), type: "number", step: "any", min: "-90", max: "90", inputmode: "decimal" }),
      lon: make("input", { id: id("lon"), type: "number", step: "any", min: "-180", max: "180", inputmode: "decimal" }),
      alt: make("input", { id: id("alt"), type: "number", step: "any", inputmode: "decimal" }),
      gpsSend: make("button", { className: "button", type: "submit", text: "Send position" }),
      gpsStatus: make("p", { className: "status", role: "status" }),
      aircraftImport: make("input", { id: id("aircraft-import"), type: "checkbox", disabled: true }),
      aircraftCount: make("dd", { text: "Unknown" }),
      aircraftLast: make("dd", { text: "Never" }),
      aircraftLines: make("dd", { text: "0" }),
      aircraftError: make("dd", { text: "None" }),
      aircraftImportNow: button("Import now", importAircraft),
      aircraftStatus: make("p", { className: "status", role: "status" })
    };
    ui.cancel.hidden = true;
    ui.settingsForm = make("form", { className: "sp-form" }, [
      make("label", { className: "sp-check" }, [ui.enabled, document.createTextNode("Use the PortaPack")]),
      ...field(id("serial"), "USB port", ui.serial),
      make("div", { className: "actions" }, [ui.save]),
      ui.settingsStatus
    ]);
    ui.freqForm = make("form", { className: "sp-form" }, [
      ...field(id("freq-name"), "List name (1-32 letters, digits, _ or -)", ui.freqName),
      ...field(id("freq-text"), "Frequency list", ui.freqText),
      make("div", { className: "actions" }, [ui.freqUpload]),
      ui.freqStatus
    ]);
    ui.gpsForm = make("form", { className: "sp-form" }, [
      make("div", { className: "sp-row" }, [
        make("div", {}, field(id("lat"), "Latitude", ui.lat)),
        make("div", {}, field(id("lon"), "Longitude", ui.lon)),
        make("div", {}, field(id("alt"), "Altitude in meters (optional)", ui.alt))
      ]),
      make("div", { className: "actions" }, [ui.gpsSend])
    ]);
    const table = (headings, body) => make("div", { className: "sp-table-wrap" }, [
      make("table", {}, [
        make("thead", {}, [make("tr", {}, headings.map(text => make("th", { scope: "col", text })))]),
        body
      ])
    ]);
    ui.statusBlock = make("div", {}, [
      make("p", {}, [ui.connection, ui.simulate]),
      ui.connectionHint,
      make("dl", {}, [
        make("dt", { text: "Firmware" }), ui.firmware,
        make("dt", { text: "Uptime" }), ui.uptime,
        make("dt", { text: "Clock" }), ui.clock,
        make("dt", { text: "Last error" }), ui.lastError
      ]),
      make("div", { className: "actions" }, [ui.setClock, ui.screenshot]),
      ui.actionStatus,
      make("p", { className: "muted", text: "Receive only: PipBoy-Cache never makes the PortaPack transmit." })
    ]);
    ui.sections = [
      make("section", { className: "card" }, [
        make("h2", { text: "Settings" }),
        make("p", { className: "muted", text: "Keep the PortaPack in normal mode (not HackRF mode) and plug it into this server by USB. Leave the USB port on \"auto\" unless you have more than one USB serial device." }),
        ui.settingsForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "SD card" }),
        make("div", { className: "actions", role: "group", "aria-label": "Folders" },
          QUICK_FOLDERS.map(name => button(name, () => openFolder("/" + name)))),
        ui.crumbs,
        make("div", { className: "actions" }, [ui.up, ui.refresh]),
        ui.filesStatus,
        table(["Name", "Size", "Action"], ui.filesBody)
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Transfer" }),
        ui.jobSummary,
        ui.progress,
        ui.jobBytes,
        ui.jobState,
        ui.jobError,
        make("div", { className: "actions" }, [ui.cancel]),
        ui.jobStatus
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Copies on PipBoy-Cache" }),
        make("p", { className: "muted", text: "Files copied from the SD card and checked with CRC32. Deleting a copy only removes PipBoy-Cache's copy, never the file on the PortaPack." }),
        table(["File", "Size", "Copied", "Actions"], ui.copiesBody),
        ui.copiesStatus
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Frequency lists" }),
        make("p", { className: "muted", text: "Lists in the FREQMAN folder on the SD card. Uploading saves the text as FREQMAN/<name>.TXT." }),
        ui.freqList,
        ui.freqForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "GPS" }),
        make("p", { className: "muted", text: "Give the PortaPack a position, from the mesh radio or typed in." }),
        make("div", { className: "actions" }, [ui.gpsMesh]),
        ui.gpsForm,
        ui.gpsStatus
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Aircraft" }),
        make("label", { className: "sp-check" }, [ui.aircraftImport, document.createTextNode("Import aircraft from the ADS-B log")]),
        make("p", { className: "muted", text: "Run the ADS-B app on the PortaPack; PipBoy-Cache reads /LOGS/ADSB.TXT every few seconds." }),
        make("dl", {}, [
          make("dt", { text: "Aircraft (last 5 minutes)" }), ui.aircraftCount,
          make("dt", { text: "Last import" }), ui.aircraftLast,
          make("dt", { text: "Lines imported" }), ui.aircraftLines,
          make("dt", { text: "Import error" }), ui.aircraftError
        ]),
        make("div", { className: "actions" }, [ui.aircraftImportNow, make("a", { className: "button", href: "/maps/", text: "View on map" })]),
        ui.aircraftStatus
      ])
    ];
    root.replaceChildren(
      make("section", { className: "card" }, [make("h2", { text: "PortaPack" }), ui.notice, ui.pageError, ui.statusBlock]),
      ...ui.sections
    );

    ui.settingsForm.addEventListener("submit", saveSettings);
    ui.freqForm.addEventListener("submit", uploadFreq);
    ui.gpsForm.addEventListener("submit", sendManualPosition);
    ui.aircraftImport.addEventListener("change", saveAircraftImport);
    document.addEventListener("visibilitychange", () => {
      if (!active) return;
      if (document.hidden) clearTimeout(pollTimer);
      else poll();
    });
    renderCrumbs();
    renderOffline();
    renderJob();
    renderCopies([]);
  }

  async function request(path, body) {
    let response;
    try {
      response = await fetch(path, {
        credentials: "same-origin", cache: "no-store",
        ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(20000)
      });
    } catch {
      throw new Error("Could not reach PipBoy-Cache. Check the connection and try again.");
    }
    let data = {};
    try { data = (await response.json()) || {}; } catch { data = {}; }
    if (!response.ok) {
      const access = response.status === 401 || (response.status === 403 && (!!data.admin_password_required || data.error === "admin_password_required"));
      if (response.status === 401) showNotice("Sign in to Settings to use the PortaPack.");
      else if (access) showNotice("Set an admin password under System > Admin Access first.");
      const fallback = response.status === 502 || response.status === 503 ? "The PortaPack service is not responding." : "The request could not be completed.";
      const error = new Error(typeof data.error === "string" && data.error ? data.error : fallback);
      error.status = response.status;
      error.access = access;
      throw error;
    }
    return data;
  }
  function showNotice(text) {
    ui.notice.textContent = text;
    ui.notice.hidden = false;
    ui.pageError.hidden = true;
    ui.statusBlock.hidden = true;
    ui.sections.forEach(section => { section.hidden = true; });
    resetLoaded();
  }
  function hideNotice() {
    ui.notice.hidden = true;
    ui.statusBlock.hidden = false;
    ui.sections.forEach(section => { section.hidden = false; });
  }
  function setPageError(text) {
    ui.pageError.textContent = text;
    ui.pageError.hidden = !text;
  }
  function resetLoaded() {
    settingsLoaded = false;
    copiesLoaded = false;
    freqLoaded = false;
    filesLoaded = false;
    lastConnected = null;
    lastStatus = 0;
  }

  function known(value) { return value !== null && value !== undefined && value !== ""; }
  function formatSize(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "—";
    if (bytes < 1024) return bytes + (bytes === 1 ? " byte" : " bytes");
    const units = ["KB", "MB", "GB", "TB"];
    let value = bytes / 1024;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++; }
    return value.toLocaleString("en-US", { maximumFractionDigits: value < 10 ? 1 : 0 }) + " " + units[unit];
  }
  function formatAgo(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "Never";
    const seconds = Math.max(0, Math.round(Date.now() / 1000 - value));
    if (seconds < 60) return seconds + (seconds === 1 ? " second ago" : " seconds ago");
    if (seconds < 3600) return Math.floor(seconds / 60) + " min ago";
    if (seconds < 86400) return Math.floor(seconds / 3600) + " hr ago";
    return formatTime(value);
  }
  function formatTime(value) {
    if (typeof value !== "number") return known(value) ? String(value) : "—";
    const date = new Date(value * 1000);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  }
  function parseClock(text) {
    const match = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/.exec(String(text || ""));
    if (!match) return null;
    const [, y, mo, d, h, mi, s] = match.map(Number);
    return new Date(y, mo - 1, d, h, mi, s).getTime();
  }
  function clockText() {
    if (!status?.device_time) return status?.server_time ? "Unknown (server: " + status.server_time + ")" : "Unknown";
    let text = status.device_time;
    if (status.server_time) {
      text += " (server: " + status.server_time;
      const device = parseClock(status.device_time);
      const server = parseClock(status.server_time);
      if (device !== null && server !== null) {
        const seconds = Math.round(Math.abs(device - server) / 1000);
        if (seconds <= 2) text += ", in sync";
        else if (seconds < 120) text += ", " + seconds + " seconds " + (device < server ? "behind" : "ahead");
        else if (seconds < 7200) text += ", " + Math.round(seconds / 60) + " minutes " + (device < server ? "behind" : "ahead");
        else text += ", " + Math.round(seconds / 3600) + " hours " + (device < server ? "behind" : "ahead");
      }
      text += ")";
    }
    return text;
  }
  function parentPath(path) {
    return path.replace(/\/[^/]*$/, "") || "/";
  }
  function childPath(name) {
    return (currentPath === "/" ? "" : currentPath) + "/" + name;
  }
  function jobRunning() { return job?.state === "running"; }
  function connected() { return !!status?.connected; }

  async function run(control, out, working, task) {
    if (busy.has(control)) return;
    busy.add(control);
    control.disabled = true;
    out.textContent = working;
    try {
      out.textContent = (await task()) || "";
    } catch (error) {
      out.textContent = error.access ? "" : error.message;
    } finally {
      busy.delete(control);
      control.disabled = false;
      updateControls();
    }
  }
  function updateControls() {
    if (!built) return;
    const online = connected();
    [ui.setClock, ui.screenshot, ui.gpsMesh, ui.gpsSend, ui.freqUpload, ui.aircraftImportNow].forEach(control => {
      control.disabled = !online || busy.has(control);
    });
    ui.save.disabled = !settingsLoaded || busy.has(ui.save);
    ui.aircraftImport.disabled = !settingsLoaded || busy.has(ui.aircraftImport);
    ui.cancel.hidden = !jobRunning();
    ui.cancel.disabled = busy.has(ui.cancel);
    ui.up.disabled = currentPath === "/";
    const blocked = !online || jobRunning() || !!status?.busy;
    ui.filesBody.querySelectorAll("button[data-copy]").forEach(control => {
      control.disabled = blocked || busy.has(control);
      control.title = blocked && online ? "Wait for the current transfer to finish." : "";
    });
  }

  function renderStatus() {
    let text = "Not connected";
    let hint = "";
    if (status && !status.enabled) {
      text = "Off";
      hint = "Turn on \"Use the PortaPack\" under Settings below to connect.";
    } else if (status?.connected) {
      text = "Connected on " + (status.device || status.serial_port || "USB");
    } else if (status) {
      hint = "Keep the PortaPack in normal mode (not HackRF mode) and plug it into this server by USB.";
    }
    ui.connection.textContent = text;
    ui.connectionHint.textContent = hint;
    ui.connectionHint.hidden = !hint;
    ui.simulate.hidden = !status?.simulate;
    ui.firmware.textContent = status?.firmware_version || "Unknown";
    ui.uptime.textContent = status?.uptime || "Unknown";
    ui.clock.textContent = clockText();
    ui.lastError.textContent = status?.last_error || "None";
    updateControls();
  }
  function renderOffline() {
    ui.filesBody.replaceChildren(emptyRow("Connect the PortaPack to browse its SD card.", 3));
    ui.freqList.replaceChildren(make("li", { className: "muted", text: "Connect the PortaPack to see its frequency lists." }));
    updateControls();
  }
  function emptyRow(text, span) {
    const td = make("td", { className: "muted", text });
    td.colSpan = span;
    return make("tr", {}, [td]);
  }

  function renderCrumbs() {
    const parts = currentPath.split("/").filter(Boolean);
    const crumbs = [["SD card", "/"]];
    parts.forEach((part, index) => crumbs.push([part, "/" + parts.slice(0, index + 1).join("/")]));
    ui.crumbs.replaceChildren();
    crumbs.forEach(([label, path], index) => {
      if (index) ui.crumbs.append(make("span", { className: "muted", "aria-hidden": "true", text: "/" }));
      const last = index === crumbs.length - 1;
      const crumb = button(label, last ? null : () => openFolder(path), "sp-link");
      if (last) crumb.setAttribute("aria-current", "location");
      ui.crumbs.append(crumb);
    });
    updateControls();
  }
  function openFolder(path) {
    loadFiles(path);
  }
  async function loadFiles(path) {
    const seq = ++filesSeq;
    filesLoaded = true;
    currentPath = path;
    renderCrumbs();
    ui.filesStatus.textContent = "Loading " + path + "…";
    try {
      const data = await request("/api/sigint/files?path=" + encodeURIComponent(path));
      if (seq !== filesSeq) return;
      if (typeof data.path === "string" && data.path.startsWith("/")) {
        currentPath = data.path;
        renderCrumbs();
      }
      renderFiles(Array.isArray(data.entries) ? data.entries : []);
      ui.filesStatus.textContent = "";
    } catch (error) {
      if (seq !== filesSeq) return;
      ui.filesBody.replaceChildren(emptyRow("This folder could not be read.", 3));
      ui.filesStatus.textContent = error.access ? "" : error.message;
    }
  }
  function renderFiles(entries) {
    const sorted = [...entries].sort((a, b) => (a.type === "dir" ? 0 : 1) - (b.type === "dir" ? 0 : 1) ||
      String(a.name).localeCompare(String(b.name), "en-US", { sensitivity: "base" }));
    ui.filesBody.replaceChildren();
    sorted.forEach(entry => {
      const name = String(entry.name || "").replace(/\/$/, "");
      if (!name) return;
      const path = childPath(name);
      const row = make("tr");
      if (entry.type === "dir") {
        row.append(
          make("td", {}, [button(name + "/", () => openFolder(path), "sp-link")]),
          make("td", { className: "muted", text: "Folder" }),
          make("td")
        );
      } else {
        const copy = button("Copy to PipBoy-Cache", () => copyFile(path, copy));
        copy.dataset.copy = "1";
        copy.setAttribute("aria-label", "Copy " + name + " to PipBoy-Cache");
        row.append(
          make("td", { text: name }),
          make("td", { className: "sp-nowrap", text: formatSize(entry.size) }),
          make("td", { className: "sp-nowrap" }, [copy])
        );
      }
      ui.filesBody.append(row);
    });
    if (!ui.filesBody.childElementCount) ui.filesBody.append(emptyRow("This folder is empty.", 3));
    updateControls();
  }
  function copyFile(path, control) {
    run(control, ui.filesStatus, "Starting the copy of " + path + "…", async () => {
      const data = await request("/api/sigint/copy", { path });
      if (data.job) job = data.job;
      renderJob();
      schedule();
      return "Copying " + path + " into PipBoy-Cache. Progress is shown under Transfer.";
    });
  }

  function renderJob() {
    const running = jobRunning();
    if (!job) {
      ui.jobSummary.textContent = "No copies or uploads yet.";
      [ui.progress, ui.jobBytes, ui.jobState, ui.jobError].forEach(node => { node.hidden = true; });
      updateControls();
      return;
    }
    const kind = job.kind === "upload" ? "Upload of " : "Copy of ";
    ui.jobSummary.textContent = kind + (job.path || "a file");
    const done = Number(job.bytes_done) || 0;
    const total = Number(job.bytes_total) || 0;
    const percent = total > 0 ? Math.min(100, Math.floor(done * 100 / total)) : (job.state === "done" ? 100 : 0);
    ui.progress.value = percent;
    ui.progress.hidden = false;
    ui.jobBytes.textContent = percent + "% · " + formatSize(done) + (total > 0 ? " of " + formatSize(total) : "");
    ui.jobBytes.hidden = false;
    let state = JOB_STATES[job.state] || String(job.state || "Unknown");
    if (job.state === "done" && job.kind !== "upload") state = "Done. The copy matches the file on the SD card (CRC32).";
    if (!running && job.finished) state += " · " + formatTime(job.finished);
    ui.jobState.textContent = "State: " + state;
    ui.jobState.hidden = false;
    ui.jobError.textContent = job.error || "";
    ui.jobError.hidden = !job.error;
    updateControls();
  }
  async function loadJob() {
    const before = job;
    const data = await request("/api/sigint/job");
    job = data.job || null;
    renderJob();
    const finished = before?.state === "running" && (!job || job.id !== before.id || job.state !== "running");
    if (finished) {
      loadCopies();
      if (before.kind === "upload" && connected()) loadFreqman();
    }
  }
  function cancelJob() {
    run(ui.cancel, ui.jobStatus, "Canceling…", async () => {
      const data = await request("/api/sigint/job/cancel", {});
      if (data.job) job = data.job;
      renderJob();
      schedule();
      return "";
    });
  }

  async function loadCopies() {
    copiesLoaded = true;
    try {
      const data = await request("/api/sigint/copies");
      renderCopies(Array.isArray(data.copies) ? data.copies : []);
      ui.copiesStatus.textContent = "";
    } catch (error) {
      copiesLoaded = false;
      ui.copiesStatus.textContent = error.access ? "" : error.message;
    }
  }
  function renderCopies(copies) {
    ui.copiesBody.replaceChildren();
    copies.forEach(copy => {
      const path = String(copy.path || "");
      if (!path) return;
      const download = make("a", { className: "button", href: "/api/sigint/copies/download?path=" + encodeURIComponent(path), download: "", text: "Download" });
      download.setAttribute("aria-label", "Download " + path);
      const remove = button("Delete copy", () => deleteCopy(path, remove));
      remove.setAttribute("aria-label", "Delete PipBoy-Cache's copy of " + path);
      ui.copiesBody.append(make("tr", {}, [
        make("td", { text: path }),
        make("td", { className: "sp-nowrap", text: formatSize(copy.size) }),
        make("td", { text: formatTime(copy.time) }),
        make("td", { className: "sp-nowrap" }, [download, remove])
      ]));
    });
    if (!ui.copiesBody.childElementCount) ui.copiesBody.append(emptyRow("No copies yet. Use \"Copy to PipBoy-Cache\" on a file in the SD card list.", 4));
  }
  function deleteCopy(path, control) {
    if (!window.confirm("Delete PipBoy-Cache's copy of " + path + "?\n\nThis only deletes the copy on PipBoy-Cache. The file on the PortaPack's SD card is not touched.")) return;
    run(control, ui.copiesStatus, "Deleting the copy…", async () => {
      const data = await request("/api/sigint/copies/delete", { path });
      renderCopies(Array.isArray(data.copies) ? data.copies : []);
      return "Deleted PipBoy-Cache's copy of " + path + ". The file on the PortaPack is unchanged.";
    });
  }

  async function loadSettings() {
    settingsLoaded = false;
    try {
      fillSettings(await request("/api/sigint/settings"));
      settingsLoaded = true;
      ui.settingsStatus.textContent = "";
    } catch (error) {
      ui.settingsStatus.textContent = error.access ? "" : error.message;
    }
    updateControls();
  }
  function fillSettings(settings) {
    ui.enabled.checked = !!settings.enabled;
    ui.serial.value = settings.serial_port || "auto";
    ui.aircraftImport.checked = !!settings.aircraft_import;
  }
  function saveSettings(event) {
    event.preventDefault();
    if (ui.save.disabled) return;
    run(ui.save, ui.settingsStatus, "Saving…", async () => {
      fillSettings(await request("/api/sigint/settings", {
        enabled: ui.enabled.checked,
        serial_port: ui.serial.value.trim() || "auto"
      }));
      lastStatus = 0;
      lastConnected = null;
      setTimeout(poll, 0);
      return ui.enabled.checked ? "Settings saved. The service is reconnecting to the PortaPack." : "Settings saved. The PortaPack is turned off.";
    });
  }

  function renderAircraftImport(info) {
    ui.aircraftLast.textContent = formatAgo(info?.last_import);
    ui.aircraftLines.textContent = Number(info?.lines_imported || 0).toLocaleString("en-US");
    ui.aircraftError.textContent = info?.error || "None";
  }
  async function loadAircraft() {
    try {
      const data = await request("/api/sigint/aircraft");
      const list = Array.isArray(data.aircraft) ? data.aircraft : [];
      const placed = list.filter(plane => typeof plane.lat === "number" && typeof plane.lon === "number").length;
      ui.aircraftCount.textContent = list.length.toLocaleString("en-US") + " (" + placed.toLocaleString("en-US") + " with a position)";
      renderAircraftImport(data.import);
      if (aircraftLoadError && ui.aircraftStatus.textContent === aircraftLoadError) ui.aircraftStatus.textContent = "";
      aircraftLoadError = "";
    } catch (error) {
      if (!error.access && !busy.has(ui.aircraftImportNow) && !busy.has(ui.aircraftImport)) ui.aircraftStatus.textContent = aircraftLoadError = error.message;
    }
  }
  function saveAircraftImport() {
    const wanted = ui.aircraftImport.checked;
    run(ui.aircraftImport, ui.aircraftStatus, "Saving…", async () => {
      try {
        const settings = await request("/api/sigint/settings", { aircraft_import: wanted });
        ui.aircraftImport.checked = !!settings.aircraft_import;
      } catch (error) {
        ui.aircraftImport.checked = !wanted;
        throw error;
      }
      loadAircraft();
      return wanted ? "Aircraft import is on." : "Aircraft import is off.";
    });
  }
  function importAircraft() {
    run(ui.aircraftImportNow, ui.aircraftStatus, "Reading the ADS-B log…", async () => {
      renderAircraftImport(await request("/api/sigint/aircraft/import", {}));
      await loadAircraft();
      return "Checked the ADS-B log.";
    });
  }

  function setClock() {
    run(ui.setClock, ui.actionStatus, "Setting the PortaPack clock…", async () => {
      status = await request("/api/sigint/clock/sync", {});
      lastStatus = Date.now();
      renderStatus();
      return "The PortaPack clock is set to this server's time.";
    });
  }
  function takeScreenshot() {
    run(ui.screenshot, ui.actionStatus, "Taking a screenshot…", async () => {
      const data = await request("/api/sigint/screenshot", {});
      if (currentPath === "/SCREENSHOTS") loadFiles(currentPath);
      return data.path ? "Screenshot saved on the SD card as " + data.path + "." : "Screenshot taken.";
    });
  }

  async function loadFreqman() {
    freqLoaded = true;
    try {
      const data = await request("/api/sigint/freqman");
      renderFreq(Array.isArray(data.files) ? data.files : []);
    } catch (error) {
      freqLoaded = false;
      ui.freqList.replaceChildren(make("li", { className: "sp-error", text: error.access ? "" : error.message }));
    }
  }
  function renderFreq(files) {
    freqFiles = files;
    ui.freqList.replaceChildren(...files.map(file => make("li", { text: String(file.name || "") + " · " + formatSize(file.size) })));
    if (!files.length) ui.freqList.append(make("li", { className: "muted", text: "No frequency lists in FREQMAN yet." }));
  }
  function uploadFreq(event) {
    event.preventDefault();
    const name = ui.freqName.value.trim();
    const text = ui.freqText.value;
    if (!FREQ_NAME.test(name)) {
      ui.freqStatus.textContent = "Use 1 to 32 letters, digits, _ or - for the list name.";
      return;
    }
    if (!text.trim()) {
      ui.freqStatus.textContent = "Enter the frequency list text.";
      return;
    }
    if (new TextEncoder().encode(text).length > FREQ_MAX_BYTES) {
      ui.freqStatus.textContent = "The list is larger than 64 KB. Split it into smaller lists.";
      return;
    }
    const exists = freqFiles.some(file => String(file.name || "").replace(/\.txt$/i, "").toLowerCase() === name.toLowerCase());
    if (exists && !window.confirm("Replace the frequency list " + name + ".TXT on the PortaPack with this text?")) return;
    run(ui.freqUpload, ui.freqStatus, "Uploading " + name + ".TXT…", async () => {
      const data = await request("/api/sigint/freqman", { name, text });
      renderFreq(Array.isArray(data.files) ? data.files : []);
      return "Uploaded FREQMAN/" + name + ".TXT to the PortaPack.";
    });
  }

  function sentText(sent) {
    if (!sent) return "Position sent to the PortaPack.";
    const number = (value) => Number(value).toLocaleString("en-US", { maximumFractionDigits: 6 });
    return "Sent to the PortaPack: latitude " + number(sent.lat) + ", longitude " + number(sent.lon) +
      (known(sent.alt) ? ", altitude " + number(sent.alt) + " m" : "") + ".";
  }
  function sendMeshPosition() {
    run(ui.gpsMesh, ui.gpsStatus, "Sending the mesh radio position…", async () =>
      sentText((await request("/api/sigint/gps", { source: "mesh" })).sent));
  }
  function sendManualPosition(event) {
    event.preventDefault();
    const lat = Number(ui.lat.value);
    const lon = Number(ui.lon.value);
    if (ui.lat.value.trim() === "" || !Number.isFinite(lat) || lat < -90 || lat > 90) {
      ui.gpsStatus.textContent = "Enter a latitude from -90 to 90.";
      return;
    }
    if (ui.lon.value.trim() === "" || !Number.isFinite(lon) || lon < -180 || lon > 180) {
      ui.gpsStatus.textContent = "Enter a longitude from -180 to 180.";
      return;
    }
    const body = { source: "manual", lat, lon };
    if (ui.alt.value.trim() !== "") {
      const alt = Number(ui.alt.value);
      if (!Number.isFinite(alt)) {
        ui.gpsStatus.textContent = "Enter the altitude as a number of meters, or leave it empty.";
        return;
      }
      body.alt = alt;
    }
    run(ui.gpsSend, ui.gpsStatus, "Sending the position…", async () =>
      sentText((await request("/api/sigint/gps", body)).sent));
  }

  function loadMissing() {
    if (!settingsLoaded) loadSettings();
    if (!copiesLoaded) loadCopies();
    const online = connected();
    if (online !== lastConnected) {
      lastConnected = online;
      filesLoaded = false;
      freqLoaded = false;
      if (!online) renderOffline();
    }
    if (online) {
      if (!filesLoaded) loadFiles(currentPath);
      if (!freqLoaded) loadFreqman();
    }
  }
  function schedule() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (active && !document.hidden) pollTimer = setTimeout(poll, jobRunning() ? JOB_POLL_MS : POLL_MS);
  }
  async function poll() {
    if (polling || !active) return;
    polling = true;
    clearTimeout(pollTimer);
    try {
      if (!jobRunning() || Date.now() - lastStatus >= POLL_MS) {
        try {
          status = await request("/api/sigint/status");
        } catch (error) {
          status = null;
          renderStatus();
          throw error;
        }
        lastStatus = Date.now();
        hideNotice();
        renderStatus();
        loadMissing();
        loadAircraft();
      }
      await loadJob();
      setPageError("");
    } catch (error) {
      if (!error.access) setPageError(error.message);
    } finally {
      polling = false;
      schedule();
    }
  }

  function show(view, root, params) {
    if (view !== "portapack") return;
    const mount = root || document.getElementById("sigint-portapack-root");
    if (!mount) return;
    if (!built) {
      build(mount);
      built = true;
    }
    const wanted = String(params?.get?.("path") || "");
    if (wanted.startsWith("/") && wanted.length <= 200 && !wanted.split("/").includes("..") && !/[\u0000-\u001f\u007f]/.test(wanted)) {
      currentPath = wanted.replace(/\/+$/, "") || "/";
      filesLoaded = false;
      renderCrumbs();
    }
    active = true;
    lastStatus = 0;
    poll();
  }
  function hide() {
    active = false;
    clearTimeout(pollTimer);
    pollTimer = null;
    if (!built) return;
    // Everything is read again on the next show, so a later sign-in sees current values.
    resetLoaded();
    updateControls();
  }

  window.PipBoySigint = window.PipBoySigint || {};
  window.PipBoySigint.portapack = { show, hide };
})();
