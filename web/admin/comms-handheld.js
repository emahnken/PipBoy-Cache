// PrepperCache
// Copyright (c) 2026 Aaron Morris / A2ThreeD.
// Settings > Comms > Handheld: read the channels from a Baofeng UV-82 and keep the raw memory as a backup.
// Reading only: this page never writes to the radio.
(() => {
  const POLL_MS = 1000;
  const STATUS_MS = 5000;
  const DEFAULT_RADIO = "Baofeng UV-82";
  const SERVICE_DOWN = "The handheld radio service is not running. Check the pipboy-handheld service.";
  const STEPS = [
    "Turn the radio off.",
    "Plug the programming cable into the radio and into PipBoy-Cache.",
    "Turn the radio on and turn the volume up.",
    "Select Read from radio."
  ];
  const STYLE = `
    #comms-handheld-root [hidden] { display: none !important; }
    #comms-handheld-root h3 { margin: 16px 0 4px; }
    #comms-handheld-root p, #comms-handheld-root li { overflow-wrap: anywhere; }
    #comms-handheld-root .hh-error { color: var(--status-error, #b02020); }
    #comms-handheld-root .hh-notice { margin: 12px 0 0; padding: 12px 14px; border: 1px solid var(--status-warning, #916000); }
    #comms-handheld-root .hh-form label { display: block; margin-top: 12px; }
    #comms-handheld-root .hh-form input { display: block; width: 100%; max-width: 420px; margin: 6px 0 12px; box-sizing: border-box; }
    #comms-handheld-root .hh-devices { list-style: none; margin: 8px 0; padding: 0; }
    #comms-handheld-root .hh-devices li { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; padding: 8px 0; border-bottom: 1px solid var(--border); }
    #comms-handheld-root .hh-device-text { flex: 1 1 220px; min-width: 0; overflow-wrap: anywhere; }
    #comms-handheld-root .hh-device-text .muted, #comms-handheld-root .hh-device-text .hh-error { display: block; margin-top: 2px; }
    #comms-handheld-root .hh-selected { font-weight: bold; }
    #comms-handheld-root .hh-steps { margin: 8px 0; padding-left: 24px; }
    #comms-handheld-root progress { display: block; width: 100%; max-width: 420px; margin: 12px 0 4px; }
    #comms-handheld-root .hh-table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    #comms-handheld-root table { width: 100%; border-collapse: collapse; }
    #comms-handheld-root .hh-backups { min-width: 560px; }
    #comms-handheld-root .hh-channels { min-width: 760px; }
    #comms-handheld-root th, #comms-handheld-root td { padding: 8px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--border); }
    #comms-handheld-root td { overflow-wrap: break-word; }
    #comms-handheld-root .hh-table-wrap td { white-space: nowrap; }
    #comms-handheld-root td.hh-nowrap { white-space: nowrap; }
    #comms-handheld-root td .button { margin: 0 6px 6px 0; }
    #comms-handheld-root td .muted { display: block; margin-top: 4px; }
    #comms-handheld-root .hh-settings-group { margin: 16px 0 4px; font-size: 1rem; }
    #comms-handheld-root table.hh-settings { table-layout: fixed; }
    #comms-handheld-root .hh-settings th:first-child { width: 45%; }
    #comms-handheld-root .hh-settings th, #comms-handheld-root .hh-settings td { white-space: normal; overflow-wrap: anywhere; }
  `;

  let built = false;
  let active = false;
  let ui = {};
  let status = null;
  let backups = [];
  let pollTimer = null;
  let statusTimer = null;
  let statusSeq = 0;
  let saving = false;
  let portEdited = false;
  let devicesKey = "";
  let polling = false;
  let starting = false;
  let watchJobId = "";
  let backupsSeq = 0;
  let channelsSeq = 0;
  let shownBackupId = "";
  let settingsSeq = 0;
  let settingsBackupId = "";

  function make(tag, props, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (key === "text") node.textContent = value;
      else if (key === "className") node.className = value;
      else if (key === "hidden" || key === "disabled") node[key] = !!value;
      else if (key === "value") node.value = value;
      else node.setAttribute(key, value);
    }
    for (const child of children || []) node.append(child);
    return node;
  }
  function cell(row, text, className) {
    const td = make("td", { text: text === undefined || text === null || text === "" ? "—" : String(text) });
    if (className) td.className = className;
    row.append(td);
    return td;
  }
  function plural(count, one, many) {
    return count.toLocaleString("en-US") + " " + (count === 1 ? one : many);
  }

  function mhz(value) {
    const number = Number(value);
    if (value === null || value === undefined || value === "" || !Number.isFinite(number)) return "";
    return number.toLocaleString("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 6, useGrouping: false });
  }
  function transmitText(channel) {
    if (channel.duplex === "off") return "Receive only";
    if (channel.duplex === "split") return "Split " + mhz(channel.tx_mhz);
    if (channel.duplex === "+" || channel.duplex === "-") return channel.duplex + mhz(channel.offset_mhz);
    return "Same as receive";
  }
  function dtcsText(code, polarity) {
    return String(code).padStart(3, "0") + " " + (polarity || "N");
  }
  function toneSide(kind, tone, code, polarity) {
    if (kind === "Tone") return typeof tone === "number" ? tone.toFixed(1) : "";
    if (kind === "DTCS") return code === null || code === undefined ? "" : dtcsText(code, polarity);
    return "off";
  }
  function toneText(channel) {
    const polarity = String(channel.dtcs_polarity || "NN");
    const rtone = typeof channel.rtone === "number" ? channel.rtone.toFixed(1) : "";
    const ctone = typeof channel.ctone === "number" ? channel.ctone.toFixed(1) : "";
    if (channel.tone_mode === "Tone") return "Tone " + rtone;
    if (channel.tone_mode === "TSQL") return "TSQL " + ctone;
    if (channel.tone_mode === "DTCS") return "DTCS " + dtcsText(channel.dtcs, polarity);
    if (channel.tone_mode === "Cross") {
      const mode = String(channel.cross_mode || "->");
      const [tx, rx] = mode.split("->");
      return "Cross " + mode + " (transmit " + toneSide(tx, channel.rtone, channel.dtcs, polarity[0]) +
        ", receive " + toneSide(rx, channel.ctone, channel.rx_dtcs, polarity[1]) + ")";
    }
    return "None";
  }
  function powerText(channel) {
    const power = channel.power || "Unknown";
    return typeof channel.watts === "number" ? power + " (" + channel.watts.toFixed(1) + " W)" : power;
  }
  function dateText(value) {
    const date = new Date(String(value || ""));
    return Number.isNaN(date.getTime()) ? String(value || "") : date.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
  }
  function radioLabel() {
    const radios = Array.isArray(status?.radios) ? status.radios : [];
    return (radios.find(radio => radio && radio.id === status?.radio) || {}).label || DEFAULT_RADIO;
  }

  function build(root) {
    if (!document.getElementById("comms-handheld-style")) {
      document.head.append(make("style", { id: "comms-handheld-style", text: STYLE }));
    }
    ui = {
      notice: make("p", { className: "hh-notice", role: "alert", hidden: true }),
      pageError: make("p", { className: "hh-error", role: "alert", hidden: true }),
      radio: make("p", { text: "Radio: " + DEFAULT_RADIO }),
      device: make("p", { "aria-live": "polite", text: "Looking for the programming cable…" }),
      devices: make("ul", { className: "hh-devices", "aria-label": "USB serial devices" }),
      autoList: make("ul", { className: "hh-devices" }),
      devicesStatus: make("p", { className: "status", role: "status" }),
      simulated: make("p", { className: "hh-notice", hidden: true, text: "Simulated radio: this server is running in simulate mode, so downloads come from a built-in test radio, not a real cable." }),
      port: make("input", { id: "comms-handheld-port", type: "text", maxlength: "200", autocomplete: "off", spellcheck: "false", placeholder: "auto" }),
      portSave: make("button", { className: "button", type: "submit", text: "Save" }),
      portStatus: make("p", { className: "status", role: "status" }),
      readButton: make("button", { className: "button", type: "button", text: "Read from radio" }),
      progress: document.createElement("progress"),
      jobMessage: make("p", { "aria-live": "polite" }),
      jobError: make("p", { className: "hh-error", role: "alert", hidden: true }),
      backupsBody: make("tbody"),
      backupsStatus: make("p", { className: "status", role: "status" }),
      channelsCard: make("section", { className: "card", hidden: true }),
      channelsTitle: make("h2", { text: "Channels" }),
      channelsSummary: make("p", { "aria-live": "polite" }),
      warning: make("p", { className: "hh-notice", role: "alert", hidden: true }),
      unreadable: make("p", { className: "hh-error", hidden: true }),
      channelsBody: make("tbody"),
      channelsStatus: make("p", { className: "status", role: "status" }),
      settingsCard: make("section", { className: "card", hidden: true }),
      settingsSummary: make("p", { "aria-live": "polite" }),
      settingsNote: make("p", { className: "hh-notice", hidden: true }),
      settingsGroups: make("div"),
      settingsStatus: make("p", { className: "status", role: "status" })
    };
    ui.progress.max = 98;
    ui.progress.value = 0;
    ui.progress.hidden = true;
    ui.progress.setAttribute("aria-label", "Download progress");
    ui.portForm = make("form", { className: "hh-form" }, [
      make("label", { for: "comms-handheld-port", text: "Port" }),
      ui.port,
      make("p", { className: "muted", text: "Enter auto to find the programming cable by itself, or a path under /dev/, for example /dev/serial/by-id/usb-Prolific_..." }),
      make("div", { className: "actions" }, [ui.portSave]),
      ui.portStatus
    ]);
    ui.channelsCard.append(
      ui.channelsTitle,
      ui.channelsSummary,
      ui.warning,
      ui.unreadable,
      make("div", { className: "hh-table-wrap" }, [
        make("table", { className: "hh-channels" }, [
          make("thead", {}, [make("tr", {}, ["Location", "Name", "Receive", "Transmit", "Tone", "Power", "Mode", "Scan"].map(text => make("th", { scope: "col", text })))]),
          ui.channelsBody
        ])
      ]),
      ui.channelsStatus
    );
    ui.settingsCard.append(
      make("h2", { text: "Radio settings" }),
      make("p", { text: "Read only. Compare these with the radio's menu; changing settings comes later." }),
      ui.settingsSummary,
      ui.settingsNote,
      ui.settingsGroups,
      ui.settingsStatus
    );
    ui.sections = [
      make("section", { className: "card" }, [
        make("h2", { text: "Programming cable" }),
        ui.radio,
        ui.device,
        ui.simulated,
        make("h3", { text: "USB serial devices" }),
        ui.devices,
        ui.autoList,
        ui.devicesStatus,
        make("h3", { text: "Enter a port by hand" }),
        ui.portForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Read from radio" }),
        make("ol", { className: "hh-steps" }, STEPS.map(text => make("li", { text }))),
        make("div", { className: "actions" }, [ui.readButton]),
        ui.progress,
        ui.jobMessage,
        ui.jobError
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Backups" }),
        make("div", { className: "hh-table-wrap" }, [
          make("table", { className: "hh-backups" }, [
            make("thead", {}, [make("tr", {}, ["Date", "Firmware", "Channels", ""].map(text => make("th", { scope: "col", text })))]),
            ui.backupsBody
          ])
        ]),
        ui.backupsStatus
      ]),
      ui.channelsCard,
      ui.settingsCard
    ];
    root.replaceChildren(
      make("section", { className: "card" }, [
        make("h2", { text: "Handheld radio" }),
        ui.notice,
        ui.pageError,
        make("p", { text: "Read the channels stored in your handheld radio and keep a backup on PipBoy-Cache. Reading never changes the radio and never makes it transmit." })
      ]),
      ...ui.sections
    );

    ui.portForm.addEventListener("submit", savePort);
    ui.port.addEventListener("input", () => { portEdited = true; });
    ui.readButton.addEventListener("click", startDownload);
    renderBackups();
  }

  async function request(path, body, options) {
    let response;
    try {
      response = await fetch(path, {
        credentials: "same-origin", cache: "no-store",
        ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(options?.timeout || 15000)
      });
    } catch {
      throw new Error("Could not reach the device. Check the connection and try again.");
    }
    let data = {};
    try { data = (await response.json()) || {}; } catch { data = {}; }
    if (!response.ok) {
      const access = response.status === 401 || (response.status === 403 && !!data.admin_password_required);
      if (response.status === 401) showNotice("Sign in to Settings to use the handheld radio.");
      else if (access) showNotice("Set an admin password under System > Admin Access first.");
      const error = new Error(data.error || (response.status === 502 || response.status === 503 ? SERVICE_DOWN : "The request could not be completed."));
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
    ui.sections.forEach(section => { section.hidden = true; });
  }
  function hideNotice() {
    ui.notice.hidden = true;
    ui.sections.forEach(section => {
      section.hidden = (section === ui.channelsCard && !shownBackupId) || (section === ui.settingsCard && !settingsBackupId);
    });
  }
  function setPageError(text) {
    ui.pageError.textContent = text;
    ui.pageError.hidden = !text;
  }

  async function loadAll() {
    const sequence = ++statusSeq;
    try {
      const data = await request("/api/handheld/status");
      if (!active || sequence !== statusSeq) return;
      hideNotice();
      setPageError("");
      renderStatus(data, true);
      await loadBackups();
    } catch (error) {
      if (!active || sequence !== statusSeq || error.access) return;
      setPageError(error.message);
      scheduleRefresh();
    }
  }

  // Cable: refresh the status every few seconds while the tab is shown and no job runs,
  // so plugging and unplugging show up by themselves.

  function scheduleRefresh() {
    stopRefresh();
    if (active && !jobRunning(status?.job)) statusTimer = setTimeout(refreshStatus, STATUS_MS);
  }
  function stopRefresh() {
    clearTimeout(statusTimer);
    statusTimer = null;
  }
  async function refreshStatus() {
    statusTimer = null;
    if (!active || jobRunning(status?.job)) return;
    const sequence = ++statusSeq;
    try {
      const data = await request("/api/handheld/status", undefined, { timeout: 4000 });
      if (!active || sequence !== statusSeq) return;
      const recovered = !ui.pageError.hidden;
      hideNotice();
      setPageError("");
      renderStatus(data, false);
      if (recovered) loadBackups();
    } catch (error) {
      if (!active || sequence !== statusSeq || error.access) return;
      setPageError(error.message);
      scheduleRefresh();
    }
  }
  function settingValue() {
    return String(status?.serial_port || "auto");
  }
  function deviceList() {
    return Array.isArray(status?.devices) ? status.devices.filter(item => item && typeof item === "object" && item.path) : [];
  }
  function deviceMatches(device, value) {
    return !!value && (device.by_id === value || device.path === value);
  }
  function kindText(kind) {
    if (kind === "cable") return "Programming cable";
    if (kind === "portapack") return "PortaPack";
    if (kind === "mesh") return "Looks like a mesh radio";
    return "Other serial device";
  }
  function inUseText(inUse) {
    if (inUse === "PortaPack") return "In use by the PortaPack";
    if (inUse === "Mesh radio") return "In use by the mesh radio";
    return "In use by another service";
  }
  function renderStatus(data, force) {
    const previousJob = JSON.stringify(status?.job || null);
    status = data || {};
    const devices = deviceList();
    ui.radio.textContent = "Radio: " + radioLabel();
    if (status.device === "simulated") ui.device.textContent = "Using: simulated radio";
    else if (status.device) {
      const using = devices.find(device => deviceMatches(device, status.device));
      ui.device.textContent = "Using: " + (using?.label || status.device) + (using?.in_use ? ". " + inUseText(using.in_use) + "." : "");
    } else if (settingValue() === "auto" && status.auto_problem) ui.device.textContent = status.auto_problem;
    else ui.device.textContent = "No programming cable found.";
    ui.simulated.hidden = !status.simulate;
    if (document.activeElement !== ui.port && !portEdited) ui.port.value = settingValue();
    renderDevices(devices);
    // A refresh leaves the job area alone unless the job changed, so a download error stays readable.
    if (force || JSON.stringify(status.job || null) !== previousJob) renderJob(status.job || null);
    else scheduleRefresh();
  }
  function renderDevices(devices) {
    const setting = settingValue();
    // Rebuild only when something changed, so a refresh does not take the keyboard focus away.
    const key = JSON.stringify([setting, saving, devices, status?.auto_device || null, status?.auto_problem || null]);
    if (key === devicesKey) return;
    devicesKey = key;
    ui.devices.replaceChildren();
    for (const device of devices) {
      const selected = deviceMatches(device, setting);
      const label = String(device.label || device.path);
      const text = make("div", { className: "hh-device-text" }, [
        make("strong", { text: label }),
        make("span", { className: "muted", text: kindText(device.kind) })
      ]);
      if (device.by_id) text.append(make("span", { className: "muted", text: String(device.by_id) }));
      if (device.in_use) text.append(make("span", { className: "hh-error", text: inUseText(device.in_use) }));
      const row = make("li", {}, [text]);
      if (selected) row.append(make("span", { className: "hh-selected", text: "Selected" }));
      const use = make("button", {
        className: "button", type: "button", text: "Use this", "aria-label": "Use " + label,
        hidden: !!device.in_use, disabled: saving || selected
      });
      use.addEventListener("click", () => saveSetting(String(device.by_id || device.path), ui.devicesStatus));
      row.append(use);
      ui.devices.append(row);
    }
    if (!devices.length) ui.devices.append(make("li", {}, [make("span", { className: "hh-device-text", text: "No USB serial devices found." })]));
    const isAuto = setting === "auto";
    const automatic = make("button", { className: "button", type: "button", text: "Automatic", disabled: saving || isAuto });
    automatic.addEventListener("click", () => saveSetting("auto", ui.devicesStatus));
    const pick = status?.auto_device ? devices.find(device => deviceMatches(device, status.auto_device)) : null;
    const row = make("li", {}, [
      make("div", { className: "hh-device-text" }, [
        make("strong", { text: "Automatic" }),
        make("span", { className: "muted", text: "Use the one programming cable that is plugged in and not in use." }),
        make("span", { className: "muted", text: status?.auto_device ? "Now: " + (pick?.label || status.auto_device) : status?.auto_problem || "" })
      ])
    ]);
    if (isAuto) row.append(make("span", { className: "hh-selected", text: "Selected" }));
    row.append(automatic);
    ui.autoList.replaceChildren(row);
  }

  function savePort(event) {
    event.preventDefault();
    saveSetting(ui.port.value.trim() || "auto", ui.portStatus);
  }
  async function saveSetting(value, statusNode) {
    if (saving) return;
    saving = true;
    ui.portSave.disabled = true;
    ui.portStatus.textContent = ui.devicesStatus.textContent = "";
    statusNode.textContent = "Saving…";
    renderDevices(deviceList());
    // A status refresh already on its way would show the old setting; drop it.
    const sequence = ++statusSeq;
    try {
      const data = await request("/api/handheld/settings", { serial_port: value });
      saving = false;
      portEdited = false;
      if (document.activeElement !== ui.port) ui.port.value = data.serial_port || value;
      if (sequence === statusSeq) renderStatus(data, false);
      statusNode.textContent = "Saved.";
    } catch (error) {
      statusNode.textContent = error.access ? "" : error.message;
    } finally {
      saving = false;
      ui.portSave.disabled = false;
      renderDevices(deviceList());
      if (sequence === statusSeq) scheduleRefresh();
    }
  }

  // Download job

  function jobRunning(job) {
    return !!job && job.state === "running";
  }
  function renderJob(job) {
    const running = jobRunning(job);
    if (status) status.job = job;
    ui.readButton.disabled = running || starting;
    ui.progress.hidden = !running;
    if (running) {
      stopRefresh();
      const total = Number(job.total) || 98;
      ui.progress.max = total;
      ui.progress.value = Math.min(Number(job.done) || 0, total);
      ui.jobMessage.textContent = job.message || "Reading from the radio…";
      ui.jobError.hidden = true;
      watchJobId = String(job.id || "");
      schedulePoll();
      return;
    }
    stopPoll();
    scheduleRefresh();
    if (!job) {
      ui.jobMessage.textContent = "";
      ui.jobError.hidden = true;
      return;
    }
    const failed = job.state === "failed";
    ui.jobMessage.textContent = failed ? "The last download failed." : job.message || "Download finished.";
    ui.jobError.textContent = failed ? job.error || "The download failed." : "";
    ui.jobError.hidden = !failed;
    // Open the new backup only for a download this page watched, once.
    if (watchJobId && String(job.id || "") === watchJobId) {
      watchJobId = "";
      if (job.state === "done") finishDownload(job);
    }
  }
  async function finishDownload(job) {
    await loadBackups();
    if (!job.backup_id || !active) return;
    // The new backup's channels, then its settings below them.
    showChannels(String(job.backup_id));
    showSettings(String(job.backup_id), false);
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (active && !polling) pollTimer = setTimeout(pollJob, POLL_MS);
  }
  function stopPoll() {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
  async function pollJob() {
    pollTimer = null;
    if (!active) return;
    polling = true;
    try {
      const data = await request("/api/handheld/job");
      polling = false;
      if (active) renderJob(data.job || null);
    } catch (error) {
      polling = false;
      if (!active) return;
      if (!error.access) {
        ui.jobMessage.textContent = error.message;
        schedulePoll();
      }
    }
  }
  async function startDownload() {
    if (starting || jobRunning(status?.job)) return;
    starting = true;
    // A status refresh on its way could show the old job and stop the job poll; drop it.
    ++statusSeq;
    stopRefresh();
    ui.readButton.disabled = true;
    ui.jobError.hidden = true;
    ui.jobMessage.textContent = "Starting the download…";
    try {
      const data = await request("/api/handheld/download", {});
      starting = false;
      if (status) status.job = data.job || null;
      if (data.job) watchJobId = String(data.job.id || "");
      renderJob(data.job || null);
    } catch (error) {
      starting = false;
      ui.readButton.disabled = false;
      ui.jobMessage.textContent = "";
      scheduleRefresh();
      if (!error.access) {
        ui.jobError.textContent = error.message;
        ui.jobError.hidden = false;
      }
      // Another download may already be running; follow it.
      if (error.status === 409 && active) pollJob();
    }
  }

  // Backups

  async function loadBackups() {
    const sequence = ++backupsSeq;
    try {
      const data = await request("/api/handheld/backups");
      if (sequence !== backupsSeq) return;
      backups = Array.isArray(data.backups) ? data.backups.filter(item => item && item.id) : [];
      ui.backupsStatus.textContent = "";
      renderBackups();
    } catch (error) {
      if (sequence === backupsSeq && !error.access) ui.backupsStatus.textContent = error.message;
    }
  }
  function renderBackups() {
    ui.backupsBody.replaceChildren();
    for (const backup of backups) {
      const row = make("tr");
      const date = cell(row, dateText(backup.created), "hh-nowrap");
      if (backup.complete === false) date.append(make("span", { className: "muted", text: "Partial backup" }));
      const firmware = cell(row, backup.firmware || "(none)");
      if (backup.known_model === false) firmware.append(make("span", { className: "muted", text: "Not a known UV-82 version" }));
      cell(row, Number(backup.channel_count || 0).toLocaleString("en-US"), "hh-nowrap");
      const open = make("button", { className: "button", type: "button", text: "Show channels", "aria-label": "Show channels from " + dateText(backup.created) });
      open.addEventListener("click", () => showChannels(String(backup.id)));
      const settings = make("button", { className: "button", type: "button", text: "Show settings", "aria-label": "Show settings from " + dateText(backup.created) });
      settings.addEventListener("click", () => showSettings(String(backup.id), true));
      const remove = make("button", { className: "button", type: "button", text: "Delete", "aria-label": "Delete backup from " + dateText(backup.created) });
      remove.addEventListener("click", () => deleteBackup(backup, remove));
      row.append(make("td", {}, [open, settings, remove]));
      ui.backupsBody.append(row);
    }
    if (!backups.length) {
      const row = make("tr");
      cell(row, "No backups yet. Read from the radio to make one.").colSpan = 4;
      ui.backupsBody.append(row);
    }
  }
  async function deleteBackup(backup, button) {
    const when = dateText(backup.created);
    if (!window.confirm("Delete the backup from " + when + "? The radio is not changed.")) return;
    button.disabled = true;
    ui.backupsStatus.textContent = "Deleting…";
    try {
      await request("/api/handheld/backups/delete", { id: backup.id });
      ui.backupsStatus.textContent = "Deleted the backup from " + when + ".";
      if (shownBackupId === String(backup.id)) hideChannels();
      if (settingsBackupId === String(backup.id)) hideSettings();
      backups = backups.filter(item => item.id !== backup.id);
      renderBackups();
      await loadBackups();
    } catch (error) {
      button.disabled = false;
      if (!error.access) ui.backupsStatus.textContent = error.message;
      if (error.status === 404) loadBackups();
    }
  }

  // Channels

  function hideChannels() {
    ++channelsSeq;
    shownBackupId = "";
    ui.channelsCard.hidden = true;
    ui.channelsBody.replaceChildren();
  }
  async function showChannels(id) {
    const sequence = ++channelsSeq;
    shownBackupId = id;
    ui.channelsCard.hidden = false;
    ui.channelsStatus.textContent = "Loading channels…";
    try {
      const data = await request("/api/handheld/backups/channels?id=" + encodeURIComponent(id));
      if (sequence !== channelsSeq) return;
      ui.channelsStatus.textContent = "";
      renderChannels(data);
      if (active) ui.channelsCard.scrollIntoView({ block: "nearest" });
    } catch (error) {
      if (sequence !== channelsSeq) return;
      ui.channelsBody.replaceChildren();
      ui.channelsSummary.textContent = "";
      ui.warning.hidden = ui.unreadable.hidden = true;
      if (!error.access) ui.channelsStatus.textContent = error.message;
    }
  }
  function renderChannels(data) {
    const backup = data.backup || {};
    const channels = Array.isArray(data.channels) ? data.channels : [];
    const unreadable = Array.isArray(data.unreadable) ? data.unreadable : [];
    ui.channelsTitle.textContent = "Channels in the backup from " + dateText(backup.created);
    ui.channelsSummary.textContent = plural(channels.length, "channel", "channels") +
      (backup.firmware ? ". Firmware " + backup.firmware + "." : ".");
    ui.warning.textContent = data.warning || "";
    ui.warning.hidden = !data.warning;
    ui.unreadable.textContent = unreadable.length
      ? "These locations could not be read and are not shown: " + unreadable.join(", ") + "." : "";
    ui.unreadable.hidden = !unreadable.length;
    ui.channelsBody.replaceChildren();
    for (const channel of channels) {
      const row = make("tr");
      cell(row, channel.location, "hh-nowrap");
      const name = cell(row, channel.name);
      for (const note of Array.isArray(channel.notes) ? channel.notes : []) name.append(make("span", { className: "muted", text: note }));
      cell(row, mhz(channel.rx_mhz), "hh-nowrap");
      cell(row, transmitText(channel), "hh-nowrap");
      cell(row, toneText(channel));
      cell(row, powerText(channel), "hh-nowrap");
      cell(row, channel.mode);
      cell(row, channel.scan ? "Yes" : "No");
      ui.channelsBody.append(row);
    }
    if (!channels.length) {
      const row = make("tr");
      cell(row, "This backup has no channels.").colSpan = 8;
      ui.channelsBody.append(row);
    }
  }

  // Settings (read only)

  function hideSettings() {
    ++settingsSeq;
    settingsBackupId = "";
    ui.settingsCard.hidden = true;
    ui.settingsGroups.replaceChildren();
  }
  async function showSettings(id, scroll) {
    const sequence = ++settingsSeq;
    settingsBackupId = id;
    ui.settingsCard.hidden = false;
    ui.settingsStatus.textContent = "Loading settings…";
    try {
      const data = await request("/api/handheld/backups/settings?id=" + encodeURIComponent(id));
      if (sequence !== settingsSeq) return;
      ui.settingsStatus.textContent = "";
      renderSettings(data);
      if (active && scroll) ui.settingsCard.scrollIntoView({ block: "nearest" });
    } catch (error) {
      if (sequence !== settingsSeq) return;
      ui.settingsGroups.replaceChildren();
      ui.settingsSummary.textContent = "";
      ui.settingsNote.hidden = true;
      if (!error.access) ui.settingsStatus.textContent = error.message;
    }
  }
  function renderSettings(data) {
    const backup = data.backup || {};
    const settings = Array.isArray(data.settings) ? data.settings.filter(item => item && typeof item === "object") : [];
    const complete = typeof data.complete === "boolean" ? data.complete : backup.complete;
    ui.settingsSummary.textContent = "From the backup of " + dateText(backup.created) +
      (complete === false ? " (partial backup)." : ".");
    ui.settingsNote.textContent = data.note || "";
    ui.settingsNote.hidden = !data.note;
    // One table per group, groups in the order the service lists them.
    const groups = new Map();
    for (const item of settings) {
      const group = String(item.group || "Other");
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(item);
    }
    ui.settingsGroups.replaceChildren();
    for (const [group, items] of groups) {
      const body = make("tbody");
      for (const item of items) {
        const row = make("tr");
        row.append(make("th", { scope: "row", text: String(item.name || "") }));
        cell(row, item.value);
        body.append(row);
      }
      ui.settingsGroups.append(
        make("h3", { className: "hh-settings-group", text: group }),
        make("table", { className: "hh-settings" }, [
          make("thead", {}, [make("tr", {}, ["Setting", "Value"].map(text => make("th", { scope: "col", text })))]),
          body
        ])
      );
    }
    if (!groups.size) ui.settingsGroups.append(make("p", { text: "This backup has no settings." }));
  }

  function show(view, root) {
    if (view !== "handheld") return;
    const mount = root || document.getElementById("comms-handheld-root");
    if (!mount) return;
    if (!built) {
      build(mount);
      built = true;
    }
    active = true;
    loadAll();
  }
  function hide() {
    active = false;
    ++statusSeq;
    stopPoll();
    stopRefresh();
  }

  window.PipBoyComms = window.PipBoyComms || {};
  window.PipBoyComms.handheld = { show, hide };
})();
