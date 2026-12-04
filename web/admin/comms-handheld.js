// PrepperCache
// Copyright (c) 2026 Aaron Morris / A2ThreeD.
// Settings > Comms > Handheld: read a Baofeng UV-82 or DM-32UV, keep the raw memory as backups, build templates
// and write them to the radio (UV-82 channels; DM-32UV analog channels and zones), or restore a DM-32UV backup.
// The service does the writing: it backs up the radio first and reads it back to check the result.
//
// The file is in parts: constants, state, helpers, building the page, layout, requests, status and cable,
// jobs, backups, templates, the UV-82 editor, the DM-32UV editor, then show() and hide().
(() => {
  // ---- Constants

  const POLL_MS = 1000;
  const STATUS_MS = 5000;
  const DEFAULT_RADIO = "Baofeng UV-82";
  const SERVICE_DOWN = "The handheld radio service is not running. Check the pipboy-handheld service.";
  const LOCATION_ERROR = "Choose a channel location from 0 to 127.";
  const INTRO = "Read, back up and program your handheld radios. Reading never changes the radio. Every write backs up the radio first and checks the result by reading it back.";
  const LICENSES = [["none", "No license"], ["amateur", "Amateur radio license (Technician or higher)"]];
  const RULES_NOTE = "This check covers common U.S. FCC rules for this radio. It is a guide, not legal advice; you are responsible for how you transmit. Receiving is always allowed. North of Line A (near the Canadian border), 420-430 MHz is not available.";
  const STEPS = [
    "Turn the radio off.",
    "Plug the programming cable into the radio and into PipBoy-Cache.",
    "Turn the radio on and turn the volume up.",
    "Select Read from radio."
  ];
  const DM32_STEPS = [
    "Turn the radio off.",
    "Plug the programming cable into the radio's side jack and into PipBoy-Cache.",
    "Turn the radio on.",
    "Select Read from radio."
  ];
  const RADIO_LABELS = { uv82: "Baofeng UV-82", dm32: "Baofeng DM-32UV" };
  const SECTIONS = ["read", "backups", "templates"];
  // The steps of a write or restore job; the job's stage says which one runs.
  const JOB_STEPS = [["before", "Back up the radio"], ["write", "Write the changes"], ["check", "Read back and check"]];
  const WRITE_UV82_ONLY = "Choose the Baofeng UV-82 under Radio to write a template.";
  const WRITE_DM32_ONLY = "Choose the Baofeng DM-32UV under Radio to write this template.";
  const UV82_TEMPLATES_LINE = "A template is a list of up to 128 channels. Make one from a backup or start empty, edit it here, then write it to the radio.";
  const DM32_TEMPLATES_LINE = "A DM-32UV template is a copy of the radio's channels and zones. Make one from a DM-32UV backup in Backups, edit it here, then write it to the radio.";
  const DM32_CHANNEL_COLUMNS = ["Number", "Name", "Mode", "Receive", "Transmit", "Receive tone", "Transmit tone", "Power", "Width",
    "Color code", "Time slot", "Talk group", "Forbid TX"];
  const DM32_TEMPLATE_COLUMNS = ["Number", "Name", "Mode", "Receive", "Transmit", "Receive tone", "Transmit tone", "Power", "Width",
    "Scan", "Forbid TX", ""];
  // PipBoy-Cache changes only these DM-32UV channel modes; digital channels are changed with the CPS.
  const ANALOG_MODES = ["Analog", "Fixed Analog"];
  const TONES = [
    "67.0", "69.3", "71.9", "74.4", "77.0", "79.7", "82.5", "85.4", "88.5", "91.5", "94.8", "97.4", "100.0",
    "103.5", "107.2", "110.9", "114.8", "118.8", "123.0", "127.3", "131.8", "136.5", "141.3", "146.2", "151.4",
    "156.7", "159.8", "162.2", "165.5", "167.9", "171.3", "173.8", "177.3", "179.9", "183.5", "186.2", "189.9",
    "192.8", "196.6", "199.5", "203.5", "206.5", "210.7", "218.1", "225.7", "229.1", "233.6", "241.8", "250.3",
    "254.1"
  ];
  const DTCS_CODES = [
    23, 25, 26, 31, 32, 36, 43, 47, 51, 53, 54, 65, 71, 72, 73, 74, 114, 115, 116, 122, 125, 131, 132, 134, 143,
    145, 152, 155, 156, 162, 165, 172, 174, 205, 212, 223, 225, 226, 243, 244, 245, 246, 251, 252, 255, 261, 263,
    265, 266, 271, 274, 306, 311, 315, 325, 331, 332, 343, 346, 351, 356, 364, 365, 371, 411, 412, 413, 423, 431,
    432, 445, 446, 452, 454, 455, 462, 464, 465, 466, 503, 506, 516, 523, 526, 532, 546, 565, 606, 612, 624, 627,
    631, 632, 645, 654, 662, 664, 703, 712, 723, 731, 732, 734, 743, 754
  ];
  // DM-32UV tones: none, the 50 CTCSS tones, then every DCS code normal (D023N) and then inverted (D023I).
  const DM32_TONES = [
    ["", "None"],
    ...TONES.map(tone => [tone, tone]),
    ...DTCS_CODES.map(code => "D" + String(code).padStart(3, "0") + "N").map(text => [text, text]),
    ...DTCS_CODES.map(code => "D" + String(code).padStart(3, "0") + "I").map(text => [text, text])
  ];
  const DUPLEX_OPTIONS = [["", "Simplex"], ["+", "Plus offset (+)"], ["-", "Minus offset (-)"], ["split", "Split"], ["off", "Receive only"]];
  const TONE_MODES = [["", "None"], ["Tone", "Tone"], ["TSQL", "TSQL"], ["DTCS", "DTCS"], ["Cross", "Cross"]];
  const POLARITIES = ["NN", "NR", "RN", "RR"];
  const CROSS_MODES = ["Tone->Tone", "Tone->DTCS", "DTCS->Tone", "DTCS->DTCS", "->Tone", "->DTCS", "Tone->", "DTCS->"];
  const CHANNEL_DEFAULTS = {
    name: "", rx_mhz: "", duplex: "", offset_mhz: "0.600", tx_mhz: "", tone_mode: "", rtone: 88.5, ctone: 88.5,
    dtcs: 23, rx_dtcs: 23, dtcs_polarity: "NN", cross_mode: "Tone->Tone", power: "High", mode: "FM", scan: true, bcl: false
  };
  const DM32_DEFAULTS = {
    name: "", rx_mhz: "", tx_mhz: "", receive_only: false, scan: false, power: "High", bandwidth: "25 kHz", rx_tone: "", tx_tone: ""
  };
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
    #comms-handheld-root .hh-cable-details { margin-top: 8px; }
    #comms-handheld-root .hh-sections { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 16px; }
    #comms-handheld-root .hh-sections .button { margin: 0; }
    #comms-handheld-root .hh-sections .button[aria-pressed="true"] { background: var(--accent-subtle, #e1f2ee); border-color: var(--accent, #006e68); box-shadow: inset 0 -3px var(--accent, #006e68); font-weight: bold; }
    #comms-handheld-root .hh-steps { margin: 8px 0; padding-left: 24px; }
    #comms-handheld-root .hh-job-steps li[aria-current] { font-weight: bold; }
    #comms-handheld-root .hh-step-state { margin-left: 8px; font-weight: bold; }
    #comms-handheld-root .hh-job-backups p, #comms-handheld-root .hh-read-result p { margin: 6px 0; }
    #comms-handheld-root .hh-job-backups .button, #comms-handheld-root .hh-read-result .button { margin-left: 8px; }
    #comms-handheld-root .hh-back { margin: 0 0 12px; }
    #comms-handheld-root progress { display: block; width: 100%; max-width: 420px; margin: 12px 0 4px; }
    #comms-handheld-root .hh-table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    #comms-handheld-root table { width: 100%; border-collapse: collapse; }
    #comms-handheld-root .hh-backups { min-width: 600px; }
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
    #comms-handheld-root .hh-templates { min-width: 600px; }
    #comms-handheld-root .hh-rules-section { margin: 12px 0; padding: 12px 14px; border: 1px solid var(--border); }
    #comms-handheld-root .hh-rules-section h3 { margin-top: 0; }
    #comms-handheld-root .hh-rules-section label { display: block; margin: 8px 0 4px; }
    #comms-handheld-root .hh-rules-section select { display: block; width: 100%; max-width: 420px; box-sizing: border-box; margin-bottom: 8px; }
    #comms-handheld-root .hh-rules { min-width: 680px; }
    #comms-handheld-root .hh-table-wrap td.hh-reason { white-space: normal; min-width: 260px; }
    #comms-handheld-root .hh-template-channels { min-width: 980px; }
    #comms-handheld-root .hh-dm-template-channels { min-width: 1120px; }
    #comms-handheld-root .hh-table-wrap td.hh-row-actions { white-space: nowrap; }
    #comms-handheld-root td.hh-row-actions .button { min-width: 0; width: auto; padding: 4px 10px; margin: 0 4px 0 0; }
    #comms-handheld-root .hh-table-wrap td.hh-tx-warning { white-space: normal; color: var(--status-warning, #916000); }
    #comms-handheld-root td.hh-tx-warning span { display: block; position: sticky; left: 8px; max-width: min(680px, calc(100vw - 72px)); }
    #comms-handheld-root tr.hh-has-warning td { border-bottom: none; }
    #comms-handheld-root .hh-channel-form { margin: 12px 0; padding: 12px 14px; border: 1px solid var(--border); }
    #comms-handheld-root .hh-fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 0 16px; }
    #comms-handheld-root .hh-field label { display: block; margin: 10px 0 4px; }
    #comms-handheld-root .hh-field input[type="text"], #comms-handheld-root .hh-field select { display: block; width: 100%; box-sizing: border-box; }
    #comms-handheld-root .hh-field .muted { margin: 4px 0 0; }
    #comms-handheld-root .hh-check { display: flex; align-items: center; gap: 8px; margin: 12px 0 0; }
    #comms-handheld-root .hh-dm32-section { margin: 12px 0; padding: 12px 14px; border: 1px solid var(--border); }
    #comms-handheld-root .hh-dm32-section h3 { margin-top: 0; }
    #comms-handheld-root .hh-dm32-section label[for="hh-dm32-start"] { display: block; margin: 8px 0 4px; }
    #comms-handheld-root .hh-dm32-section input[type="number"] { display: block; width: 100%; max-width: 160px; box-sizing: border-box; }
    #comms-handheld-root .hh-dm32-section .hh-check { align-items: flex-start; margin-bottom: 8px; }
    #comms-handheld-root .hh-dm32-section .hh-check input { flex: none; margin-top: 3px; }
    #comms-handheld-root .hh-dm32-result p { margin: 6px 0; }
    #comms-handheld-root .hh-dm32-result ul { margin: 4px 0 8px; padding-left: 24px; }
    #comms-handheld-root .hh-write-line { align-self: center; }
    #comms-handheld-root .hh-dmv-channels { min-width: 1180px; }
    #comms-handheld-root .hh-dmv-small { min-width: 360px; }
    #comms-handheld-root .hh-dmv-zones p { margin: 6px 0; }
  `;

  // ---- State

  let built = false;
  let active = false;
  let ui = {};
  let status = null;
  let noticeShown = false;
  let section = "read";
  let cableOpen = null;          // null until the first status decides whether the cable details start shown
  let backups = [];
  let templates = [];
  let pollTimer = null;
  let statusTimer = null;
  let statusSeq = 0;
  let saving = false;
  let portEdited = false;
  let devicesKey = "";
  let radioSaving = false;
  let radiosKey = "";
  let stepsKey = "";
  let polling = false;
  let starting = false;
  let watchJobId = "";
  let dismissedJobId = null;     // the ended job whose panel was dismissed
  let readResultId = "";
  let backupsSeq = 0;
  let channelsSeq = 0;
  let shownBackupId = "";
  let shownChannels = null;
  let settingsSeq = 0;
  let settingsBackupId = "";
  let dmViewSeq = 0;
  let dmViewBackupId = "";
  let dmViewBackup = null;
  let templatesSeq = 0;
  let openView = null;
  let templateSeq = 0;
  let templateBusy = false;
  let editLocation = null;       // UV-82 channel form: the location being edited, or null when adding
  let editNumber = null;         // DM-32UV channel form: the channel number being edited, or null when adding
  let writeTemplateName = "";
  let dm32Seq = 0;
  let dm32Busy = false;
  let dm32Url = "";
  let dm32Timer = null;

  // ---- Helpers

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
  function countText(count) {
    return count.toLocaleString("en-US");
  }
  function plural(count, one, many) {
    return countText(count) + " " + (count === 1 ? one : many);
  }
  function button(text, onClick, props) {
    const node = make("button", { className: "button", type: "button", text, ...(props || {}) });
    node.addEventListener("click", onClick);
    return node;
  }
  function selectOf(options) {
    return make("select", {}, options.map(([value, text]) => make("option", { value, text })));
  }
  function headRow(headers) {
    return make("thead", {}, [make("tr", {}, headers.map(text => make("th", { scope: "col", text })))]);
  }
  // A table that scrolls sideways in its own box at phone width.
  function tableWrap(className, headers, body) {
    return make("div", { className: "hh-table-wrap" }, [make("table", { className }, [headRow(headers), body])]);
  }
  function listOf(value) {
    return Array.isArray(value) ? value.filter(item => item && typeof item === "object") : [];
  }
  // A whole location number 0-127 typed by hand, or null.
  function parseLocation(text) {
    const value = String(text === null || text === undefined ? "" : text).trim();
    if (!/^\d{1,3}$/.test(value)) return null;
    const number = Number(value);
    return number <= 127 ? number : null;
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
  function currentRadio() {
    return String(status?.radio || "uv82");
  }
  function radioList() {
    const radios = Array.isArray(status?.radios) ? status.radios.filter(radio => radio && radio.id) : [];
    return radios.length ? radios : [{ id: "uv82", label: DEFAULT_RADIO }];
  }
  function backupRadio(backup) {
    return backup && backup.radio === "dm32" ? "dm32" : "uv82";
  }
  function templateRadio(template) {
    return template && template.radio === "dm32" ? "dm32" : "uv82";
  }
  function viewRadio(view) {
    return view && (view.radio === "dm32" || view.template?.radio === "dm32") ? "dm32" : "uv82";
  }
  function findBackup(id) {
    return backups.find(item => String(item.id) === String(id)) || null;
  }
  function backupDate(id) {
    const backup = findBackup(id);
    return backup ? dateText(backup.created) : String(id);
  }
  function warningCountText(count) {
    return count === 1 ? "1 channel transmits outside the amateur bands." : count + " channels transmit outside the amateur bands.";
  }
  function exportItemText(item, text) {
    const name = item.name ? " " + item.name : "";
    return String(item.location) + name + ": " + String(text || "");
  }
  function exportList(items, key) {
    return make("ul", {}, items.map(item => make("li", { text: exportItemText(item, item[key]) })));
  }

  // ---- Building the page

  function build(root) {
    if (!document.getElementById("comms-handheld-style")) {
      document.head.append(make("style", { id: "comms-handheld-style", text: STYLE }));
    }
    ui = { root };
    ui.notice = make("p", { className: "hh-notice", role: "alert", hidden: true });
    ui.pageError = make("p", { className: "hh-error", role: "alert", hidden: true });
    ui.radioCard = buildRadioCard();
    ui.sectionBar = buildSectionBar();
    ui.jobPanel = buildJobPanel();
    ui.readSection = buildReadSection();
    ui.backupsSection = buildBackupsSection();
    ui.templatesSection = buildTemplatesSection();
    ui.sections = [ui.radioCard, ui.sectionBar, ui.jobPanel, ui.readSection, ui.backupsSection, ui.templatesSection];
    root.replaceChildren(
      make("section", { className: "card" }, [make("h2", { text: "Handheld radio" }), ui.notice, ui.pageError, make("p", { text: INTRO })]),
      ...ui.sections
    );
    renderRadioArea();
    renderBackups();
    renderTemplates();
    renderLayout();
  }

  // Radio card: which radio is plugged in, the cable line and the cable details behind "Cable settings".
  function buildRadioCard() {
    ui.radioList = make("ul", { className: "hh-devices", "aria-label": "Radios" });
    ui.radioStatus = make("p", { className: "status", role: "status" });
    ui.device = make("p", { "aria-live": "polite", text: "Looking for the programming cable…" });
    ui.simulated = make("p", { className: "hh-notice", hidden: true, text: "Simulated radio: this server is running in simulate mode, so downloads come from a built-in test radio, not a real cable." });
    ui.cableToggle = button("Cable settings", () => setCableOpen(!cableOpen), { "aria-expanded": "false", "aria-controls": "hh-cable-details" });
    return make("section", { className: "card" }, [
      make("h2", { text: "Radio" }),
      make("p", { text: "Which radio is plugged in:" }),
      ui.radioList,
      ui.radioStatus,
      ui.device,
      ui.simulated,
      make("div", { className: "actions" }, [ui.cableToggle]),
      buildCableDetails()
    ]);
  }
  function buildCableDetails() {
    ui.devices = make("ul", { className: "hh-devices", "aria-label": "USB serial devices" });
    ui.autoList = make("ul", { className: "hh-devices" });
    ui.devicesStatus = make("p", { className: "status", role: "status" });
    ui.port = make("input", { id: "comms-handheld-port", type: "text", maxlength: "200", autocomplete: "off", spellcheck: "false", placeholder: "auto" });
    ui.portSave = make("button", { className: "button", type: "submit", text: "Save" });
    ui.portStatus = make("p", { className: "status", role: "status" });
    ui.portForm = make("form", { className: "hh-form" }, [
      make("label", { for: "comms-handheld-port", text: "Port" }),
      ui.port,
      make("p", { className: "muted", text: "Enter auto to find the programming cable by itself, or a path under /dev/, for example /dev/serial/by-id/usb-Prolific_..." }),
      make("div", { className: "actions" }, [ui.portSave]),
      ui.portStatus
    ]);
    ui.portForm.addEventListener("submit", savePort);
    ui.port.addEventListener("input", () => { portEdited = true; });
    ui.cableDetails = make("div", { id: "hh-cable-details", className: "hh-cable-details", hidden: true }, [
      make("h3", { text: "USB serial devices" }),
      ui.devices,
      ui.autoList,
      ui.devicesStatus,
      make("h3", { text: "Enter a port by hand" }),
      ui.portForm
    ]);
    return ui.cableDetails;
  }
  // Read / Backups / Templates: they work as tabs, one section at a time.
  function buildSectionBar() {
    ui.sectionButtons = {};
    for (const id of SECTIONS) ui.sectionButtons[id] = button(sectionLabel(id), () => chooseSection(id), { "aria-pressed": "false" });
    return make("div", { className: "hh-sections", role: "group", "aria-label": "Handheld sections" }, SECTIONS.map(id => ui.sectionButtons[id]));
  }
  // The running or last job: title, write steps, progress, message or error, backups and Dismiss.
  function buildJobPanel() {
    ui.jobTitle = make("h2");
    ui.jobStepItems = JOB_STEPS.map(([, text]) => {
      const state = make("span", { className: "hh-step-state" });
      return { item: make("li", {}, [text, state]), state };
    });
    ui.jobSteps = make("ol", { className: "hh-steps hh-job-steps", hidden: true }, ui.jobStepItems.map(step => step.item));
    ui.jobProgress = document.createElement("progress");
    ui.jobProgress.hidden = true;
    ui.jobProgress.value = 0;
    ui.jobMessage = make("p", { "aria-live": "polite" });
    ui.jobError = make("p", { className: "hh-error", role: "alert", hidden: true });
    ui.jobBackups = make("div", { className: "hh-job-backups", hidden: true });
    ui.jobDismiss = button("Dismiss", dismissJob);
    return make("section", { className: "card", hidden: true }, [
      ui.jobTitle,
      ui.jobSteps,
      ui.jobProgress,
      ui.jobMessage,
      ui.jobError,
      ui.jobBackups,
      make("div", { className: "actions" }, [ui.jobDismiss])
    ]);
  }
  function buildReadSection() {
    ui.steps = make("ol", { className: "hh-steps" });
    ui.readButton = button("Read from radio", startDownload);
    ui.readStatus = make("p", { className: "status", role: "status" });
    ui.readResultText = make("span");
    ui.readResult = make("div", { className: "hh-read-result", hidden: true }, [
      make("p", {}, [ui.readResultText, button("Show backup", () => openBackup(readResultId))])
    ]);
    return make("section", { className: "card" }, [
      make("h2", { text: "Read from radio" }),
      ui.steps,
      make("div", { className: "actions" }, [ui.readButton]),
      ui.readStatus,
      ui.readResult
    ]);
  }
  // Backups: the list, or one backup's view with "Back to backups" above it.
  function buildBackupsSection() {
    ui.backupsBody = make("tbody");
    ui.backupsHidden = make("p", { className: "muted", hidden: true });
    ui.backupsStatus = make("p", { className: "status", role: "status" });
    ui.backupsList = make("section", { className: "card" }, [
      make("h2", { text: "Backups" }),
      tableWrap("hh-backups", ["Date", "Firmware", "Channels", ""], ui.backupsBody),
      ui.backupsHidden,
      ui.backupsStatus
    ]);
    ui.backupView = make("div", { hidden: true }, [
      make("div", { className: "actions hh-back" }, [button("Back to backups", closeBackupView)]),
      buildChannelsView(),
      buildSettingsView(),
      buildDmView()
    ]);
    return make("div", {}, [ui.backupsList, ui.backupView]);
  }
  function buildChannelsView() {
    ui.channelsTitle = make("h2", { text: "Channels" });
    ui.channelsSummary = make("p", { "aria-live": "polite" });
    ui.channelsRules = make("p", { hidden: true });
    ui.channelsRulesActions = make("div", { className: "actions", hidden: true }, [
      button("Make a template that follows the rules", rulesTemplateFromBackup)
    ]);
    ui.warning = make("p", { className: "hh-notice", role: "alert", hidden: true });
    ui.unreadable = make("p", { className: "hh-error", hidden: true });
    ui.channelsBody = make("tbody");
    ui.channelsStatus = make("p", { className: "status", role: "status" });
    ui.channelsCard = make("section", { className: "card", hidden: true }, [
      ui.channelsTitle,
      ui.channelsSummary,
      ui.channelsRules,
      ui.channelsRulesActions,
      ui.warning,
      ui.unreadable,
      tableWrap("hh-channels", ["Location", "Name", "Receive", "Transmit", "Tone", "Power", "Mode", "Scan"], ui.channelsBody),
      ui.channelsStatus
    ]);
    return ui.channelsCard;
  }
  function buildSettingsView() {
    ui.settingsSummary = make("p", { "aria-live": "polite" });
    ui.settingsNote = make("p", { className: "hh-notice", hidden: true });
    ui.settingsGroups = make("div");
    ui.settingsStatus = make("p", { className: "status", role: "status" });
    ui.settingsCard = make("section", { className: "card", hidden: true }, [
      make("h2", { text: "Radio settings" }),
      make("p", { text: "Read only. Compare these with the radio's menu; changing settings comes later." }),
      ui.settingsSummary,
      ui.settingsNote,
      ui.settingsGroups,
      ui.settingsStatus
    ]);
    return ui.settingsCard;
  }
  // The view of a DM-32UV backup; its parts are drawn into ui.dmBody.
  function buildDmView() {
    ui.dmActions = make("div", { className: "actions", hidden: true }, [
      button("Make template", () => { if (dmViewBackup) templateFromBackup(dmViewBackup, ui.dmStatus); }),
      button("Restore to radio", () => { if (dmViewBackup) restoreBackup(dmViewBackup, ui.dmStatus); }, { "data-hh-restore": "1" })
    ]);
    ui.dmSummary = make("p", { "aria-live": "polite" });
    ui.dmWarning = make("p", { className: "hh-notice", role: "alert", hidden: true });
    ui.dmBody = make("div");
    ui.dmStatus = make("p", { className: "status", role: "status" });
    ui.dmCard = make("section", { className: "card", hidden: true }, [
      make("h2", { text: "DM-32UV backup" }),
      make("p", { text: "To change these channels, make a template from this backup." }),
      ui.dmActions,
      ui.dmStatus,
      ui.dmSummary,
      ui.dmWarning,
      ui.dmBody
    ]);
    return ui.dmCard;
  }
  // Templates: the list, or the open template's editor with "Back to templates" above it.
  function buildTemplatesSection() {
    ui.templatesLine = make("p", { text: UV82_TEMPLATES_LINE });
    ui.newTemplateActions = make("div", { className: "actions" }, [button("New empty template", newEmptyTemplate)]);
    ui.templatesBody = make("tbody");
    ui.templatesStatus = make("p", { className: "status", role: "status" });
    ui.templatesList = make("section", { className: "card" }, [
      make("h2", { text: "Templates" }),
      ui.templatesLine,
      ui.newTemplateActions,
      tableWrap("hh-templates", ["Name", "Channels", "Rules", "Updated", ""], ui.templatesBody),
      ui.templatesStatus
    ]);
    // The rules check is shared: it moves into whichever editor is open.
    ui.rulesSection = buildRulesSection();
    ui.templateEditor = make("div", { hidden: true }, [
      make("div", { className: "actions hh-back" }, [button("Back to templates", closeTemplate)]),
      buildTemplateCard(),
      buildDmEditor()
    ]);
    return make("div", {}, [ui.templatesList, ui.templateEditor]);
  }
  // The UV-82 template editor.
  function buildTemplateCard() {
    ui.templateTitle = make("h2", { text: "Template" });
    ui.templateSummary = make("p", { "aria-live": "polite" });
    ui.addChannel = button("Add channel", () => openChannelForm(null));
    ui.writeButton = button("Write to radio", startWrite);
    ui.writeRadioLine = make("span", { className: "muted hh-write-line", text: WRITE_UV82_ONLY, hidden: true });
    ui.templateStatus = make("p", { className: "status", role: "status" });
    ui.templateUnreadable = make("p", { className: "hh-error", hidden: true });
    ui.templateBody = make("tbody");
    ui.uvRulesSlot = make("div");
    ui.templateCard = make("section", { className: "card", hidden: true }, [
      ui.templateTitle,
      ui.templateSummary,
      make("p", { className: "muted", text: "Before writing, connect the radio as for Read from radio: cable plugged in, radio on, volume up." }),
      make("div", { className: "actions" }, [ui.addChannel, ui.writeButton, ui.writeRadioLine, button("Close", closeTemplate)]),
      ui.templateStatus,
      ui.uvRulesSlot,
      buildExportSection(),
      buildChannelForm(),
      ui.templateUnreadable,
      tableWrap("hh-channels hh-template-channels", ["Location", "Name", "Receive", "Transmit", "Tone", "Power", "Mode", "Scan", ""], ui.templateBody)
    ]);
    return ui.templateCard;
  }
  // The rules check of the open template: the license select, the issues and the receive only buttons.
  function buildRulesSection() {
    ui.license = make("select", { id: "hh-license" }, LICENSES.map(([value, text]) => make("option", { value, text })));
    ui.license.addEventListener("change", saveLicense);
    ui.rulesSummary = make("p", { "aria-live": "polite" });
    ui.rulesBody = make("tbody");
    ui.rulesFirstHead = make("th", { scope: "col", text: "Location" });
    ui.rulesTable = make("div", { hidden: true }, [
      make("div", { className: "hh-table-wrap" }, [
        make("table", { className: "hh-rules" }, [
          make("thead", {}, [make("tr", {}, [ui.rulesFirstHead, ...["Name", "Transmit", "Problem", ""].map(text => make("th", { scope: "col", text }))])]),
          ui.rulesBody
        ])
      ]),
      make("div", { className: "actions" }, [button("Make all of these receive only", makeAllReceiveOnly)])
    ]);
    ui.rulesStatus = make("p", { className: "status", role: "status" });
    return make("div", { className: "hh-rules-section" }, [
      make("h3", { text: "Rules check" }),
      make("label", { for: "hh-license", text: "My license" }),
      ui.license,
      ui.rulesSummary,
      ui.rulesTable,
      ui.rulesStatus,
      make("p", { className: "muted", text: RULES_NOTE })
    ]);
  }
  // Export of the open UV-82 template as a channel file for the Baofeng DM-32's programming software.
  function buildExportSection() {
    ui.dm32Start = make("input", { id: "hh-dm32-start", type: "number", min: "1", max: "4000", step: "1", inputmode: "numeric", value: "1" });
    ui.dm32Forbid = make("input", { id: "hh-dm32-forbid", type: "checkbox" });
    ui.dm32Forbid.checked = true;
    ui.dm32Button = button("Download DM-32 file", downloadDm32);
    ui.dm32Status = make("p", { className: "status", role: "status" });
    ui.dm32Error = make("p", { className: "hh-error", role: "alert", hidden: true });
    ui.dm32Result = make("div", { className: "hh-dm32-result", "aria-live": "polite", hidden: true });
    return make("div", { className: "hh-dm32-section" }, [
      make("h3", { text: "Export for the DM-32" }),
      make("p", { text: "Make a channel file for the Baofeng DM-32's programming software (CPS). The channels go in as analog channels." }),
      make("label", { for: "hh-dm32-start", text: "First channel number" }),
      ui.dm32Start,
      make("label", { className: "hh-check", for: "hh-dm32-forbid" }, [ui.dm32Forbid, "Make channels that break the rules receive only (Forbid TX)"]),
      make("div", { className: "actions" }, [ui.dm32Button]),
      ui.dm32Status,
      ui.dm32Error,
      ui.dm32Result,
      make("p", { className: "muted", text: "In the DM-32 CPS, read the radio first so you have a backup, then import this file as the channel list. Importing does not add channels to a zone: add them on the Zone tab (up to 64 channels per zone). Check the channels in the CPS before writing to the radio." })
    ]);
  }

  function formField(label, control, id, hint) {
    control.id = id;
    const field = make("div", { className: "hh-field" }, [make("label", { for: id, text: label }), control]);
    if (hint) {
      control.setAttribute("aria-describedby", id + "-hint");
      field.append(make("p", { className: "muted", id: id + "-hint", text: hint }));
    }
    return field;
  }
  function checkField(label, control, id) {
    control.id = id;
    return make("div", { className: "hh-field" }, [make("label", { className: "hh-check", for: id }, [control, label])]);
  }
  // The UV-82 channel form: every field of encode_channel, with the ones the chosen modes use shown.
  function buildChannelForm() {
    const toneOptions = TONES.map(tone => [tone, tone + " Hz"]);
    const codeOptions = DTCS_CODES.map(code => [String(code), String(code).padStart(3, "0")]);
    const f = ui.form = {
      location: make("input", { type: "text", inputmode: "numeric", maxlength: "3", autocomplete: "off" }),
      name: make("input", { type: "text", maxlength: "7", autocomplete: "off", spellcheck: "false", autocapitalize: "characters" }),
      rx: make("input", { type: "text", inputmode: "decimal", maxlength: "10", autocomplete: "off", placeholder: "146.520" }),
      duplex: selectOf(DUPLEX_OPTIONS),
      offset: make("input", { type: "text", inputmode: "decimal", maxlength: "10", autocomplete: "off", placeholder: "0.600" }),
      tx: make("input", { type: "text", inputmode: "decimal", maxlength: "10", autocomplete: "off", placeholder: "146.520" }),
      toneMode: selectOf(TONE_MODES),
      rtone: selectOf(toneOptions),
      ctone: selectOf(toneOptions),
      dtcs: selectOf(codeOptions),
      rxDtcs: selectOf(codeOptions),
      polarity: selectOf(POLARITIES.map(value => [value, value])),
      cross: selectOf(CROSS_MODES.map(value => [value, value])),
      power: selectOf([["High", "High"], ["Low", "Low"]]),
      mode: selectOf([["FM", "FM"], ["NFM", "NFM"]]),
      scan: make("input", { type: "checkbox" }),
      bcl: make("input", { type: "checkbox" })
    };
    ui.fields = {
      location: formField("Location", f.location, "hh-ch-location"),
      offset: formField("Offset (MHz)", f.offset, "hh-ch-offset"),
      tx: formField("Transmit (MHz)", f.tx, "hh-ch-tx"),
      rtone: formField("Transmit tone", f.rtone, "hh-ch-rtone"),
      ctone: formField("Receive tone", f.ctone, "hh-ch-ctone"),
      dtcs: formField("DTCS code", f.dtcs, "hh-ch-dtcs"),
      rxDtcs: formField("Receive DTCS code", f.rxDtcs, "hh-ch-rx-dtcs"),
      polarity: formField("DTCS polarity", f.polarity, "hh-ch-polarity"),
      cross: formField("Cross mode", f.cross, "hh-ch-cross")
    };
    ui.formTitle = make("h3", { text: "Add channel" });
    ui.formError = make("p", { className: "hh-error", role: "alert", hidden: true });
    ui.formSave = make("button", { className: "button", type: "submit", text: "Save channel" });
    ui.channelForm = make("form", { className: "hh-channel-form", hidden: true }, [
      ui.formTitle,
      make("div", { className: "hh-fields" }, [
        ui.fields.location,
        formField("Name", f.name, "hh-ch-name"),
        formField("Receive (MHz)", f.rx, "hh-ch-rx"),
        formField("Duplex", f.duplex, "hh-ch-duplex"),
        ui.fields.offset,
        ui.fields.tx,
        formField("Tone mode", f.toneMode, "hh-ch-tone-mode"),
        ui.fields.cross,
        ui.fields.rtone,
        ui.fields.ctone,
        ui.fields.dtcs,
        ui.fields.rxDtcs,
        ui.fields.polarity,
        formField("Power", f.power, "hh-ch-power"),
        formField("Mode", f.mode, "hh-ch-mode"),
        checkField("Scan", f.scan, "hh-ch-scan"),
        checkField("Busy channel lockout", f.bcl, "hh-ch-bcl")
      ]),
      ui.formError,
      make("div", { className: "actions" }, [ui.formSave, button("Cancel", closeChannelForm)])
    ]);
    for (const control of [f.duplex, f.toneMode, f.cross]) control.addEventListener("change", updateFormFields);
    ui.channelForm.addEventListener("submit", saveChannel);
    return ui.channelForm;
  }
  // The DM-32UV template editor.
  function buildDmEditor() {
    ui.dmTitle = make("h2", { text: "Template" });
    ui.dmSource = make("p");
    ui.dmRoom = make("p", { "aria-live": "polite" });
    ui.dmAddChannel = button("Add channel", () => openDmForm(null));
    ui.dmWriteButton = button("Write to radio", startWrite);
    ui.dmWriteLine = make("span", { className: "muted hh-write-line", text: WRITE_DM32_ONLY, hidden: true });
    ui.dmEditStatus = make("p", { className: "status", role: "status" });
    ui.dmRulesSlot = make("div");
    ui.dmChannelsBody = make("tbody");
    ui.dmZones = make("div");
    ui.dmEditor = make("section", { className: "card", hidden: true }, [
      ui.dmTitle,
      ui.dmSource,
      ui.dmRoom,
      make("p", { className: "muted", text: "Before writing, connect the radio as for Read from radio: cable plugged in, radio on." }),
      make("div", { className: "actions" }, [ui.dmAddChannel, ui.dmWriteButton, ui.dmWriteLine, button("Close", closeTemplate)]),
      ui.dmEditStatus,
      buildImportSection(),
      ui.dmRulesSlot,
      buildDmForm(),
      make("h3", { text: "Channels" }),
      tableWrap("hh-channels hh-dm-template-channels", DM32_TEMPLATE_COLUMNS, ui.dmChannelsBody),
      ui.dmZones
    ]);
    return ui.dmEditor;
  }
  function buildImportSection() {
    ui.importSelect = make("select", { id: "hh-import-from" });
    ui.importControls = make("div", {}, [
      make("label", { for: "hh-import-from", text: "UV-82 template" }),
      ui.importSelect,
      make("div", { className: "actions" }, [button("Add channels", importChannels)])
    ]);
    ui.importEmpty = make("p", { text: "Make a UV-82 template first to add its channels here.", hidden: true });
    ui.importStatus = make("p", { className: "status", role: "status" });
    ui.importResult = make("div", { className: "hh-dm32-result", "aria-live": "polite", hidden: true });
    return make("div", { className: "hh-rules-section" }, [
      make("h3", { text: "Add channels from a UV-82 template" }),
      ui.importControls,
      ui.importEmpty,
      ui.importStatus,
      ui.importResult
    ]);
  }
  // The DM-32UV channel form: the fields of check_fields, plus the zone when adding.
  function buildDmForm() {
    const d = ui.dmForm = {
      number: make("input", { type: "text", readonly: "readonly" }),
      name: make("input", { type: "text", maxlength: "15", autocomplete: "off", spellcheck: "false" }),
      rx: make("input", { type: "text", inputmode: "decimal", maxlength: "11", autocomplete: "off", placeholder: "146.520" }),
      tx: make("input", { type: "text", inputmode: "decimal", maxlength: "11", autocomplete: "off", placeholder: "146.520" }),
      receiveOnly: make("input", { type: "checkbox" }),
      scan: make("input", { type: "checkbox" }),
      power: selectOf([["Low", "Low"], ["Medium", "Medium"], ["High", "High"]]),
      bandwidth: selectOf([["12.5 kHz", "12.5 kHz"], ["25 kHz", "25 kHz"]]),
      rxTone: selectOf(DM32_TONES),
      txTone: selectOf(DM32_TONES),
      zone: make("select")
    };
    ui.dmZoneField = formField("Zone", d.zone, "hh-dm-zone");
    ui.dmFormTitle = make("h3", { text: "Add channel" });
    ui.dmFormError = make("p", { className: "hh-error", role: "alert", hidden: true });
    ui.dmFormSave = make("button", { className: "button", type: "submit", text: "Save channel" });
    ui.dmChannelForm = make("form", { className: "hh-channel-form", hidden: true }, [
      ui.dmFormTitle,
      make("div", { className: "hh-fields" }, [
        formField("Number", d.number, "hh-dm-number"),
        formField("Name", d.name, "hh-dm-name"),
        formField("Receive (MHz)", d.rx, "hh-dm-rx"),
        formField("Transmit (MHz)", d.tx, "hh-dm-tx", "Leave empty to transmit on the receive frequency."),
        checkField("Receive only", d.receiveOnly, "hh-dm-receive-only"),
        checkField("Scan", d.scan, "hh-dm-scan"),
        formField("Power", d.power, "hh-dm-power"),
        formField("Width", d.bandwidth, "hh-dm-width"),
        formField("Receive tone", d.rxTone, "hh-dm-rx-tone"),
        formField("Transmit tone", d.txTone, "hh-dm-tx-tone"),
        ui.dmZoneField
      ]),
      ui.dmFormError,
      make("div", { className: "actions" }, [ui.dmFormSave, button("Cancel", closeDmForm)])
    ]);
    ui.dmChannelForm.addEventListener("submit", saveDmChannel);
    return ui.dmChannelForm;
  }

  // ---- Layout: which section, view and panel are shown

  function renderLayout() {
    if (!ui.sections) return;
    if (noticeShown) {
      ui.sections.forEach(node => { node.hidden = true; });
      return;
    }
    ui.radioCard.hidden = ui.sectionBar.hidden = false;
    ui.jobPanel.hidden = !jobPanelVisible();
    ui.readSection.hidden = section !== "read";
    ui.backupsSection.hidden = section !== "backups";
    ui.templatesSection.hidden = section !== "templates";
    const viewing = backupViewOpen();
    ui.backupsList.hidden = viewing;
    ui.backupView.hidden = !viewing;
    ui.channelsCard.hidden = !shownBackupId;
    ui.settingsCard.hidden = !settingsBackupId;
    ui.dmCard.hidden = !dmViewBackupId;
    const dm = !!openView && viewRadio(openView) === "dm32";
    ui.templatesList.hidden = !!openView;
    ui.templateEditor.hidden = !openView;
    ui.templateCard.hidden = !openView || dm;
    ui.dmEditor.hidden = !dm;
    renderSectionButtons();
  }
  function sectionLabel(id) {
    const radio = currentRadio();
    if (id === "backups") return "Backups (" + countText(backups.filter(item => backupRadio(item) === radio).length) + ")";
    if (id === "templates") return "Templates (" + countText(templates.filter(item => templateRadio(item) === radio).length) + ")";
    return "Read";
  }
  function renderSectionButtons() {
    if (!ui.sectionButtons) return;
    for (const id of SECTIONS) {
      ui.sectionButtons[id].textContent = sectionLabel(id);
      ui.sectionButtons[id].setAttribute("aria-pressed", String(section === id));
    }
  }
  function chooseSection(id) {
    section = id;
    renderLayout();
  }
  function setCableOpen(open) {
    cableOpen = !!open;
    ui.cableDetails.hidden = !cableOpen;
    ui.cableToggle.setAttribute("aria-expanded", String(cableOpen));
  }
  function showNotice(text) {
    ui.notice.textContent = text;
    ui.notice.hidden = false;
    ui.pageError.hidden = true;
    noticeShown = true;
    renderLayout();
  }
  function hideNotice() {
    ui.notice.hidden = true;
    noticeShown = false;
    renderLayout();
  }
  function setPageError(text) {
    ui.pageError.textContent = text;
    ui.pageError.hidden = !text;
  }

  // ---- Requests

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
  async function loadAll() {
    const sequence = ++statusSeq;
    try {
      const data = await request("/api/handheld/status");
      if (!active || sequence !== statusSeq) return;
      hideNotice();
      setPageError("");
      renderStatus(data, true);
      await Promise.all([loadBackups(), loadTemplates()]);
    } catch (error) {
      if (!active || sequence !== statusSeq || error.access) return;
      setPageError(error.message);
      scheduleRefresh();
    }
  }

  // ---- Status and cable
  // The status refreshes every few seconds while the tab is shown and no job runs,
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
      if (recovered) {
        loadBackups();
        loadTemplates();
      }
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
    const previousRadio = status ? currentRadio() : "";
    status = data || {};
    ui.device.textContent = cableText(deviceList());
    ui.simulated.hidden = !status.simulate;
    // The cable details start shown only when no cable is usable.
    if (cableOpen === null) setCableOpen(!status.device && !status.simulate);
    if (document.activeElement !== ui.port && !portEdited) ui.port.value = settingValue();
    if (previousRadio && previousRadio !== currentRadio()) radioChanged();
    renderRadioArea();
    renderDevices(deviceList());
    // A refresh leaves the job panel alone unless the job changed, so an error stays readable.
    if (force || JSON.stringify(status.job || null) !== previousJob) renderJob(status.job || null);
    else scheduleRefresh();
  }
  function cableText(devices) {
    if (status.device === "simulated") return "Cable: Simulated radio";
    if (status.device) {
      const using = devices.find(device => deviceMatches(device, status.device));
      return "Cable: " + (using?.label || status.device) + (using?.in_use ? ". " + inUseText(using.in_use) + "." : "");
    }
    if (settingValue() === "auto" && status.auto_problem) return String(status.auto_problem);
    return "No programming cable found.";
  }
  function renderDevices(devices) {
    const setting = settingValue();
    // Rebuild only when something changed, so a refresh does not take the keyboard focus away.
    const key = JSON.stringify([setting, saving, devices, status?.auto_device || null, status?.auto_problem || null]);
    if (key === devicesKey) return;
    devicesKey = key;
    ui.devices.replaceChildren(...devices.map(device => deviceRow(device, deviceMatches(device, setting))));
    if (!devices.length) ui.devices.append(make("li", {}, [make("span", { className: "hh-device-text", text: "No USB serial devices found." })]));
    ui.autoList.replaceChildren(automaticRow(devices, setting === "auto"));
  }
  function deviceRow(device, selected) {
    const label = String(device.label || device.path);
    const text = make("div", { className: "hh-device-text" }, [
      make("strong", { text: label }),
      make("span", { className: "muted", text: kindText(device.kind) })
    ]);
    if (device.by_id) text.append(make("span", { className: "muted", text: String(device.by_id) }));
    if (device.in_use) text.append(make("span", { className: "hh-error", text: inUseText(device.in_use) }));
    const row = make("li", {}, [text]);
    if (selected) row.append(make("span", { className: "hh-selected", text: "Selected" }));
    row.append(button("Use this", () => saveSetting(String(device.by_id || device.path), ui.devicesStatus), {
      "aria-label": "Use " + label, hidden: !!device.in_use, disabled: saving || selected
    }));
    return row;
  }
  function automaticRow(devices, isAuto) {
    const pick = status?.auto_device ? devices.find(device => deviceMatches(device, status.auto_device)) : null;
    const row = make("li", {}, [
      make("div", { className: "hh-device-text" }, [
        make("strong", { text: "Automatic" }),
        make("span", { className: "muted", text: "Use the one programming cable that is plugged in and not in use." }),
        make("span", { className: "muted", text: status?.auto_device ? "Now: " + (pick?.label || status.auto_device) : status?.auto_problem || "" })
      ])
    ]);
    if (isAuto) row.append(make("span", { className: "hh-selected", text: "Selected" }));
    row.append(button("Automatic", () => saveSetting("auto", ui.devicesStatus), { disabled: saving || isAuto }));
    return row;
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

  // ---- Radio: the buttons, the steps for the chosen radio and which buttons may write

  function renderRadioArea() {
    renderRadios();
    renderSteps();
    setJobButtons();
  }
  function renderRadios() {
    const radios = radioList();
    const current = currentRadio();
    // Rebuild only when something changed, so a refresh does not take the keyboard focus away.
    const key = JSON.stringify([radios, current, radioSaving]);
    if (key === radiosKey) return;
    radiosKey = key;
    ui.radioList.replaceChildren(...radios.map(radio => radioRow(radio, String(radio.id) === current)));
  }
  function radioRow(radio, selected) {
    const label = String(radio.label || radio.id);
    const row = make("li", {}, [button(label, () => saveRadio(String(radio.id)), { "aria-label": "Use the " + label, disabled: radioSaving || selected })]);
    if (selected) row.append(make("span", { className: "hh-selected", text: "Selected" }));
    return row;
  }
  function renderSteps() {
    const steps = currentRadio() === "dm32" ? DM32_STEPS : STEPS;
    const key = steps.join("\n");
    if (key === stepsKey) return;
    stepsKey = key;
    ui.steps.replaceChildren(...steps.map(text => make("li", { text })));
  }
  // Another radio keeps the section but closes any open backup or template.
  function radioChanged() {
    closeBackupView();
    closeTemplate();
    renderBackups();
    renderTemplates();
  }
  async function saveRadio(id) {
    if (radioSaving) return;
    radioSaving = true;
    ui.radioStatus.textContent = "Saving…";
    renderRadios();
    // A status refresh already on its way would show the old setting; drop it.
    const sequence = ++statusSeq;
    try {
      const data = await request("/api/handheld/settings", { radio: id });
      if (sequence === statusSeq) renderStatus(data, false);
      else if (status && status.radio !== (data.radio || id)) {
        status.radio = data.radio || id;
        radioChanged();
      }
      ui.radioStatus.textContent = "Saved.";
    } catch (error) {
      ui.radioStatus.textContent = error.access ? "" : error.message;
    } finally {
      radioSaving = false;
      renderRadioArea();
      if (sequence === statusSeq) scheduleRefresh();
    }
  }

  // ---- Jobs: one runs at a time (a read, a write or a restore), followed with the same 1-second poll

  function jobRunning(job) {
    return !!job && job.state === "running";
  }
  function isWriteJob(job) {
    return !!job && (job.kind === "write" || job.kind === "restore");
  }
  function jobPanelVisible() {
    const job = status?.job;
    return !!job && (jobRunning(job) || String(job.id || "") !== dismissedJobId);
  }
  function setJobButtons() {
    if (!ui.readButton) return;
    const busy = jobRunning(status?.job) || starting;
    const radio = currentRadio();
    ui.readButton.disabled = busy;
    ui.writeButton.disabled = busy || !openView || radio !== "uv82";
    ui.writeRadioLine.hidden = radio === "uv82";
    ui.dmWriteButton.disabled = busy || !openView || radio !== "dm32";
    ui.dmWriteLine.hidden = radio === "dm32";
    // Restoring works only with the DM-32UV chosen.
    ui.root.querySelectorAll("[data-hh-restore]").forEach(node => { node.disabled = busy || radio !== "dm32"; });
  }
  function renderJob(job) {
    const running = jobRunning(job);
    if (status) status.job = job;
    setJobButtons();
    if (job) renderJobPanel(job);
    renderReadResult();
    renderLayout();
    if (running) {
      stopRefresh();
      watchJobId = String(job.id || "");
      schedulePoll();
      return;
    }
    stopPoll();
    scheduleRefresh();
    // Follow up only on a job this page watched, once: its backups are new.
    if (job && watchJobId && String(job.id || "") === watchJobId) {
      watchJobId = "";
      loadBackups();
    }
  }
  function jobTemplateName(job) {
    const id = String(job.template_id || "");
    const template = templates.find(item => String(item.id) === id) || (isOpen(id) ? openView.template : null);
    return template ? String(template.name || "") : writeTemplateName;
  }
  function jobTitle(job) {
    if (job.title) return String(job.title);
    if (job.kind === "restore") return "Restoring backup " + String(job.restore_backup_id || "");
    if (job.kind === "write") return "Writing " + jobTemplateName(job);
    return "Reading the radio";
  }
  function stageLabel(job) {
    if (job.stage === "before") return "Reading the radio before writing";
    if (job.stage === "write") return "Writing to the radio";
    if (job.stage === "check") return "Checking the radio";
    return isWriteJob(job) ? "Write progress" : "Download progress";
  }
  // Earlier steps are Done, the running one is Now; when the job is done every step is Done.
  function stepState(job, index) {
    if (job.state === "done") return "Done";
    const current = JOB_STEPS.findIndex(([stage]) => stage === job.stage);
    if (current < 0) return "";
    if (index < current) return "Done";
    return index === current && jobRunning(job) ? "Now" : "";
  }
  function renderJobPanel(job) {
    const running = jobRunning(job);
    const writes = isWriteJob(job);
    ui.jobTitle.textContent = jobTitle(job);
    ui.jobSteps.hidden = !writes;
    ui.jobStepItems.forEach((step, index) => {
      const state = writes ? stepState(job, index) : "";
      step.state.textContent = state;
      if (state === "Now") step.item.setAttribute("aria-current", "step");
      else step.item.removeAttribute("aria-current");
    });
    ui.jobProgress.hidden = !running;
    if (running) {
      const total = Number(job.total) || 1;
      ui.jobProgress.max = total;
      ui.jobProgress.value = Math.min(Number(job.done) || 0, total);
      ui.jobProgress.setAttribute("aria-label", stageLabel(job));
    }
    const failed = job.state === "failed";
    ui.jobMessage.textContent = failed ? "" : String(job.message || (running ? "Working…" : ""));
    ui.jobError.textContent = failed ? String(job.error || (writes ? "The write failed." : "The download failed.")) : "";
    ui.jobError.hidden = !failed;
    ui.jobBackups.hidden = !writes || running;
    if (writes && !running) {
      ui.jobBackups.replaceChildren(
        jobBackupLine("Backup before writing:", job.before_backup_id),
        jobBackupLine("Backup after writing:", job.after_backup_id)
      );
    }
    ui.jobDismiss.hidden = running;
  }
  function jobBackupLine(label, id) {
    if (!id) return make("p", { text: label + " none" });
    const when = backupDate(id);
    return make("p", {}, [
      label + " " + when,
      button("Show backup", () => openBackup(String(id)), { "aria-label": "Show the backup from " + when })
    ]);
  }
  function dismissJob() {
    const job = status?.job;
    if (!job || jobRunning(job)) return;
    dismissedJobId = String(job.id || "");
    renderLayout();
  }
  // After a read: "Saved a backup with <n> channels." and a Show backup button.
  function renderReadResult() {
    const job = status?.job;
    const id = job && !isWriteJob(job) && job.state === "done" && job.backup_id ? String(job.backup_id) : "";
    const backup = id ? findBackup(id) : null;
    readResultId = backup ? id : "";
    ui.readResult.hidden = !backup;
    if (backup) ui.readResultText.textContent = "Saved a backup with " + plural(Number(backup.channel_count) || 0, "channel", "channels") + ".";
  }
  function schedulePoll() {
    stopPoll();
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
  // Starts a read, write or restore; a refused start shows its sentence in statusNode.
  async function startJob(path, body, statusNode, startText) {
    if (starting || jobRunning(status?.job)) return;
    starting = true;
    // A status refresh on its way could show the old job and stop the job poll; drop it.
    ++statusSeq;
    stopRefresh();
    setJobButtons();
    statusNode.textContent = startText;
    try {
      const data = await request(path, body);
      starting = false;
      statusNode.textContent = "";
      const job = data.job || null;
      if (job) watchJobId = String(job.id || "");
      renderJob(job);
      if (active && job) ui.jobPanel.scrollIntoView({ block: "nearest" });
    } catch (error) {
      starting = false;
      setJobButtons();
      scheduleRefresh();
      statusNode.textContent = error.access ? "" : error.message;
      // Another job may already be running; follow it.
      if (error.status === 409 && active) pollJob();
    }
  }
  function startDownload() {
    startJob("/api/handheld/download", {}, ui.readStatus, "Starting the download…");
  }

  // ---- Backups

  async function loadBackups() {
    const sequence = ++backupsSeq;
    try {
      const data = await request("/api/handheld/backups");
      if (sequence !== backupsSeq) return;
      backups = listOf(data.backups).filter(item => item.id);
      ui.backupsStatus.textContent = "";
      renderBackups();
      renderReadResult();
      // The job panel names its backups by date, which comes from this list.
      if (status?.job) renderJobPanel(status.job);
    } catch (error) {
      if (sequence === backupsSeq && !error.access) ui.backupsStatus.textContent = error.message;
    }
  }
  // Only the selected radio's backups; a line says how many other radios' backups are hidden.
  function renderBackups() {
    const radio = currentRadio();
    const mine = backups.filter(backup => backupRadio(backup) === radio);
    const others = backups.length - mine.length;
    ui.backupsBody.replaceChildren(...mine.map(backupRow));
    if (!mine.length) {
      const row = make("tr");
      cell(row, "No backups for this radio yet.").colSpan = 4;
      ui.backupsBody.append(row);
    }
    ui.backupsHidden.textContent = others === 1 ? "1 backup from another radio is hidden. Choose that radio above to see it."
      : countText(others) + " backups from other radios are hidden. Choose that radio above to see them.";
    ui.backupsHidden.hidden = !others;
    renderSectionButtons();
    setJobButtons();
  }
  function backupRow(backup) {
    const dm32 = backupRadio(backup) === "dm32";
    const row = make("tr");
    const date = cell(row, dateText(backup.created), "hh-nowrap");
    if (backup.note) date.append(make("span", { className: "muted", text: String(backup.note) }));
    if (backup.complete === false) date.append(make("span", { className: "muted", text: "Partial backup" }));
    const firmware = cell(row, backup.firmware || "(none)");
    if (backup.known_model === false) {
      firmware.append(make("span", { className: "muted", text: dm32 ? "Not a tested DM-32UV firmware" : "Not a known UV-82 version" }));
    }
    cell(row, Number(backup.channel_count || 0).toLocaleString("en-US"), "hh-nowrap");
    row.append(make("td", {}, dm32 ? dm32BackupButtons(backup) : uv82BackupButtons(backup)));
    return row;
  }
  function uv82BackupButtons(backup) {
    const when = dateText(backup.created);
    const id = String(backup.id);
    const remove = button("Delete", () => deleteBackup(backup, remove), { "aria-label": "Delete backup from " + when });
    return [
      button("Show channels", () => { closeBackupView(); showChannels(id); }, { "aria-label": "Show channels from " + when }),
      button("Show settings", () => { closeBackupView(); showSettings(id); }, { "aria-label": "Show settings from " + when }),
      button("Make template", () => templateFromBackup(backup, ui.backupsStatus), { "aria-label": "Make a template from the backup from " + when }),
      remove
    ];
  }
  function dm32BackupButtons(backup) {
    const when = dateText(backup.created);
    const remove = button("Delete", () => deleteBackup(backup, remove), { "aria-label": "Delete backup from " + when });
    return [
      button("Show DM-32 backup", () => { closeBackupView(); showDmView(String(backup.id)); }, { "aria-label": "Show the DM-32 backup from " + when }),
      button("Make template", () => templateFromBackup(backup, ui.backupsStatus), { "aria-label": "Make a template from the backup from " + when }),
      button("Restore to radio", () => restoreBackup(backup, ui.backupsStatus), {
        "aria-label": "Restore the backup from " + when + " to the radio", "data-hh-restore": "1",
        disabled: currentRadio() !== "dm32" || jobRunning(status?.job) || starting
      }),
      remove
    ];
  }
  async function deleteBackup(backup, node) {
    const when = dateText(backup.created);
    if (!window.confirm("Delete the backup from " + when + "? The radio is not changed.")) return;
    node.disabled = true;
    ui.backupsStatus.textContent = "Deleting…";
    try {
      await request("/api/handheld/backups/delete", { id: backup.id });
      ui.backupsStatus.textContent = "Deleted the backup from " + when + ".";
      const id = String(backup.id);
      if (shownBackupId === id || settingsBackupId === id || dmViewBackupId === id) closeBackupView();
      backups = backups.filter(item => item.id !== backup.id);
      renderBackups();
      await loadBackups();
    } catch (error) {
      node.disabled = false;
      if (!error.access) ui.backupsStatus.textContent = error.message;
      if (error.status === 404) loadBackups();
    }
  }
  function restoreBackup(backup, statusNode) {
    if (currentRadio() !== "dm32" || starting || jobRunning(status?.job)) return;
    const when = dateText(backup.created);
    if (!window.confirm("Restore the backup from " + when + " to the DM-32UV? This puts the radio's channels and zones back the way they were in this backup. PipBoy-Cache backs up the radio first and checks the result by reading it back.")) return;
    startJob("/api/handheld/backups/restore", { id: backup.id }, statusNode, "Starting the restore…");
  }

  // ---- One backup's view (replaces the list until "Back to backups")

  function backupViewOpen() {
    return !!(shownBackupId || settingsBackupId || dmViewBackupId);
  }
  function closeBackupView() {
    hideChannels();
    hideSettings();
    hideDmView();
    renderLayout();
  }
  // Opens a backup in the Backups section: a DM-32UV backup's view, or a UV-82 backup's channels and settings.
  function openBackup(id) {
    if (!id) return;
    const backup = findBackup(id);
    const radio = backup ? backupRadio(backup) : status?.job?.radio === "dm32" ? "dm32" : currentRadio();
    section = "backups";
    closeBackupView();
    if (radio === "dm32") showDmView(id);
    else {
      showChannels(id);
      showSettings(id);
    }
  }
  function scrollToBackupView() {
    if (active) ui.backupView.scrollIntoView({ block: "nearest" });
  }

  function hideChannels() {
    ++channelsSeq;
    shownBackupId = "";
    shownChannels = null;
    ui.channelsBody.replaceChildren();
  }
  async function showChannels(id, stay) {
    const sequence = ++channelsSeq;
    shownBackupId = id;
    renderLayout();
    ui.channelsStatus.textContent = "Loading channels…";
    try {
      const data = await request("/api/handheld/backups/channels?id=" + encodeURIComponent(id));
      if (sequence !== channelsSeq) return;
      ui.channelsStatus.textContent = "";
      renderChannels(data);
      if (!stay) scrollToBackupView();
    } catch (error) {
      if (sequence !== channelsSeq) return;
      ui.channelsBody.replaceChildren();
      ui.channelsSummary.textContent = "";
      shownChannels = null;
      ui.warning.hidden = ui.unreadable.hidden = ui.channelsRules.hidden = ui.channelsRulesActions.hidden = true;
      if (!error.access) ui.channelsStatus.textContent = error.message;
    }
  }
  function channelCells(row, channel) {
    cell(row, channel.location, "hh-nowrap");
    const name = cell(row, channel.name);
    for (const note of Array.isArray(channel.notes) ? channel.notes : []) name.append(make("span", { className: "muted", text: note }));
    cell(row, mhz(channel.rx_mhz), "hh-nowrap");
    cell(row, transmitText(channel), "hh-nowrap");
    cell(row, toneText(channel));
    cell(row, powerText(channel), "hh-nowrap");
    cell(row, channel.mode);
    cell(row, channel.scan ? "Yes" : "No");
  }
  function rulesLine(issues) {
    if (!issues) return "";
    if (!issues.length) return "Rules check: every channel follows the rules for your license.";
    return issues.length === 1 ? "Rules check: 1 channel may break the rules for your license."
      : "Rules check: " + countText(issues.length) + " channels may break the rules for your license.";
  }
  function renderChannels(data) {
    const backup = data.backup || {};
    const channels = listOf(data.channels);
    const unreadable = Array.isArray(data.unreadable) ? data.unreadable : [];
    ui.channelsTitle.textContent = "Channels in the backup from " + dateText(backup.created);
    ui.channelsSummary.textContent = plural(channels.length, "channel", "channels") +
      (backup.firmware ? ". Firmware " + backup.firmware + "." : ".");
    ui.warning.textContent = data.warning || "";
    ui.warning.hidden = !data.warning;
    shownChannels = data;
    const issues = ruleIssues(data.rules);
    ui.channelsRules.textContent = rulesLine(issues);
    ui.channelsRules.hidden = !issues;
    ui.channelsRulesActions.hidden = !issues || !issues.length;
    ui.unreadable.textContent = unreadable.length
      ? "These locations could not be read and are not shown: " + unreadable.join(", ") + "." : "";
    ui.unreadable.hidden = !unreadable.length;
    ui.channelsBody.replaceChildren();
    for (const channel of channels) {
      const row = make("tr");
      channelCells(row, channel);
      ui.channelsBody.append(row);
    }
    if (!channels.length) {
      const row = make("tr");
      cell(row, "This backup has no channels.").colSpan = 8;
      ui.channelsBody.append(row);
    }
  }

  function hideSettings() {
    ++settingsSeq;
    settingsBackupId = "";
    ui.settingsGroups.replaceChildren();
  }
  async function showSettings(id) {
    const sequence = ++settingsSeq;
    settingsBackupId = id;
    renderLayout();
    ui.settingsStatus.textContent = "Loading settings…";
    try {
      const data = await request("/api/handheld/backups/settings?id=" + encodeURIComponent(id));
      if (sequence !== settingsSeq) return;
      ui.settingsStatus.textContent = "";
      renderSettings(data);
      if (!shownBackupId) scrollToBackupView();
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
    const settings = listOf(data.settings);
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
        make("table", { className: "hh-settings" }, [headRow(["Setting", "Value"]), body])
      );
    }
    if (!groups.size) ui.settingsGroups.append(make("p", { text: "This backup has no settings." }));
  }

  // ---- DM-32UV backup view

  function hideDmView() {
    ++dmViewSeq;
    dmViewBackupId = "";
    dmViewBackup = null;
    ui.dmActions.hidden = true;
    ui.dmStatus.textContent = "";
    ui.dmBody.replaceChildren();
  }
  async function showDmView(id) {
    const sequence = ++dmViewSeq;
    dmViewBackupId = id;
    dmViewBackup = null;
    ui.dmActions.hidden = true;
    renderLayout();
    ui.dmStatus.textContent = "Loading the backup…";
    try {
      const data = await request("/api/handheld/backups/dm32?id=" + encodeURIComponent(id));
      if (sequence !== dmViewSeq) return;
      ui.dmStatus.textContent = "";
      renderDmView(data);
      dmViewBackup = data.backup && data.backup.id ? data.backup : findBackup(id);
      ui.dmActions.hidden = !dmViewBackup;
      setJobButtons();
      scrollToBackupView();
    } catch (error) {
      if (sequence !== dmViewSeq) return;
      ui.dmBody.replaceChildren();
      ui.dmSummary.textContent = "";
      ui.dmWarning.hidden = true;
      if (!error.access) ui.dmStatus.textContent = error.message;
      if (error.status === 404) loadBackups();
    }
  }
  function renderDmView(data) {
    const backup = data.backup || {};
    const channels = listOf(data.channels);
    ui.dmSummary.textContent = "From the backup of " + dateText(backup.created) + ". " + plural(channels.length, "channel", "channels") + ".";
    ui.dmWarning.textContent = data.warning || "";
    ui.dmWarning.hidden = !data.warning;
    ui.dmBody.replaceChildren(
      ...dmInfoPart(listOf(data.info)),
      ...dmChannelsPart(channels),
      ...dmZonesPart(listOf(data.zones), channels),
      ...dmTalkGroupsPart(listOf(data.talk_groups)),
      ...dmRadioIdsPart(listOf(data.radio_ids))
    );
  }
  function textCell(value) {
    return make("td", { text: value === null || value === undefined ? "" : String(value) });
  }
  // A table that scrolls sideways in its own box; null values are empty cells.
  function dmTable(className, headers, rows) {
    return tableWrap(className, headers, make("tbody", {}, rows.map(values => make("tr", {}, values.map(textCell)))));
  }
  // A heading, then the table, or the "No ..." line when there are no rows.
  function dmPart(title, emptyText, className, headers, rows) {
    return [make("h3", { text: title }), rows.length ? dmTable(className, headers, rows) : make("p", { text: emptyText })];
  }
  function dmInfoPart(info) {
    return [make("h3", { text: "Radio information" }),
      dmTable("hh-dmv-small", ["Setting", "Value"], info.map(item => [item.name, item.value]))];
  }
  function timeSlotText(slot) {
    return slot === null || slot === undefined ? null : "TS " + slot;
  }
  function talkGroupText(group) {
    if (group && typeof group === "object") return group.name ?? null;
    return group;
  }
  function dmChannelValues(channel) {
    return [
      channel.number, channel.name, channel.mode, channel.rx_mhz, channel.tx_mhz, channel.rx_tone, channel.tx_tone,
      channel.power, channel.bandwidth, channel.color_code, timeSlotText(channel.time_slot),
      talkGroupText(channel.talk_group), channel.receive_only ? "Yes" : "No"
    ];
  }
  function dmChannelsPart(channels) {
    return dmPart("Channels", "No channels.", "hh-dmv-channels", DM32_CHANNEL_COLUMNS, channels.map(dmChannelValues));
  }
  // One line per zone: "<name> (<count> channels): <number> <name>, ...".
  function zoneText(zone, names) {
    const numbers = Array.isArray(zone.channels) ? zone.channels : [];
    const members = numbers.map(number => {
      const name = names.get(Number(number));
      return name ? number + " " + name : String(number);
    });
    return String(zone.name || "") + " (" + numbers.length + " channels):" + (members.length ? " " + members.join(", ") : "");
  }
  function dmZonesPart(zones, channels) {
    const names = new Map(channels.map(channel => [Number(channel.number), String(channel.name || "")]));
    const lines = zones.map(zone => make("p", { text: zoneText(zone, names) }));
    return [make("h3", { text: "Zones" }), lines.length ? make("div", { className: "hh-dmv-zones" }, lines) : make("p", { text: "No zones." })];
  }
  function dmTalkGroupsPart(groups) {
    return dmPart("Talk groups", "No talk groups.", "hh-dmv-small", ["Name", "Number", "Type"],
      groups.map(group => [group.name, group.number, group.call_type]));
  }
  function dmRadioIdsPart(ids) {
    return dmPart("Radio IDs", "No radio IDs.", "hh-dmv-small", ["Name", "ID"], ids.map(item => [item.name, item.id]));
  }

  // ---- Templates list

  async function loadTemplates() {
    const sequence = ++templatesSeq;
    try {
      const data = await request("/api/handheld/templates");
      if (sequence !== templatesSeq) return;
      templates = listOf(data.templates).filter(item => item.id);
      renderTemplates();
    } catch (error) {
      if (sequence === templatesSeq && !error.access) ui.templatesStatus.textContent = error.message;
    }
  }
  // Only the selected radio's templates; a new empty template is always a UV-82 template.
  function renderTemplates() {
    const radio = currentRadio();
    const mine = templates.filter(template => templateRadio(template) === radio);
    ui.templatesLine.textContent = radio === "dm32" ? DM32_TEMPLATES_LINE : UV82_TEMPLATES_LINE;
    ui.newTemplateActions.hidden = radio !== "uv82";
    ui.templatesBody.replaceChildren(...mine.map(templateRow));
    if (!mine.length) {
      const row = make("tr");
      cell(row, "No templates yet.").colSpan = 5;
      ui.templatesBody.append(row);
    }
    renderSectionButtons();
    if (openView && viewRadio(openView) === "dm32") renderImportChoices();
  }
  function templateRow(template) {
    const row = make("tr");
    const name = cell(row, template.name);
    if (template.source_backup) name.append(make("span", { className: "muted", text: "From the backup from " + backupDate(template.source_backup) }));
    const warnings = Number(template.tx_warnings) || 0;
    if (warnings) name.append(make("span", { className: "muted", text: warningCountText(warnings) }));
    cell(row, Number(template.channel_count || 0).toLocaleString("en-US"), "hh-nowrap");
    const issues = template.issues;
    cell(row, typeof issues !== "number" ? "" : issues ? plural(issues, "issue", "issues") : "OK", "hh-nowrap");
    cell(row, dateText(template.updated), "hh-nowrap");
    const label = String(template.name || "");
    row.append(make("td", {}, [
      button("Open", () => openTemplate(template), { "aria-label": "Open the template " + label }),
      button("Rename", () => renameTemplate(template), { "aria-label": "Rename the template " + label }),
      button("Delete", () => deleteTemplate(template), { "aria-label": "Delete the template " + label })
    ]));
    return row;
  }
  // Runs one template request at a time; errors go to statusNode.
  async function templateAction(statusNode, work, doneText) {
    if (templateBusy) return;
    templateBusy = true;
    statusNode.textContent = "Working…";
    try {
      await work();
      statusNode.textContent = doneText || "";
    } catch (error) {
      statusNode.textContent = error.access ? "" : error.message;
      if (error.status === 404) loadTemplates();
    } finally {
      templateBusy = false;
    }
  }
  // A change to the open template: shows the answer if that template is still open.
  async function postTemplate(path, body) {
    const view = await request(path, body);
    if (isOpen(body.id)) showTemplate(view);
    loadTemplates();
    return view;
  }
  function askTemplateName(defaultName) {
    const name = window.prompt("Name for the template (up to 40 characters):", defaultName);
    return name === null ? null : name.trim();
  }
  // Makes a template and opens it in the Templates section.
  function createTemplate(statusNode, body, doneText) {
    templateAction(statusNode, async () => {
      showTemplate(await request("/api/handheld/templates/create", body));
      loadTemplates();
      editorStatus().textContent = doneText;
      scrollToEditor();
    }, "");
  }
  function newEmptyTemplate() {
    const name = askTemplateName("New template");
    if (name === null) return;
    createTemplate(ui.templatesStatus, { name }, "Made the template \"" + name + "\".");
  }
  function templateFromBackup(backup, statusNode) {
    const when = dateText(backup.created);
    const name = askTemplateName("From backup " + when);
    if (name === null) return;
    createTemplate(statusNode, { name, backup_id: backup.id }, "Made the template \"" + name + "\" from the backup from " + when + ".");
  }
  function openTemplate(template) {
    templateAction(ui.templatesStatus, async () => {
      showTemplate(await request("/api/handheld/templates/get?id=" + encodeURIComponent(template.id)));
      scrollToEditor();
    }, "");
  }
  function renameTemplate(template) {
    const name = window.prompt("New name for the template (up to 40 characters):", String(template.name || ""));
    if (name === null) return;
    templateAction(ui.templatesStatus, async () => {
      const view = await request("/api/handheld/templates/rename", { id: template.id, name: name.trim() });
      if (isOpen(template.id)) showTemplate(view);
      await loadTemplates();
    }, "Renamed the template.");
  }
  function deleteTemplate(template) {
    if (!window.confirm("Delete the template \"" + template.name + "\"? The radio is not changed.")) return;
    templateAction(ui.templatesStatus, async () => {
      await request("/api/handheld/templates/delete", { id: template.id });
      if (isOpen(template.id)) closeTemplate();
      templates = templates.filter(item => item.id !== template.id);
      renderTemplates();
      await loadTemplates();
    }, "Deleted the template \"" + template.name + "\".");
  }

  // ---- The open template (either radio)

  function isOpen(id) {
    return !!openView && String(openView.template?.id) === String(id);
  }
  function editorStatus() {
    return openView && viewRadio(openView) === "dm32" ? ui.dmEditStatus : ui.templateStatus;
  }
  function scrollToEditor() {
    if (active && openView) ui.templateEditor.scrollIntoView({ block: "nearest" });
  }
  function showTemplate(view) {
    if (!view || typeof view !== "object" || !view.template) return;
    // A form left open for another template must not save into this one.
    if (!isOpen(view.template.id)) resetEditors();
    openView = view;
    ++templateSeq;
    section = "templates";
    placeRules();
    if (viewRadio(view) === "dm32") renderDmTemplate();
    else renderTemplate();
    setJobButtons();
    renderLayout();
  }
  function closeTemplate() {
    ++templateSeq;
    openView = null;
    resetEditors();
    ui.templateBody.replaceChildren();
    ui.dmChannelsBody.replaceChildren();
    setJobButtons();
    renderLayout();
  }
  function resetEditors() {
    closeChannelForm();
    closeDmForm();
    resetExport();
    clearImport();
    ui.templateStatus.textContent = ui.dmEditStatus.textContent = ui.rulesStatus.textContent = "";
  }
  // The rules check moves into the open editor; a DM-32UV template's issues name channel numbers.
  function placeRules() {
    const dm = viewRadio(openView) === "dm32";
    (dm ? ui.dmRulesSlot : ui.uvRulesSlot).append(ui.rulesSection);
    ui.rulesFirstHead.textContent = dm ? "Number" : "Location";
  }
  function issueCount(view) {
    const ruleList = ruleIssues(view.rules);
    return ruleList ? ruleList.length : Number(view.template?.issues) || 0;
  }
  function issuesConfirmLine(view) {
    const issues = issueCount(view);
    if (issues === 1) return "1 channel may break the rules (see Rules check).";
    return issues > 1 ? countText(issues) + " channels may break the rules (see Rules check)." : "";
  }
  // Write to radio, for either radio: the service backs up, writes and reads back.
  function startWrite() {
    const view = openView;
    if (!view || starting || jobRunning(status?.job)) return;
    const dm = viewRadio(view) === "dm32";
    if (currentRadio() !== (dm ? "dm32" : "uv82")) return;
    if (!window.confirm(dm ? dmWriteConfirmText(view) : writeConfirmText(view))) return;
    writeTemplateName = String(view.template?.name || "");
    startJob("/api/handheld/templates/write", { id: view.template.id }, dm ? ui.dmEditStatus : ui.templateStatus, "Starting the write…");
  }

  // ---- Rules check

  // The issues of a rules JSON, or null when there is none.
  function ruleIssues(rules) {
    if (!rules || typeof rules !== "object" || !Array.isArray(rules.issues)) return null;
    return listOf(rules.issues);
  }
  function issueLocations(issues) {
    return [...new Set(issues.map(issue => Number(issue.location)))];
  }
  function currentLicense() {
    const license = openView?.rules?.license || status?.license;
    return LICENSES.some(([value]) => value === license) ? license : "none";
  }
  function renderRules() {
    ui.license.value = currentLicense();
    const issues = ruleIssues(openView.rules);
    ui.rulesBody.replaceChildren();
    ui.rulesTable.hidden = !issues || !issues.length;
    if (!issues) {
      ui.rulesSummary.textContent = "";
      return;
    }
    ui.rulesSummary.textContent = !issues.length ? "Every channel follows the rules for your license."
      : issues.length === 1 ? "1 channel may break the rules:" : countText(issues.length) + " channels may break the rules:";
    for (const issue of issues) {
      const location = Number(issue.location);
      const row = make("tr");
      cell(row, location, "hh-nowrap");
      cell(row, issue.name);
      cell(row, mhz(issue.tx_mhz), "hh-nowrap");
      cell(row, issue.reason, "hh-reason");
      row.append(make("td", { className: "hh-row-actions" }, [
        button("Make receive only", () => makeReceiveOnly([location]), { "aria-label": "Make channel " + location + " receive only" })
      ]));
      ui.rulesBody.append(row);
    }
  }
  function makeReceiveOnly(locations) {
    if (!openView || !locations.length) return;
    const id = openView.template.id;
    // A form left open would save the old transmit frequency back.
    closeChannelForm();
    closeDmForm();
    templateAction(ui.rulesStatus,
      () => postTemplate("/api/handheld/templates/receive_only", { id, locations }),
      locations.length === 1 ? "Channel " + locations[0] + " is now receive only."
        : plural(locations.length, "channel is", "channels are") + " now receive only.");
  }
  function makeAllReceiveOnly() {
    const locations = issueLocations((openView && ruleIssues(openView.rules)) || []);
    if (!locations.length) return;
    if (!window.confirm("Make " + plural(locations.length, "channel", "channels") + " receive only (" + locations.join(", ") +
        ")? Only their transmit frequency is removed; everything else stays the same. The radio is not changed until you write the template.")) return;
    makeReceiveOnly(locations);
  }
  async function saveLicense() {
    if (!openView) return;
    const license = ui.license.value;
    const id = openView.template.id;
    const label = (LICENSES.find(([value]) => value === license) || ["", license])[1];
    await templateAction(ui.rulesStatus, async () => {
      // A status refresh already on its way would show the old setting; drop it.
      const sequence = ++statusSeq;
      try {
        const data = await request("/api/handheld/settings", { license });
        if (sequence === statusSeq) renderStatus(data, false);
        else if (status) status.license = license;
      } finally {
        if (sequence === statusSeq) scheduleRefresh();
      }
      const view = await request("/api/handheld/templates/get?id=" + encodeURIComponent(id));
      if (isOpen(id)) showTemplate(view);
      loadTemplates();
      if (shownBackupId) showChannels(shownBackupId, true);
    }, "Saved. Checked again for: " + label + ".");
    // A refused or skipped change shows the license in use again.
    if (openView) ui.license.value = currentLicense();
  }
  // A new template from the shown backup, with every channel that may break the rules made receive only.
  function rulesTemplateFromBackup() {
    const data = shownChannels;
    const backup = data && data.backup;
    if (!backup || !backup.id) return;
    const when = dateText(backup.created);
    const name = askTemplateName("Rules-checked " + when);
    if (name === null) return;
    templateAction(ui.channelsStatus, async () => {
      const made = await request("/api/handheld/templates/create", { name, backup_id: backup.id });
      showTemplate(made);
      loadTemplates();
      // The new template is checked with the same license as the backup; its issues are the backup's.
      const locations = issueLocations(ruleIssues(made.rules) || ruleIssues(data.rules) || []);
      if (locations.length) await postTemplate("/api/handheld/templates/receive_only", { id: made.template.id, locations });
      ui.templateStatus.textContent = "Made the template \"" + name + "\" from the backup from " + when + ". Every channel that may break the rules is now receive only.";
      scrollToEditor();
    }, "");
  }

  // ---- UV-82 template editor

  // The empty locations of the open template (the API's "free" is only a count).
  function freeLocations() {
    const used = new Set();
    for (const channel of listOf(openView?.channels)) used.add(Number(channel.location));
    for (const location of Array.isArray(openView?.unreadable) ? openView.unreadable : []) used.add(Number(location));
    const free = [];
    for (let location = 0; location < 128; location += 1) if (!used.has(location)) free.push(location);
    return free;
  }
  function templateSummary(meta, free) {
    const warnings = Number(meta.tx_warnings) || 0;
    return plural(Number(meta.channel_count) || 0, "channel", "channels") + ", " +
      plural(free.length, "free location", "free locations") + ". " +
      (meta.source_backup ? "Made from the backup from " + backupDate(meta.source_backup) + ". " : "") +
      "Updated " + dateText(meta.updated) + "." + (warnings ? " " + warningCountText(warnings) : "");
  }
  function renderTemplate() {
    const meta = openView.template || {};
    const channels = listOf(openView.channels);
    const unreadable = Array.isArray(openView.unreadable) ? openView.unreadable : [];
    const free = freeLocations();
    ui.templateTitle.textContent = String(meta.name || "Template");
    ui.templateSummary.textContent = templateSummary(meta, free);
    ui.addChannel.disabled = !free.length;
    ui.templateUnreadable.textContent = unreadable.length
      ? "Unreadable channel locations: " + unreadable.join(", ") + ". Their stored bytes are kept and written back unchanged." : "";
    ui.templateUnreadable.hidden = !unreadable.length;
    renderRules();
    ui.templateBody.replaceChildren();
    for (const channel of channels) ui.templateBody.append(...templateRows(channel));
    if (!channels.length) {
      const row = make("tr");
      cell(row, "This template has no channels. Select Add channel to add one.").colSpan = 9;
      ui.templateBody.append(row);
    }
  }
  function warningRow(text, columns) {
    return make("tr", {}, [make("td", { className: "hh-tx-warning", colspan: String(columns) }, [make("span", { text: String(text) })])]);
  }
  function templateRows(channel) {
    const location = Number(channel.location);
    const row = make("tr");
    channelCells(row, channel);
    row.append(make("td", { className: "hh-row-actions" }, [
      button("Edit", () => openChannelForm(channel), { "aria-label": "Edit channel " + location }),
      button("Move up", () => moveChannel(location, location - 1), { "aria-label": "Move channel " + location + " up", disabled: location <= 0 }),
      button("Move down", () => moveChannel(location, location + 1), { "aria-label": "Move channel " + location + " down", disabled: location >= 127 }),
      button("Move to", () => moveChannelTo(location), { "aria-label": "Move channel " + location + " to another location" }),
      button("Remove", () => removeChannel(channel), { "aria-label": "Remove channel " + location })
    ]));
    if (!channel.tx_warning) return [row];
    row.className = "hh-has-warning";
    return [row, warningRow(channel.tx_warning, 9)];
  }
  function writeConfirmText(view) {
    const meta = view.template || {};
    const lines = ["Write the template \"" + meta.name + "\" to the radio? This replaces all 128 channels and names on the radio. PipBoy-Cache backs up the radio first and checks the result by reading it back."];
    const channels = Array.isArray(view.channels) ? view.channels.length : 0;
    if (!(Number(meta.channel_count) || channels)) lines.push("This template is empty: writing it removes every channel from the radio.");
    const warnings = Number(meta.tx_warnings) || 0;
    if (warnings > 0) lines.push(warningCountText(warnings));
    const issues = issuesConfirmLine(view);
    if (issues) lines.push(issues);
    return lines.join("\n\n");
  }
  function moveChannel(from, to) {
    if (!openView) return;
    const id = openView.template.id;
    const swap = !freeLocations().includes(to);
    closeChannelForm();
    templateAction(ui.templateStatus,
      () => postTemplate("/api/handheld/templates/move", { id, from, to }),
      swap ? "Swapped channel locations " + from + " and " + to + "." : "Moved channel " + from + " to " + to + ".");
  }
  function moveChannelTo(from) {
    const answer = window.prompt("Move channel " + from + " to which location (0-127)? If that location has a channel, the two swap.", String(from));
    if (answer === null) return;
    const to = parseLocation(answer);
    if (to === null) {
      ui.templateStatus.textContent = LOCATION_ERROR;
      return;
    }
    if (to !== from) moveChannel(from, to);
  }
  function removeChannel(channel) {
    if (!openView) return;
    const id = openView.template.id;
    const location = Number(channel.location);
    const name = channel.name ? " (" + channel.name + ")" : "";
    if (!window.confirm("Remove channel " + location + name + " from this template? The radio is not changed until you write the template.")) return;
    closeChannelForm();
    templateAction(ui.templateStatus,
      () => postTemplate("/api/handheld/templates/remove", { id, location }),
      "Removed channel " + location + ".");
  }

  // Export for the DM-32
  function resetExport() {
    ++dm32Seq;
    dm32Busy = false;
    ui.dm32Button.disabled = false;
    ui.dm32Status.textContent = "";
    ui.dm32Error.hidden = true;
    ui.dm32Result.hidden = true;
    ui.dm32Result.replaceChildren();
  }
  function renderExport(data, filename) {
    const count = Number(data.count) || 0;
    const forbidTx = Number(data.forbid_tx) || 0;
    const skipped = listOf(data.skipped);
    const changes = listOf(data.changes);
    const nodes = [make("p", { text: "Exported " + plural(count, "channel", "channels") + " to " + filename + "." })];
    if (forbidTx > 0) nodes.push(make("p", { text: countText(forbidTx) + " are receive only (Forbid TX)." }));
    if (skipped.length) nodes.push(make("p", { text: "Left out: " }), exportList(skipped, "reason"));
    if (changes.length) nodes.push(exportList(changes, "change"));
    ui.dm32Result.replaceChildren(...nodes);
    ui.dm32Result.hidden = false;
  }
  // Frees the last file's object URL; the link's download has started by then.
  function revokeExportUrl() {
    clearTimeout(dm32Timer);
    dm32Timer = null;
    if (dm32Url) URL.revokeObjectURL(dm32Url);
    dm32Url = "";
  }
  function saveCsv(text, filename) {
    revokeExportUrl();
    dm32Url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
    const link = document.createElement("a");
    link.href = dm32Url;
    link.download = filename;
    link.hidden = true;
    document.body.append(link);
    link.click();
    link.remove();
    dm32Timer = setTimeout(revokeExportUrl, 1000);
  }
  async function downloadDm32() {
    if (!openView || dm32Busy) return;
    const sequence = ++dm32Seq;
    const id = openView.template.id;
    // The service checks the number; send what was typed.
    const start = String(ui.dm32Start.value || "").trim();
    const forbid = ui.dm32Forbid.checked ? "1" : "0";
    dm32Busy = true;
    ui.dm32Button.disabled = true;
    ui.dm32Status.textContent = "Making the file…";
    ui.dm32Error.hidden = true;
    ui.dm32Result.hidden = true;
    try {
      const data = await request("/api/handheld/templates/dm32?id=" + encodeURIComponent(id) +
        "&start=" + encodeURIComponent(start) + "&forbid=" + forbid);
      if (sequence !== dm32Seq) return;
      const filename = String(data.filename || "template-dm32.csv");
      saveCsv(String(data.csv || ""), filename);
      ui.dm32Status.textContent = "";
      renderExport(data, filename);
    } catch (error) {
      if (sequence !== dm32Seq) return;
      ui.dm32Status.textContent = "";
      if (!error.access) {
        ui.dm32Error.textContent = error.message;
        ui.dm32Error.hidden = false;
      }
      if (error.status === 404) loadTemplates();
    } finally {
      if (sequence === dm32Seq) {
        dm32Busy = false;
        ui.dm32Button.disabled = false;
      }
    }
  }

  // UV-82 channel form
  function toneValue(value) {
    const number = Number(value);
    return TONES.find(tone => Math.abs(Number(tone) - number) < 0.051) || "88.5";
  }
  function channelToFields(channel) {
    const duplex = ["", "+", "-", "split", "off"].includes(channel.duplex) ? channel.duplex : "";
    return {
      name: String(channel.name || ""),
      rx_mhz: mhz(channel.rx_mhz),
      duplex,
      offset_mhz: duplex === "+" || duplex === "-" ? mhz(channel.offset_mhz) : CHANNEL_DEFAULTS.offset_mhz,
      tx_mhz: duplex === "split" ? mhz(channel.tx_mhz) : "",
      tone_mode: channel.tone_mode || "",
      rtone: channel.rtone ?? CHANNEL_DEFAULTS.rtone,
      ctone: channel.ctone ?? CHANNEL_DEFAULTS.ctone,
      dtcs: channel.dtcs ?? CHANNEL_DEFAULTS.dtcs,
      rx_dtcs: channel.rx_dtcs ?? CHANNEL_DEFAULTS.rx_dtcs,
      dtcs_polarity: channel.dtcs_polarity || "NN",
      cross_mode: channel.tone_mode === "Cross" && channel.cross_mode ? channel.cross_mode : CHANNEL_DEFAULTS.cross_mode,
      power: channel.power === "Low" ? "Low" : "High",
      mode: channel.mode === "NFM" ? "NFM" : "FM",
      scan: !!channel.scan,
      bcl: !!channel.bcl
    };
  }
  function setSelect(select, value, fallback) {
    select.value = String(value);
    if (select.value !== String(value)) select.value = String(fallback);
  }
  function fillForm(fields) {
    const f = ui.form;
    f.name.value = fields.name;
    f.rx.value = fields.rx_mhz;
    setSelect(f.duplex, fields.duplex, "");
    f.offset.value = fields.offset_mhz;
    f.tx.value = fields.tx_mhz;
    setSelect(f.toneMode, fields.tone_mode, "");
    setSelect(f.rtone, toneValue(fields.rtone), "88.5");
    setSelect(f.ctone, toneValue(fields.ctone), "88.5");
    setSelect(f.dtcs, fields.dtcs, "23");
    setSelect(f.rxDtcs, fields.rx_dtcs, "23");
    setSelect(f.polarity, fields.dtcs_polarity, "NN");
    setSelect(f.cross, fields.cross_mode, "Tone->Tone");
    setSelect(f.power, fields.power, "High");
    setSelect(f.mode, fields.mode, "FM");
    f.scan.checked = !!fields.scan;
    f.bcl.checked = !!fields.bcl;
  }
  // Shows the offset only for + and -, the transmit frequency only for Split, and the tone fields the tone mode uses.
  function updateFormFields() {
    const f = ui.form;
    const duplex = f.duplex.value;
    const mode = f.toneMode.value;
    const cross = mode === "Cross";
    const [tx, rx] = cross ? f.cross.value.split("->") : ["", ""];
    ui.fields.offset.hidden = duplex !== "+" && duplex !== "-";
    ui.fields.tx.hidden = duplex !== "split";
    ui.fields.cross.hidden = !cross;
    ui.fields.rtone.hidden = !(mode === "Tone" || tx === "Tone");
    ui.fields.ctone.hidden = !(mode === "TSQL" || rx === "Tone");
    ui.fields.dtcs.hidden = !(mode === "DTCS" || tx === "DTCS");
    ui.fields.rxDtcs.hidden = rx !== "DTCS";
    ui.fields.polarity.hidden = !(mode === "DTCS" || tx === "DTCS" || rx === "DTCS");
  }
  function openChannelForm(channel) {
    if (!openView) return;
    const free = freeLocations();
    const location = channel ? Number(channel.location) : free[0];
    if (location === undefined) {
      ui.templateStatus.textContent = "All 128 channel locations are in use. Remove a channel first.";
      return;
    }
    editLocation = channel ? location : null;
    fillForm(channel ? channelToFields(channel) : CHANNEL_DEFAULTS);
    ui.form.location.value = String(location);
    ui.form.location.disabled = !!channel;
    ui.formTitle.textContent = channel ? "Edit channel " + location : "Add channel";
    ui.formError.hidden = true;
    ui.channelForm.hidden = false;
    updateFormFields();
    ui.channelForm.scrollIntoView({ block: "nearest" });
    (channel ? ui.form.name : ui.form.location).focus();
  }
  function closeChannelForm() {
    editLocation = null;
    ui.channelForm.hidden = true;
    ui.formError.hidden = true;
  }
  // Frequencies go as strings, tones and codes as numbers, Scan and Busy channel lockout as booleans.
  function collectFields() {
    const f = ui.form;
    const duplex = f.duplex.value;
    return {
      name: f.name.value,
      rx_mhz: f.rx.value.trim(),
      duplex,
      offset_mhz: duplex === "+" || duplex === "-" ? f.offset.value.trim() : "0",
      tx_mhz: duplex === "split" ? f.tx.value.trim() : null,
      tone_mode: f.toneMode.value,
      rtone: Number(f.rtone.value),
      ctone: Number(f.ctone.value),
      dtcs: Number(f.dtcs.value),
      rx_dtcs: Number(f.rxDtcs.value),
      dtcs_polarity: f.polarity.value,
      cross_mode: f.cross.value,
      power: f.power.value,
      mode: f.mode.value,
      scan: f.scan.checked,
      bcl: f.bcl.checked
    };
  }
  function showFormError(node, text) {
    node.textContent = text;
    node.hidden = !text;
  }
  async function saveChannel(event) {
    event.preventDefault();
    if (!openView || templateBusy) return;
    const location = editLocation !== null ? editLocation : parseLocation(ui.form.location.value);
    if (location === null) return showFormError(ui.formError, LOCATION_ERROR);
    const free = freeLocations();
    if (editLocation === null && !free.includes(location) &&
        !window.confirm("Channel location " + location + " is already in use. Replace it?")) return;
    const id = openView.template.id;
    templateBusy = true;
    ui.formSave.disabled = true;
    showFormError(ui.formError, "");
    try {
      const view = await request("/api/handheld/templates/channel", { id, location, channel: collectFields() });
      if (isOpen(id)) showTemplate(view);
      closeChannelForm();
      ui.templateStatus.textContent = "Saved channel " + location + ".";
      loadTemplates();
    } catch (error) {
      if (!error.access) showFormError(ui.formError, error.message);
      if (error.status === 404) loadTemplates();
    } finally {
      templateBusy = false;
      ui.formSave.disabled = false;
    }
  }

  // ---- DM-32UV template editor

  function renderDmTemplate() {
    const meta = openView.template || {};
    const channels = listOf(openView.channels);
    const freeChannels = Number(openView.free_channels) || 0;
    const freeZones = Number(openView.free_zones) || 0;
    ui.dmTitle.textContent = String(meta.name || "Template");
    ui.dmSource.textContent = meta.source_backup ? "Made from the backup " + meta.source_backup + "." : "";
    ui.dmSource.hidden = !meta.source_backup;
    ui.dmRoom.textContent = "Room for " + countText(freeChannels) + " more channels and " + countText(freeZones) + " more zones.";
    ui.dmAddChannel.disabled = !freeChannels;
    renderRules();
    renderImportChoices();
    ui.dmChannelsBody.replaceChildren();
    for (const channel of channels) ui.dmChannelsBody.append(...dmTemplateRows(channel));
    if (!channels.length) {
      const row = make("tr");
      cell(row, "No channels.").colSpan = DM32_TEMPLATE_COLUMNS.length;
      ui.dmChannelsBody.append(row);
    }
    ui.dmZones.replaceChildren(...dmZonesPart(listOf(openView.zones), channels));
  }
  function dmTemplateValues(channel) {
    return [
      channel.number, channel.name, channel.mode, channel.rx_mhz, channel.tx_mhz, channel.rx_tone, channel.tx_tone,
      channel.power, channel.bandwidth, channel.scan ? "Yes" : "No", channel.receive_only ? "Yes" : "No"
    ];
  }
  // Analog channels can be edited and removed here; digital channels only with the CPS.
  function dmChannelActions(channel) {
    const number = Number(channel.number);
    if (!ANALOG_MODES.includes(channel.mode)) return [make("span", { className: "muted", text: "Change with the CPS" })];
    return [
      button("Edit", () => openDmForm(channel), { "aria-label": "Edit channel " + number }),
      button("Remove", () => removeDmChannel(channel), { "aria-label": "Remove channel " + number })
    ];
  }
  function dmTemplateRows(channel) {
    const row = make("tr", {}, dmTemplateValues(channel).map(textCell));
    row.append(make("td", { className: "hh-row-actions" }, dmChannelActions(channel)));
    if (!channel.tx_warning) return [row];
    row.className = "hh-has-warning";
    return [row, warningRow(channel.tx_warning, DM32_TEMPLATE_COLUMNS.length)];
  }
  function removeDmChannel(channel) {
    if (!openView) return;
    const id = openView.template.id;
    const number = Number(channel.number);
    const name = channel.name ? " " + channel.name : "";
    if (!window.confirm("Remove channel " + number + name + "? It is also taken out of every zone.")) return;
    closeDmForm();
    templateAction(ui.dmEditStatus,
      () => postTemplate("/api/handheld/templates/remove", { id, number }),
      "Removed channel " + number + ".");
  }
  function dmWriteConfirmText(view) {
    const lines = ["Write the template \"" + String(view.template?.name || "") + "\" to the DM-32UV? This replaces the radio's channels and zones with the ones in this template. PipBoy-Cache backs up the radio first and checks the result by reading it back."];
    const issues = issuesConfirmLine(view);
    if (issues) lines.push(issues);
    return lines.join("\n\n");
  }

  // Add channels from a UV-82 template
  function renderImportChoices() {
    const choices = templates.filter(template => templateRadio(template) === "uv82");
    const previous = ui.importSelect.value;
    ui.importSelect.replaceChildren(...choices.map(template => make("option", { value: String(template.id), text: String(template.name || template.id) })));
    if (choices.some(template => String(template.id) === previous)) ui.importSelect.value = previous;
    ui.importControls.hidden = !choices.length;
    ui.importEmpty.hidden = !!choices.length;
  }
  function clearImport() {
    ui.importStatus.textContent = "";
    ui.importResult.hidden = true;
    ui.importResult.replaceChildren();
  }
  function importChannels() {
    if (!openView || !ui.importSelect.value) return;
    const id = openView.template.id;
    const from = ui.importSelect.value;
    closeDmForm();
    clearImport();
    templateAction(ui.importStatus, async () => {
      const view = await postTemplate("/api/handheld/templates/import", { id, from });
      if (isOpen(id)) renderImportResult(view.import || {});
    }, "");
  }
  function importAddedText(result) {
    const added = Number(result.added) || 0;
    const first = Number(result.first_number) || 0;
    const zones = Array.isArray(result.zones) ? result.zones.map(String).join(", ") : "";
    const channels = added === 1 ? "1 channel (number " + first + ")"
      : countText(added) + " channels (numbers " + first + "-" + (first + added - 1) + ")";
    return "Added " + channels + " in the zone " + zones + ".";
  }
  function renderImportResult(result) {
    const changes = listOf(result.changes);
    const skipped = listOf(result.skipped);
    const nodes = [make("p", { text: importAddedText(result) })];
    if (changes.length) nodes.push(exportList(changes, "change"));
    if (skipped.length) nodes.push(make("p", { text: "Left out: " }), exportList(skipped, "reason"));
    ui.importResult.replaceChildren(...nodes);
    ui.importResult.hidden = false;
  }

  // DM-32UV channel form
  function dmChannelFields(channel) {
    const rx = channel.rx_mhz ?? "";
    let tx = channel.tx_mhz ?? "";
    // Transmitting on the receive frequency shows as an empty Transmit box.
    if (tx !== "" && Number(tx) === Number(rx)) tx = "";
    return {
      name: String(channel.name || ""),
      rx_mhz: String(rx),
      tx_mhz: String(tx),
      receive_only: !!channel.receive_only,
      scan: !!channel.scan,
      power: ["Low", "Medium", "High"].includes(channel.power) ? channel.power : "High",
      bandwidth: channel.bandwidth === "12.5 kHz" ? "12.5 kHz" : "25 kHz",
      rx_tone: String(channel.rx_tone || ""),
      tx_tone: String(channel.tx_tone || "")
    };
  }
  function fillDmForm(fields) {
    const d = ui.dmForm;
    d.name.value = fields.name;
    d.rx.value = fields.rx_mhz;
    d.tx.value = fields.tx_mhz;
    d.receiveOnly.checked = !!fields.receive_only;
    d.scan.checked = !!fields.scan;
    setSelect(d.power, fields.power, "High");
    setSelect(d.bandwidth, fields.bandwidth, "25 kHz");
    setSelect(d.rxTone, fields.rx_tone, "");
    setSelect(d.txTone, fields.tx_tone, "");
  }
  // "No zone" and every zone of the open template, for a new channel.
  function fillZoneChoices() {
    const zones = listOf(openView?.zones);
    ui.dmForm.zone.replaceChildren(
      make("option", { value: "", text: "No zone" }),
      ...zones.map(zone => make("option", { value: String(zone.number), text: String(zone.name || "Zone " + zone.number) }))
    );
  }
  function openDmForm(channel) {
    if (!openView) return;
    editNumber = channel ? Number(channel.number) : null;
    fillDmForm(channel ? dmChannelFields(channel) : DM32_DEFAULTS);
    ui.dmForm.number.value = channel ? String(editNumber) : "New channel";
    ui.dmZoneField.hidden = !!channel;
    if (!channel) fillZoneChoices();
    ui.dmFormTitle.textContent = channel ? "Edit channel " + editNumber : "Add channel";
    showFormError(ui.dmFormError, "");
    ui.dmChannelForm.hidden = false;
    ui.dmChannelForm.scrollIntoView({ block: "nearest" });
    ui.dmForm.name.focus();
  }
  function closeDmForm() {
    editNumber = null;
    ui.dmChannelForm.hidden = true;
    ui.dmFormError.hidden = true;
  }
  function collectDmFields() {
    const d = ui.dmForm;
    return {
      name: d.name.value,
      rx_mhz: d.rx.value.trim(),
      tx_mhz: d.tx.value.trim() || null,
      receive_only: d.receiveOnly.checked,
      scan: d.scan.checked,
      power: d.power.value,
      bandwidth: d.bandwidth.value,
      rx_tone: d.rxTone.value,
      tx_tone: d.txTone.value
    };
  }
  async function saveDmChannel(event) {
    event.preventDefault();
    if (!openView || templateBusy) return;
    const id = openView.template.id;
    const number = editNumber;
    const body = { id, channel: collectDmFields() };
    if (number !== null) body.number = number;
    else body.zone = ui.dmForm.zone.value ? Number(ui.dmForm.zone.value) : null;
    templateBusy = true;
    ui.dmFormSave.disabled = true;
    showFormError(ui.dmFormError, "");
    try {
      const view = await request("/api/handheld/templates/channel", body);
      if (isOpen(id)) showTemplate(view);
      closeDmForm();
      ui.dmEditStatus.textContent = number !== null ? "Saved channel " + number + "." : "Added the channel.";
      loadTemplates();
    } catch (error) {
      if (!error.access) showFormError(ui.dmFormError, error.message);
      if (error.status === 404) loadTemplates();
    } finally {
      templateBusy = false;
      ui.dmFormSave.disabled = false;
    }
  }

  // ---- Showing and hiding the tab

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
    revokeExportUrl();
  }

  window.PipBoyComms = window.PipBoyComms || {};
  window.PipBoyComms.handheld = { show, hide };
})();
