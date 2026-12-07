// Field Cache
// Copyright (c) 2026 Field Cache contributors.
// Settings > Comms > Radio and Security: key vault, radio keys and device key pair.
(() => {
  const ROOT_IDS = { radio: "comms-radio-root", security: "comms-security-root" };
  const STYLE = [
    "#comms-radio-root [hidden], #comms-security-root [hidden] { display: none !important; }",
    "#comms-radio-root .card, #comms-security-root .card { margin: 0 0 16px; }",
    "#comms-radio-root .warning, #comms-security-root .warning { border-color: var(--status-warning, #916000); }",
    "#comms-security-root .danger { border-color: var(--status-error, #b02020); }",
    "#comms-radio-root label, #comms-security-root label { display: block; margin-top: 12px; }",
    "#comms-radio-root input:not([type=\"checkbox\"]), #comms-radio-root select, #comms-security-root input:not([type=\"checkbox\"]) { display: block; max-width: 420px; margin: 6px 0 12px; }",
    "#comms-security-root input[type=\"checkbox\"] { display: inline-block; width: auto; margin-right: 8px; }",
    "#comms-radio-root .vault-secret, #comms-security-root .vault-secret { font: 1.35rem ui-monospace, monospace; overflow-wrap: anywhere; white-space: pre-wrap; user-select: text; }",
    "#comms-radio-root .fingerprint, #comms-security-root .fingerprint { font-family: ui-monospace, monospace; overflow-wrap: anywhere; }",
    "#comms-security-root dt { font-weight: 700; margin-top: 16px; }",
    "#comms-security-root dd { margin: 4px 0; overflow-wrap: anywhere; }",
    "#comms-radio-root .radio-keys-list { padding-left: 0; list-style: none; }",
    "#comms-radio-root .radio-keys-list > li { padding: 16px 0; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }",
    "#comms-radio-root details, #comms-security-root details { margin: 16px 0; }",
    "#comms-radio-root summary, #comms-security-root summary { cursor: pointer; }"
  ].join("\n");
  const actionNames = {
    "vault-created": "Vault created", "vault-unlocked": "Vault unlocked",
    "vault-unlock-failed": "Vault unlock failed", "vault-locked": "Vault locked",
    "vault-rewrapped": "Vault updated for the admin password", "vault-recovered": "Vault recovered",
    "vault-destroyed": "Vault destroyed", "key-generated": "Radio key generated",
    "key-imported": "Radio key imported", "key-revealed": "Radio key revealed",
    "key-deleted": "Radio key deleted", "device-key-regenerated": "Device key pair regenerated"
  };
  const signInMessage = "Sign in to Settings to manage keys.";
  const passwordRequiredMessage = "Set an admin password under System > Admin Access first.";

  let built = false;
  let shown = false;
  let generation = 0;
  let session = null;
  let vault = null;
  let busy = false;
  let revealedKey = "";
  let revealTimer = null;
  let countdownTimer = null;
  let revealDeadline = 0;
  const refs = {};
  const roots = [];
  const el = (id) => refs[id];

  // Small element builder; text always goes through textContent.
  function h(tag, props, children) {
    const node = document.createElement(tag);
    Object.entries(props || {}).forEach(([key, value]) => {
      if (value === undefined || value === null || value === false) return;
      if (key === "ref") refs[value] = node;
      else if (key === "text") node.textContent = value;
      else if (key === "className") node.className = value;
      else if (key === "hidden") node.hidden = true;
      else node.setAttribute(key, value === true ? "" : value);
    });
    (children || []).forEach(child => node.append(child));
    return node;
  }
  function field(id, labelText, props) {
    return [h("label", { for: "comms-" + id, text: labelText }), h("input", { id: "comms-" + id, ref: id, ...props })];
  }
  function card(props, children) {
    return h("section", { className: "card" + (props.extra ? " " + props.extra : ""), ...props, extra: undefined }, children);
  }

  function insecureWarning() {
    const link = h("a", { href: "https://" + location.hostname + "/admin/#comms/security", text: "Open the secure address" });
    const warning = h("aside", { className: "card warning" }, ["This page is open without a secure connection. ", link, " before entering your admin password."]);
    warning.hidden = location.protocol === "https:";
    return warning;
  }

  function buildRadio(root) {
    const lockedLink = h("a", { href: "#comms/security", text: "Unlock the key vault under Security" });
    root.append(
      insecureWarning(),
      h("p", { ref: "radio-session", className: "status", "aria-live": "polite", hidden: true }),
      h("div", { ref: "radio-area", hidden: true }, [
        card({ ref: "radio-key-card", "aria-labelledby": "comms-radio-keys-title" }, [
          h("h2", { id: "comms-radio-keys-title", text: "Radio keys" }),
          h("p", { text: "For the Baofeng DM-32, enter the 64 characters in the programming software under \"Digital Encrypt\" as type AES-256. The key must sit in the same position in the key list on every radio: that position is the slot number here. AES-128 uses 32 characters and requires a compatible radio setting." }),
          h("p", { text: "In the United States, encrypted voice is not allowed on amateur radio frequencies; use only licensed business or public safety frequencies." }),
          h("p", { ref: "radio-locked", className: "muted", hidden: true }, [lockedLink, " to manage radio keys."]),
          h("p", { ref: "radio-status", className: "status", "aria-live": "polite" }),
          h("ul", { ref: "radio-keys-list", className: "radio-keys-list" }),
          h("section", { ref: "radio-key-reveal", className: "card warning", hidden: true, "aria-label": "Revealed radio key" }, [
            h("p", { ref: "radio-key-reveal-label" }), h("p", { ref: "radio-key-reveal-value", className: "vault-secret" }),
            h("p", { ref: "radio-key-countdown", role: "status" }), h("p", { ref: "radio-key-copy-status", "aria-live": "polite" }),
            h("div", { className: "actions" }, [
              h("button", { ref: "radio-key-copy-button", className: "button", type: "button", text: "Copy key" }),
              h("button", { ref: "radio-key-hide-button", className: "button", type: "button", text: "Hide key" })
            ])
          ]),
          h("form", { ref: "radio-key-generate-form" }, [
            h("h3", { text: "Generate radio key" }),
            ...field("radio-key-label", "Label", { type: "text", maxlength: "32", required: true }),
            ...field("radio-key-slot", "Slot", { type: "number", min: "1", max: "255", value: "1", required: true }),
            h("label", { for: "comms-radio-key-algorithm", text: "Algorithm" }),
            h("select", { id: "comms-radio-key-algorithm", ref: "radio-key-algorithm" }, [
              h("option", { value: "aes-256", text: "AES-256" }), h("option", { value: "aes-128", text: "AES-128" })
            ]),
            ...field("radio-key-note", "Note", { type: "text", maxlength: "200" }),
            h("button", { className: "button", type: "submit", text: "Generate key" })
          ]),
          h("details", {}, [h("summary", { text: "Import radio key" }), h("form", { ref: "radio-key-import-form" }, [
            ...field("radio-key-import-label", "Label", { type: "text", maxlength: "32", required: true }),
            ...field("radio-key-import-slot", "Slot", { type: "number", min: "1", max: "255", value: "1", required: true }),
            ...field("radio-key-import-hex", "Key (32 or 64 hexadecimal characters)", { className: "fingerprint", type: "text", autocomplete: "off", spellcheck: "false", required: true }),
            ...field("radio-key-import-note", "Note", { type: "text", maxlength: "200" }),
            h("button", { className: "button", type: "submit", text: "Import key" })
          ])])
        ])
      ])
    );
  }

  function buildSecurity(root) {
    root.append(
      insecureWarning(),
      h("p", { ref: "security-session", className: "status", "aria-live": "polite", hidden: true }),
      h("div", { ref: "security-area", hidden: true }, [
        card({ ref: "vault-card", "aria-labelledby": "comms-vault-title" }, [
          h("h2", { id: "comms-vault-title", text: "Key vault" }),
          h("p", { ref: "vault-status", className: "status", "aria-live": "polite", text: "Key vault unavailable." }),
          h("p", { ref: "vault-unavailable", className: "warning", hidden: true, text: "The device needs the python3-cryptography package." }),
          h("form", { ref: "vault-create-form", hidden: true }, [
            h("p", { text: "The vault unlocks with the admin password. A recovery code will be shown once. Write it down and keep it somewhere safe." }),
            ...field("vault-create-password", "Admin password", { type: "password", autocomplete: "current-password", required: true }),
            h("button", { className: "button", type: "submit", text: "Create vault" })
          ]),
          h("div", { ref: "vault-recovery-panel", className: "card warning", hidden: true }, [
            h("p", { text: "Write down this recovery code. It will not be shown again." }),
            h("p", { ref: "vault-recovery-code", className: "vault-secret" }),
            h("label", {}, [h("input", { ref: "vault-recovery-saved", type: "checkbox" }), "I wrote down the recovery code"]),
            h("button", { ref: "vault-recovery-done", className: "button", type: "button", disabled: true, text: "Done" })
          ]),
          h("p", { ref: "vault-needs-recovery", hidden: true, text: "The admin password no longer opens the vault. Use the recovery form below." }),
          h("form", { ref: "vault-unlock-form", hidden: true }, [
            ...field("vault-unlock-password", "Admin password", { type: "password", autocomplete: "current-password", required: true }),
            h("button", { className: "button", type: "submit", text: "Unlock vault" })
          ]),
          h("button", { ref: "vault-lock-button", className: "button", type: "button", hidden: true, text: "Lock vault" }),
          h("details", { ref: "vault-recover-details", hidden: true }, [h("summary", { text: "Recover vault" }), h("form", { ref: "vault-recover-form" }, [
            ...field("vault-recover-code", "Recovery code", { type: "text", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", required: true }),
            ...field("vault-recover-password", "Current admin password", { type: "password", autocomplete: "current-password", required: true }),
            h("button", { className: "button", type: "submit", text: "Recover vault" })
          ])])
        ]),
        card({ ref: "device-key-card" }, [
          h("h2", { text: "Device key pair" }),
          h("p", { text: "The private key never leaves the device. This pair proves that files and key bundles came from this device; later, it can lock keys to individual phones." }),
          h("dl", {}, [
            h("dt", { text: "Fingerprint (SHA-256)" }), h("dd", { ref: "device-key-fingerprint", className: "fingerprint", text: "Unavailable" }),
            h("dt", { text: "Algorithm" }), h("dd", { ref: "device-key-algorithm", text: "Unavailable" }),
            h("dt", { text: "Created" }), h("dd", { ref: "device-key-created", text: "Unavailable" })
          ]),
          h("div", { className: "actions" }, [
            h("a", { ref: "device-key-download", className: "button", href: "/api/security/vault/device-key.pem", download: true, text: "Download public key" }),
            h("button", { ref: "device-key-regenerate-button", className: "button", type: "button", text: "Regenerate device key pair" })
          ])
        ]),
        card({}, [h("h2", { text: "Activity log" }), h("ul", { ref: "vault-audit-list" })]),
        card({ ref: "vault-danger-card", extra: "danger" }, [
          h("h2", { text: "Destroy key vault" }),
          h("p", { text: "This erases every stored key and the device key pair from this device. It cannot be undone. It does not erase keys already programmed into radios." }),
          h("form", { ref: "vault-destroy-form" }, [
            ...field("vault-destroy-confirm", "Type DESTROY to confirm", { type: "text", autocomplete: "off", spellcheck: "false", required: true }),
            ...field("vault-destroy-password", "Admin password", { type: "password", autocomplete: "current-password", required: true }),
            h("button", { className: "button", type: "submit", disabled: true, text: "Destroy vault" })
          ])
        ])
      ])
    );
  }

  function eachControl(fn) {
    roots.forEach(root => root.querySelectorAll("input, select, button").forEach(fn));
  }
  function setVaultStatus(text) {
    el("vault-status").textContent = text;
    el("radio-status").textContent = text;
  }
  function renderSession(value) {
    session = value;
    const signedIn = !!(value && value.enabled && value.authenticated);
    const message = signedIn ? "" : value && value.enabled === false ? passwordRequiredMessage : signInMessage;
    ["radio-session", "security-session"].forEach(id => {
      el(id).textContent = message;
      el(id).hidden = signedIn;
    });
    updateVaultControls();
  }
  async function request(path, body) {
    let response;
    let data;
    try {
      response = await fetch(path, {
        credentials: "same-origin", cache: "no-store",
        ...(body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(15000)
      });
      data = await response.json().catch(() => {
        if (response.ok) throw new Error("Invalid response");
        return {};
      });
    } catch {
      throw new Error("Could not reach the device. Reload the page and try again.");
    } finally {
      roots.forEach(root => root.querySelectorAll('input[type="password"]').forEach(input => { input.value = ""; }));
    }
    if (!response.ok) {
      if (response.status === 401) renderSession({ enabled: true, authenticated: false });
      if (response.status === 403 && data.admin_password_required) renderSession({ enabled: false, authenticated: false });
      const error = new Error(response.status === 401 ? signInMessage : response.status === 403 && data.admin_password_required ? passwordRequiredMessage : data.error || "The request could not be completed.");
      error.status = response.status;
      throw error;
    }
    return data;
  }
  function localTime(value) {
    const date = new Date(value);
    return value && !Number.isNaN(date.getTime()) ? date.toLocaleString("en-US") : "Unknown date";
  }
  function hideReveal() {
    clearTimeout(revealTimer);
    clearInterval(countdownTimer);
    revealTimer = null;
    countdownTimer = null;
    revealedKey = "";
    if (!built) return;
    el("radio-key-reveal-value").textContent = "";
    el("radio-key-reveal-label").textContent = "";
    el("radio-key-countdown").textContent = "";
    el("radio-key-copy-status").textContent = "";
    el("radio-key-reveal").hidden = true;
  }
  function clearVaultInputs() {
    if (!built) return;
    roots.forEach(root => root.querySelectorAll('input[type="password"]').forEach(input => { input.value = ""; }));
    el("vault-recover-code").value = "";
    el("radio-key-import-hex").value = "";
  }
  function vaultStateText() {
    return !vault || !vault.available ? "Key vault unavailable" : !vault.exists ? "Key vault not created yet" : vault.needs_recovery ? "Key vault needs the recovery code" : vault.unlocked ? "Key vault unlocked" : "Key vault locked";
  }
  function updateVaultControls() {
    const signedIn = !!(session?.enabled && session.authenticated);
    const ready = signedIn && !!vault?.available;
    const unlocked = ready && vault.exists && vault.unlocked;
    el("radio-area").hidden = !signedIn;
    el("security-area").hidden = !signedIn;
    el("radio-locked").hidden = !signedIn || !vault || unlocked;
    if (!signedIn) { hideReveal(); clearVaultInputs(); }
    eachControl(control => { control.disabled = busy || !ready; });
    ["radio-key-generate-form", "radio-key-import-form"].forEach(id => {
      el(id).querySelectorAll("input, select, button").forEach(control => { control.disabled = busy || !unlocked; });
    });
    roots.forEach(root => root.querySelectorAll("[data-unlocked]").forEach(button => { button.disabled = busy || !unlocked; }));
    el("device-key-regenerate-button").disabled = busy || !unlocked;
    el("vault-recovery-done").disabled = busy || !el("vault-recovery-saved").checked;
    el("vault-destroy-form").querySelector("button").disabled = busy || !ready || !vault?.exists || el("vault-destroy-confirm").value !== "DESTROY";
    el("device-key-download").hidden = !ready || !vault?.device_key || busy;
  }
  function renderVault(data) {
    // Keep one-time recovery material outside the retained status object.
    const { recovery_code, ...metadata } = data;
    vault = metadata;
    setVaultStatus(vaultStateText() + "." + (data.error ? " " + data.error : ""));
    el("vault-unavailable").hidden = data.available !== false;
    el("vault-create-form").hidden = !data.available || data.exists;
    el("vault-unlock-form").hidden = !data.available || !data.exists || data.unlocked;
    el("vault-recover-details").hidden = !data.available || !data.exists || data.unlocked;
    el("vault-needs-recovery").hidden = !data.needs_recovery;
    el("vault-lock-button").hidden = !data.available || !data.unlocked;
    el("vault-danger-card").hidden = !data.exists;
    if (!data.unlocked) hideReveal();
    if (recovery_code) {
      el("vault-recovery-code").textContent = recovery_code;
      el("vault-recovery-saved").checked = false;
      el("vault-recovery-panel").hidden = false;
    }
    const device = data.device_key;
    el("device-key-fingerprint").textContent = device?.fingerprint_sha256 || "Unavailable";
    el("device-key-algorithm").textContent = device?.algorithm || "Unavailable";
    el("device-key-created").textContent = device ? localTime(device.created_at) : "Unavailable";
    const keys = data.radio_keys || [];
    const list = el("radio-keys-list");
    list.replaceChildren();
    keys.forEach(key => {
      const row = document.createElement("li");
      const description = document.createElement("p");
      description.textContent = "Slot " + key.slot + " · " + key.label + " · " + (key.algorithm === "aes-128" ? "AES-128" : "AES-256") + " · " + localTime(key.created_at) + (key.note ? " · " + key.note : "");
      row.append(description);
      const actions = document.createElement("div");
      actions.className = "actions";
      ["Reveal", "Delete"].forEach(action => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "button";
        button.textContent = action;
        button.dataset.unlocked = "true";
        button.addEventListener("click", () => {
          if (action === "Reveal") revealRadioKey(key);
          else if (window.confirm('Delete "' + key.label + '" (slot ' + key.slot + ')? This cannot be undone.')) {
            hideReveal();
            vaultAction("/api/security/vault/radio-keys/delete", { id: key.id, confirm: "DELETE" });
          }
        });
        actions.append(button);
      });
      row.append(actions);
      list.append(row);
    });
    if (!keys.length) {
      const empty = document.createElement("li");
      empty.textContent = "No radio keys stored.";
      list.append(empty);
    }
    let slot = 1;
    while (slot <= 255 && keys.some(key => key.slot === slot)) slot++;
    el("radio-key-slot").value = slot <= 255 ? String(slot) : "";
    el("radio-key-import-slot").value = slot <= 255 ? String(slot) : "";
    const audit = el("vault-audit-list");
    audit.replaceChildren();
    (data.audit || []).forEach(entry => {
      const item = document.createElement("li");
      item.textContent = localTime(entry.time) + " · " + (actionNames[entry.action] || entry.action) + " · " + (entry.detail || "No detail") + " · " + (entry.remote || "Unknown address");
      audit.append(item);
    });
    if (!audit.childElementCount) {
      const empty = document.createElement("li");
      empty.textContent = "No activity recorded.";
      audit.append(empty);
    }
    updateVaultControls();
  }
  async function loadVault() {
    try { renderVault(await request("/api/security/vault")); }
    catch (error) {
      setVaultStatus(vaultStateText() + ". " + error.message);
      throw error;
    }
  }
  async function vaultAction(path, body, onResult) {
    if (busy || !session?.enabled || !session.authenticated) { clearVaultInputs(); return; }
    busy = true;
    updateVaultControls();
    try {
      const data = await request(path, body);
      if (onResult) await onResult(data);
      else renderVault(data.vault || data);
    } catch (error) {
      hideReveal();
      if (error.status === 423 || error.status === 503) {
        if (vault) { vault.unlocked = false; if (error.status === 503) vault.available = false; }
        try { await loadVault(); } catch { /* Preserve the original action error. */ }
      }
      setVaultStatus(vaultStateText() + ". " + error.message);
    } finally {
      Object.keys(body).forEach(key => { if (["password", "recovery_code", "key_hex"].includes(key)) body[key] = ""; });
      clearVaultInputs();
      busy = false;
      updateVaultControls();
    }
  }
  async function revealRadioKey(key) {
    hideReveal();
    await vaultAction("/api/security/vault/radio-keys/reveal", { id: key.id }, async data => {
      // Refresh the activity log before displaying the secret; a concurrent lock clears it.
      try {
        await loadVault();
        if (!vault.unlocked || document.hidden || !shown || !session?.authenticated) return;
        revealedKey = data.key_hex;
      } finally { data.key_hex = ""; }
      el("radio-key-reveal-label").textContent = key.label + " (slot " + key.slot + ")";
      el("radio-key-reveal-value").textContent = revealedKey.match(/.{1,4}/g).join(" ");
      el("radio-key-reveal").hidden = false;
      revealDeadline = Date.now() + 60000;
      const countdown = () => { el("radio-key-countdown").textContent = "Hides in " + Math.max(0, Math.ceil((revealDeadline - Date.now()) / 1000)) + " seconds."; };
      countdown();
      countdownTimer = setInterval(countdown, 1000);
      revealTimer = setTimeout(hideReveal, 60000);
    });
  }
  function bindVaultForm(id, path, makeBody) {
    el(id).addEventListener("submit", event => {
      event.preventDefault();
      vaultAction(path, makeBody());
    });
  }
  function bindEvents() {
    bindVaultForm("vault-create-form", "/api/security/vault/create", () => ({ password: el("vault-create-password").value }));
    bindVaultForm("vault-unlock-form", "/api/security/vault/unlock", () => ({ password: el("vault-unlock-password").value }));
    bindVaultForm("vault-recover-form", "/api/security/vault/recover", () => ({ recovery_code: el("vault-recover-code").value, password: el("vault-recover-password").value }));
    bindVaultForm("vault-destroy-form", "/api/security/vault/destroy", () => ({ password: el("vault-destroy-password").value, confirm: el("vault-destroy-confirm").value }));
    bindVaultForm("radio-key-generate-form", "/api/security/vault/radio-keys/generate", () => ({ label: el("radio-key-label").value, slot: Number(el("radio-key-slot").value), algorithm: el("radio-key-algorithm").value, note: el("radio-key-note").value }));
    bindVaultForm("radio-key-import-form", "/api/security/vault/radio-keys/import", () => ({ label: el("radio-key-import-label").value, slot: Number(el("radio-key-import-slot").value), key_hex: el("radio-key-import-hex").value, note: el("radio-key-import-note").value }));
    el("vault-lock-button").addEventListener("click", () => { hideReveal(); vaultAction("/api/security/vault/lock", {}); });
    el("device-key-regenerate-button").addEventListener("click", () => {
      if (window.confirm("Regenerate the device key pair? Its fingerprint will change and future signatures will use the new pair.")) vaultAction("/api/security/vault/device-key/regenerate", { confirm: "REGENERATE" });
    });
    el("vault-destroy-confirm").addEventListener("input", updateVaultControls);
    el("vault-recovery-saved").addEventListener("change", updateVaultControls);
    el("vault-recovery-done").addEventListener("click", () => {
      if (!el("vault-recovery-saved").checked) return;
      el("vault-recovery-code").textContent = "";
      el("vault-recovery-panel").hidden = true;
      el("vault-recovery-saved").checked = false;
    });
    el("radio-key-hide-button").addEventListener("click", hideReveal);
    el("radio-key-copy-button").addEventListener("click", async () => {
      if (!revealedKey) return;
      try {
        await navigator.clipboard.writeText(revealedKey);
        if (revealedKey) el("radio-key-copy-status").textContent = "Key copied. Clear your clipboard after programming the radio.";
      } catch {
        if (revealedKey) el("radio-key-copy-status").textContent = "Could not copy. Select the visible key to copy it manually.";
      }
    });
    document.addEventListener("visibilitychange", () => { if (document.hidden) { hideReveal(); clearVaultInputs(); } });
  }
  function build() {
    const radioRoot = document.getElementById(ROOT_IDS.radio);
    const securityRoot = document.getElementById(ROOT_IDS.security);
    if (!radioRoot || !securityRoot) return false;
    const style = document.createElement("style");
    style.textContent = STYLE;
    document.head.append(style);
    roots.push(radioRoot, securityRoot);
    buildRadio(radioRoot);
    buildSecurity(securityRoot);
    bindEvents();
    built = true;
    return true;
  }

  async function show(view) {
    if (view !== "radio" && view !== "security") return;
    if (!built && !build()) return;
    shown = true;
    const current = ++generation;
    try {
      const value = await request("/api/admin/session");
      if (current !== generation) return;
      renderSession(value);
      if (value.enabled && value.authenticated) await loadVault();
    } catch (error) {
      if (current !== generation) return;
      if (error.status !== 401 && error.status !== 403) setVaultStatus(vaultStateText() + ". " + error.message);
      if (!session) {
        ["radio-session", "security-session"].forEach(id => {
          el(id).textContent = error.message;
          el(id).hidden = false;
        });
      }
    }
  }
  function hide() {
    shown = false;
    generation++;
    hideReveal();
    clearVaultInputs();
  }

  window.FieldCacheComms = window.FieldCacheComms || {};
  window.FieldCacheComms.vault = { show, hide };
})();
