// PrepperCache
// Copyright (c) 2026 Aaron Morris / A2ThreeD.
// Settings > Comms > Mesh: mesh radio status, connection settings, nodes, and messages.
(() => {
  const MAX_BYTES = 200;
  const POLL_MS = 5000;
  const CONNECTED_SECONDS = 2 * 3600;
  const FILTER_KEY = "fieldcache-mesh-node-filters";
  const STYLE = `
    #comms-mesh-root h3 { margin: 16px 0 4px; }
    #comms-mesh-root .mesh-error { color: var(--status-error, #b02020); }
    #comms-mesh-root .mesh-notice { margin: 12px 0 0; padding: 12px 14px; border: 1px solid var(--status-warning, #916000); }
    #comms-mesh-root [hidden] { display: none !important; }
    #comms-mesh-root dl { margin: 0; }
    #comms-mesh-root dt { font-weight: 700; margin-top: 12px; }
    #comms-mesh-root dd { margin: 4px 0; overflow-wrap: anywhere; }
    #comms-mesh-root .mesh-badge { display: inline-block; margin-left: 8px; padding: 0 8px; border: 1px solid var(--accent, #006e68); border-radius: 999px; font-size: .85rem; white-space: nowrap; }
    #comms-mesh-root .mesh-form label:not(.mesh-check) { display: block; margin-top: 12px; }
    #comms-mesh-root .mesh-form :is(select, input:not([type="checkbox"]), textarea) { display: block; width: 100%; max-width: 420px; margin: 6px 0 12px; box-sizing: border-box; }
    #comms-mesh-root textarea { max-width: 100%; min-height: 96px; resize: vertical; padding: 12px 14px; font: inherit; color: var(--text); background: var(--bg-secondary, #fff); border: 1px solid var(--border); }
    #comms-mesh-root .mesh-form textarea { max-width: 100%; }
    #comms-mesh-root .mesh-check { display: flex; align-items: center; gap: 8px; margin: 12px 0; cursor: pointer; }
    #comms-mesh-root .mesh-check input { margin: 0; }
    #comms-mesh-root .mesh-table-wrap { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    #comms-mesh-root table { width: 100%; min-width: 900px; border-collapse: collapse; }
    #comms-mesh-root th, #comms-mesh-root td { padding: 8px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--border); }
    #comms-mesh-root td { overflow-wrap: anywhere; }
    #comms-mesh-root td label { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; cursor: pointer; }
    #comms-mesh-root tr.mesh-focus td { background: var(--accent-subtle, #e1f2ee); }
    #comms-mesh-root tr.mesh-focus td:first-child { box-shadow: inset 4px 0 var(--accent, #006e68); }
    #comms-mesh-root .mesh-log { max-height: 420px; margin: 12px 0 16px; padding: 0; overflow-y: auto; list-style: none; border: 1px solid var(--border); }
    #comms-mesh-root .mesh-log li { padding: 8px 12px; border-bottom: 1px solid var(--border); }
    #comms-mesh-root .mesh-log li.outgoing { border-left: 4px solid var(--accent, #006e68); }
    #comms-mesh-root .mesh-meta { margin: 0; font-size: .85rem; color: var(--muted); overflow-wrap: anywhere; }
    #comms-mesh-root .mesh-text { margin: 4px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
    #comms-mesh-root .mesh-compose-row { display: flex; flex-wrap: wrap; gap: 0 16px; }
    #comms-mesh-root .mesh-compose-row > div { flex: 1 1 200px; min-width: 0; }
    #comms-mesh-root .mesh-filters { display: flex; flex-wrap: wrap; gap: 0 24px; }
    #comms-mesh-root .mesh-top { display: flex; flex-wrap: wrap; gap: 0 20px; align-items: stretch; }
    #comms-mesh-root .mesh-top > .card { flex: 1 1 380px; min-width: 0; }
    #comms-mesh-root .mesh-top > .mesh-messages { flex-grow: 1.4; display: flex; flex-direction: column; }
    #comms-mesh-root .mesh-messages .mesh-log { flex: 1 1 auto; min-height: 160px; max-height: 340px; }
    #comms-mesh-root .mesh-counter.over { color: var(--status-error, #b02020); font-weight: 700; }
  `;

  let built = false;
  let active = false;
  let ui = {};
  let encoder = null;
  const messages = new Map();
  let status = null;
  let checking = false;
  let nodes = [];
  let messagesLoaded = false;
  let settingsLoaded = false;
  let pendingToggles = 0;
  let pollTimer = null;
  let polling = false;
  let sending = false;
  let focusNode = "";
  let focusDone = true;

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
  function check(input, label) {
    return make("label", { className: "mesh-check" }, [input, document.createTextNode(label)]);
  }

  function build(root) {
    if (!document.getElementById("comms-mesh-style")) {
      document.head.append(make("style", { id: "comms-mesh-style", text: STYLE }));
    }
    encoder = new TextEncoder();
    const id = (name) => "comms-mesh-" + name;
    ui = {
      notice: make("p", { className: "mesh-notice", role: "alert", hidden: true }),
      pageError: make("p", { className: "mesh-error", role: "alert", hidden: true }),
      connection: make("strong", { "aria-live": "polite", text: "Checking the mesh radio…" }),
      simulate: make("span", { className: "mesh-badge", hidden: true, text: "Simulation: no real radio" }),
      local: make("dd", { text: "Unavailable" }),
      hardware: make("dd", { text: "Unavailable" }),
      firmware: make("dd", { text: "Unavailable" }),
      region: make("dd", { text: "Unavailable" }),
      channels: make("dd", { text: "Unavailable" }),
      lastError: make("dd", { text: "None" }),
      lastRx: make("dd", { text: "Never" }),
      lastCheck: make("dd", { text: "Not checked yet" }),
      checkButton: make("button", { className: "button", type: "button", text: "Check radio" }),
      checkStatus: make("p", { className: "status", role: "status" }),
      enabled: make("input", { id: id("enabled"), type: "checkbox" }),
      transport: make("select", { id: id("transport") }, [option("tcp", "Wi-Fi (TCP)"), option("serial", "USB")]),
      host: make("input", { id: id("host"), type: "text", autocomplete: "off", spellcheck: "false", maxlength: "253", placeholder: "192.168.1.50" }),
      port: make("input", { id: id("port"), type: "number", min: "1", max: "65535", value: "4403" }),
      serial: make("input", { id: id("serial"), type: "text", autocomplete: "off", spellcheck: "false", maxlength: "200", value: "auto" }),
      retention: make("input", { id: id("retention"), type: "number", min: "1", max: "3650", value: "30" }),
      untracked: make("input", { id: id("untracked"), type: "checkbox" }),
      save: make("button", { className: "button", type: "submit", disabled: true, text: "Save" }),
      settingsStatus: make("p", { className: "status", role: "status" }),
      nodesSummary: make("p", { "aria-live": "polite", text: "Loading nodes…" }),
      filterTracked: make("input", { id: id("filter-tracked"), type: "checkbox" }),
      filterConnected: make("input", { id: id("filter-connected"), type: "checkbox" }),
      nodesBody: make("tbody"),
      nodesStatus: make("p", { className: "mesh-error", role: "status" }),
      log: make("ul", { className: "mesh-log", role: "log", "aria-live": "polite", tabindex: "0", "aria-label": "Message log" }),
      channel: make("select", { id: id("channel") }),
      to: make("select", { id: id("to") }, [option("broadcast", "Everyone")]),
      text: make("textarea", { id: id("text"), maxlength: "1000", "aria-describedby": id("count") }),
      send: make("button", { className: "button", type: "submit", disabled: true, text: "Send" }),
      count: make("span", { id: id("count"), className: "mesh-counter", text: "0 / 200 bytes" }),
      hint: make("p", { className: "muted" }),
      composeStatus: make("p", { className: "status", role: "status" })
    };
    ui.tcpFields = make("div", {}, [
      ...field(id("host"), "Radio IP address or host name", ui.host),
      ...field(id("port"), "Port", ui.port)
    ]);
    ui.serialFields = make("div", { hidden: true }, field(id("serial"), "USB port", ui.serial));
    ui.settingsForm = make("form", { className: "mesh-form" }, [
      check(ui.enabled, "Use the mesh radio"),
      ...field(id("transport"), "Connection", ui.transport),
      ui.tcpFields,
      ui.serialFields,
      ...field(id("retention"), "Position history (days)", ui.retention),
      check(ui.untracked, "Show untracked nodes on the map"),
      make("div", { className: "actions" }, [ui.save]),
      ui.settingsStatus
    ]);
    ui.composeForm = make("form", { className: "mesh-form" }, [
      make("div", { className: "mesh-compose-row" }, [
        make("div", {}, field(id("channel"), "Channel", ui.channel)),
        make("div", {}, field(id("to"), "To", ui.to))
      ]),
      ...field(id("text"), "Message", ui.text),
      make("div", { className: "actions" }, [ui.send, ui.count]),
      ui.hint,
      ui.composeStatus
    ]);
    const headings = ["Name", "ID", "Hardware", "Last heard", "Battery", "SNR", "Hops", "Position", "Track", "Message"];
    ui.statusBlock = make("div", {}, [
      make("h3", { text: "Status" }),
      make("p", {}, [ui.connection, ui.simulate]),
      make("dl", {}, [
        make("dt", { text: "This radio" }), ui.local,
        make("dt", { text: "Hardware" }), ui.hardware,
        make("dt", { text: "Firmware" }), ui.firmware,
        make("dt", { text: "Region" }), ui.region,
        make("dt", { text: "Channels" }), ui.channels,
        make("dt", { text: "Last heard from radio" }), ui.lastRx,
        make("dt", { text: "Last check" }), ui.lastCheck,
        make("dt", { text: "Last error" }), ui.lastError
      ]),
      make("div", { className: "actions" }, [ui.checkButton]),
      ui.checkStatus
    ]);
    ui.messagesCard = make("section", { className: "card mesh-messages" }, [
      make("h2", { text: "Messages" }),
      ui.log,
      ui.composeForm
    ]);
    ui.sections = [
      ui.messagesCard,
      make("section", { className: "card" }, [
        make("h2", { text: "Connection settings" }),
        make("p", { className: "muted", text: "On the radio, set the region, turn on Wi-Fi on the same network as this server, and enter the radio's IP address here. For USB, plug the radio into this server and leave the USB port on \"auto\"." }),
        ui.settingsForm
      ]),
      make("section", { className: "card" }, [
        make("h2", { text: "Nodes" }),
        make("p", { className: "muted", text: "Track keeps a position history and shows the node on the map. Message allows direct messages to the node." }),
        make("div", { className: "mesh-filters", role: "group", "aria-label": "Filter nodes" }, [
          check(ui.filterTracked, "Tracked only"),
          check(ui.filterConnected, "Connected (heard in the last 2 hours)")
        ]),
        ui.nodesSummary,
        make("div", { className: "mesh-table-wrap" }, [
          make("table", {}, [
            make("thead", {}, [make("tr", {}, headings.map(text => make("th", { scope: "col", text })))]),
            ui.nodesBody
          ])
        ]),
        ui.nodesStatus
      ])
    ];
    // Status and messages share the top row on wide screens and stack on narrow ones.
    root.replaceChildren(
      make("div", { className: "mesh-top" }, [
        make("section", { className: "card mesh-status" }, [make("h2", { text: "Mesh radio" }), ui.notice, ui.pageError, ui.statusBlock]),
        ui.messagesCard
      ]),
      ...ui.sections.slice(1)
    );

    try {
      let storedValue = localStorage.getItem(FILTER_KEY);
      if (storedValue === null) {
        storedValue = localStorage.getItem("pipboy-mesh-node-filters"); // legacy key from before the Field Cache rename
        if (storedValue !== null) {
          localStorage.setItem(FILTER_KEY, storedValue);
          localStorage.removeItem("pipboy-mesh-node-filters"); // legacy key from before the Field Cache rename
        }
      }
      const saved = JSON.parse(storedValue || "{}");
      ui.filterTracked.checked = saved.tracked === true;
      ui.filterConnected.checked = saved.connected === true;
    } catch { /* Filters start off when browser storage is unavailable. */ }
    [ui.filterTracked, ui.filterConnected].forEach(input => input.addEventListener("change", () => {
      try {
        localStorage.setItem(FILTER_KEY, JSON.stringify({ tracked: ui.filterTracked.checked, connected: ui.filterConnected.checked }));
      } catch { /* The filter still applies for this visit. */ }
      renderNodes();
    }));
    ui.transport.addEventListener("change", updateTransportFields);
    ui.settingsForm.addEventListener("submit", saveSettings);
    ui.text.addEventListener("input", () => { ui.composeStatus.textContent = ""; updateCompose(); });
    ui.composeForm.addEventListener("submit", sendMessage);
    ui.checkButton.addEventListener("click", checkRadio);
    document.addEventListener("visibilitychange", () => {
      if (!active) return;
      if (document.hidden) clearTimeout(pollTimer);
      else poll();
    });
    updateCompose();
  }

  async function request(path, body, timeoutMs = 15000) {
    let response;
    try {
      response = await fetch(path, {
        credentials: "same-origin", cache: "no-store",
        ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(timeoutMs)
      });
    } catch {
      throw new Error("Could not reach the device. Check the connection and try again.");
    }
    let data = {};
    try { data = (await response.json()) || {}; } catch { data = {}; }
    if (!response.ok) {
      const access = response.status === 401 || (response.status === 403 && !!data.admin_password_required);
      if (response.status === 401) showNotice("Sign in to Settings to use the mesh radio.");
      else if (access) showNotice("Set an admin password under System > Admin Access first.");
      const error = new Error(data.error || (response.status === 502 ? "The mesh radio service is not responding." : "The request could not be completed."));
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
    settingsLoaded = false;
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
  function known(value) { return value !== null && value !== undefined && value !== ""; }
  function ago(epoch) {
    if (typeof epoch !== "number" || !Number.isFinite(epoch)) return "Never";
    const seconds = Math.max(0, Date.now() / 1000 - epoch);
    if (seconds < 60) return "Just now";
    if (seconds < 3600) return Math.floor(seconds / 60) + " min ago";
    if (seconds < 86400) return Math.floor(seconds / 3600) + " hr ago";
    const days = Math.floor(seconds / 86400);
    return days + (days === 1 ? " day ago" : " days ago");
  }
  function clock(epoch) {
    const date = new Date(epoch * 1000);
    if (Number.isNaN(date.getTime())) return "Unknown time";
    const today = new Date().toDateString() === date.toDateString();
    return date.toLocaleString("en-US", today ? { hour: "numeric", minute: "2-digit" } : { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  }
  function nodeName(node) {
    return node.long_name || node.short_name || node.id || "!" + Number(node.num).toString(16).padStart(8, "0");
  }
  function nameForNum(num) {
    const node = nodes.find(item => item.num === num);
    return node ? nodeName(node) : "!" + Number(num).toString(16).padStart(8, "0");
  }
  function channelName(channel) {
    return channel.name || (channel.role === "PRIMARY" ? "Primary" : "Channel " + channel.index);
  }
  function channelForIndex(index) {
    const channel = (status?.channels || []).find(item => item.index === index);
    return channel ? channelName(channel) : "Channel " + (index ?? 0);
  }
  function battery(value) {
    if (typeof value !== "number") return "—";
    return value > 100 ? "Plugged in" : value + "%";
  }

  function checkText(result) {
    if (!result) return "Not checked yet";
    const how = result.source === "auto" ? " (automatic)" : "";
    if (result.ok) return "Answered in " + result.ms + " ms, " + ago(result.time).toLowerCase() + how;
    return "No answer, " + ago(result.time).toLowerCase() + how + ". " + result.message;
  }
  async function checkRadio() {
    if (checking) return;
    checking = true;
    ui.checkButton.disabled = true;
    ui.checkStatus.textContent = "Asking the radio to answer (up to 15 seconds)…";
    try {
      const result = await request("/api/mesh/check", {}, 30000);
      ui.checkStatus.textContent = result.ok
        ? "The radio answered in " + result.ms + " ms. The connection is working."
        : result.message + (status?.connected ? " The service is reconnecting to the radio." : "");
      if (status) { status.last_check = result; renderStatus(); }
      poll();
    } catch (error) {
      if (!error.access) ui.checkStatus.textContent = error.message;
    } finally {
      checking = false;
      ui.checkButton.disabled = !status;
    }
  }

  function renderStatus() {
    const transport = status?.transport === "serial" ? "USB" : "Wi-Fi";
    let connection = "Not connected";
    if (status?.connected) connection = "Connected over " + transport + (status.target ? " to " + status.target : "");
    else if (status && !status.enabled) connection = "Not connected. Turn on \"Use the mesh radio\" below to connect.";
    ui.connection.textContent = connection;
    ui.simulate.hidden = !status?.simulate;
    const local = status?.local_node;
    ui.local.textContent = local ? nodeName(local) + (local.short_name && local.long_name ? " (" + local.short_name + ")" : "") + (local.id ? " · " + local.id : "") : "Unavailable";
    ui.hardware.textContent = local?.hw_model || "Unavailable";
    ui.firmware.textContent = status?.firmware_version || "Unavailable";
    ui.region.textContent = status?.region || "Unavailable";
    const channels = [...(status?.channels || [])].sort((a, b) => a.index - b.index);
    ui.channels.textContent = channels.length ? channels.map(channelName).join(", ") : "Unavailable";
    ui.lastError.textContent = status?.last_error || "None";
    ui.lastRx.textContent = status?.connected || known(status?.last_rx) ? ago(status?.last_rx) : "Never";
    ui.lastCheck.textContent = checkText(status?.last_check);
    if (!checking) ui.checkButton.disabled = !status;
    renderChannels(channels);
    updateCompose();
  }
  function renderChannels(channels) {
    const select = ui.channel;
    const list = channels.length ? channels : [{ index: 0, name: "", role: "PRIMARY" }];
    const signature = JSON.stringify(list.map(channel => [channel.index, channelName(channel)]));
    if (select.dataset.signature === signature) return;
    const previous = select.value;
    select.replaceChildren(...list.map(channel => option(String(channel.index), channelName(channel))));
    if (list.some(channel => String(channel.index) === previous)) select.value = previous;
    select.dataset.signature = signature;
  }
  function renderRecipients() {
    const select = ui.to;
    const allowed = nodes.filter(node => node.messaging && !node.is_local).sort((a, b) => nodeName(a).localeCompare(nodeName(b)));
    const signature = JSON.stringify(allowed.map(node => [node.num, nodeName(node)]));
    if (select.dataset.signature === signature) return;
    const previous = select.value;
    select.replaceChildren(option("broadcast", "Everyone"), ...allowed.map(node =>
      option(String(node.num), nodeName(node) + (node.short_name && node.long_name ? " (" + node.short_name + ")" : ""))));
    if (previous === "broadcast" || allowed.some(node => String(node.num) === previous)) select.value = previous;
    else {
      select.value = "broadcast";
      ui.composeStatus.textContent = "The selected recipient can no longer be messaged. The recipient is now Everyone.";
    }
    select.dataset.signature = signature;
  }

  function renderNodes() {
    const body = ui.nodesBody;
    const focusKey = document.activeElement?.dataset?.focusKey || "";
    const all = [...nodes].sort((a, b) => (b.is_local ? 1 : 0) - (a.is_local ? 1 : 0) || (b.last_heard || 0) - (a.last_heard || 0));
    const onlyTracked = ui.filterTracked.checked;
    const onlyConnected = ui.filterConnected.checked;
    const now = Date.now() / 1000;
    // This radio and a node opened from the map always stay in the list.
    const sorted = all.filter(node => node.is_local || (focusNode && String(node.num) === focusNode) ||
      ((!onlyTracked || node.tracked) && (!onlyConnected || (node.last_heard && now - node.last_heard <= CONNECTED_SECONDS))));
    const heard = all.length === 1 ? "1 node heard." : all.length + " nodes heard.";
    ui.nodesSummary.textContent = onlyTracked || onlyConnected ? "Showing " + sorted.length + " of " + all.length + " nodes." : heard;
    body.replaceChildren();
    const cell = (row, text) => { const td = make("td", { text }); row.append(td); return td; };
    let focusRow = null;
    sorted.forEach(node => {
      const row = make("tr");
      if (focusNode && String(node.num) === focusNode) {
        row.className = "mesh-focus";
        focusRow = row;
      }
      const nameCell = make("td", {}, [make("strong", { text: node.long_name || node.short_name || "Unknown" })]);
      if (node.short_name && node.long_name) nameCell.append(make("span", { className: "muted", text: " (" + node.short_name + ")" }));
      if (node.is_local) nameCell.append(make("span", { className: "mesh-badge", text: "This radio" }));
      row.append(nameCell);
      cell(row, node.id || "—");
      cell(row, node.hw_model || "—");
      cell(row, ago(node.last_heard));
      cell(row, battery(node.battery));
      cell(row, typeof node.snr === "number" ? node.snr.toLocaleString("en-US", { maximumFractionDigits: 1 }) + " dB" : "—");
      cell(row, node.hops_away === 0 ? "Direct" : known(node.hops_away) ? String(node.hops_away) : "—");
      const hasPosition = typeof node.lat === "number" && typeof node.lon === "number";
      const positionCell = cell(row, hasPosition ? "Yes" : "No");
      if (hasPosition) {
        positionCell.append(make("br"), make("a", { href: "/maps/?node=" + encodeURIComponent(node.num), text: "View on map" }));
      }
      [["tracked", "Track"], ["messaging", "Message"]].forEach(([key, label]) => {
        const td = make("td");
        if (!node.is_local) {
          const input = make("input", { type: "checkbox", checked: !!node[key], "aria-label": label + " " + nodeName(node) });
          input.dataset.focusKey = key + "-" + node.num;
          input.addEventListener("change", () => setNodeFlag(node, key, input));
          td.append(make("label", {}, [input, document.createTextNode(label)]));
        } else td.textContent = "—";
        row.append(td);
      });
      body.append(row);
    });
    if (!sorted.length) {
      const row = make("tr");
      cell(row, all.length ? "No nodes match the filters." : "No nodes heard yet.").colSpan = 10;
      body.append(row);
    }
    if (focusKey) body.querySelector('[data-focus-key="' + CSS.escape(focusKey) + '"]')?.focus();
    if (!focusDone) {
      focusDone = true;
      if (focusRow) focusRow.scrollIntoView({ block: "center", inline: "nearest" });
      else ui.nodesStatus.textContent = "Node " + focusNode + " has not been heard.";
    }
  }
  async function setNodeFlag(node, key, input) {
    const wanted = input.checked;
    input.disabled = true;
    pendingToggles++;
    try {
      const data = await request("/api/mesh/nodes/" + encodeURIComponent(node.num), { [key]: wanted });
      const updated = data.node || data;
      nodes = nodes.map(item => item.num === node.num ? { ...item, ...(updated.num === node.num ? updated : { [key]: wanted }) } : item);
      ui.nodesStatus.textContent = "";
    } catch (error) {
      if (!error.access) ui.nodesStatus.textContent = error.message;
    } finally {
      pendingToggles--;
      renderNodes();
      renderRecipients();
    }
  }

  function renderMessages(forceBottom) {
    const log = ui.log;
    const atBottom = forceBottom || !log.childElementCount || log.scrollHeight - log.scrollTop - log.clientHeight < 32;
    const list = [...messages.values()].sort((a, b) => (a.time - b.time) || String(a.id).localeCompare(String(b.id), "en-US", { numeric: true }));
    while (list.length > 1000) messages.delete(list.shift().id);
    log.replaceChildren();
    const states = { sent: "Sent", delivered: "Delivered", failed: "Failed" };
    list.forEach(message => {
      const outgoing = message.direction === "out";
      const from = message.from_name || (outgoing ? "This radio" : nameForNum(message.from));
      const to = message.to === "broadcast" ? "Everyone" : nameForNum(message.to);
      log.append(make("li", outgoing ? { className: "outgoing" } : {}, [
        make("p", { className: "mesh-meta", text: clock(message.time) + " · " + from + " → " + to + " · " + channelForIndex(message.channel) + (outgoing ? " · " + (states[message.delivery] || "Sending") : "") }),
        make("p", { className: "mesh-text", text: message.text || "" })
      ]));
    });
    if (!list.length) log.append(make("li", { className: "muted", text: "No messages yet." }));
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
  function updateCompose() {
    const text = ui.text.value;
    const bytes = encoder.encode(text).length;
    const connected = !!status?.connected;
    ui.count.textContent = bytes + " / " + MAX_BYTES + " bytes";
    ui.count.classList.toggle("over", bytes > MAX_BYTES);
    ui.send.disabled = sending || !connected || !text.trim() || bytes > MAX_BYTES;
    ui.hint.textContent = connected ? (bytes > MAX_BYTES ? "The message is too long. Shorten it to 200 bytes or less." : "") : "Sending is available when the radio is connected.";
  }

  async function loadSettings() {
    try {
      fillSettings(await request("/api/mesh/settings"));
      settingsLoaded = true;
      ui.save.disabled = false;
    } catch (error) {
      if (!error.access) ui.settingsStatus.textContent = error.message;
    }
  }
  function fillSettings(settings) {
    ui.enabled.checked = !!settings.enabled;
    ui.transport.value = settings.transport === "serial" ? "serial" : "tcp";
    ui.host.value = settings.host || "";
    ui.port.value = known(settings.port) ? String(settings.port) : "4403";
    ui.serial.value = settings.serial_port || "auto";
    ui.retention.value = known(settings.retention_days) ? String(settings.retention_days) : "30";
    ui.untracked.checked = !!settings.show_untracked;
    updateTransportFields();
  }
  function updateTransportFields() {
    const serial = ui.transport.value === "serial";
    ui.tcpFields.hidden = serial;
    ui.serialFields.hidden = !serial;
  }
  async function loadNodes() {
    const data = await request("/api/mesh/nodes");
    if (pendingToggles) return;
    nodes = Array.isArray(data.nodes) ? data.nodes : [];
    renderNodes();
    renderRecipients();
  }
  async function loadMessages() {
    let path = "/api/mesh/messages?limit=200";
    if (messagesLoaded) {
      // Ask again from the oldest recent outgoing message still waiting for a delivery result.
      const now = Date.now() / 1000;
      let since = 0;
      for (const message of messages.values()) if (message.time > since) since = message.time;
      for (const message of messages.values()) if (message.direction === "out" && message.delivery === "sent" && now - message.time < 600 && message.time < since) since = message.time;
      path += "&since=" + encodeURIComponent(since);
    }
    const data = await request(path);
    let changed = !messagesLoaded;
    for (const message of Array.isArray(data.messages) ? data.messages : []) {
      const old = messages.get(message.id);
      if (!old || old.delivery !== message.delivery || old.text !== message.text) { messages.set(message.id, message); changed = true; }
    }
    if (changed) renderMessages(!messagesLoaded);
    messagesLoaded = true;
  }

  async function poll() {
    if (polling || !active) return;
    polling = true;
    clearTimeout(pollTimer);
    try {
      try {
        status = await request("/api/mesh/status");
      } catch (error) {
        status = null;
        renderStatus();
        throw error;
      }
      hideNotice();
      renderStatus();
      if (!settingsLoaded) await loadSettings();
      const problems = [];
      try { await loadNodes(); } catch (error) { if (error.access) return; problems.push(error.message); }
      try { await loadMessages(); } catch (error) { if (error.access) return; problems.push(error.message); }
      setPageError(problems[0] || "");
    } catch (error) {
      if (!error.access) setPageError(error.message);
    } finally {
      polling = false;
      clearTimeout(pollTimer);
      if (active && !document.hidden) pollTimer = setTimeout(poll, POLL_MS);
    }
  }

  async function saveSettings(event) {
    event.preventDefault();
    const button = ui.save;
    if (button.disabled) return;
    button.disabled = true;
    ui.settingsStatus.textContent = "Saving…";
    try {
      fillSettings(await request("/api/mesh/settings", {
        enabled: ui.enabled.checked,
        transport: ui.transport.value,
        host: ui.host.value.trim(),
        port: Number(ui.port.value),
        serial_port: ui.serial.value.trim() || "auto",
        retention_days: Number(ui.retention.value),
        show_untracked: ui.untracked.checked
      }));
      ui.settingsStatus.textContent = "Settings saved. The service is reconnecting to the radio.";
      poll();
    } catch (error) {
      if (!error.access) ui.settingsStatus.textContent = error.message;
    } finally { button.disabled = !settingsLoaded; }
  }
  async function sendMessage(event) {
    event.preventDefault();
    updateCompose();
    if (ui.send.disabled) return;
    const to = ui.to.value;
    sending = true;
    updateCompose();
    ui.composeStatus.textContent = "Sending…";
    try {
      const data = await request("/api/mesh/send", { to: to === "broadcast" ? "broadcast" : Number(to), channel: Number(ui.channel.value || 0), text: ui.text.value });
      if (data.message && known(data.message.id)) messages.set(data.message.id, data.message);
      ui.text.value = "";
      ui.composeStatus.textContent = "";
      renderMessages(true);
    } catch (error) {
      if (!error.access) ui.composeStatus.textContent = error.message;
    } finally {
      sending = false;
      updateCompose();
    }
  }

  function show(view, root, params) {
    if (view !== "mesh") return;
    const mount = root || document.getElementById("comms-mesh-root");
    if (!mount) return;
    if (!built) {
      build(mount);
      built = true;
    }
    const wanted = String(params?.get?.("node") || "");
    focusNode = /^\d+$/.test(wanted) ? wanted : "";
    focusDone = !focusNode;
    ui.nodesStatus.textContent = "";
    active = true;
    if (focusNode && nodes.length && !pendingToggles) renderNodes();
    poll();
  }
  function hide() {
    active = false;
    clearTimeout(pollTimer);
    pollTimer = null;
    if (!built) return;
    // Settings are read again on the next show, so a later sign-in sees current values.
    settingsLoaded = false;
    ui.save.disabled = true;
  }

  window.FieldCacheComms = window.FieldCacheComms || {};
  window.FieldCacheComms.mesh = { show, hide };
})();
