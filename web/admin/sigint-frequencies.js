// PrepperCache
// Copyright (c) 2026 Aaron Morris / A2ThreeD.
// Settings > Sigint > Frequencies: spectrum chart and frequency reference.
(() => {
  const DATA_URL = "/admin/sigint-frequencies.json";
  const SVG_NS = "http://www.w3.org/2000/svg";
  const FREQ_NAME = /^[A-Za-z0-9_-]{1,32}$/;
  const RESIZE_MS = 150;
  const PRESETS = [
    { id: "full", label: "Full range", low: 1, high: 6000, log: true },
    { id: "hf", label: "HF (1-30 MHz)", low: 1, high: 30 },
    { id: "vhf", label: "VHF (30-300 MHz)", low: 30, high: 300 },
    { id: "wxsat", label: "Weather satellites (136.5-138.5 MHz)", low: 136.5, high: 138.5 },
    { id: "marine", label: "Marine and NOAA (156-163 MHz)", low: 156, high: 163 },
    { id: "uhf", label: "UHF (300-1,000 MHz)", low: 300, high: 1000 },
    { id: "lband", label: "L-band (1-2 GHz)", low: 1000, high: 2000 },
    { id: "ism24", label: "2.4 GHz", low: 2390, high: 2490 },
    { id: "ghz5", label: "5 GHz (5.1-6 GHz)", low: 5100, high: 6000 }
  ];
  const LOG_TICKS = [1, 3, 10, 30, 100, 300, 1000, 3000, 6000];
  const STATUS_TEXT = { active: "Active", inactive: "Retired", varies: "Varies" };
  const STYLE = `
    #sigint-frequencies-root [hidden] { display: none !important; }
    #sigint-frequencies-root h3 { margin: 16px 0 4px; }
    #sigint-frequencies-root p, #sigint-frequencies-root li, #sigint-frequencies-root dd { overflow-wrap: anywhere; }
    #sigint-frequencies-root .sf-error { color: var(--status-error, #b02020); }
    #sigint-frequencies-root .sf-presets { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 12px; }
    #sigint-frequencies-root .sf-presets .button { margin: 0; }
    #sigint-frequencies-root .sf-presets .button[aria-pressed="true"] { color: var(--bg-card, #000); background: var(--accent, #006e68); }
    #sigint-frequencies-root .sf-chart { display: block; width: 100%; height: auto; max-width: 100%; color: var(--text); }
    #sigint-frequencies-root .sf-chart text { fill: currentColor; font: 12px/1 ui-monospace, monospace; }
    #sigint-frequencies-root .sf-chart .sf-axis { stroke: var(--border, #888); stroke-width: 1; }
    #sigint-frequencies-root .sf-chart .sf-grid { stroke: var(--border, #888); stroke-width: 1; stroke-dasharray: 2 4; opacity: .5; }
    #sigint-frequencies-root .sf-chart .sf-row-label { fill: var(--muted, #888); }
    #sigint-frequencies-root .sf-chart [role="button"] { cursor: pointer; outline: none; }
    #sigint-frequencies-root .sf-chart [role="button"]:focus .sf-focus,
    #sigint-frequencies-root .sf-chart .sf-selected .sf-focus { stroke: var(--text); stroke-width: 2; opacity: 1; }
    #sigint-frequencies-root .sf-chart .sf-focus { fill: none; opacity: 0; }
    #sigint-frequencies-root .sf-chart .sf-retired { opacity: .45; }
    #sigint-frequencies-root .sf-legend { display: flex; flex-wrap: wrap; gap: 6px; margin: 12px 0 0; padding: 0; list-style: none; }
    #sigint-frequencies-root .sf-chip { display: inline-flex; align-items: center; gap: 6px; margin: 0; padding: 4px 10px; font: inherit; font-size: .85rem; color: var(--text); background: none; border: 1px solid var(--border); border-radius: 999px; cursor: pointer; text-align: left; }
    #sigint-frequencies-root .sf-chip[aria-pressed="false"] { opacity: .5; text-decoration: line-through; }
    #sigint-frequencies-root .sf-swatch { display: inline-block; flex: none; width: 12px; height: 12px; border-radius: 2px; vertical-align: middle; }
    #sigint-frequencies-root .sf-details { margin: 12px 0 0; padding: 12px 14px; border: 1px solid var(--accent, #006e68); }
    #sigint-frequencies-root .sf-details h3 { margin-top: 0; }
    #sigint-frequencies-root .sf-details dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 4px 12px; margin: 0 0 8px; }
    #sigint-frequencies-root .sf-details dt { font-weight: 700; }
    #sigint-frequencies-root .sf-details dd { margin: 0; }
    #sigint-frequencies-root .sf-details-body { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; align-items: start; }
    #sigint-frequencies-root .sf-details-ant { display: flex; flex-direction: column; align-items: center; gap: 6px; width: 120px; text-align: center; }
    #sigint-frequencies-root .sf-details-ant .button { padding: 4px 8px; min-width: 0; max-width: 100%; white-space: normal; }
    #sigint-frequencies-root .sf-antenna.sf-flash { outline: 2px solid var(--accent, #006e68); outline-offset: 2px; }
    @media (max-width: 480px) {
      #sigint-frequencies-root .sf-details-body { grid-template-columns: minmax(0, 1fr); }
      #sigint-frequencies-root .sf-details-ant { width: auto; flex-direction: row; flex-wrap: wrap; justify-content: flex-start; text-align: left; }
      #sigint-frequencies-root .sf-details-ant .sf-ant-pic { width: 40px; height: 80px; }
    }
    #sigint-frequencies-root .sf-badge { display: inline-block; margin-left: 8px; padding: 0 8px; border: 1px solid var(--accent, #006e68); border-radius: 999px; font-size: .85rem; white-space: nowrap; }
    #sigint-frequencies-root .sf-layer { margin: 12px 0 0; padding: 0 0 12px; border-bottom: 1px solid var(--border); }
    #sigint-frequencies-root .sf-layer:last-of-type { border-bottom: 0; }
    #sigint-frequencies-root .sf-list { margin: 6px 0 0; padding-left: 20px; }
    #sigint-frequencies-root .sf-filters { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin: 12px 0; }
    #sigint-frequencies-root .sf-check { display: inline-flex; align-items: center; gap: 8px; cursor: pointer; }
    #sigint-frequencies-root .sf-check input { margin: 0; }
    #sigint-frequencies-root .sf-search, #sigint-frequencies-root .sf-name { display: block; width: 100%; max-width: 420px; margin: 6px 0 12px; box-sizing: border-box; }
    #sigint-frequencies-root .sf-table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    #sigint-frequencies-root table { width: 100%; min-width: 900px; border-collapse: collapse; }
    #sigint-frequencies-root th, #sigint-frequencies-root td { padding: 8px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--border); }
    #sigint-frequencies-root td { overflow-wrap: anywhere; }
    #sigint-frequencies-root td.sf-nowrap { white-space: nowrap; }
    #sigint-frequencies-root tbody tr { cursor: pointer; }
    #sigint-frequencies-root tbody tr.sf-row-selected { outline: 2px solid var(--accent, #006e68); outline-offset: -2px; }
    #sigint-frequencies-root tbody tr.sf-row-retired { opacity: .6; }
    #sigint-frequencies-root .sf-antennas { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; margin: 12px 0 0; padding: 0; list-style: none; }
    @media (min-width: 760px) { #sigint-frequencies-root .sf-antennas { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    @media (min-width: 1200px) { #sigint-frequencies-root .sf-antennas { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
    #sigint-frequencies-root .sf-antenna { display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 12px; align-items: start; min-width: 0; margin: 0; padding: 12px; border: 1px solid var(--border); }
    #sigint-frequencies-root .sf-antenna h3 { margin: 0 0 4px; }
    #sigint-frequencies-root .sf-antenna p { margin: 0 0 8px; }
    #sigint-frequencies-root .sf-ant-label { font-weight: 700; color: var(--accent, #006e68); filter: brightness(1.35); }
    #sigint-frequencies-root .sf-antenna-text { min-width: 0; overflow-wrap: anywhere; }
    #sigint-frequencies-root .sf-ant-pic { display: block; width: 64px; height: 128px; color: var(--accent, #006e68); }
    #sigint-frequencies-root .sf-ant-pic .sf-metal { stroke: var(--muted, #888); }
    #sigint-frequencies-root .sf-ant-pic text { fill: var(--text); stroke: none; font: 10px/1 ui-monospace, monospace; }
  `;

  let built = false;
  let active = false;
  let loading = false;
  let data = null;
  let raw = null;
  let saving = false;
  let ui = {};
  let presetId = "full";
  let selectedId = null;
  let resizeTimer = null;
  let lastWidth = 0;
  const enabledCats = new Set();
  const checked = new Set();
  const filters = { mapOnly: false, showRetired: false, search: "" };
  const byId = new Map();
  const catById = new Map();
  const layerById = new Map();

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
  function svg(tag, attrs, children) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key === "text") node.textContent = value;
      else node.setAttribute(key, String(value));
    }
    for (const child of children || []) node.append(child);
    return node;
  }
  function swatch(categoryId) {
    const node = make("span", { className: "sf-swatch", "aria-hidden": "true" });
    node.style.background = categoryColor(categoryId);
    return node;
  }
  function button(text, onClick, className) {
    const node = make("button", { className: className || "button", type: "button", text });
    if (onClick) node.addEventListener("click", onClick);
    return node;
  }

  // Mayhem FREQMAN lines: f=<Hz>,d=<description without commas, at most 30 characters>.
  function toFreqman(list) {
    return (list || []).map(entry => {
      const hz = Math.round(Number(entry.mhz) * 1e6);
      const name = String(entry.name == null ? "" : entry.name).replace(/,/g, "").trim().slice(0, 30).trim();
      return "f=" + hz + ",d=" + name + "\n";
    }).join("");
  }

  function formatMHz(mhz) {
    return Number(mhz).toLocaleString("en-US", { maximumFractionDigits: 4 });
  }
  function formatFreq(mhz) {
    return formatMHz(mhz) + " MHz";
  }
  function formatTick(mhz) {
    if (mhz >= 1000) return Number(mhz / 1000).toLocaleString("en-US", { maximumFractionDigits: 3 }) + " GHz";
    return formatMHz(mhz) + " MHz";
  }
  function formatBandwidth(khz) {
    return khz == null || khz === "" ? "Unknown" : Number(khz).toLocaleString("en-US", { maximumFractionDigits: 3 }) + " kHz";
  }
  function categoryName(id) {
    return catById.get(id)?.name || String(id || "Other");
  }
  function categoryColor(id) {
    const color = String(catById.get(id)?.color || "");
    return /^#[0-9a-fA-F]{3,8}$/.test(color) ? color : "#888888";
  }
  function layerText(id) {
    if (!id) return "";
    const layer = layerById.get(id);
    const name = layer?.name || String(id);
    return layer?.status ? name + " (" + String(layer.status) + ")" : name;
  }
  function statusText(status) {
    return STATUS_TEXT[status] || String(status || "Unknown");
  }
  function appText(app) {
    return app ? String(app) : "None";
  }

  // Pick the kit antenna for a frequency: the lowest "prefer" among antennas whose ranges cover it, else the fallback.
  function antennaFor(entry, data) {
    const list = Array.isArray(data?.antennas) ? data.antennas.filter(item => item && typeof item === "object") : [];
    const mhz = Number(entry?.mhz);
    const covers = item => Array.isArray(item.ranges) && item.ranges.some(range =>
      Array.isArray(range) && mhz >= Number(range[0]) && mhz <= Number(range[1]));
    const rank = item => {
      const prefer = Number(item.prefer);
      return item.prefer != null && Number.isFinite(prefer) ? prefer : Infinity;
    };
    let antenna = null;
    for (const item of list) {
      if (item.kind !== "antenna" || !covers(item)) continue;
      if (!antenna || rank(item) < rank(antenna)) antenna = item;
    }
    const inRange = !!antenna;
    if (!antenna) antenna = list.find(item => item.id === data?.antenna_fallback) || null;
    return {
      id: antenna ? antenna.id : null,
      antenna,
      in_range: inRange,
      lna: entry?.lna === true,
      amplifier: list.find(item => item.kind === "amplifier") || null,
      note: entry?.antenna_note ? String(entry.antenna_note) : ""
    };
  }

  function antennaText(entry) {
    const pick = antennaFor(entry, data);
    let text = pick.antenna ? String(pick.antenna.name || pick.id) : "Unknown";
    if (pick.antenna && !pick.in_range) text += " (below its rated range)";
    if (pick.lna && pick.amplifier) text += " + " + String(pick.amplifier.name || pick.amplifier.id);
    if (pick.note) text += ". " + pick.note;
    return text;
  }

  // Best antenna for a band: the same pick as the band's middle frequency (lowest "prefer" wins),
  // marked as partial when that antenna's ranges do not cover the whole band.
  function bandAntenna(band) {
    const low = Number(band.low_mhz), high = Number(band.high_mhz);
    const pick = antennaFor({ mhz: (low + high) / 2 }, data);
    const ranges = pick.antenna && Array.isArray(pick.antenna.ranges) ? pick.antenna.ranges : [];
    const whole = ranges.some(range => Array.isArray(range) && low >= Number(range[0]) && high <= Number(range[1]));
    return { ...pick, partial: pick.in_range && !whole };
  }

  function bandAntennaText(band) {
    const pick = bandAntenna(band);
    if (!pick.antenna) return "Unknown";
    let text = String(pick.antenna.name || pick.id);
    if (!pick.in_range) text += " (below its rated range)";
    else if (pick.partial) text += " (covers part of this band)";
    return text;
  }

  // Picture of the suggested antenna beside the details, with a link to its card.
  function detailsAntenna(pick) {
    if (!pick || !pick.antenna) return null;
    const card = () => ui.antCard && ui.antCard.querySelector("#sf-ant-" + CSS.escape(String(pick.id)));
    const go = () => {
      const node = card();
      if (!node) return;
      node.scrollIntoView({ behavior: "smooth", block: "start" });
      node.classList.add("sf-flash");
      setTimeout(() => node.classList.remove("sf-flash"), 2000);
    };
    return make("div", { className: "sf-details-ant" }, [
      antennaPicture(pick.antenna.picture),
      make("span", { className: "muted", text: String(pick.antenna.name || pick.id) }),
      button("Antenna details", go)
    ]);
  }

  // Antenna pictures: simple line art in an 80 x 160 box.
  function sma(y) {
    return [
      svg("rect", { class: "sf-metal", x: 32, y, width: 16, height: 9, rx: 1 }),
      svg("line", { class: "sf-metal", x1: 37, x2: 37, y1: y, y2: y + 9 }),
      svg("line", { class: "sf-metal", x1: 43, x2: 43, y1: y, y2: y + 9 }),
      svg("rect", { class: "sf-metal", x: 35, y: y + 9, width: 10, height: 12 }),
      svg("line", { class: "sf-metal", x1: 35, x2: 45, y1: y + 13, y2: y + 13 }),
      svg("line", { class: "sf-metal", x1: 35, x2: 45, y1: y + 17, y2: y + 17 })
    ];
  }
  function magBase(x, width) {
    return [
      svg("rect", { x, y: 134, width, height: 12, rx: 6 }),
      svg("path", { class: "sf-metal", d: "M" + (x + width) + " 142 C" + (x + width + 10) + " 142 66 156 78 154" })
    ];
  }
  const PICTURES = {
    "telescopic": () => {
      const parts = [];
      const widths = [9, 7, 5.5, 4, 2.5];
      widths.forEach((width, index) => {
        parts.push(svg("rect", { class: "sf-metal", x: 40 - width / 2, y: 112 - index * 24, width, height: 24 }));
      });
      parts.push(svg("circle", { class: "sf-metal", cx: 40, cy: 13, r: 3 }), ...sma(136));
      return parts;
    },
    "blade": () => [
      svg("rect", { x: 29, y: 12, width: 22, height: 98, rx: 11 }),
      svg("rect", { x: 36, y: 110, width: 8, height: 10 }),
      svg("circle", { class: "sf-metal", cx: 40, cy: 126, r: 6 }),
      svg("circle", { class: "sf-metal", cx: 40, cy: 126, r: 2 }),
      ...sma(132)
    ],
    "whip-coil": () => [
      svg("line", { x1: 40, x2: 40, y1: 8, y2: 82 }),
      svg("polyline", { points: "40,82 33,85 47,89 33,93 47,97 33,101 47,105 40,108" }),
      svg("line", { x1: 40, x2: 40, y1: 108, y2: 128 }),
      svg("rect", { x: 36, y: 126, width: 8, height: 8 }),
      ...magBase(24, 32)
    ],
    "mag-tall": () => [
      svg("rect", { x: 31, y: 10, width: 18, height: 116, rx: 9 }),
      svg("rect", { x: 35, y: 126, width: 10, height: 8 }),
      ...magBase(8, 64)
    ],
    "lna": () => [
      svg("rect", { x: 18, y: 56, width: 44, height: 48, rx: 4 }),
      svg("rect", { class: "sf-metal", x: 4, y: 74, width: 14, height: 12, rx: 1 }),
      svg("rect", { class: "sf-metal", x: 62, y: 74, width: 14, height: 12, rx: 1 }),
      svg("line", { x1: 27, x2: 51, y1: 80, y2: 80 }),
      svg("polyline", { points: "45,74 52,80 45,86" }),
      svg("text", { x: 11, y: 68, "text-anchor": "middle", text: "IN" }),
      svg("text", { x: 69, y: 68, "text-anchor": "middle", text: "OUT" })
    ]
  };
  function genericAntenna() {
    return [
      svg("line", { x1: 40, x2: 40, y1: 14, y2: 132 }),
      svg("circle", { cx: 40, cy: 12, r: 2.5 }),
      ...sma(132)
    ];
  }
  function antennaPicture(key) {
    const draw = Object.prototype.hasOwnProperty.call(PICTURES, key) ? PICTURES[key] : genericAntenna;
    return svg("svg", {
      class: "sf-ant-pic", viewBox: "0 0 80 160", width: 64, height: 128, "aria-hidden": "true", focusable: "false",
      fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round"
    }, draw());
  }

  function build(root) {
    if (!document.getElementById("sigint-frequencies-style")) {
      document.head.append(make("style", { id: "sigint-frequencies-style", text: STYLE }));
    }
    const id = (name) => "sigint-freq-" + name;
    ui = {
      root,
      loadStatus: make("p", { className: "status", role: "status", text: "Loading the frequency reference…" }),
      intro: make("section", { className: "card" }),
      chartCard: make("section", { className: "card", hidden: true }),
      presets: make("div", { className: "sf-presets", role: "group", "aria-label": "Frequency range" }),
      chartWrap: make("div"),
      legend: make("ul", { className: "sf-legend", "aria-label": "Categories (select to show or hide)" }),
      details: make("div", { className: "sf-details", role: "region", "aria-label": "Frequency details", tabindex: "-1", hidden: true }),
      useCard: make("section", { className: "card", hidden: true }),
      antCard: make("section", { className: "card", hidden: true }),
      tableCard: make("section", { className: "card", hidden: true }),
      chips: make("div", { className: "sf-legend", role: "group", "aria-label": "Categories" }),
      mapOnly: make("input", { id: id("map-only"), type: "checkbox" }),
      showRetired: make("input", { id: id("retired"), type: "checkbox" }),
      search: make("input", { id: id("search"), className: "sf-search", type: "search", autocomplete: "off", spellcheck: "false", placeholder: "Name, use, mode or app" }),
      tableBody: make("tbody"),
      tableStatus: make("p", { className: "muted", role: "status" }),
      saveCard: make("section", { className: "card", hidden: true }),
      count: make("p", { role: "status" }),
      listName: make("input", { id: id("list-name"), className: "sf-name", type: "text", autocomplete: "off", spellcheck: "false", maxlength: "32", pattern: "[A-Za-z0-9_\\-]{1,32}", value: "FIELDCACHE" }),
      saveButton: make("button", { className: "button", type: "submit", text: "Save as frequency list" }),
      saveStatus: make("p", { className: "status", role: "status" })
    };
    ui.intro.append(make("h2", { text: "Frequency reference" }), ui.loadStatus);

    for (const preset of PRESETS) {
      const node = button(preset.label, () => setPreset(preset.id));
      node.dataset.preset = preset.id;
      ui.presets.append(node);
    }
    ui.chartCard.append(
      make("h2", { text: "Spectrum" }),
      make("p", { className: "muted", text: "Select a band or marker for details. Ringed markers feed a planned map layer; faded, dashed ones are retired." }),
      ui.presets, ui.chartWrap, ui.legend, ui.details
    );

    ui.useCard.append(make("h2", { text: "Use cases" }));
    ui.antCard.append(make("h2", { text: "Antennas" }));

    ui.mapOnly.addEventListener("change", () => { filters.mapOnly = ui.mapOnly.checked; renderTable(); });
    ui.showRetired.addEventListener("change", () => { filters.showRetired = ui.showRetired.checked; renderTable(); });
    ui.search.addEventListener("input", () => { filters.search = ui.search.value.trim().toLowerCase(); renderTable(); });
    ui.tableCard.append(
      make("h2", { text: "Frequencies" }),
      make("h3", { text: "Categories" }), ui.chips,
      make("div", { className: "sf-filters" }, [
        make("label", { className: "sf-check" }, [ui.mapOnly, document.createTextNode("Feeds the map")]),
        make("label", { className: "sf-check" }, [ui.showRetired, document.createTextNode("Show retired")])
      ]),
      make("label", { for: id("search"), text: "Search" }), ui.search,
      ui.tableStatus,
      make("div", { className: "sf-table-wrap" }, [
        make("table", {}, [
          make("thead", {}, [make("tr", {}, ["Save", "Frequency (MHz)", "Name", "Category", "Mode", "Bandwidth (kHz)", "Use", "Mayhem app", "Map", "Status"].map(text => make("th", { scope: "col", text })))]),
          ui.tableBody
        ])
      ])
    );

    const form = make("form", {}, [
      ui.count,
      make("div", { className: "actions" }, [button("Select shown", selectShown), button("Clear", clearChecked)]),
      make("label", { for: id("list-name"), text: "List name (1-32 letters, digits, _ or -)" }), ui.listName,
      make("div", { className: "actions" }, [ui.saveButton]),
      ui.saveStatus
    ]);
    form.addEventListener("submit", save);
    ui.saveCard.append(
      make("h2", { text: "Save to PortaPack" }),
      make("p", { text: "Check frequencies in the table above, then save them to the PortaPack SD card as a frequency list (FREQMAN/<name>.TXT). Open it on the PortaPack in Frequency Manager or the Recon and Scanner apps." }),
      form
    );

    root.replaceChildren(ui.intro, ui.chartCard, ui.antCard, ui.useCard, ui.tableCard, ui.saveCard);
    built = true;
  }

  async function load() {
    if (loading || data) return;
    loading = true;
    ui.loadStatus.className = "status";
    ui.loadStatus.textContent = "Loading the frequency reference…";
    try {
      const response = await fetch(DATA_URL, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error("The frequency reference could not be loaded (HTTP " + response.status + ").");
      const parsed = await response.json();
      if (!parsed || !Array.isArray(parsed.frequencies)) throw new Error("The frequency reference file is not valid.");
      raw = parsed;
      setData(parsed);
    } catch (error) {
      ui.loadStatus.className = "status sf-error";
      ui.loadStatus.textContent = error instanceof SyntaxError ? "The frequency reference file is not valid." : (error.message || "The frequency reference could not be loaded.");
      ui.loadStatus.append(" ", button("Try again", load));
    } finally {
      loading = false;
    }
  }

  function setData(parsed) {
    data = {
      notes: Array.isArray(parsed.notes) ? parsed.notes : [],
      region: parsed.region || "",
      updated: parsed.updated || "",
      categories: Array.isArray(parsed.categories) ? parsed.categories : [],
      layers: Array.isArray(parsed.map_layers) ? parsed.map_layers : [],
      bands: (Array.isArray(parsed.bands) ? parsed.bands : []).filter(band => Number.isFinite(Number(band.low_mhz)) && Number.isFinite(Number(band.high_mhz))),
      antennas: Array.isArray(parsed.antennas) ? parsed.antennas.filter(item => item && typeof item === "object") : [],
      antenna_fallback: parsed.antenna_fallback || null,
      frequencies: parsed.frequencies.filter(entry => entry && entry.id && Number.isFinite(Number(entry.mhz))).slice().sort((a, b) => Number(a.mhz) - Number(b.mhz))
    };
    byId.clear();
    catById.clear();
    layerById.clear();
    data.frequencies.forEach(entry => byId.set(String(entry.id), entry));
    data.categories.forEach(category => catById.set(category.id, category));
    data.layers.forEach(layer => layerById.set(layer.id, layer));
    // Categories used by entries but missing from the list still get a row.
    for (const item of [...data.frequencies, ...data.bands]) {
      if (!catById.has(item.category)) {
        const category = { id: item.category, name: String(item.category || "Other"), color: "#888888" };
        data.categories.push(category);
        catById.set(category.id, category);
      }
    }
    enabledCats.clear();
    data.categories.forEach(category => enabledCats.add(category.id));
    renderIntro();
    renderLegend();
    renderChart();
    renderUseCases();
    renderAntennas();
    renderTable();
    ui.chartCard.hidden = false;
    ui.useCard.hidden = false;
    ui.antCard.hidden = false;
    ui.tableCard.hidden = false;
    ui.saveCard.hidden = false;
  }

  function renderIntro() {
    const facts = [];
    if (data.region) facts.push("Region: " + data.region);
    if (data.updated) facts.push("Updated " + data.updated);
    ui.intro.replaceChildren(
      make("h2", { text: "Frequency reference" }),
      make("p", { text: "Common frequencies a HackRF One with a PortaPack can listen to, shown on a spectrum chart, with what each is used for and which Mayhem app receives it." }),
      make("ul", {}, data.notes.map(note => make("li", { text: String(note) }))),
      make("p", { className: "muted", text: facts.join(" · ") })
    );
  }

  // Spectrum chart.
  function currentPreset() {
    return PRESETS.find(preset => preset.id === presetId) || PRESETS[0];
  }
  function setPreset(id) {
    presetId = id;
    renderChart();
  }
  function scaleFor(preset, left, width) {
    if (preset.log) {
      const lo = Math.log10(preset.low);
      const span = Math.log10(preset.high) - lo;
      return mhz => left + (Math.log10(Math.max(mhz, preset.low)) - lo) / span * width;
    }
    return mhz => left + (mhz - preset.low) / (preset.high - preset.low) * width;
  }
  function linearTicks(low, high) {
    const raw = (high - low) / 5;
    const power = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map(m => m * power).find(s => s >= raw) || raw;
    const ticks = [];
    for (let value = Math.ceil(low / step) * step; value <= high + step * 1e-9; value += step) ticks.push(Number(value.toFixed(6)));
    return ticks;
  }
  function chartWidth() {
    const width = Math.round(ui.chartWrap.clientWidth || ui.root?.clientWidth || 640);
    return Math.max(320, Math.min(1200, width));
  }

  function renderChart() {
    if (!data) return;
    const preset = currentPreset();
    ui.presets.querySelectorAll("button").forEach(node => node.setAttribute("aria-pressed", String(node.dataset.preset === preset.id)));
    const W = chartWidth();
    lastWidth = W;
    const pad = 12;
    const plotW = W - pad * 2;
    const x = scaleFor(preset, pad, plotW);
    const inRange = mhz => mhz >= preset.low && mhz <= preset.high;
    const rows = data.categories.filter(category => enabledCats.has(category.id)).map(category => ({
      category,
      bands: data.bands.filter(band => band.category === category.id && Number(band.high_mhz) >= preset.low && Number(band.low_mhz) <= preset.high),
      marks: data.frequencies.filter(entry => entry.category === category.id && inRange(Number(entry.mhz)))
    })).filter(row => row.bands.length || row.marks.length);

    const rowH = 40;
    const top = 8;
    const axisY = top + rows.length * rowH + 4;
    const H = axisY + 28;
    const ticks = preset.log ? LOG_TICKS : linearTicks(preset.low, preset.high);
    const chart = svg("svg", { class: "sf-chart", viewBox: "0 0 " + W + " " + H, width: "100%", role: "group", "aria-label": "Spectrum chart, " + preset.label + (preset.log ? ", logarithmic scale" : "") });
    chart.append(svg("title", { text: "Spectrum chart: " + preset.label }));

    const grid = svg("g", { "aria-hidden": "true" });
    let labelEnd = -Infinity;
    ticks.forEach((tick, index) => {
      const tx = x(tick);
      grid.append(svg("line", { class: "sf-grid", x1: tx, x2: tx, y1: top, y2: axisY }));
      grid.append(svg("line", { class: "sf-axis", x1: tx, x2: tx, y1: axisY, y2: axisY + 5 }));
      const text = formatTick(tick);
      const textW = text.length * 7.5;
      const anchor = index === 0 && tx - pad < 30 ? "start" : (index === ticks.length - 1 && W - pad - tx < 30 ? "end" : "middle");
      const start = anchor === "start" ? tx : (anchor === "end" ? tx - textW : tx - textW / 2);
      // Skip a label that would overlap the previous one (log ticks crowd near 6 GHz on narrow screens).
      if (start < labelEnd + 6) return;
      labelEnd = start + textW;
      grid.append(svg("text", { x: tx, y: axisY + 19, "text-anchor": anchor, text }));
    });
    grid.append(svg("line", { class: "sf-axis", x1: pad, x2: W - pad, y1: axisY, y2: axisY }));
    chart.append(grid);

    rows.forEach((row, index) => {
      const y = top + index * rowH;
      const mid = y + 27;
      const color = categoryColor(row.category.id);
      chart.append(svg("text", { class: "sf-row-label", x: pad, y: y + 12, "aria-hidden": "true", text: row.category.name }));
      chart.append(svg("line", { class: "sf-grid", x1: pad, x2: W - pad, y1: mid, y2: mid, "aria-hidden": "true" }));
      for (const band of row.bands) {
        const low = Math.max(Number(band.low_mhz), preset.low);
        const high = Math.min(Number(band.high_mhz), preset.high);
        let x1 = x(low);
        let x2 = x(high);
        if (x2 - x1 < 4) { const c = (x1 + x2) / 2; x1 = c - 2; x2 = c + 2; }
        const label = band.name + ", " + formatMHz(band.low_mhz) + " to " + formatFreq(band.high_mhz);
        const group = svg("g", { tabindex: "0", role: "button", "aria-label": label }, [
          svg("title", { text: label }),
          svg("rect", { x: x1, y: mid - 6, width: x2 - x1, height: 12, rx: 2, fill: color, "fill-opacity": ".45", stroke: color }),
          svg("rect", { class: "sf-focus", x: x1 - 2, y: mid - 8, width: x2 - x1 + 4, height: 16, rx: 3 })
        ]);
        bindActivate(group, () => showDetails({ band }));
        chart.append(group);
      }
      for (const entry of row.marks) {
        const cx = x(Number(entry.mhz));
        const retired = entry.status === "inactive";
        const label = entry.name + ", " + formatFreq(entry.mhz) + (retired ? ", retired" : "") + (entry.map ? ", feeds the " + (layerById.get(entry.map)?.name || entry.map) + " map layer" : "");
        const group = svg("g", { tabindex: "0", role: "button", "aria-label": label, "data-id": entry.id, class: (retired ? "sf-retired" : "") + (String(entry.id) === selectedId ? " sf-selected" : "") }, [
          svg("title", { text: label }),
          svg("line", { x1: cx, x2: cx, y1: mid - 9, y2: mid + 9, stroke: color, "stroke-width": 2, "stroke-dasharray": retired ? "2 2" : "none" }),
          svg("circle", { cx, cy: mid, r: 4, fill: retired ? "none" : color, stroke: color, "stroke-width": 1.5, "stroke-dasharray": retired ? "2 2" : "none" })
        ]);
        if (entry.map) group.append(svg("circle", { cx, cy: mid, r: 8, fill: "none", stroke: color, "stroke-width": 1.5, "stroke-dasharray": retired ? "2 2" : "none" }));
        group.append(svg("circle", { class: "sf-focus", cx, cy: mid, r: 11 }));
        bindActivate(group, () => showDetails({ entry }));
        chart.append(group);
      }
    });
    if (!rows.length) {
      ui.chartWrap.replaceChildren(make("p", { className: "muted", text: "Nothing to show in this range. Pick another range or turn on more categories." }));
      return;
    }
    ui.chartWrap.replaceChildren(chart);
  }

  function bindActivate(node, handler) {
    node.addEventListener("click", handler);
    node.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        handler();
      }
    });
  }

  function renderLegend() {
    const chip = category => {
      const node = make("button", { className: "sf-chip", type: "button", "aria-pressed": String(enabledCats.has(category.id)) }, [
        swatch(category.id),
        document.createTextNode(category.name)
      ]);
      node.addEventListener("click", () => toggleCategory(category.id));
      return node;
    };
    ui.legend.replaceChildren(...data.categories.map(category => make("li", {}, [chip(category)])));
    ui.chips.replaceChildren(...data.categories.map(chip));
  }

  function toggleCategory(id) {
    if (enabledCats.has(id)) enabledCats.delete(id);
    else enabledCats.add(id);
    renderLegend();
    renderChart();
    renderTable();
  }

  function showDetails({ entry, band }) {
    const rows = [];
    let title;
    if (entry) {
      title = entry.name;
      selectedId = String(entry.id);
      rows.push(
        ["Frequency", formatFreq(entry.mhz)],
        ["Category", categoryName(entry.category)],
        ["Mode", entry.mode || "Unknown"],
        ["Bandwidth", formatBandwidth(entry.bandwidth_khz)],
        ["Use", entry.use || ""],
        ["Mayhem app", appText(entry.mayhem_app)],
        ["Antenna", antennaText(entry)],
        ["Map layer", entry.map ? layerText(entry.map) : "None"],
        ["Status", statusText(entry.status)]
      );
    } else {
      title = band.name;
      selectedId = null;
      rows.push(
        ["Range", formatMHz(band.low_mhz) + " to " + formatFreq(band.high_mhz)],
        ["Category", categoryName(band.category)],
        ["Antenna", bandAntennaText(band)]
      );
      const inside = data.frequencies.filter(item => item.category === band.category && Number(item.mhz) >= Number(band.low_mhz) && Number(item.mhz) <= Number(band.high_mhz));
      if (inside.length) rows.push(["Listed frequencies", inside.map(item => item.name + " (" + formatFreq(item.mhz) + ")").join("; ")]);
    }
    ui.details.replaceChildren(
      make("h3", { text: title }),
      make("div", { className: "sf-details-body" }, [
        make("dl", {}, rows.flatMap(([term, value]) => [make("dt", { text: term }), make("dd", { text: String(value) })])),
        detailsAntenna(entry ? antennaFor(entry, data) : bandAntenna(band))
      ].filter(Boolean)),
      make("div", { className: "actions" }, [button("Close", closeDetails)])
    );
    ui.details.hidden = false;
    markSelected();
  }

  function closeDetails() {
    if (!ui.details) return;
    ui.details.hidden = true;
    ui.details.replaceChildren();
    selectedId = null;
    markSelected();
  }

  function markSelected() {
    ui.chartWrap.querySelectorAll("g[data-id]").forEach(node => node.classList.toggle("sf-selected", node.getAttribute("data-id") === selectedId));
    ui.tableBody.querySelectorAll("tr[data-id]").forEach(node => node.classList.toggle("sf-row-selected", node.dataset.id === selectedId));
  }

  function selectRow(entry) {
    const mhz = Number(entry.mhz);
    const preset = currentPreset();
    if (!enabledCats.has(entry.category)) {
      enabledCats.add(entry.category);
      renderLegend();
      presetId = mhz >= preset.low && mhz <= preset.high ? presetId : "full";
      renderChart();
    } else if (mhz < preset.low || mhz > preset.high) {
      setPreset("full");
    }
    showDetails({ entry });
    ui.chartCard.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  function renderUseCases() {
    const blocks = data.layers.map(layer => {
      const entries = data.frequencies.filter(entry => entry.map === layer.id);
      const heading = make("h3", { text: layer.name || layer.id });
      if (layer.status) heading.append(make("span", { className: "sf-badge", text: layer.status === "planned" ? "Planned" : String(layer.status) }));
      return make("div", { className: "sf-layer" }, [
        heading,
        make("p", { text: layer.description || "" }),
        entries.length
          ? make("ul", { className: "sf-list" }, entries.map(entry => make("li", {
            text: entry.name + " · " + formatFreq(entry.mhz) + " · Mayhem app: " + appText(entry.mayhem_app) + (entry.status === "inactive" ? " (retired)" : "")
          })))
          : make("p", { className: "muted", text: "No listed frequencies." })
      ]);
    });
    ui.useCard.replaceChildren(
      make("h2", { text: "Use cases" }),
      make("p", { className: "muted", text: "These will become overlays on the offline map once Field Cache can decode them from the PortaPack." }),
      ...blocks
    );
  }

  function rangesText(item) {
    const ranges = Array.isArray(item.ranges) ? item.ranges.filter(range => Array.isArray(range) && range.length >= 2) : [];
    return ranges.map(range => formatFreq(range[0]) + " to " + formatFreq(range[1])).join(" and ");
  }
  function gainText(item) {
    if (item.gain_dbi != null && item.gain_dbi !== "") return formatMHz(item.gain_dbi) + " dBi";
    if (item.gain_db != null && item.gain_db !== "") return formatMHz(item.gain_db) + " dB";
    return "";
  }

  function renderAntennas() {
    const listed = data.frequencies.filter(entry => entry.status !== "inactive");
    const items = data.antennas.map(item => {
      const suggested = item.kind === "amplifier"
        ? listed.filter(entry => entry.lna === true)
        : listed.filter(entry => antennaFor(entry, data).id === item.id);
      // Each section gets a bold label so the card is easy to scan.
      const lines = [
        ["Range", rangesText(item)],
        ["Advertised gain", gainText(item)],
        ["Connector", item.connector],
        ["Looks like", item.looks_like],
        ["Best for", item.best_for],
        ["Tips", item.tips],
        ["Suggested for", suggested.length ? suggested.map(entry => entry.name).join(", ") : "None of the listed frequencies"]
      ].filter(([, value]) => value != null && value !== "");
      return make("li", { className: "sf-antenna", id: "sf-ant-" + String(item.id) }, [
        antennaPicture(item.picture),
        make("div", { className: "sf-antenna-text" }, [
          make("h3", { text: String(item.name || item.id || "Antenna") }),
          ...lines.map(([label, value]) => make("p", {}, [make("strong", { className: "sf-ant-label", text: label + ":" }), " " + String(value)]))
        ])
      ]);
    });
    ui.antCard.replaceChildren(
      make("h2", { text: "Antennas" }),
      make("p", { className: "muted", text: "Which antenna from your kit to use for each listed frequency." }),
      items.length ? make("ul", { className: "sf-antennas" }, items) : make("p", { className: "muted", text: "No antennas listed." })
    );
  }

  // Table and filters.
  function shownEntries() {
    return data.frequencies.filter(entry => {
      if (!enabledCats.has(entry.category)) return false;
      if (filters.mapOnly && !entry.map) return false;
      if (!filters.showRetired && entry.status === "inactive") return false;
      if (filters.search) {
        const haystack = [entry.name, entry.use, entry.mode, entry.mayhem_app].map(value => String(value || "").toLowerCase()).join("\n");
        if (!haystack.includes(filters.search)) return false;
      }
      return true;
    });
  }

  function renderTable() {
    if (!data) return;
    const entries = shownEntries();
    ui.tableBody.replaceChildren(...entries.map(entry => {
      const id = String(entry.id);
      const retired = entry.status === "inactive";
      const box = make("input", { type: "checkbox", "aria-label": "Save " + entry.name, checked: checked.has(id) && !retired, disabled: retired });
      if (retired) box.title = "Retired frequencies cannot be saved";
      box.addEventListener("change", () => {
        if (box.checked && !retired) checked.add(id);
        else checked.delete(id);
        updateCount();
      });
      const mapCell = make("td");
      if (entry.map) mapCell.append(make("span", { className: "sf-badge", text: layerText(entry.map) }));
      const row = make("tr", { "data-id": id, className: (retired ? "sf-row-retired" : "") + (id === selectedId ? " sf-row-selected" : "") }, [
        make("td", {}, [box]),
        make("td", { className: "sf-nowrap", text: formatMHz(entry.mhz) }),
        make("td", { text: entry.name }),
        make("td", {}, [
          swatch(entry.category),
          document.createTextNode(" " + categoryName(entry.category))
        ]),
        make("td", { className: "sf-nowrap", text: entry.mode || "" }),
        make("td", { className: "sf-nowrap", text: entry.bandwidth_khz == null ? "" : Number(entry.bandwidth_khz).toLocaleString("en-US", { maximumFractionDigits: 3 }) }),
        make("td", { text: entry.use || "" }),
        make("td", { text: entry.mayhem_app || "" }),
        mapCell,
        make("td", { className: "sf-nowrap", text: entry.status === "active" ? "" : statusText(entry.status) })
      ]);
      row.addEventListener("click", event => {
        if (event.target.closest("input, label, a, button")) return;
        selectRow(entry);
      });
      return row;
    }));
    if (!entries.length) {
      ui.tableBody.append(make("tr", {}, [make("td", { colspan: "10", className: "muted", text: "No frequencies match these filters." })]));
    }
    ui.tableStatus.textContent = "Showing " + entries.length + " of " + data.frequencies.length + " frequencies. Select a row to see it on the chart.";
    updateCount();
  }

  // Only checked rows that are currently shown (and not retired) are saved.
  function savableEntries() {
    return shownEntries().filter(entry => checked.has(String(entry.id)) && entry.status !== "inactive");
  }

  function updateCount() {
    if (!data) return;
    const savable = savableEntries();
    const hidden = [...checked].filter(id => byId.has(id) && !savable.some(entry => String(entry.id) === id)).length;
    let text = savable.length === 1 ? "1 frequency checked." : savable.length + " frequencies checked.";
    if (hidden) text += " " + hidden + " more checked but hidden by the filters will not be saved.";
    ui.count.textContent = text;
    ui.saveButton.disabled = saving || !savable.length;
  }

  function selectShown() {
    shownEntries().filter(entry => entry.status !== "inactive").forEach(entry => checked.add(String(entry.id)));
    renderTable();
  }

  function clearChecked() {
    checked.clear();
    renderTable();
  }

  async function request(path, body) {
    let response;
    try {
      response = await fetch(path, {
        credentials: "same-origin", cache: "no-store",
        ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      });
    } catch {
      throw new Error("Could not reach Field Cache. Check the connection and try again.");
    }
    let result = {};
    try { result = (await response.json()) || {}; } catch { result = {}; }
    if (!response.ok) {
      if (response.status === 401) throw new Error("Sign in to Settings to use the PortaPack.");
      if (response.status === 403 && (result.admin_password_required || result.error === "admin_password_required")) {
        throw new Error("Set an admin password under System > Admin Access first.");
      }
      const fallback = response.status === 502 || response.status === 503 ? "The PortaPack service is not responding." : "The request could not be completed (HTTP " + response.status + ").";
      throw new Error(typeof result.error === "string" && result.error ? result.error : fallback);
    }
    return result;
  }

  async function save(event) {
    event.preventDefault();
    if (saving) return;
    const name = ui.listName.value.trim();
    if (!FREQ_NAME.test(name)) {
      ui.saveStatus.textContent = "Use 1 to 32 letters, digits, _ or - for the list name.";
      ui.listName.focus();
      return;
    }
    const entries = savableEntries();
    if (!entries.length) {
      ui.saveStatus.textContent = "Check at least one frequency in the table first.";
      return;
    }
    saving = true;
    ui.saveButton.disabled = true;
    ui.saveStatus.textContent = "Checking the PortaPack…";
    try {
      const listing = await request("/api/sigint/freqman");
      const files = Array.isArray(listing.files) ? listing.files : [];
      const exists = files.some(file => String(file?.name || file || "").replace(/\.txt$/i, "").toLowerCase() === name.toLowerCase());
      if (exists && !window.confirm("Replace the frequency list " + name + ".TXT on the PortaPack?")) {
        ui.saveStatus.textContent = "Not saved.";
        return;
      }
      ui.saveStatus.textContent = "Saving " + name + ".TXT…";
      await request("/api/sigint/freqman", { name, text: toFreqman(entries) });
      ui.saveStatus.textContent = "Saved " + entries.length + (entries.length === 1 ? " frequency" : " frequencies") + " to FREQMAN/" + name + ".TXT on the PortaPack.";
    } catch (error) {
      ui.saveStatus.textContent = error.message || "The frequency list could not be saved.";
    } finally {
      saving = false;
      updateCount();
    }
  }

  function onResize() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      resizeTimer = null;
      if (active && data && Math.abs(chartWidth() - lastWidth) > 8) renderChart();
    }, RESIZE_MS);
  }

  function show(view, root) {
    if (view !== "frequencies") return;
    const mount = root || document.getElementById("sigint-frequencies-root");
    if (!mount) return;
    if (!built || ui.root !== mount || !mount.contains(ui.intro)) build(mount);
    if (!active) window.addEventListener("resize", onResize);
    active = true;
    if (raw && ui.chartCard.hidden) setData(raw);
    else if (data) {
      if (Math.abs(chartWidth() - lastWidth) > 8) renderChart();
    } else {
      load();
    }
  }

  function hide() {
    active = false;
    window.removeEventListener("resize", onResize);
    clearTimeout(resizeTimer);
    resizeTimer = null;
    closeDetails();
  }

  window.FieldCacheSigint = window.FieldCacheSigint || {};
  window.FieldCacheSigint.frequencies = { show, hide, toFreqman, antennaFor };
})();
