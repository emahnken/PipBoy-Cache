// PrepperCache
// Copyright (c) 2026 Aaron Morris / A2ThreeD.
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
      filterText: make("input", { id: id("filter-text"), type: "search", autocomplete: "off", placeholder: "Call sign, location or notes" }),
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
      saveStatus: make("p", { className: "status", role: "status" })
    };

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

    ui.filtersForm = make("form", { className: "rp-form rp-filters", role: "search", "aria-label": "Filter repeaters" }, [
      make("div", {}, field(id("filter-mode"), "Mode", ui.filterMode)),
      make("div", {}, field(id("filter-band"), "Band", ui.filterBand)),
      make("div", {}, field(id("filter-text"), "Search", ui.filterText))
    ]);
    const headings = ["Call sign", "Output (MHz)", "Offset", "Tone", "Mode", "Access", "Location", "Source", "Actions"];
    ui.saveForm = make("form", { className: "rp-form" }, [
      ui.selectedCount,
      ...field(id("list-name"), "List name on the PortaPack (1-32 letters, digits, _ or -)", ui.listName),
      make("div", { className: "actions" }, [ui.saveButton, ui.clearButton]),
      ui.saveStatus
    ]);
    ui.sections = [
      make("section", { className: "card" }, [
        make("h2", { text: "Import a list" }),
        make("p", { className: "muted", text: "CHIRP files are detected automatically. Other CSV files need a header row; columns are matched by name." }),
        ui.importForm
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
    updateSelected();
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
      await Promise.all([loadLists(), loadRepeaters()]);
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
    cancel.addEventListener("click", close);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const body = entry ? { id: entry.id } : {};
      const numbers = ["output_mhz", "input_mhz", "color_code", "lat", "lon"];
      for (const { key, input } of inputs) {
        const value = input.value.trim();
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
      const byId = new Map(chosen.map(entry => [String(entry.id), entry]));
      const skippedText = skipped.length
        ? " Skipped: " + skipped.map(item => {
          const entry = byId.get(String(item.id));
          return (entry ? entryName(entry) : "Repeater " + item.id) + (item.reason ? " (" + item.reason.replace(/\.$/, "") + ")" : "");
        }).join("; ") + "."
        : "";
      if (!count || !list.text) {
        ui.saveStatus.textContent = "None of the checked repeaters can be saved to the PortaPack." + skippedText;
        return;
      }
      const service = { service: "The PortaPack service is not responding." };
      ui.saveStatus.textContent = "Checking the PortaPack…";
      const listing = await request("/api/sigint/freqman", undefined, service);
      const files = Array.isArray(listing.files) ? listing.files : [];
      const exists = files.some(file => String(file?.name || file || "").replace(/\.txt$/i, "").toLowerCase() === name.toLowerCase());
      if (exists && !window.confirm("Replace the frequency list " + name + ".TXT on the PortaPack?")) {
        ui.saveStatus.textContent = "Not saved.";
        return;
      }
      ui.saveStatus.textContent = "Saving " + name + ".TXT…";
      await request("/api/sigint/freqman", { name, text: list.text }, { ...service, timeout: 60000 });
      ui.saveStatus.textContent = "Saved " + plural(count, "repeater", "repeaters") + " to FREQMAN/" + name + ".TXT on the PortaPack." + skippedText;
    } catch (error) {
      if (!error.access) ui.saveStatus.textContent = error.message || "The frequency list could not be saved.";
    } finally {
      ui.saveButton.disabled = false;
    }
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
  }

  window.PipBoyComms = window.PipBoyComms || {};
  window.PipBoyComms.repeaters = { show, hide };
})();
