// Field Cache
// Copyright (c) 2026 Field Cache contributors.
// Settings > Comms > Repeaters: import repeater lists, edit repeaters, and save them to the PortaPack.
(() => {
  const MAX_FILE_BYTES = 2 * 1024 * 1024;
  const FREQ_NAME = /^[A-Za-z0-9_-]{1,32}$/;
  const MAX_FREQMAN_IDS = 500;
  const SEARCH_MS = 300;
  const MODES = ["FM", "NFM", "AM", "DMR", "DSTAR", "FUSION", "P25", "NXDN", "OTHER"];
  const ANALOG = ["FM", "NFM", "AM"];
  const MODE_NAMES = { DSTAR: "D-STAR", FUSION: "Fusion", OTHER: "Other" };
  const ACCESS = [["open", "Open"], ["closed", "Closed"], ["members", "Members only"], ["permission", "By permission"], ["unknown", "Unknown"]];
  const BANDS = [["10m", "10 m"], ["6m", "6 m"], ["2m", "2 m"], ["1.25m", "1.25 m"], ["70cm", "70 cm"], ["33cm", "33 cm"], ["23cm", "23 cm"], ["other", "Other bands"]];
  const FIELD_NAMES = {
    output_mhz: "Output frequency", input_mhz: "Input frequency", offset: "Offset", offset_mhz: "Offset", tone_up: "Tone (to open)",
    tone_down: "Tone (repeater sends)", callsign: "Call sign", location: "Location", lat: "Latitude", lon: "Longitude", mode: "Mode",
    color_code: "Color code", access: "Access", notes: "Notes"
  };
  const POLL_MS = 3000;
  const TALKGROUP_LIMIT = 200;
  const DEFAULT_RADIUS_KM = 150;
  const SCHEDULES = [["manual", "Only when I click Update"], ["daily", "Once a day"]];
  const RB_LINK = "https://www.repeaterbook.com";
  const RB_CREDIT = "Data courtesy of RepeaterBook.com";
  const RB_TOKEN_REQUEST = "https://www.repeaterbook.com/api/token_request.php";
  const RB_AGENT_HINT = "Field Cache/1.0 (personal radio programming; <your email>)";
  const RB_SERVICES = { amateur: "Amateur", gmrs: "GMRS" };
  const RB_MODES = { any: "Any mode", analog: "Analog", tetra: "Tetra" };
  const RB_STATUS = { "on-air": "On air", "off-air": "Off air", unknown: "Unknown" };
  const CHIRP_RECEIVE_HINT = "The radio will not transmit on these channels. Transmitting needs a license for that service and a radio certified for it.";
  const CHIRP_REQUEST = { timeout: 60000 };
  const RECEIVE_LABEL = "Receive only (recommended until you are licensed)";
  // The handheld TX_NOTE (docs/handheld.md, Phase 7), shown wherever transmit can be turned on.
  const TX_NOTE = "Transmitting needs a license for that frequency: an amateur radio license (Technician or higher) for ham repeaters, and on DMR your own DMR ID from RadioID.net. These Baofeng radios are not certified for FRS, GMRS, MURS or business channels. This is a guide, not legal advice; you are responsible for how you transmit. Receiving is always allowed.";
  const DMR_HINT = "DMR repeaters become one receive-only channel per time slot, or, with transmit, one channel per listed talk group (up to 16).";
  const NO_TEMPLATES = "Make a template on the Handheld tab first (from a backup of your radio).";
  const HANDHELD_DOWN = "The Handheld service is not available.";
  const HANDHELD_REQUEST = { service: HANDHELD_DOWN, timeout: 60000 };
  const DEFAULT_ZONE = "Repeaters";
  const STYLE = `
    #comms-repeaters-root [hidden] { display: none !important; }
    #comms-repeaters-root h3 { margin: 16px 0 4px; }
    #comms-repeaters-root p, #comms-repeaters-root li { overflow-wrap: anywhere; }
    #comms-repeaters-root .rp-error { color: var(--status-error, #b02020); }
    #comms-repeaters-root .rp-notice { margin: 12px 0 0; padding: 12px 14px; border: 1px solid var(--status-warning, #916000); }
    #comms-repeaters-root .rp-form label:not(.rp-check) { display: block; margin-top: 12px; }
    #comms-repeaters-root .rp-form :is(select, input:not([type="checkbox"])) { display: block; width: 100%; max-width: 420px; margin: 6px 0 12px; box-sizing: border-box; }
    #comms-repeaters-root .rp-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 180px), 1fr)); gap: 0 16px; }
    #comms-repeaters-root .rp-grid > div { min-width: 0; }
    #comms-repeaters-root .rp-grid.rp-bottom > div { display: grid; grid-row: span 2; grid-template-rows: subgrid; }
    #comms-repeaters-root .rp-grid.rp-bottom > div > label { align-self: end; }
    #comms-repeaters-root .rp-grid :is(select, input:not([type="checkbox"])) { max-width: 100%; }
    #comms-repeaters-root .rp-filters { display: flex; flex-wrap: wrap; gap: 0 16px; align-items: flex-end; }
    #comms-repeaters-root .rp-filters > div { flex: 1 1 150px; min-width: 0; }
    #comms-repeaters-root .rp-filters :is(select, input) { max-width: 100%; }
    #comms-repeaters-root .rp-table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    #comms-repeaters-root table { width: 100%; border-collapse: collapse; }
    #comms-repeaters-root .rp-main { min-width: 1000px; }
    #comms-repeaters-root .rp-preview { min-width: 640px; }
    #comms-repeaters-root th, #comms-repeaters-root td { padding: 8px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--border); }
    #comms-repeaters-root td { overflow-wrap: anywhere; }
    #comms-repeaters-root td.rp-nowrap { white-space: nowrap; }
    #comms-repeaters-root td .button { margin: 0 6px 6px 0; }
    #comms-repeaters-root tr.rp-focus td { background: var(--accent-subtle, #e1f2ee); }
    #comms-repeaters-root tr.rp-focus td:first-child { box-shadow: inset 4px 0 var(--accent, #006e68); }
    #comms-repeaters-root tr.rp-edit-row td { background: var(--bg-secondary, transparent); }
    #comms-repeaters-root .rp-editor { margin: 12px 0; padding: 12px 14px; border: 1px solid var(--accent, #006e68); max-width: 100%; box-sizing: border-box; }
    #comms-repeaters-root tr.rp-edit-row .rp-editor { position: sticky; left: 0; max-width: min(100%, calc(100vw - 64px)); margin: 0; }
    #comms-repeaters-root .rp-skipped { max-height: 240px; margin: 8px 0; padding-left: 20px; overflow-y: auto; }
    #comms-repeaters-root .rp-check { display: inline-flex; align-items: center; gap: 8px; margin: 12px 0; cursor: pointer; }
    #comms-repeaters-root .rp-source { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; padding: 12px 0; border-bottom: 1px solid var(--border); }
    #comms-repeaters-root .rp-source-info { flex: 1 1 240px; min-width: 0; }
    #comms-repeaters-root .rp-source-info p { margin: 4px 0 0; }
    #comms-repeaters-root .rp-source-controls { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; max-width: 100%; }
    #comms-repeaters-root .rp-source-controls select { max-width: 100%; }
    #comms-repeaters-root .rp-source-controls .rp-check { margin: 0; }
    #comms-repeaters-root .rp-source > .status { flex: 1 1 100%; margin: 0; }
    #comms-repeaters-root .rp-source > .status:empty { display: none; }
    #comms-repeaters-root details summary { margin-top: 16px; cursor: pointer; }
    #comms-repeaters-root .rp-rb { min-width: 860px; }
  `;

  let built = false;
  let active = false;
  let ui = {};
  let lists = [];
  let entries = [];
  let fileText = "";
  let fileName = "";
  let preview = null;
  let mapping = null;
  let previewing = 0;
  let searchTimer = null;
  let loadSeq = 0;
  let focusId = "";
  let focusDone = true;
  let editingId = null;
  const selected = new Map();
  let sourcesData = null;
  let sourcesSeq = 0;
  let pollTimer = null;
  let busySources = new Set();
  let areaDirty = false;
  let talkgroupCount = 0;
  let talkgroupsLoaded = false;
  let talkgroupTimer = null;
  let talkgroupSeq = 0;
  const sourceRows = new Map();
  let rbData = null;
  let rbSeq = 0;
  let rbSearchSeq = 0;
  let rbBusy = false;
  let rbSearching = false;
  let rbStateTouched = false;
  let rbResults = [];
  let chirpRadios = [];
  let chirpSeq = 0;
  let handheldTemplates = [];
  let templatesState = "loading";
  let templatesSeq = 0;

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
  function option(value, text) {
    return make("option", { value, text });
  }
  function field(id, label, input) {
    return [make("label", { for: id, text: label }), input];
  }
  function cell(row, text, className) {
    const td = make("td", { text: text === undefined || text === null || text === "" ? "—" : String(text) });
    if (className) td.className = className;
    row.append(td);
    return td;
  }
  function known(value) { return value !== null && value !== undefined && value !== ""; }

  function mhz(value) {
    return typeof value === "number" && Number.isFinite(value)
      ? value.toLocaleString("en-US", { minimumFractionDigits: 3, maximumFractionDigits: 4, useGrouping: false }) : "";
  }
  function offsetText(entry) {
    if (typeof entry.offset_mhz !== "number") return "";
    return (entry.offset_mhz > 0 ? "+" : "") + mhz(entry.offset_mhz);
  }
  function toneText(entry) {
    if (!entry.tone_up && !entry.tone_down) return "";
    if (entry.tone_up && entry.tone_down && entry.tone_up !== entry.tone_down) return entry.tone_up + " / " + entry.tone_down;
    return entry.tone_up || "Receive " + entry.tone_down;
  }
  function modeText(entry) {
    const mode = MODE_NAMES[entry.mode] || entry.mode || "";
    if (entry.mode === "DMR") {
      return [mode, known(entry.color_code) ? "CC" + entry.color_code : "", entry.network || ""].filter(Boolean).join(" · ");
    }
    return mode + (known(entry.color_code) ? " CC" + entry.color_code : "");
  }
  function accessText(value) {
    return (ACCESS.find(([key]) => key === value) || ACCESS[ACCESS.length - 1])[1];
  }
  function sourcesText(entry) {
    return (Array.isArray(entry.sources) ? entry.sources : []).map(source => source?.name).filter(Boolean).join(", ");
  }
  function entryName(entry) {
    return [entry.callsign, entry.location].filter(Boolean).join(" ") || mhz(entry.output_mhz) + " MHz";
  }
  function entryIds(entry) {
    return Array.isArray(entry.ids) && entry.ids.length ? entry.ids : [entry.id];
  }
  function plural(count, one, many) {
    return count.toLocaleString("en-US") + " " + (count === 1 ? one : many);
  }

  function build(root) {
    if (!document.getElementById("comms-repeaters-style")) {
      document.head.append(make("style", { id: "comms-repeaters-style", text: STYLE }));
    }
    const id = (name) => "comms-repeaters-" + name;
    ui = {
      notice: make("p", { className: "rp-notice", role: "alert", hidden: true }),
      pageError: make("p", { className: "rp-error", role: "alert", hidden: true }),
      summary: make("p", { "aria-live": "polite", text: "Loading repeaters…" }),
      file: make("input", { id: id("file"), type: "file", accept: ".csv,.txt,text/csv,text/plain" }),
      name: make("input", { id: id("name"), type: "text", maxlength: "60", autocomplete: "off", placeholder: "My county repeaters" }),
      credit: make("input", { id: id("credit"), type: "text", maxlength: "120", autocomplete: "off", placeholder: "Data courtesy of RepeaterBook.com" }),
      format: make("select", { id: id("format") }, [option("auto", "Auto"), option("chirp", "CHIRP"), option("generic", "Other CSV")]),
      target: make("select", { id: id("target") }, [option("", "Add as a new list")]),
      previewButton: make("button", { className: "button", type: "button", disabled: true, text: "Preview" }),
      importButton: make("button", { className: "button", type: "submit", disabled: true, text: "Import" }),
      importStatus: make("p", { className: "status", role: "status" }),
      previewBox: make("div", { hidden: true }),
      mappingBox: make("div", { className: "rp-grid" }),
      previewSummary: make("p"),
      previewBody: make("tbody"),
      skippedTitle: make("h3", { text: "Skipped rows", hidden: true }),
      skipped: make("ul", { className: "rp-skipped", hidden: true }),
      listsBody: make("tbody"),
      listsStatus: make("p", { className: "status", role: "status" }),
      filterMode: make("select", { id: id("filter-mode") }, [option("", "All"), option("analog", "Analog"), option("digital", "Digital")]),
      filterBand: make("select", { id: id("filter-band") }, [option("", "All bands"), ...BANDS.map(([value, text]) => option(value, text))]),
      filterText: make("input", { id: id("filter-text"), type: "text", autocomplete: "off", placeholder: "Call sign, location or notes" }),
      addButton: make("button", { className: "button", type: "button", text: "Add repeater" }),
      addBox: make("div", { hidden: true }),
      tableSummary: make("p", { "aria-live": "polite" }),
      body: make("tbody"),
      tableStatus: make("p", { className: "status", role: "status" }),
      checkAll: make("input", { type: "checkbox", "aria-label": "Check all repeaters shown" }),
      listName: make("input", { id: id("list-name"), type: "text", maxlength: "32", autocomplete: "off", spellcheck: "false", placeholder: "REPEATERS" }),
      saveButton: make("button", { className: "button", type: "submit", text: "Save to PortaPack" }),
      clearButton: make("button", { className: "button", type: "button", text: "Clear checks" }),
      selectedCount: make("p", { "aria-live": "polite" }),
      saveStatus: make("p", { className: "status", role: "status" }),
      areaLat: make("input", { id: id("area-lat"), type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false", placeholder: "33.4484" }),
      areaLon: make("input", { id: id("area-lon"), type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false", placeholder: "-112.0740" }),
      areaRadius: make("input", { id: id("area-radius"), type: "number", min: "10", max: "500", step: "1", inputmode: "numeric", value: String(DEFAULT_RADIUS_KM) }),
      areaState: make("select", { id: id("area-state") }, [option("", "None")]),
      locateButton: make("button", { className: "button", type: "button", text: "Use this device's location" }),
      areaSave: make("button", { className: "button", type: "submit", text: "Save area" }),
      areaStatus: make("p", { className: "status", role: "status" }),
      sourcesBox: make("div"),
      sourcesStatus: make("p", { className: "status", role: "status" }),
      talkgroups: make("details", { hidden: true }),
      talkgroupSummary: make("summary", { text: "BrandMeister talkgroups (0)" }),
      talkgroupSearch: make("input", { id: id("talkgroup-search"), type: "text", autocomplete: "off", placeholder: "Talkgroup number or name" }),
      talkgroupBody: make("tbody"),
      talkgroupStatus: make("p", { className: "status", role: "status" }),
      rbVault: make("p", { hidden: true }),
      rbInfo: make("p", { "aria-live": "polite", text: "Loading…" }),
      rbToken: make("input", { id: id("rb-token"), type: "password", autocomplete: "off", spellcheck: "false", maxlength: "220" }),
      rbAgent: make("input", { id: id("rb-agent"), type: "text", autocomplete: "off", spellcheck: "false", maxlength: "200", placeholder: RB_AGENT_HINT }),
      rbSave: make("button", { className: "button", type: "submit", text: "Save token" }),
      rbTest: make("button", { className: "button", type: "button", text: "Test connection" }),
      rbDelete: make("button", { className: "button", type: "button", text: "Delete token" }),
      rbTokenStatus: make("p", { className: "status", role: "status" }),
      rbState: make("select", { id: id("rb-state") }),
      rbService: make("select", { id: id("rb-service") }),
      rbMode: make("select", { id: id("rb-mode") }),
      rbBand: make("select", { id: id("rb-band") }),
      rbCity: make("input", { id: id("rb-city"), type: "text", maxlength: "40", autocomplete: "off", placeholder: "Phoenix" }),
      rbCallsign: make("input", { id: id("rb-callsign"), type: "text", maxlength: "10", autocomplete: "off", spellcheck: "false", placeholder: "W7ABC" }),
      rbOffAir: make("input", { id: id("rb-off-air"), type: "checkbox" }),
      rbSearch: make("button", { className: "button", type: "submit", text: "Search RepeaterBook" }),
      rbSearchStatus: make("p", { className: "status", role: "status" }),
      rbResultsBox: make("div", { hidden: true }),
      rbCount: make("p", { "aria-live": "polite" }),
      rbBody: make("tbody"),
      rbAnalog: make("button", { className: "button", type: "button", text: "Select all analog" }),
      rbPicked: make("p", { "aria-live": "polite" }),
      rbListName: make("input", { id: id("rb-list-name"), type: "text", maxlength: "32", autocomplete: "off", spellcheck: "false", placeholder: "REPEATERBOOK" }),
      rbSaveList: make("button", { className: "button", type: "submit", text: "Save to PortaPack" }),
      rbSaveStatus: make("p", { className: "status", role: "status" }),
      chirpRadio: make("select", { id: id("chirp-radio") }),
      chirpStart: make("input", { id: id("chirp-start"), type: "number", min: "0", step: "1", inputmode: "numeric" }),
      chirpReceive: make("input", { id: id("chirp-receive"), type: "checkbox", checked: true, "aria-describedby": id("chirp-receive-hint") }),
      chirpButton: make("button", { className: "button", type: "submit", text: "Download CHIRP file" }),
      chirpStatus: make("p", { className: "status", role: "status" }),
      rbChirpRadio: make("select", { id: id("rb-chirp-radio") }),
      rbChirpStart: make("input", { id: id("rb-chirp-start"), type: "number", min: "0", step: "1", inputmode: "numeric" }),
      rbChirpReceive: make("input", { id: id("rb-chirp-receive"), type: "checkbox", checked: true, "aria-describedby": id("rb-chirp-receive-hint") }),
      rbChirpButton: make("button", { className: "button", type: "button", text: "Download CHIRP file" })
    };
    // One "Add to template" control set: the Template select, Zone name (DM-32UV only), Receive only and TX_NOTE.
    const putParts = (prefix, buttonType, status) => {
      const parts = {
        template: make("select", { id: id(prefix + "template") }),
        zone: make("input", { id: id(prefix + "zone"), type: "text", maxlength: "10", autocomplete: "off", spellcheck: "false", value: DEFAULT_ZONE }),
        receive: make("input", { id: id(prefix + "receive"), type: "checkbox", checked: true }),
        txNote: make("p", { id: id(prefix + "tx-note"), className: "rp-notice", text: TX_NOTE, hidden: true }),
        hint: make("p", { className: "muted", text: DMR_HINT, hidden: true }),
        empty: make("p", { hidden: true }),
        button: make("button", { className: "button", type: buttonType, text: "Add to template", disabled: true }),
        status: status || make("p", { className: "status", role: "status" }),
        busy: false
      };
      parts.templateBox = make("div", {}, field(id(prefix + "template"), "Template", parts.template));
      parts.zoneBox = make("div", { hidden: true }, field(id(prefix + "zone"), "Zone name", parts.zone));
      parts.nodes = [
        parts.empty,
        make("div", { className: "rp-grid" }, [parts.templateBox, parts.zoneBox]),
        make("label", { className: "rp-check", for: id(prefix + "receive") }, [parts.receive, make("span", { text: RECEIVE_LABEL })]),
        parts.txNote,
        parts.hint
      ];
      return parts;
    };
    ui.put = putParts("put-", "submit");
    ui.rbPut = putParts("rb-put-", "button", ui.rbSaveStatus);
    const chirpFields = (prefix, radio, start, receive) => [
      make("div", { className: "rp-grid" }, [
        make("div", {}, field(id(prefix + "radio"), "Radio", radio)),
        make("div", {}, field(id(prefix + "start"), "First memory location", start))
      ]),
      make("label", { className: "rp-check", for: id(prefix + "receive") }, [receive, make("span", { text: RECEIVE_LABEL })]),
      make("p", { id: id(prefix + "receive-hint"), className: "muted", text: CHIRP_RECEIVE_HINT })
    ];
    ui.chirp = { radio: ui.chirpRadio, start: ui.chirpStart, receive: ui.chirpReceive, button: ui.chirpButton, status: ui.chirpStatus };
    ui.rbChirp = { radio: ui.rbChirpRadio, start: ui.rbChirpStart, receive: ui.rbChirpReceive, button: ui.rbChirpButton, status: ui.rbSaveStatus };

    ui.importForm = make("form", { className: "rp-form" }, [
      ...field(id("file"), "Repeater file (.csv or .txt, up to 2 MB)", ui.file),
      make("div", { className: "rp-grid" }, [
        make("div", {}, field(id("name"), "List name", ui.name)),
        make("div", {}, field(id("credit"), "Credit line", ui.credit)),
        make("div", {}, field(id("format"), "Format", ui.format)),
        make("div", {}, field(id("target"), "Store as", ui.target))
      ]),
      make("div", { className: "actions" }, [ui.previewButton, ui.importButton]),
      ui.importStatus,
      ui.previewBox
    ]);
    ui.mappingTitle = make("h3", { text: "Columns" });
    ui.mappingHint = make("p", { className: "muted", text: "Each field shows the column it is read from. Change a column to preview again." });
    ui.previewBox.append(
      ui.mappingTitle,
      ui.mappingHint,
      ui.mappingBox,
      make("h3", { text: "First rows" }),
      ui.previewSummary,
      make("div", { className: "rp-table-wrap" }, [
        make("table", { className: "rp-preview" }, [
          make("thead", {}, [make("tr", {}, ["Call sign", "Output (MHz)", "Offset", "Tone", "Mode", "Access", "Location"].map(text => make("th", { scope: "col", text })))]),
          ui.previewBody
        ])
      ]),
      ui.skippedTitle,
      ui.skipped
    );

    ui.areaForm = make("form", { className: "rp-form" }, [
      make("h3", { text: "Area" }),
      make("p", { className: "muted", text: "OpenStreetMap and BrandMeister repeaters within the radius of this point are fetched. RadioID.net lists repeaters by state." }),
      make("div", { className: "rp-grid rp-bottom" }, [
        make("div", {}, field(id("area-lat"), "Latitude", ui.areaLat)),
        make("div", {}, field(id("area-lon"), "Longitude", ui.areaLon)),
        make("div", {}, field(id("area-radius"), "Radius (km, 10-500)", ui.areaRadius)),
        make("div", {}, field(id("area-state"), "State (for RadioID.net)", ui.areaState))
      ]),
      make("div", { className: "actions" }, [ui.locateButton, ui.areaSave]),
      ui.areaStatus
    ]);
    ui.talkgroups.append(
      ui.talkgroupSummary,
      make("div", { className: "rp-form" }, field(id("talkgroup-search"), "Search talkgroups", ui.talkgroupSearch)),
      ui.talkgroupStatus,
      make("div", { className: "rp-table-wrap" }, [
        make("table", {}, [
          make("thead", {}, [make("tr", {}, ["ID", "Name"].map(text => make("th", { scope: "col", text })))]),
          ui.talkgroupBody
        ])
      ])
    );

    ui.filtersForm = make("form", { className: "rp-form rp-filters", role: "search", "aria-label": "Filter repeaters" }, [
      make("div", {}, field(id("filter-mode"), "Mode", ui.filterMode)),
      make("div", {}, field(id("filter-band"), "Band", ui.filterBand)),
      make("div", {}, field(id("filter-text"), "Search", ui.filterText))
    ]);
    ui.rbTokenForm = make("form", { className: "rp-form" }, [
      ...field(id("rb-token"), "RepeaterBook token", ui.rbToken),
      ...field(id("rb-agent"), "User-Agent registered with the token (app name and your contact email)", ui.rbAgent),
      make("div", { className: "actions" }, [ui.rbSave, ui.rbTest, ui.rbDelete]),
      ui.rbTokenStatus
    ]);
    ui.rbSearchForm = make("form", { className: "rp-form", role: "search", "aria-label": "Search RepeaterBook", hidden: true }, [
      make("h3", { text: "Search" }),
      make("div", { className: "rp-grid" }, [
        make("div", {}, field(id("rb-state"), "State", ui.rbState)),
        make("div", {}, field(id("rb-service"), "Service", ui.rbService)),
        make("div", {}, field(id("rb-mode"), "Mode", ui.rbMode)),
        make("div", {}, field(id("rb-band"), "Band", ui.rbBand)),
        make("div", {}, field(id("rb-city"), "City", ui.rbCity)),
        make("div", {}, field(id("rb-callsign"), "Call sign", ui.rbCallsign))
      ]),
      make("label", { className: "rp-check", for: id("rb-off-air") }, [ui.rbOffAir, make("span", { text: "Include off-air repeaters" })]),
      make("div", { className: "actions" }, [ui.rbSearch]),
      ui.rbSearchStatus
    ]);
    ui.rbSaveForm = make("form", { className: "rp-form" }, [
      ui.rbPicked,
      ...field(id("rb-list-name"), "List name on the PortaPack (1-32 letters, digits, _ or -)", ui.rbListName),
      ...chirpFields("rb-chirp-", ui.rbChirpRadio, ui.rbChirpStart, ui.rbChirpReceive),
      ...ui.rbPut.nodes,
      make("div", { className: "actions" }, [ui.rbSaveList, ui.rbChirpButton, ui.rbPut.button, ui.rbAnalog]),
      ui.rbSaveStatus
    ]);
    ui.rbResultsBox.append(
      make("h3", { text: "Results" }),
      ui.rbCount,
      make("p", { className: "muted" }, [externalLink(RB_LINK, RB_CREDIT)]),
      make("div", { className: "rp-table-wrap" }, [
        make("table", { className: "rp-rb" }, [
          make("thead", {}, [make("tr", {}, ["", "Call sign", "Output (MHz)", "Offset", "Tone", "Modes", "Access", "Status", "Location"].map(text => make("th", { scope: "col", text })))]),
          ui.rbBody
        ])
      ]),
      ui.rbSaveForm
    );
    const headings = ["Call sign", "Output (MHz)", "Offset", "Tone", "Mode", "Access", "Location", "Source", "Actions"];
    ui.saveForm = make("form", { className: "rp-form" }, [
      ui.selectedCount,
      ...field(id("list-name"), "List name on the PortaPack (1-32 letters, digits, _ or -)", ui.listName),
      make("div", { className: "actions" }, [ui.saveButton, ui.clearButton]),
      ui.saveStatus
    ]);
    ui.chirpForm = make("form", { className: "rp-form" }, [
      ...chirpFields("chirp-", ui.chirpRadio, ui.chirpStart, ui.chirpReceive),
      make("div", { className: "actions" }, [ui.chirpButton]),
      ui.chirpStatus
    ]);
    ui.putForm = make("form", { className: "rp-form" }, [
      ...ui.put.nodes,
      make("div", { className: "actions" }, [ui.put.button]),
      ui.put.status
    ]);
    ui.sections = [
      make("section", { className: "card" }, [
        make("h2", { text: "Import a list" }),
        make("p", { className: "muted", text: "CHIRP files are detected automatically. Other CSV files need a header row; columns are matched by name." }),
        ui.importForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Online sources" }),
        make("p", { className: "rp-notice", text: "OpenStreetMap is open data (ODbL). BrandMeister and RadioID.net are free public lists without published reuse terms: keep their data on this server for your own use." }),
        make("p", { className: "muted", text: "Updates need internet access. The map keeps the last good copy offline." }),
        ui.areaForm,
        make("h3", { text: "Sources" }),
        ui.sourcesBox,
        ui.sourcesStatus,
        ui.talkgroups
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "RepeaterBook" }),
        make("p", { className: "muted", text: "Search RepeaterBook with your own approved API token. Results are shown here only and are not stored on this server or put on the map." }),
        make("p", {}, [externalLink(RB_TOKEN_REQUEST, "Request a token")]),
        make("h3", { text: "Token" }),
        ui.rbVault,
        ui.rbInfo,
        ui.rbTokenForm,
        ui.rbSearchForm,
        ui.rbResultsBox
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Lists" }),
        make("div", { className: "rp-table-wrap" }, [
          make("table", {}, [
            make("thead", {}, [make("tr", {}, ["Name", "Credit", "Entries", "Imported", ""].map(text => make("th", { scope: "col", text })))]),
            ui.listsBody
          ])
        ]),
        ui.listsStatus
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Repeaters" }),
        ui.filtersForm,
        make("div", { className: "actions" }, [ui.addButton]),
        ui.addBox,
        ui.tableSummary,
        make("div", { className: "rp-table-wrap" }, [
          make("table", { className: "rp-main" }, [
            make("thead", {}, [make("tr", {}, [make("th", { scope: "col" }, [ui.checkAll]), ...headings.map(text => make("th", { scope: "col", text }))])]),
            ui.body
          ])
        ]),
        ui.tableStatus
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Save to PortaPack" }),
        make("p", { className: "muted", text: "Check repeaters in the table above, then save them as a frequency list on the PortaPack's SD card. The PortaPack receives analog (FM and AM) repeaters only; digital ones are skipped." }),
        ui.saveForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Export for CHIRP" }),
        make("p", { className: "muted", text: "Check repeaters in the table above, then download a CHIRP file. In CHIRP, read your radio (Radio → Download from radio), then use File → Import to add this file, and write it back to the radio." }),
        ui.chirpForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Put on a radio" }),
        make("p", { className: "muted", text: "Add the checked repeaters to a radio template on the Handheld tab. Then open the template there and write it to the radio." }),
        ui.putForm
      ])
    ];
    root.replaceChildren(
      make("section", { className: "card" }, [
        make("h2", { text: "Repeaters" }),
        ui.notice,
        ui.pageError,
        ui.summary,
        make("p", { className: "muted", text: "Import only lists you are allowed to use, such as your own export for personal use. Keep the source's credit line." })
      ]),
      ...ui.sections
    );

    ui.file.addEventListener("change", readFile);
    ui.format.addEventListener("change", () => { mapping = null; if (fileText) runPreview(); });
    ui.previewButton.addEventListener("click", () => runPreview());
    ui.importForm.addEventListener("submit", runImport);
    ui.filtersForm.addEventListener("submit", event => { event.preventDefault(); loadRepeaters(); });
    ui.filterMode.addEventListener("change", () => loadRepeaters());
    ui.filterBand.addEventListener("change", () => loadRepeaters());
    ui.filterText.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadRepeaters(), SEARCH_MS);
    });
    ui.addButton.addEventListener("click", () => {
      if (!ui.addBox.hidden) return;
      closeEditor();
      ui.addBox.replaceChildren(editor(null, () => { ui.addBox.hidden = true; ui.addBox.replaceChildren(); }));
      ui.addBox.hidden = false;
      ui.addBox.querySelector("input")?.focus();
    });
    ui.checkAll.addEventListener("change", () => {
      for (const entry of entries) {
        if (ui.checkAll.checked) selected.set(String(entry.id), entry);
        else selected.delete(String(entry.id));
      }
      ui.body.querySelectorAll("input[data-select]").forEach(input => { input.checked = ui.checkAll.checked; });
      updateSelected();
    });
    ui.clearButton.addEventListener("click", () => {
      selected.clear();
      ui.body.querySelectorAll("input[data-select]").forEach(input => { input.checked = false; });
      updateSelected();
    });
    ui.saveForm.addEventListener("submit", saveToPortaPack);
    for (const input of [ui.areaLat, ui.areaLon, ui.areaRadius, ui.areaState]) {
      input.addEventListener("input", () => { areaDirty = true; });
      input.addEventListener("change", () => { areaDirty = true; });
    }
    ui.locateButton.addEventListener("click", useDeviceLocation);
    ui.areaForm.addEventListener("submit", saveArea);
    ui.talkgroups.addEventListener("toggle", () => {
      if (ui.talkgroups.open && !talkgroupsLoaded) loadTalkgroups();
    });
    ui.talkgroupSearch.addEventListener("input", () => {
      clearTimeout(talkgroupTimer);
      talkgroupTimer = setTimeout(() => loadTalkgroups(), SEARCH_MS);
    });
    ui.rbTokenForm.addEventListener("submit", saveRbToken);
    ui.rbTest.addEventListener("click", testRbToken);
    ui.rbDelete.addEventListener("click", deleteRbToken);
    ui.rbState.addEventListener("change", () => { rbStateTouched = true; });
    ui.rbSearchForm.addEventListener("submit", searchRepeaterBook);
    ui.rbAnalog.addEventListener("click", () => {
      ui.rbBody.querySelectorAll("input[data-rb]").forEach(input => { if (!input.disabled) input.checked = true; });
      updateRbPicked();
    });
    ui.rbSaveForm.addEventListener("submit", saveRbToPortaPack);
    for (const parts of [ui.chirp, ui.rbChirp]) {
      parts.radio.addEventListener("change", () => applyRadio(parts, true));
    }
    ui.chirpForm.addEventListener("submit", exportChirp);
    ui.rbChirpButton.addEventListener("click", exportRbChirp);
    // Enter in the location field downloads the file instead of saving to the PortaPack.
    ui.rbChirpStart.addEventListener("keydown", event => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      exportRbChirp();
    });
    for (const parts of [ui.put, ui.rbPut]) {
      parts.template.addEventListener("change", () => applyTemplate(parts));
      parts.receive.addEventListener("change", () => { parts.txNote.hidden = parts.receive.checked; });
    }
    ui.putForm.addEventListener("submit", addToTemplate);
    ui.rbPut.button.addEventListener("click", addRbToTemplate);
    // Enter in the zone name adds to the template instead of saving to the PortaPack.
    ui.rbPut.zone.addEventListener("keydown", event => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      addRbToTemplate();
    });
    updateSelected();
  }
  function externalLink(href, text) {
    return make("a", { href, target: "_blank", rel: "noopener noreferrer", text });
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
      if (response.status === 401) showNotice("Sign in to Settings to manage repeaters.");
      else if (access) showNotice("Set an admin password under System > Admin Access first.");
      const missing = options?.service || "The repeaters service is not responding.";
      const error = new Error(data.error || (response.status === 502 || response.status === 503 ? missing : "The request could not be completed."));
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
    ui.sections.forEach(section => { section.hidden = false; });
  }
  function setPageError(text) {
    ui.pageError.textContent = text;
    ui.pageError.hidden = !text;
  }

  async function loadAll() {
    try {
      await loadStatus();
      hideNotice();
      setPageError("");
      await Promise.all([loadLists(), loadRepeaters(), loadSources(), loadRepeaterBook(), loadChirpRadios(), loadTemplates()]);
    } catch (error) {
      if (!error.access) setPageError(error.message);
    }
  }
  async function loadStatus() {
    const data = await request("/api/repeaters/status");
    const count = Number(data.repeaters) || 0, mapped = Number(data.mapped) || 0, listCount = Number(data.lists) || 0;
    ui.summary.textContent = plural(count, "repeater", "repeaters") + " from " + plural(listCount, "list", "lists") + ". " +
      plural(mapped, "has a location", "have a location") + " on the map.";
  }
  async function refreshStatus() {
    try { await loadStatus(); } catch { /* The summary keeps its last value. */ }
  }

  async function loadLists() {
    try {
      const data = await request("/api/repeaters/lists");
      renderLists(Array.isArray(data.lists) ? data.lists : []);
      ui.listsStatus.textContent = "";
    } catch (error) {
      if (!error.access) ui.listsStatus.textContent = error.message;
    }
  }
  function renderLists(items) {
    lists = items;
    ui.listsBody.replaceChildren();
    for (const list of lists) {
      const row = make("tr");
      row.append(make("td", {}, [make("strong", { text: list.name || "Untitled" })]));
      cell(row, list.credit);
      cell(row, Number(list.entries || 0).toLocaleString("en-US"), "rp-nowrap");
      const date = new Date(Number(list.imported_at) * 1000);
      cell(row, Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" }), "rp-nowrap");
      const remove = make("button", { className: "button", type: "button", text: "Delete", "aria-label": "Delete list " + (list.name || "") });
      remove.addEventListener("click", () => deleteList(list, remove));
      row.append(make("td", {}, [remove]));
      ui.listsBody.append(row);
    }
    if (!lists.length) {
      const row = make("tr");
      cell(row, "No lists imported yet.").colSpan = 5;
      ui.listsBody.append(row);
    }
    const previous = ui.target.value;
    ui.target.replaceChildren(option("", "Add as a new list"), ...lists.map(list => option(String(list.id), "Replace list: " + (list.name || "Untitled"))));
    if (lists.some(list => String(list.id) === previous)) ui.target.value = previous;
  }
  async function deleteList(list, button) {
    const count = Number(list.entries || 0);
    if (!window.confirm("Delete the list " + (list.name || "Untitled") + " and its " + plural(count, "repeater", "repeaters") + "?")) return;
    button.disabled = true;
    ui.listsStatus.textContent = "Deleting…";
    try {
      const data = await request("/api/repeaters/lists/delete", { id: list.id });
      renderLists(Array.isArray(data.lists) ? data.lists : lists.filter(item => item.id !== list.id));
      ui.listsStatus.textContent = "Deleted the list " + (list.name || "Untitled") + ".";
      await Promise.all([loadRepeaters(), refreshStatus()]);
    } catch (error) {
      button.disabled = false;
      if (!error.access) ui.listsStatus.textContent = error.message;
    }
  }

  // Online sources

  function sourceBusy(source) {
    return source?.state === "queued" || source?.state === "running";
  }
  function sourceStatusText(source) {
    if (source.state === "queued") return "Queued";
    if (source.state === "running") return "Updating...";
    if (source.state === "error") return source.message || "The last update failed.";
    const date = new Date(Number(source.last_success) * 1000);
    if (known(source.last_success) && !Number.isNaN(date.getTime())) {
      return "Updated " + date.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }) + ": " +
        plural(Number(source.last_count) || 0, "repeater", "repeaters");
    }
    return "Never updated";
  }
  async function loadSources() {
    const sequence = ++sourcesSeq;
    try {
      const data = await request("/api/repeaters/sources");
      if (sequence === sourcesSeq) {
        ui.sourcesStatus.textContent = "";
        renderSources(data);
      }
      return true;
    } catch (error) {
      if (sequence === sourcesSeq && !error.access) ui.sourcesStatus.textContent = error.message;
      return !!error.access;
    }
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (active && busySources.size) pollTimer = setTimeout(pollSources, POLL_MS);
  }
  async function pollSources() {
    pollTimer = null;
    if (!active) return;
    const ok = await loadSources();
    // A failed poll keeps polling while a source was still busy.
    if (!ok && !pollTimer) schedulePoll();
  }
  function fillArea(area) {
    ui.areaLat.value = area && known(area.lat) ? String(area.lat) : "";
    ui.areaLon.value = area && known(area.lon) ? String(area.lon) : "";
    ui.areaRadius.value = area && known(area.radius_km) ? String(area.radius_km) : String(DEFAULT_RADIUS_KM);
    const state = area?.state || "";
    ui.areaState.value = [...ui.areaState.options].some(item => item.value === state) ? state : "";
  }
  function renderSources(data) {
    sourcesData = data || {};
    const states = Array.isArray(sourcesData.states) ? sourcesData.states.map(String) : [];
    const previous = ui.areaState.value;
    ui.areaState.replaceChildren(option("", "None"), ...states.map(name => option(name, name)));
    ui.areaState.value = states.includes(previous) ? previous : "";
    if (!areaDirty) fillArea(sourcesData.area);
    defaultRbState();

    const items = Array.isArray(sourcesData.sources) ? sourcesData.sources.filter(source => source && source.id) : [];
    const ids = new Set(items.map(source => String(source.id)));
    for (const [key, parts] of sourceRows) {
      if (!ids.has(key)) { parts.row.remove(); sourceRows.delete(key); }
    }
    items.forEach((source, index) => {
      const parts = renderSource(source);
      // Move rows only when the order changed, so a focused control keeps its focus.
      if (ui.sourcesBox.children[index] !== parts.row) ui.sourcesBox.insertBefore(parts.row, ui.sourcesBox.children[index] || null);
    });
    if (!items.length) ui.sourcesStatus.textContent = "No online sources are available.";

    const count = Number(sourcesData.talkgroups) || 0;
    ui.talkgroups.hidden = count <= 0;
    ui.talkgroupSummary.textContent = "BrandMeister talkgroups (" + count.toLocaleString("en-US") + ")";
    if (count !== talkgroupCount) {
      talkgroupCount = count;
      talkgroupsLoaded = false;
      if (count > 0 && ui.talkgroups.open) loadTalkgroups();
    }

    const busyNow = new Set(items.filter(sourceBusy).map(source => String(source.id)));
    const finished = [...busySources].some(key => !busyNow.has(key));
    busySources = busyNow;
    if (finished) Promise.all([loadLists(), loadRepeaters(), refreshStatus()]);
    schedulePoll();
  }
  function renderSource(source) {
    const key = String(source.id);
    let parts = sourceRows.get(key);
    if (!parts) {
      const switchId = "comms-repeaters-source-" + key + "-on";
      parts = {
        name: make("strong"),
        credit: make("p", { className: "muted" }),
        status: make("p", { "aria-live": "polite" }),
        toggle: make("input", { id: switchId, type: "checkbox", role: "switch" }),
        toggleText: make("span", { text: "Off" }),
        schedule: make("select", {}, SCHEDULES.map(([value, text]) => option(value, text))),
        update: make("button", { className: "button", type: "button", text: "Update now" }),
        note: make("p", { className: "status", role: "status" }),
        saving: false
      };
      parts.row = make("div", { className: "rp-source" }, [
        make("div", { className: "rp-source-info" }, [parts.name, parts.credit, parts.status]),
        make("div", { className: "rp-source-controls" }, [
          make("label", { className: "rp-check", for: switchId }, [parts.toggle, parts.toggleText]),
          parts.schedule,
          parts.update
        ]),
        parts.note
      ]);
      parts.toggle.addEventListener("change", () => saveSource(key, { enabled: parts.toggle.checked }));
      parts.schedule.addEventListener("change", () => saveSource(key, { schedule: parts.schedule.value }));
      parts.update.addEventListener("click", () => updateSource(key));
      sourceRows.set(key, parts);
    }
    parts.source = source;
    const name = source.name || key;
    parts.name.textContent = name;
    parts.credit.textContent = source.credit || "";
    parts.credit.hidden = !source.credit;
    parts.status.textContent = sourceStatusText(source);
    parts.status.className = source.state === "error" ? "rp-error" : "";
    parts.toggle.checked = !!source.enabled;
    parts.toggle.setAttribute("aria-label", name + " on");
    parts.toggleText.textContent = source.enabled ? "On" : "Off";
    parts.schedule.value = source.schedule === "daily" ? "daily" : "manual";
    parts.schedule.setAttribute("aria-label", "When to update " + name);
    parts.update.setAttribute("aria-label", "Update " + name + " now");
    parts.toggle.disabled = parts.schedule.disabled = parts.saving;
    parts.update.disabled = parts.saving || parts.updating || sourceBusy(source);
    return parts;
  }
  async function saveSource(key, change) {
    const parts = sourceRows.get(key);
    if (!parts) return;
    const current = parts.source;
    const item = {
      id: current.id,
      enabled: change.enabled === undefined ? !!current.enabled : change.enabled,
      schedule: change.schedule === undefined ? (current.schedule === "daily" ? "daily" : "manual") : change.schedule
    };
    parts.saving = true;
    parts.note.textContent = "Saving…";
    renderSource({ ...current, enabled: item.enabled, schedule: item.schedule });
    try {
      const data = await request("/api/repeaters/sources/save", { sources: [item] });
      ++sourcesSeq;
      parts.saving = false;
      parts.note.textContent = "";
      ui.sourcesStatus.textContent = "";
      renderSources(data);
    } catch (error) {
      parts.saving = false;
      parts.note.textContent = error.access ? "" : error.message;
      renderSource(current);
    }
  }
  async function updateSource(key) {
    const parts = sourceRows.get(key);
    if (!parts || parts.updating) return;
    parts.updating = true;
    parts.note.textContent = "";
    renderSource(parts.source);
    try {
      const data = await request("/api/repeaters/sources/update", { id: parts.source.id });
      ++sourcesSeq;
      parts.updating = false;
      if (data.source && sourcesData) {
        const sources = (Array.isArray(sourcesData.sources) ? sourcesData.sources : [])
          .map(source => String(source.id) === key ? { ...source, ...data.source } : source);
        renderSources({ ...sourcesData, sources });
      } else {
        await loadSources();
      }
    } catch (error) {
      parts.updating = false;
      if (!error.access) parts.note.textContent = error.message;
      renderSource(parts.source);
    }
  }
  async function saveArea(event) {
    event.preventDefault();
    if (ui.areaSave.disabled) return;
    const numberFrom = (input, name) => {
      const value = input.value.trim();
      const number = Number(value);
      if (!value || !Number.isFinite(number)) {
        ui.areaStatus.textContent = "Enter a number for the " + name + ".";
        input.focus();
        return null;
      }
      return number;
    };
    const lat = numberFrom(ui.areaLat, "latitude");
    if (lat === null) return;
    const lon = numberFrom(ui.areaLon, "longitude");
    if (lon === null) return;
    const radius = numberFrom(ui.areaRadius, "radius");
    if (radius === null) return;
    ui.areaSave.disabled = true;
    ui.areaStatus.textContent = "Saving…";
    try {
      const data = await request("/api/repeaters/sources/save", { area: { lat, lon, radius_km: radius, state: ui.areaState.value } });
      ++sourcesSeq;
      areaDirty = false;
      ui.sourcesStatus.textContent = "";
      renderSources(data);
      ui.areaStatus.textContent = "Saved the area.";
    } catch (error) {
      if (!error.access) ui.areaStatus.textContent = error.message;
    } finally {
      ui.areaSave.disabled = false;
    }
  }
  function useDeviceLocation() {
    const https = window.isSecureContext ? "" : " The browser shares its location only over a secure (HTTPS) connection.";
    if (!navigator.geolocation) {
      ui.areaStatus.textContent = "This browser cannot share its location here. It needs a secure (HTTPS) connection; enter the latitude and longitude instead.";
      return;
    }
    ui.locateButton.disabled = true;
    ui.areaStatus.textContent = "Finding this device's location…";
    navigator.geolocation.getCurrentPosition(position => {
      ui.locateButton.disabled = false;
      ui.areaLat.value = String(Number(position.coords.latitude.toFixed(4)));
      ui.areaLon.value = String(Number(position.coords.longitude.toFixed(4)));
      areaDirty = true;
      ui.areaStatus.textContent = "Location found. Choose Save area to keep it.";
    }, error => {
      ui.locateButton.disabled = false;
      ui.areaStatus.textContent = (error?.message || "The location could not be found.") + https;
    }, { enableHighAccuracy: false, timeout: 20000, maximumAge: 600000 });
  }
  async function loadTalkgroups() {
    clearTimeout(talkgroupTimer);
    talkgroupTimer = null;
    const query = new URLSearchParams({ limit: String(TALKGROUP_LIMIT) });
    const text = ui.talkgroupSearch.value.trim().slice(0, 80);
    if (text) query.set("q", text);
    const sequence = ++talkgroupSeq;
    ui.talkgroupStatus.textContent = "Loading talkgroups…";
    try {
      const data = await request("/api/repeaters/talkgroups?" + query.toString());
      if (sequence !== talkgroupSeq) return;
      talkgroupsLoaded = true;
      const items = Array.isArray(data.talkgroups) ? data.talkgroups : [];
      const total = Number(data.total) || items.length;
      ui.talkgroupBody.replaceChildren();
      for (const item of items) {
        const row = make("tr");
        cell(row, item.id, "rp-nowrap");
        cell(row, item.name);
        ui.talkgroupBody.append(row);
      }
      if (!items.length) {
        const row = make("tr");
        cell(row, text ? "No talkgroups match the search." : "No talkgroups are stored.").colSpan = 2;
        ui.talkgroupBody.append(row);
      }
      ui.talkgroupStatus.textContent = items.length < total
        ? "Showing the first " + items.length.toLocaleString("en-US") + " of " + plural(total, "talkgroup", "talkgroups") + "."
        : plural(total, "talkgroup", "talkgroups") + (text ? " match the search." : ".");
    } catch (error) {
      if (sequence !== talkgroupSeq) return;
      if (!error.access) ui.talkgroupStatus.textContent = error.message;
    }
  }

  // RepeaterBook (results live only in this page)

  const RB_REQUEST = { service: "The portal is not responding.", timeout: 60000 };
  async function loadRepeaterBook() {
    const sequence = ++rbSeq;
    try {
      const data = await request("/api/repeaterbook", undefined, RB_REQUEST);
      if (sequence === rbSeq) renderRepeaterBook(data);
    } catch (error) {
      if (sequence === rbSeq && !error.access) ui.rbInfo.textContent = error.message;
    }
  }
  function dateText(value) {
    const date = new Date(typeof value === "number" ? value * 1000 : String(value || ""));
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" });
  }
  function renderRepeaterBook(data) {
    ++rbSeq;
    rbData = data || {};
    const vault = rbData.vault || {};
    const token = rbData.token && typeof rbData.token === "object" ? rbData.token : null;
    const ready = !!(vault.available && vault.exists && vault.unlocked);
    ui.rbVault.hidden = ready;
    if (!ready) {
      const security = make("a", { href: "/admin/security.html", text: "Security" });
      ui.rbVault.replaceChildren(...(vault.available && vault.exists
        ? ["The key vault is locked, so the RepeaterBook token cannot be used. Sign out and sign in again to unlock it (see ", security, ")."]
        : ["RepeaterBook tokens are kept in the key vault. Create the key vault first in Settings > ", security, "."]));
    }
    ui.rbInfo.hidden = !ready;
    ui.rbTokenForm.hidden = !ready;
    ui.rbInfo.textContent = token
      ? "Saved " + (dateText(token.created_at) || "earlier") + ", ends in " + (token.last4 || "????") + ". User-Agent: " + (token.user_agent || "none")
      : "No token saved";
    ui.rbToken.value = "";
    if (document.activeElement !== ui.rbAgent) ui.rbAgent.value = token?.user_agent || "";
    ui.rbTest.disabled = ui.rbDelete.disabled = rbBusy || !token;
    ui.rbSave.disabled = rbBusy;

    const previous = ui.rbState.value;
    const states = Array.isArray(rbData.states) ? rbData.states.filter(state => state && known(state.id)) : [];
    ui.rbState.replaceChildren(...states.map(state => option(String(state.id), state.name || String(state.id))));
    if (states.some(state => String(state.id) === previous)) ui.rbState.value = previous;
    const fill = (select, values, label) => {
      const keep = select.value;
      select.replaceChildren(...(Array.isArray(values) ? values : []).map(value => option(String(value), label(String(value)))));
      if ([...select.options].some(item => item.value === keep)) select.value = keep;
    };
    fill(ui.rbService, rbData.services, value => RB_SERVICES[value] || value);
    fill(ui.rbMode, rbData.modes, value => RB_MODES[value] || value);
    fill(ui.rbBand, rbData.bands, value => value === "any" ? "Any band" : (BANDS.find(([key]) => key === value) || [value, value])[1]);
    defaultRbState();

    ui.rbSearchForm.hidden = !(ready && token);
    if (ui.rbSearchForm.hidden) dropRbResults();
    ui.rbSearch.disabled = rbSearching;
  }
  function defaultRbState() {
    if (rbStateTouched || !ui.rbState.options.length) return;
    const name = String(sourcesData?.area?.state || "").toLowerCase();
    const match = name && (rbData?.states || []).find(state => String(state?.name || "").toLowerCase() === name);
    if (match) ui.rbState.value = String(match.id);
  }
  function setRbBusy(busy) {
    rbBusy = busy;
    const saved = !!rbData?.token;
    ui.rbSave.disabled = busy;
    ui.rbTest.disabled = ui.rbDelete.disabled = busy || !saved;
  }
  async function saveRbToken(event) {
    event.preventDefault();
    if (rbBusy) return;
    const token = ui.rbToken.value.trim();
    ui.rbToken.value = "";
    if (!token) {
      ui.rbTokenStatus.textContent = "Enter the RepeaterBook token.";
      ui.rbToken.focus();
      return;
    }
    setRbBusy(true);
    ui.rbTokenStatus.textContent = "Saving…";
    try {
      const data = await request("/api/repeaterbook/token", { token, user_agent: ui.rbAgent.value.trim() }, RB_REQUEST);
      setRbBusy(false);
      renderRepeaterBook(data);
      ui.rbTokenStatus.textContent = "Saved the token.";
    } catch (error) {
      setRbBusy(false);
      if (!error.access) ui.rbTokenStatus.textContent = error.message;
    } finally {
      ui.rbToken.value = "";
    }
  }
  async function testRbToken() {
    if (rbBusy) return;
    setRbBusy(true);
    ui.rbTokenStatus.textContent = "Asking RepeaterBook…";
    try {
      const data = await request("/api/repeaterbook/test", {}, RB_REQUEST);
      ui.rbTokenStatus.textContent = data.message || "RepeaterBook accepted the token.";
    } catch (error) {
      if (!error.access) ui.rbTokenStatus.textContent = error.message;
    } finally {
      setRbBusy(false);
    }
  }
  async function deleteRbToken() {
    if (rbBusy || !window.confirm("Delete the saved RepeaterBook token from the key vault?")) return;
    setRbBusy(true);
    ui.rbTokenStatus.textContent = "Deleting…";
    try {
      const data = await request("/api/repeaterbook/token/delete", { confirm: "DELETE" }, RB_REQUEST);
      setRbBusy(false);
      renderRepeaterBook(data);
      ui.rbTokenStatus.textContent = "Deleted the token.";
    } catch (error) {
      setRbBusy(false);
      if (!error.access) ui.rbTokenStatus.textContent = error.message;
    }
  }
  async function searchRepeaterBook(event) {
    event.preventDefault();
    if (rbSearching) return;
    if (!ui.rbState.value) {
      ui.rbSearchStatus.textContent = "Choose a state.";
      ui.rbState.focus();
      return;
    }
    const body = { state: ui.rbState.value, service: ui.rbService.value || "amateur", include_off_air: ui.rbOffAir.checked };
    if (ui.rbMode.value) body.mode = ui.rbMode.value;
    if (ui.rbBand.value) body.band = ui.rbBand.value;
    const city = ui.rbCity.value.trim();
    if (city) body.city = city;
    const callsign = ui.rbCallsign.value.trim().toUpperCase();
    if (callsign) body.callsign = callsign;
    const sequence = ++rbSearchSeq;
    rbSearching = true;
    ui.rbSearch.disabled = true;
    ui.rbSearchStatus.textContent = "Searching RepeaterBook…";
    try {
      const data = await request("/api/repeaterbook/search", body, RB_REQUEST);
      if (sequence !== rbSearchSeq) return;
      ui.rbSearchStatus.textContent = "";
      ui.rbSaveStatus.textContent = "";
      renderRbResults(data);
    } catch (error) {
      if (sequence !== rbSearchSeq) return;
      if (!error.access) ui.rbSearchStatus.textContent = error.message;
      if (error.status === 409) loadRepeaterBook();
    } finally {
      if (sequence === rbSearchSeq) {
        rbSearching = false;
        ui.rbSearch.disabled = false;
      }
    }
  }
  function renderRbResults(data) {
    rbResults = Array.isArray(data?.repeaters) ? data.repeaters : [];
    const count = Number(data?.count) || rbResults.length;
    const total = Number(data?.total) || count;
    ui.rbCount.textContent = count.toLocaleString("en-US") + " of " + plural(total, "repeater", "repeaters");
    ui.rbBody.replaceChildren();
    rbResults.forEach((entry, index) => {
      const row = make("tr");
      const box = make("input", { type: "checkbox", disabled: !entry.freqman, "aria-label": "Check " + entryName(entry) });
      if (!entry.freqman) box.title = entry.freqman_skip || "The PortaPack cannot decode this repeater.";
      box.dataset.rb = String(index);
      box.addEventListener("change", updateRbPicked);
      row.append(make("td", {}, [box]));
      const link = typeof entry.rb_link === "string" && entry.rb_link.startsWith(RB_LINK + "/") ? entry.rb_link : "";
      const name = make("strong", { text: entry.callsign || "—" });
      row.append(make("td", {}, [link ? make("a", { href: link, target: "_blank", rel: "noopener noreferrer" }, [name]) : name]));
      cell(row, mhz(entry.output_mhz), "rp-nowrap");
      cell(row, offsetText(entry), "rp-nowrap");
      cell(row, toneText(entry));
      cell(row, (Array.isArray(entry.modes) ? entry.modes : [entry.mode]).filter(Boolean).map(mode => MODE_NAMES[mode] || mode).join(", "));
      cell(row, accessText(entry.access));
      cell(row, RB_STATUS[entry.status] || entry.status);
      cell(row, entry.location);
      ui.rbBody.append(row);
    });
    if (!rbResults.length) {
      const row = make("tr");
      cell(row, "No repeaters match the search.").colSpan = 9;
      ui.rbBody.append(row);
    }
    ui.rbResultsBox.hidden = false;
    updateRbPicked();
  }
  function rbPickedEntries() {
    return [...ui.rbBody.querySelectorAll("input[data-rb]:checked")].map(input => rbResults[Number(input.dataset.rb)]).filter(entry => entry?.freqman);
  }
  function updateRbPicked() {
    const count = rbPickedEntries().length;
    ui.rbPicked.textContent = count ? plural(count, "repeater is", "repeaters are") + " checked." : "No repeaters are checked.";
    ui.rbAnalog.disabled = !rbResults.some(entry => entry.freqman);
  }
  function dropRbResults() {
    ++rbSearchSeq;
    rbSearching = false;
    rbResults = [];
    if (!built) return;
    ui.rbBody.replaceChildren();
    ui.rbCount.textContent = "";
    ui.rbResultsBox.hidden = true;
    ui.rbSearch.disabled = false;
    ui.rbSearchStatus.textContent = "";
    ui.rbSaveStatus.textContent = "";
  }
  async function saveRbToPortaPack(event) {
    event.preventDefault();
    if (ui.rbSaveList.disabled) return;
    const name = ui.rbListName.value.trim();
    if (!FREQ_NAME.test(name)) {
      ui.rbSaveStatus.textContent = "Use 1 to 32 letters, digits, _ or - for the list name.";
      ui.rbListName.focus();
      return;
    }
    const chosen = rbPickedEntries();
    if (!chosen.length) {
      ui.rbSaveStatus.textContent = "Check at least one repeater in the table first.";
      return;
    }
    if (chosen.length > MAX_FREQMAN_IDS) {
      ui.rbSaveStatus.textContent = "Check at most " + MAX_FREQMAN_IDS + " repeaters for one list.";
      return;
    }
    ui.rbSaveList.disabled = true;
    try {
      const text = chosen.map(entry => entry.freqman).join("\n") + "\n";
      if (await writeFreqman(name, text, ui.rbSaveStatus)) {
        ui.rbSaveStatus.textContent = "Saved " + plural(chosen.length, "repeater", "repeaters") + " to FREQMAN/" + name + ".TXT on the PortaPack.";
      }
    } catch (error) {
      if (!error.access) ui.rbSaveStatus.textContent = error.message || "The frequency list could not be saved.";
    } finally {
      ui.rbSaveList.disabled = false;
    }
  }

  // Import

  function decode(buffer) {
    // UTF-8 first; files saved by older spreadsheet programs are often Latin-1.
    try { return new TextDecoder("utf-8", { fatal: true }).decode(buffer); } catch { return new TextDecoder("windows-1252").decode(buffer); }
  }
  function readFile() {
    const file = ui.file.files?.[0];
    fileText = "";
    preview = null;
    mapping = null;
    renderPreview();
    updateImportButtons();
    if (!file) { ui.importStatus.textContent = ""; return; }
    if (file.size > MAX_FILE_BYTES) {
      ui.importStatus.textContent = "The file is larger than 2 MB. Split it into smaller files and import each one.";
      ui.file.value = "";
      return;
    }
    ui.importStatus.textContent = "Reading the file…";
    const reader = new FileReader();
    reader.addEventListener("load", () => {
      if (ui.file.files?.[0] !== file) return;
      fileText = decode(reader.result);
      fileName = file.name;
      if (!ui.name.value.trim()) ui.name.value = file.name.replace(/\.[^.]*$/, "").slice(0, 60);
      updateImportButtons();
      runPreview();
    });
    reader.addEventListener("error", () => {
      ui.importStatus.textContent = "The file could not be read.";
    });
    reader.readAsArrayBuffer(file);
  }
  function importBody() {
    const body = { text: fileText, format: ui.format.value };
    if (mapping && preview?.format === "generic") {
      body.format = "generic";
      body.mapping = mapping;
    }
    return body;
  }
  function updateImportButtons() {
    ui.previewButton.disabled = !fileText || previewing > 0;
    ui.importButton.disabled = !fileText || previewing > 0 || ui.importButton.dataset.busy === "1";
  }
  async function runPreview() {
    if (!fileText) return;
    const sequence = ++previewing;
    updateImportButtons();
    ui.importStatus.textContent = "Reading " + fileName + "…";
    try {
      const data = await request("/api/repeaters/import/preview", importBody(), { timeout: 60000 });
      if (sequence !== previewing) return;
      preview = data;
      mapping = data.mapping && typeof data.mapping === "object" ? { ...data.mapping } : null;
      const total = Number(data.total) || 0, skippedCount = Number(data.skipped_count) || 0;
      const formatName = data.format === "chirp" ? "CHIRP" : "Other CSV";
      ui.importStatus.textContent = formatName + " file: " + plural(total, "repeater", "repeaters") + " found" +
        (skippedCount ? ", " + plural(skippedCount, "row", "rows") + " skipped." : ".");
      renderPreview();
    } catch (error) {
      if (sequence !== previewing) return;
      preview = null;
      renderPreview();
      if (!error.access) ui.importStatus.textContent = error.message;
    } finally {
      if (sequence === previewing) previewing = 0;
      updateImportButtons();
    }
  }
  function renderPreview() {
    ui.previewBox.hidden = !preview;
    ui.mappingBox.replaceChildren();
    ui.previewBody.replaceChildren();
    ui.skipped.replaceChildren();
    if (!preview) return;
    const headers = Array.isArray(preview.headers) ? preview.headers.map(String) : [];
    const editable = preview.format === "generic" && mapping;
    ui.mappingTitle.hidden = ui.mappingHint.hidden = ui.mappingBox.hidden = !editable;
    if (editable) {
      for (const [key, value] of Object.entries(mapping)) {
        const selectId = "comms-repeaters-map-" + key;
        const select = make("select", { id: selectId }, [option("", "(none)"), ...headers.map(header => option(header, header))]);
        select.value = known(value) && headers.includes(String(value)) ? String(value) : "";
        select.addEventListener("change", () => {
          mapping = { ...mapping, [key]: select.value || null };
          runPreview();
        });
        ui.mappingBox.append(make("div", {}, field(selectId, FIELD_NAMES[key] || key, select)));
      }
    }
    const rows = Array.isArray(preview.rows) ? preview.rows : [];
    const total = Number(preview.total) || 0;
    ui.previewSummary.textContent = rows.length ? "Showing the first " + rows.length + " of " + total.toLocaleString("en-US") + "." : "No valid rows were found.";
    for (const entry of rows) {
      const row = make("tr");
      cell(row, entry.callsign);
      cell(row, mhz(entry.output_mhz), "rp-nowrap");
      cell(row, offsetText(entry), "rp-nowrap");
      cell(row, toneText(entry));
      cell(row, modeText(entry));
      cell(row, accessText(entry.access));
      cell(row, entry.location);
      ui.previewBody.append(row);
    }
    const skipped = Array.isArray(preview.skipped) ? preview.skipped : [];
    const skippedCount = Number(preview.skipped_count) || skipped.length;
    ui.skippedTitle.hidden = ui.skipped.hidden = !skipped.length;
    ui.skippedTitle.textContent = "Skipped rows (" + skippedCount.toLocaleString("en-US") + ")";
    for (const item of skipped) ui.skipped.append(make("li", { text: "Line " + item.line + ": " + (item.reason || "Not readable.") }));
    if (skippedCount > skipped.length) ui.skipped.append(make("li", { className: "muted", text: "…and " + plural(skippedCount - skipped.length, "more row", "more rows") + "." }));
  }
  async function runImport(event) {
    event.preventDefault();
    if (ui.importButton.disabled) return;
    const name = ui.name.value.trim();
    if (!name) {
      ui.importStatus.textContent = "Enter a list name.";
      ui.name.focus();
      return;
    }
    const body = { ...importBody(), name, credit: ui.credit.value.trim() };
    const replace = lists.find(list => String(list.id) === ui.target.value);
    if (replace) {
      if (!window.confirm("Replace every repeater in the list " + (replace.name || "Untitled") + " with this file?")) return;
      body.replace_list_id = replace.id;
    }
    ui.importButton.dataset.busy = "1";
    updateImportButtons();
    ui.importStatus.textContent = "Importing…";
    try {
      const data = await request("/api/repeaters/import", body, { timeout: 120000 });
      const imported = Number(data.imported) || 0, skippedCount = Number(data.skipped_count) || 0;
      ui.importStatus.textContent = "Imported " + plural(imported, "repeater", "repeaters") + " into the list " + (data.list?.name || name) + "." +
        (skippedCount ? " " + plural(skippedCount, "row was", "rows were") + " skipped." : "");
      fileText = "";
      preview = null;
      mapping = null;
      ui.file.value = "";
      ui.name.value = "";
      ui.credit.value = "";
      ui.target.value = "";
      renderPreview();
      await Promise.all([loadLists(), loadRepeaters(), refreshStatus()]);
    } catch (error) {
      if (!error.access) ui.importStatus.textContent = error.message;
    } finally {
      delete ui.importButton.dataset.busy;
      updateImportButtons();
    }
  }

  // Repeaters table

  async function loadRepeaters() {
    clearTimeout(searchTimer);
    const query = new URLSearchParams({ limit: "5000" });
    if (ui.filterMode.value) query.set("mode", ui.filterMode.value);
    if (ui.filterBand.value) query.set("band", ui.filterBand.value);
    const text = ui.filterText.value.trim();
    if (text) query.set("q", text);
    const sequence = ++loadSeq;
    try {
      const data = await request("/api/repeaters/repeaters?" + query.toString());
      if (sequence !== loadSeq) return;
      entries = Array.isArray(data.repeaters) ? data.repeaters : [];
      const total = Number(data.total) || entries.length;
      const filtered = ui.filterMode.value || ui.filterBand.value || text;
      ui.tableSummary.textContent = entries.length < total
        ? "Showing " + entries.length.toLocaleString("en-US") + " of " + plural(total, "repeater", "repeaters") + ". Narrow the filters to see the rest."
        : plural(entries.length, "repeater", "repeaters") + (filtered ? " match the filters." : ".");
      ui.tableStatus.textContent = "";
      for (const entry of entries) if (selected.has(String(entry.id))) selected.set(String(entry.id), entry);
      renderTable();
    } catch (error) {
      if (sequence !== loadSeq) return;
      if (!error.access) ui.tableStatus.textContent = error.message;
    }
  }
  function matchesFocus(entry) {
    return focusId && entryIds(entry).some(value => String(value) === focusId);
  }
  function renderTable() {
    editingId = null;
    ui.body.replaceChildren();
    let focusRow = null;
    for (const entry of entries) {
      const row = make("tr");
      row.dataset.id = String(entry.id);
      if (matchesFocus(entry)) {
        row.className = "rp-focus";
        focusRow = focusRow || row;
      }
      const box = make("input", { type: "checkbox", checked: selected.has(String(entry.id)), "aria-label": "Check " + entryName(entry) });
      box.dataset.select = "1";
      box.addEventListener("change", () => {
        if (box.checked) selected.set(String(entry.id), entry);
        else selected.delete(String(entry.id));
        updateSelected();
      });
      row.append(make("td", {}, [box]));
      row.append(make("td", {}, [make("strong", { text: entry.callsign || "—" })]));
      cell(row, mhz(entry.output_mhz), "rp-nowrap");
      cell(row, offsetText(entry), "rp-nowrap");
      cell(row, toneText(entry));
      cell(row, modeText(entry));
      cell(row, accessText(entry.access));
      cell(row, entry.location);
      cell(row, sourcesText(entry));
      const edit = make("button", { className: "button", type: "button", text: "Edit", "aria-label": "Edit " + entryName(entry) });
      const remove = make("button", { className: "button", type: "button", text: "Delete", "aria-label": "Delete " + entryName(entry) });
      edit.addEventListener("click", () => openEditor(entry, row));
      remove.addEventListener("click", () => deleteRepeater(entry, remove));
      row.append(make("td", { className: "rp-nowrap" }, [edit, remove]));
      ui.body.append(row);
    }
    if (!entries.length) {
      const row = make("tr");
      cell(row, "No repeaters yet. Import a list or add a repeater.").colSpan = 10;
      ui.body.append(row);
    }
    updateSelected();
    if (!focusDone) {
      focusDone = true;
      if (focusRow) focusRow.scrollIntoView({ block: "center", inline: "nearest" });
      else ui.tableStatus.textContent = "Repeater " + focusId + " was not found.";
    }
  }
  function updateSelected() {
    const count = selected.size;
    ui.selectedCount.textContent = count ? plural(count, "repeater is", "repeaters are") + " checked." : "No repeaters are checked.";
    const shown = entries.filter(entry => selected.has(String(entry.id))).length;
    ui.checkAll.checked = !!entries.length && shown === entries.length;
    ui.checkAll.indeterminate = shown > 0 && shown < entries.length;
    ui.clearButton.disabled = !count;
  }
  function closeEditor() {
    ui.body.querySelector("tr.rp-edit-row")?.remove();
    editingId = null;
  }
  function openEditor(entry, row) {
    if (editingId === entry.id) return;
    closeEditor();
    ui.addBox.hidden = true;
    ui.addBox.replaceChildren();
    editingId = entry.id;
    const td = make("td", { colspan: "10" }, [editor(entry, closeEditor)]);
    const editRow = make("tr", { className: "rp-edit-row" }, [td]);
    row.after(editRow);
    td.querySelector("input")?.focus();
  }
  function editor(entry, close) {
    const prefix = "comms-repeaters-edit-" + (entry ? entry.id : "new") + "-";
    const text = (key, label, attrs) => {
      const input = make("input", { id: prefix + key, type: "text", autocomplete: "off", ...(attrs || {}) });
      input.value = entry && known(entry[key]) ? String(entry[key]) : "";
      return { key, input, nodes: make("div", {}, field(prefix + key, label, input)) };
    };
    const pick = (key, label, choices, fallback) => {
      const select = make("select", { id: prefix + key }, choices.map(([value, name]) => option(value, name)));
      select.value = entry && choices.some(([value]) => value === entry[key]) ? entry[key] : fallback;
      return { key, input: select, nodes: make("div", {}, field(prefix + key, label, select)) };
    };
    const decimal = { inputmode: "decimal", spellcheck: "false" };
    const inputs = [
      text("callsign", "Call sign", { maxlength: "16", spellcheck: "false" }),
      text("location", "Location", { maxlength: "80" }),
      text("output_mhz", "Output (MHz)", { ...decimal, required: "" }),
      text("input_mhz", "Input (MHz)", decimal),
      text("tone_up", "Tone to open (CTCSS or DCS)", { maxlength: "8", placeholder: "100.0 or D023N", spellcheck: "false" }),
      text("tone_down", "Tone the repeater sends", { maxlength: "8", spellcheck: "false" }),
      pick("mode", "Mode", MODES.map(mode => [mode, MODE_NAMES[mode] || mode]), "FM"),
      text("color_code", "Color code (DMR, 0-15)", { inputmode: "numeric" }),
      text("dmr_id", "DMR ID", { maxlength: "8", inputmode: "numeric", spellcheck: "false" }),
      text("network", "Network", { maxlength: "40", placeholder: "BrandMeister" }),
      pick("access", "Access", ACCESS, "unknown"),
      text("lat", "Latitude", decimal),
      text("lon", "Longitude", decimal),
      text("notes", "Notes", { maxlength: "200" })
    ];
    const status = make("p", { className: "status", role: "status" });
    const save = make("button", { className: "button", type: "submit", text: entry ? "Save" : "Add repeater" });
    const cancel = make("button", { className: "button", type: "button", text: "Cancel" });
    const form = make("form", { className: "rp-form rp-editor" }, [
      make("h3", { text: entry ? "Edit " + entryName(entry) : "Add repeater" }),
      make("div", { className: "rp-grid" }, inputs.map(item => item.nodes)),
      make("div", { className: "actions" }, [save, cancel]),
      status
    ]);
    if (entry && entryIds(entry).length > 1) {
      form.firstChild.after(make("p", { className: "muted", text: "This repeater appears in several lists. Your changes apply to the copy from " + (entry.sources?.[0]?.name || "the first list") + "." }));
    }
    const modeInput = inputs.find(item => item.key === "mode").input;
    const dmrOnly = inputs.filter(item => item.key === "dmr_id" || item.key === "network");
    const showDmr = () => { for (const item of dmrOnly) item.nodes.hidden = modeInput.value !== "DMR"; };
    modeInput.addEventListener("change", showDmr);
    showDmr();
    cancel.addEventListener("click", close);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const body = entry ? { id: entry.id } : {};
      const numbers = ["output_mhz", "input_mhz", "color_code", "dmr_id", "lat", "lon"];
      for (const { key, input } of inputs) {
        const value = dmrOnly.some(item => item.input === input) && modeInput.value !== "DMR" ? "" : input.value.trim();
        if (!value) { body[key] = null; continue; }
        if (numbers.includes(key)) {
          const number = Number(value);
          if (!Number.isFinite(number)) {
            status.textContent = "Enter a number for " + input.labels?.[0]?.textContent + ".";
            input.focus();
            return;
          }
          body[key] = number;
        } else body[key] = key === "callsign" ? value.toUpperCase() : value;
      }
      if (body.output_mhz === null) {
        status.textContent = "Enter the output frequency in MHz.";
        inputs[2].input.focus();
        return;
      }
      if ((body.lat === null) !== (body.lon === null)) {
        status.textContent = "Enter both latitude and longitude, or neither.";
        return;
      }
      save.disabled = true;
      status.textContent = "Saving…";
      try {
        const data = await request("/api/repeaters/repeaters/save", body);
        const saved = data.repeater || {};
        ui.tableStatus.textContent = entry ? "Saved " + entryName({ ...entry, ...saved }) + "." : "Added " + entryName({ ...body, ...saved }) + ".";
        close();
        await Promise.all([loadRepeaters(), refreshStatus()]);
      } catch (error) {
        save.disabled = false;
        if (!error.access) status.textContent = error.message;
      }
    });
    return form;
  }
  async function deleteRepeater(entry, button) {
    const ids = entryIds(entry);
    const copies = ids.length > 1 ? " It appears in " + ids.length + " lists; every copy is deleted." : "";
    if (!window.confirm("Delete the repeater " + entryName(entry) + "?" + copies)) return;
    button.disabled = true;
    ui.tableStatus.textContent = "Deleting…";
    try {
      for (const id of ids) await request("/api/repeaters/repeaters/delete", { id });
      selected.delete(String(entry.id));
      ui.tableStatus.textContent = "Deleted " + entryName(entry) + ".";
      await Promise.all([loadRepeaters(), loadLists(), refreshStatus()]);
    } catch (error) {
      button.disabled = false;
      if (!error.access) ui.tableStatus.textContent = error.message;
      loadRepeaters();
    }
  }

  // Save to PortaPack

  async function saveToPortaPack(event) {
    event.preventDefault();
    if (ui.saveButton.disabled) return;
    const name = ui.listName.value.trim();
    if (!FREQ_NAME.test(name)) {
      ui.saveStatus.textContent = "Use 1 to 32 letters, digits, _ or - for the list name.";
      ui.listName.focus();
      return;
    }
    const chosen = [...selected.values()];
    if (!chosen.length) {
      ui.saveStatus.textContent = "Check at least one repeater in the table first.";
      return;
    }
    if (chosen.length > MAX_FREQMAN_IDS) {
      ui.saveStatus.textContent = "Check at most " + MAX_FREQMAN_IDS + " repeaters for one list.";
      return;
    }
    ui.saveButton.disabled = true;
    ui.saveStatus.textContent = "Preparing the list…";
    try {
      const list = await request("/api/repeaters/freqman", { ids: chosen.map(entry => entry.id) });
      const count = Number(list.count) || 0;
      const skipped = Array.isArray(list.skipped) ? list.skipped : [];
      const skippedText = skippedSentence(skipped, idName(chosen));
      if (!count || !list.text) {
        ui.saveStatus.textContent = "None of the checked repeaters can be saved to the PortaPack." + skippedText;
        return;
      }
      if (!(await writeFreqman(name, list.text, ui.saveStatus))) return;
      ui.saveStatus.textContent = "Saved " + plural(count, "repeater", "repeaters") + " to FREQMAN/" + name + ".TXT on the PortaPack." + skippedText;
    } catch (error) {
      if (!error.access) ui.saveStatus.textContent = error.message || "The frequency list could not be saved.";
    } finally {
      ui.saveButton.disabled = false;
    }
  }
  // Writes FREQMAN/<name>.TXT, asking before replacing a list. Returns false when the admin declines.
  async function writeFreqman(name, text, status) {
    const service = { service: "The PortaPack service is not responding." };
    status.textContent = "Checking the PortaPack…";
    const listing = await request("/api/sigint/freqman", undefined, service);
    const files = Array.isArray(listing.files) ? listing.files : [];
    const exists = files.some(file => String(file?.name || file || "").replace(/\.txt$/i, "").toLowerCase() === name.toLowerCase());
    if (exists && !window.confirm("Replace the frequency list " + name + ".TXT on the PortaPack?")) {
      status.textContent = "Not saved.";
      return false;
    }
    status.textContent = "Saving " + name + ".TXT…";
    await request("/api/sigint/freqman", { name, text }, { ...service, timeout: 60000 });
    return true;
  }
  // " Skipped: <name> (<reason>); …." for the skipped items of a PortaPack or CHIRP reply, or "".
  function skippedSentence(skipped, nameOf) {
    return skipped.length
      ? " Skipped: " + skipped.map(item => nameOf(item) + (item.reason ? " (" + String(item.reason).replace(/\.$/, "") + ")" : "")).join("; ") + "."
      : "";
  }
  function idName(chosen) {
    const byId = new Map(chosen.map(entry => [String(entry.id), entry]));
    return item => {
      const entry = byId.get(String(item.id));
      return entry ? entryName(entry) : "Repeater " + item.id;
    };
  }

  // Export for CHIRP (the file is made by the repeaters service; this page only downloads it)

  async function loadChirpRadios() {
    const sequence = ++chirpSeq;
    try {
      const data = await request("/api/repeaters/chirp/radios");
      if (sequence !== chirpSeq) return;
      chirpRadios = (Array.isArray(data.radios) ? data.radios : []).filter(radio => radio && known(radio.id));
      for (const parts of [ui.chirp, ui.rbChirp]) {
        const previous = parts.radio.value;
        parts.radio.replaceChildren(...chirpRadios.map(radio => option(String(radio.id), radio.label || String(radio.id))));
        const keep = chirpRadios.some(radio => String(radio.id) === previous);
        if (keep) parts.radio.value = previous;
        applyRadio(parts, !keep || !parts.start.value);
      }
      if (ui.chirpStatus.dataset.radios) ui.chirpStatus.textContent = "";
      delete ui.chirpStatus.dataset.radios;
    } catch (error) {
      if (sequence !== chirpSeq || error.access) return;
      ui.chirpStatus.textContent = error.message;
      ui.chirpStatus.dataset.radios = "1";
    }
  }
  function chosenRadio(parts) {
    return chirpRadios.find(radio => String(radio.id) === parts.radio.value) || null;
  }
  function applyRadio(parts, reset) {
    const radio = chosenRadio(parts);
    if (!radio) return;
    parts.start.min = String(radio.first);
    parts.start.max = String(radio.last);
    if (reset) parts.start.value = String(radio.default_start);
  }
  function localDate() {
    const now = new Date();
    return now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0") + "-" + String(now.getDate()).padStart(2, "0");
  }
  function saveFile(name, text) {
    const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
    const link = make("a", { href: url, hidden: true });
    link.download = name;
    document.body.append(link);
    link.click();
    link.remove();
    // Give the browser a moment to start the download before the address is released.
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  // Posts one CHIRP export and downloads the file. body holds ids or entries; nameOf names a skipped item.
  async function downloadChirp(parts, count, body, nameOf) {
    if (parts.button.disabled) return;
    const radio = chosenRadio(parts);
    if (!radio) {
      parts.status.textContent = chirpRadios.length ? "Choose a radio." : "The radio list could not be loaded.";
      if (!chirpRadios.length) loadChirpRadios();
      return;
    }
    if (!count) {
      parts.status.textContent = "Check at least one repeater in the table first.";
      return;
    }
    if (count > MAX_FREQMAN_IDS) {
      parts.status.textContent = "Check at most " + MAX_FREQMAN_IDS + " repeaters for one file.";
      return;
    }
    const raw = parts.start.value.trim();
    const start = raw ? Number(raw) : Number(radio.default_start);
    if (parts.start.validity?.badInput || !Number.isInteger(start) || start < Number(radio.first) || start > Number(radio.last)) {
      parts.status.textContent = "Enter a first memory location from " + radio.first + " to " + radio.last + ".";
      parts.start.focus();
      return;
    }
    parts.button.disabled = true;
    parts.status.textContent = "Preparing the CHIRP file…";
    try {
      const data = await request("/api/repeaters/chirp", { radio: String(radio.id), start, receive_only: parts.receive.checked, ...body }, CHIRP_REQUEST);
      const exported = Number(data.count) || 0;
      const skippedText = skippedSentence(Array.isArray(data.skipped) ? data.skipped : [], nameOf);
      if (!exported || typeof data.text !== "string") {
        parts.status.textContent = "None of the checked repeaters can be exported for this radio." + skippedText;
        return;
      }
      const file = "fieldcache-" + String(radio.id).replace(/[^A-Za-z0-9_-]/g, "") + "-" + localDate() + ".csv";
      saveFile(file, data.text);
      parts.status.textContent = "Downloaded " + plural(exported, "repeater", "repeaters") + " (locations " + data.first + " to " + data.last + ") as " + file + "." + skippedText;
    } catch (error) {
      if (!error.access) parts.status.textContent = error.message || "The CHIRP file could not be made.";
    } finally {
      parts.button.disabled = false;
    }
  }
  function exportChirp(event) {
    event.preventDefault();
    const chosen = [...selected.values()];
    downloadChirp(ui.chirp, chosen.length, { ids: chosen.map(entry => entry.id) }, idName(chosen));
  }
  function exportRbChirp() {
    const chosen = rbPickedEntries();
    const body = {
      entries: chosen.map(entry => ({
        output_mhz: entry.output_mhz, input_mhz: entry.input_mhz ?? null, tone_up: entry.tone_up ?? null, tone_down: entry.tone_down ?? null,
        mode: entry.mode ?? null, callsign: entry.callsign ?? null, location: entry.location ?? null
      })),
      credit: "Data courtesy of RepeaterBook.com"
    };
    downloadChirp(ui.rbChirp, chosen.length, body, item => {
      const entry = chosen[Number(item.index)];
      return entry ? entryName(entry) : "Result " + (Number(item.index) + 1);
    });
  }

  // Put on a radio (the repeaters service makes the channels; the handheld service adds them to a template)

  async function loadTemplates() {
    const sequence = ++templatesSeq;
    try {
      const data = await request("/api/handheld/templates", undefined, HANDHELD_REQUEST);
      if (sequence !== templatesSeq) return;
      handheldTemplates = (Array.isArray(data.templates) ? data.templates : []).filter(template => template && known(template.id));
      templatesState = "ready";
    } catch (error) {
      if (sequence !== templatesSeq || error.access) return;
      handheldTemplates = [];
      templatesState = "down";
    }
    for (const parts of [ui.put, ui.rbPut]) {
      const previous = parts.template.value;
      parts.template.replaceChildren(...handheldTemplates.map(template =>
        option(String(template.id), (template.name || "Untitled") + " (" + (template.label || template.radio || "") + ")")));
      if (handheldTemplates.some(template => String(template.id) === previous)) parts.template.value = previous;
      applyTemplate(parts);
    }
  }
  function chosenTemplate(parts) {
    return handheldTemplates.find(template => String(template.id) === parts.template.value) || null;
  }
  function applyTemplate(parts) {
    const template = chosenTemplate(parts);
    const message = templatesState === "down" ? HANDHELD_DOWN : templatesState === "ready" && !handheldTemplates.length ? NO_TEMPLATES : "";
    parts.empty.textContent = message;
    parts.empty.hidden = !message;
    parts.templateBox.hidden = !handheldTemplates.length;
    parts.zoneBox.hidden = parts.hint.hidden = template?.radio !== "dm32";
    parts.txNote.hidden = parts.receive.checked;
    parts.button.disabled = parts.busy || !template;
  }
  // Turns repeaters into channels, then adds them to the chosen template. body holds ids or entries; nameOf names a skipped item.
  async function putOnRadio(parts, count, body, nameOf) {
    if (parts.busy) return;
    const template = chosenTemplate(parts);
    if (!template) {
      parts.status.textContent = templatesState === "down" ? HANDHELD_DOWN : NO_TEMPLATES;
      return;
    }
    if (!count) {
      parts.status.textContent = "Check at least one repeater in the table first.";
      return;
    }
    if (count > MAX_FREQMAN_IDS) {
      parts.status.textContent = "Check at most " + MAX_FREQMAN_IDS + " repeaters at once.";
      return;
    }
    const dm32 = template.radio === "dm32";
    const name = template.name || "Untitled";
    parts.busy = true;
    applyTemplate(parts);
    parts.status.textContent = "Preparing the channels…";
    try {
      const made = await request("/api/repeaters/handheld", { radio: String(template.radio), receive_only: parts.receive.checked, ...body }, CHIRP_REQUEST);
      const channels = Array.isArray(made.channels) ? made.channels : [];
      const skippedText = skippedSentence(Array.isArray(made.skipped) ? made.skipped : [], nameOf);
      if (!(Number(made.count) || 0) || !channels.length) {
        parts.status.textContent = "None of the checked repeaters can be added to this radio." + skippedText;
        return;
      }
      parts.status.textContent = "Adding the channels to " + name + "…";
      const post = { id: template.id, channels };
      if (dm32) post.zone = parts.zone.value.trim() || null;
      const data = await request("/api/handheld/templates/add_channels", post, HANDHELD_REQUEST);
      const added = Number(data.added?.count) || channels.length;
      const zones = dm32 && Array.isArray(data.added?.zones) ? data.added.zones.filter(Boolean) : [];
      parts.status.textContent = "Added " + (added === 1 ? "1 channel to " : added.toLocaleString("en-US") + " channels to ") + name + "." +
        (zones.length ? " In the zone " + zones.join(", ") + "." : "") + skippedText +
        " Open the Handheld tab to write the template to the radio.";
    } catch (error) {
      if (!error.access) parts.status.textContent = error.message || "The channels could not be added.";
    } finally {
      parts.busy = false;
      applyTemplate(parts);
    }
  }
  function addToTemplate(event) {
    event.preventDefault();
    const chosen = [...selected.values()];
    putOnRadio(ui.put, chosen.length, { ids: chosen.map(entry => entry.id) }, idName(chosen));
  }
  function addRbToTemplate() {
    const chosen = rbPickedEntries();
    const body = {
      entries: chosen.map(entry => ({
        output_mhz: entry.output_mhz, input_mhz: entry.input_mhz ?? null, tone_up: entry.tone_up ?? null, tone_down: entry.tone_down ?? null,
        mode: entry.mode ?? null, callsign: entry.callsign ?? null, location: entry.location ?? null, color_code: entry.color_code ?? null
      })),
      credit: "Data courtesy of RepeaterBook.com"
    };
    putOnRadio(ui.rbPut, chosen.length, body, item => {
      const entry = chosen[Number(item.index)];
      return entry ? entryName(entry) : "Result " + (Number(item.index) + 1);
    });
  }

  function show(view, root, params) {
    if (view !== "repeaters") return;
    const mount = root || document.getElementById("comms-repeaters-root");
    if (!mount) return;
    if (!built) {
      build(mount);
      built = true;
    }
    const wanted = String((params && typeof params.get === "function" && params.get("id")) || "").trim();
    focusId = /^\d+$/.test(wanted) ? wanted : "";
    focusDone = !focusId;
    if (focusId) {
      // Clear the filters so the repeater opened from the map is in the table.
      ui.filterMode.value = "";
      ui.filterBand.value = "";
      ui.filterText.value = "";
    }
    ui.tableStatus.textContent = "";
    active = true;
    loadAll();
  }
  function hide() {
    active = false;
    clearTimeout(searchTimer);
    searchTimer = null;
    clearTimeout(pollTimer);
    pollTimer = null;
    clearTimeout(talkgroupTimer);
    talkgroupTimer = null;
    ++rbSeq;
    dropRbResults();
    if (built) ui.rbToken.value = "";
  }

  window.FieldCacheComms = window.FieldCacheComms || {};
  window.FieldCacheComms.repeaters = { show, hide };
})();
