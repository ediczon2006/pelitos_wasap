(() => {
  "use strict";

  // Clave mantenida únicamente en memoria RAM de esta pestaña abierta.
  let volatileAdminToken = "";
  let canClaimInitialAdmin = false;

  const htmlRoot = document.documentElement;
  const adminTokenInput = document.getElementById("adminToken");
  const toastRegion = document.getElementById("toastRegion");
  const wizardSection = document.getElementById("setupWizardSection");
  const syncModal = document.getElementById("confirmSyncModal");

  const E164_WITH_PLUS_RE = /^\+[1-9]\d{7,14}$/;
  const DIGITS_ONLY_RE = /^\d{5,32}$/;
  const E164_DIGITS_RE = /^[1-9]\d{7,14}$/;

  function notifyToast(message, type = "info") {
    const item = document.createElement("div");
    item.className = `toast ${type === "error" ? "is-error" : "is-success"}`;
    item.textContent = message;
    toastRegion.appendChild(item);
    window.setTimeout(() => {
      if (item.parentNode) {
        item.parentNode.removeChild(item);
      }
    }, 4800);
  }

  function setButtonBusy(btn, busy, busyLabel) {
    if (!btn) return;
    if (busy) {
      btn.dataset.originalLabel = btn.textContent;
      btn.textContent = busyLabel;
      btn.disabled = true;
    } else {
      if (btn.dataset.originalLabel) {
        btn.textContent = btn.dataset.originalLabel;
      }
      btn.disabled = false;
    }
  }

  function getActiveToken() {
    const typed = adminTokenInput.value.trim();
    if (typed) {
      volatileAdminToken = typed;
    }
    return volatileAdminToken;
  }

  function clearSecretInputs() {
    ["access_token", "app_secret", "verify_token", "wizAdminToken"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) {
        el.value = "";
        el.type = "password";
      }
    });
  }

  // Llamadas exclusivamente a rutas relativas del mismo origen (cumple CSP y CORS estricto)
  const isFilePreview = window.location.protocol === "file:";

  async function adminFetch(relativePath, options = {}) {
    if (isFilePreview) {
      notifyToast(
        "Modo vista previa local: ejecuta install.bat y abre http://localhost:8000/panel para conectar el bot en vivo.",
        "error"
      );
      throw new Error("Servidor local no iniciado");
    }
    const token = getActiveToken();
    if (!token) {
      notifyToast("Ingresa primero tu llave de administrador arriba.", "error");
      throw new Error("Token requerido");
    }
    const headers = Object.assign(
      { Authorization: `Bearer ${token}` },
      options.headers || {}
    );
    const response = await fetch(relativePath, Object.assign({}, options, {
      headers,
      credentials: "omit",
      cache: "no-store"
    }));
    let data = {};
    try {
      data = await response.json();
    } catch (_err) {
      data = {};
    }
    return { response, data };
  }

  // -------------------------------------------------------------------------
  // Selector de tema claro / oscuro / automático
  // -------------------------------------------------------------------------
  document.getElementById("themeSelect").addEventListener("change", (ev) => {
    const mode = ev.target.value;
    htmlRoot.setAttribute("data-theme", mode);
  });

  // -------------------------------------------------------------------------
  // Botones Mostrar / Ocultar campos secretos
  // -------------------------------------------------------------------------
  document.querySelectorAll(".toggle-secret").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-target");
      const input = document.getElementById(targetId);
      if (!input) return;
      input.type = input.type === "password" ? "text" : "password";
    });
  });

  // -------------------------------------------------------------------------
  // Navegación accesible por pestañas (Click + Teclado Flechas)
  // -------------------------------------------------------------------------
  const tabButtons = Array.from(document.querySelectorAll(".tab-btn"));
  const tabPanels = Array.from(document.querySelectorAll(".tab-panel"));

  function activateTab(tabName, moveFocus = false) {
    tabButtons.forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
      btn.setAttribute("tabindex", active ? "0" : "-1");
      if (active && moveFocus) {
        btn.focus();
      }
    });
    tabPanels.forEach((panel) => {
      panel.classList.toggle("hidden", panel.id !== `tabpanel-${tabName}`);
    });
  }

  tabButtons.forEach((btn, idx) => {
    btn.addEventListener("click", () => activateTab(btn.dataset.tab, false));
    btn.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
        ev.preventDefault();
        const dir = ev.key === "ArrowRight" ? 1 : -1;
        const nextIdx = (idx + dir + tabButtons.length) % tabButtons.length;
        activateTab(tabButtons[nextIdx].dataset.tab, true);
      }
    });
  });

  // -------------------------------------------------------------------------
  // Asistente de Primer Uso (4 pasos)
  // -------------------------------------------------------------------------
  function showWizardStep(stepNum) {
    [1, 2, 3, 4].forEach((n) => {
      const pane = document.getElementById(`wizardStep${n}`);
      if (pane) pane.classList.toggle("hidden", n !== stepNum);
    });
    document.querySelectorAll("[data-step-indicator]").forEach((li) => {
      const n = Number(li.getAttribute("data-step-indicator"));
      li.classList.toggle("is-active", n === stepNum);
    });
  }

  document.getElementById("btnOpenWizard").addEventListener("click", () => {
    wizardSection.classList.remove("hidden");
    showWizardStep(1);
  });

  document.getElementById("btnCloseWizard").addEventListener("click", () => {
    wizardSection.classList.add("hidden");
  });

  document.getElementById("btnGenerateAdminKey").addEventListener("click", () => {
    const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_";
    const bytes = new Uint8Array(44);
    window.crypto.getRandomValues(bytes);
    let generated = "";
    bytes.forEach((b) => {
      generated += alphabet[b % alphabet.length];
    });
    const wizInput = document.getElementById("wizAdminToken");
    wizInput.value = generated;
    wizInput.type = "text";
    notifyToast("Clave segura generada. Cópiala y guárdala en un lugar seguro.", "info");
  });

  document.getElementById("btnSaveWizStep1").addEventListener("click", async () => {
    const wizInput = document.getElementById("wizAdminToken");
    const errEl = document.getElementById("err-wizAdminToken");
    const candidate = wizInput.value.trim();
    errEl.textContent = "";

    if (candidate.length < 32 || /\s/.test(candidate)) {
      errEl.textContent = "La clave debe tener al menos 32 caracteres y no contener espacios.";
      wizInput.classList.add("is-invalid");
      return;
    }
    wizInput.classList.remove("is-invalid");

    if (canClaimInitialAdmin) {
      const btn = document.getElementById("btnSaveWizStep1");
      setButtonBusy(btn, true, "Guardando clave...");
      try {
        const res = await fetch("/panel/setup-admin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ admin_token: candidate }),
          credentials: "omit",
          cache: "no-store"
        });
        const data = await res.json();
        if (!res.ok) {
          errEl.textContent = data.error || "No se pudo registrar la clave inicial.";
          return;
        }
        canClaimInitialAdmin = false;
      } catch (_err) {
        errEl.textContent = "Error de conexión con el servidor.";
        return;
      } finally {
        setButtonBusy(btn, false);
      }
    }

    volatileAdminToken = candidate;
    clearSecretInputs();
    notifyToast("Paso 1 completado: llave activa en esta pestaña.", "info");
    showWizardStep(2);
    await refreshAllAdminData();
  });

  document.getElementById("btnWizGoAccounts").addEventListener("click", () => activateTab("cuentas", false));
  document.getElementById("btnWizToStep3").addEventListener("click", () => showWizardStep(3));
  document.getElementById("btnWizGoCatalogs").addEventListener("click", () => activateTab("catalogos", false));
  document.getElementById("btnWizToStep4").addEventListener("click", () => showWizardStep(4));
  document.getElementById("btnWizGoTests").addEventListener("click", () => activateTab("pruebas", false));

  document.getElementById("btnCopyWebhookWiz").addEventListener("click", async () => {
    const urlText = document.getElementById("wizWebhookUrl").textContent;
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(urlText);
      notifyToast("Dirección del Webhook copiada al portapapeles.", "info");
    }
  });

  document.getElementById("btnFinishWizard").addEventListener("click", async () => {
    try {
      await adminFetch("/admin/setup-complete", { method: "POST" });
    } catch (_err) {
      // Continúa cerrando visualmente
    }
    wizardSection.classList.add("hidden");
    activateTab("inicio", false);
    notifyToast("¡Configuración inicial completada!", "info");
  });

  // -------------------------------------------------------------------------
  // Carga inicial de metadatos públicos (/panel/meta)
  // -------------------------------------------------------------------------
  async function loadPublicMeta() {
    if (isFilePreview) {
      document.getElementById("kpiBotStatus").textContent = "Vista previa local";
      document.getElementById("kpiAccountsCount").textContent =
        "Ejecuta install.bat y abre http://localhost:8000/panel";
      document.getElementById("semaphoreLabel").textContent = "Requiere servidor activo";
      const errList = document.getElementById("recentErrorsList");
      if (errList) {
        errList.textContent = "";
        const li = document.createElement("li");
        li.className = "empty-item";
        li.textContent =
          "Estás viendo el panel como archivo local (file://). Para conectar números de WhatsApp, subir catálogos y usar el simulador en vivo, inicia el servidor con install.bat (o docker compose up -d) y abre http://localhost:8000/panel.";
        errList.appendChild(li);
      }
      return;
    }
    try {
      const res = await fetch("/panel/meta", { credentials: "omit", cache: "no-store" });
      if (!res.ok) return;
      const meta = await res.json();

      document.getElementById("headerBusinessName").textContent = meta.business_name || "Pelitos Veterinaria";
      document.getElementById("footerBusinessName").textContent = meta.business_name || "Pelitos Veterinaria";
      document.getElementById("appVersionBadge").textContent = `v${meta.version || "2.0.0"}`;
      document.getElementById("footerTimezone").textContent = meta.timezone || "America/Lima";
      document.getElementById("kpiWebhookUrl").textContent = meta.webhook_url || "/webhook";
      document.getElementById("wizWebhookUrl").textContent = meta.webhook_url || "/webhook";
      document.getElementById("helpWebhookUrl").textContent = meta.webhook_url || "/webhook";

      if (meta.setup) {
        canClaimInitialAdmin = Boolean(meta.setup.can_claim_admin);
        if (meta.setup.needs_setup) {
          wizardSection.classList.remove("hidden");
          showWizardStep(canClaimInitialAdmin ? 1 : 2);
        }
      }
    } catch (_err) {
      // Sin conexión aún
    }
  }

  // -------------------------------------------------------------------------
  // Carga de Pestaña Inicio, Cuentas y Catálogos
  // -------------------------------------------------------------------------
  function formatIsoDate(isoStr) {
    if (!isoStr) return "Sin registro";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return isoStr;
    return dt.toLocaleString("es-PE", { dateStyle: "short", timeStyle: "short" });
  }

  function renderDashboard(dash) {
    const m = dash.metrics || {};
    document.getElementById("kpiBotStatus").textContent = dash.bot_active ? "Activo y atendiendo" : "En espera de número";
    document.getElementById("kpiAccountsCount").textContent = `${m.active_accounts || 0} número(s) conectado(s)`;
    document.getElementById("kpiInboundToday").textContent = String(m.inbound_today || 0);
    document.getElementById("kpiOutboundToday").textContent = String(m.outbound_today || 0);
    document.getElementById("kpiLastSync").textContent = formatIsoDate(m.last_catalog_sync_at);
    document.getElementById("kpiPendingEscalations").textContent = `${m.pending_escalations || 0} consulta(s) derivadas a persona`;

    const dot = document.getElementById("semaphoreDot");
    const semLabel = document.getElementById("semaphoreLabel");
    if (dash.webhook_health === "healthy") {
      dot.className = "light-dot is-ok";
      semLabel.textContent = "Operativo";
    } else if (dash.webhook_health === "error") {
      dot.className = "light-dot is-err";
      semLabel.textContent = "Error de conexión";
    } else {
      dot.className = "light-dot is-warn";
      semLabel.textContent = "Falta conectar un número";
    }

    const errList = document.getElementById("recentErrorsList");
    errList.textContent = "";
    const issues = dash.recent_errors || [];
    if (issues.length === 0) {
      const li = document.createElement("li");
      li.className = "empty-item";
      li.textContent = "Todo marcha bien. No se registran errores recientes.";
      errList.appendChild(li);
    } else {
      issues.forEach((iss) => {
        const li = document.createElement("li");
        li.textContent = `[${formatIsoDate(iss.timestamp)}] ${iss.message}`;
        errList.appendChild(li);
      });
    }
  }

  function renderAccounts(accounts) {
    const tbody = document.getElementById("accountsTableBody");
    const select = document.getElementById("testPhoneId");
    tbody.textContent = "";
    select.textContent = "";

    const defaultOpt = document.createElement("option");
    defaultOpt.value = "";
    defaultOpt.textContent = "Automático (si tienes un solo número activo)";
    select.appendChild(defaultOpt);

    if (!accounts || accounts.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "empty-cell";
      td.textContent = "Aún no has registrado ningún número de WhatsApp.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    accounts.forEach((acc) => {
      if (acc.status === "active") {
        const opt = document.createElement("option");
        opt.value = acc.phone_number_id;
        opt.textContent = `${acc.phone_masked} (ID: ${acc.phone_number_id})`;
        select.appendChild(opt);
      }

      const tr = document.createElement("tr");

      const tdPhone = document.createElement("td");
      tdPhone.textContent = acc.phone_masked;

      const tdPid = document.createElement("td");
      const code = document.createElement("code");
      code.textContent = acc.phone_number_id;
      tdPid.appendChild(code);

      const tdStatus = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `status-badge ${acc.status === "active" ? "status-synced" : "status-missing"}`;
      badge.textContent = acc.status === "active" ? "Activo" : "Desactivado";
      tdStatus.appendChild(badge);

      const tdDate = document.createElement("td");
      tdDate.textContent = formatIsoDate(acc.updated_at);

      const tdAct = document.createElement("td");
      if (acc.status === "active") {
        const btnDel = document.createElement("button");
        btnDel.type = "button";
        btnDel.className = "btn-danger-sm";
        btnDel.textContent = "Dar de baja";
        btnDel.addEventListener("click", () => deactivateAccount(acc.phone_number_id));
        tdAct.appendChild(btnDel);
      } else {
        tdAct.textContent = "Claves borradas";
      }

      tr.appendChild(tdPhone);
      tr.appendChild(tdPid);
      tr.appendChild(tdStatus);
      tr.appendChild(tdDate);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
  }

  function renderCatalogs(catalogs) {
    const tbody = document.getElementById("catalogsTableBody");
    tbody.textContent = "";
    if (!catalogs || catalogs.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "empty-cell";
      td.textContent = "No hay catálogos registrados en la carpeta.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    catalogs.forEach((cat) => {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const strong = document.createElement("strong");
      strong.textContent = cat.visible_name;
      tdName.appendChild(strong);

      const tdFile = document.createElement("td");
      const code = document.createElement("code");
      code.textContent = cat.filename;
      tdFile.appendChild(code);

      const tdSize = document.createElement("td");
      tdSize.textContent = cat.file_exists ? `${cat.size_mb} MB` : "No encontrado";

      const tdDate = document.createElement("td");
      tdDate.textContent = formatIsoDate(cat.modified_at);

      const tdStatus = document.createElement("td");
      const badge = document.createElement("span");
      if (cat.upload_status === "synced") {
        badge.className = "status-badge status-synced";
        badge.textContent = "Listo en WhatsApp";
      } else if (cat.upload_status === "pending") {
        badge.className = "status-badge status-pending";
        badge.textContent = "Falta sincronizar";
      } else {
        badge.className = "status-badge status-missing";
        badge.textContent = "Falta archivo";
      }
      tdStatus.appendChild(badge);

      tr.appendChild(tdName);
      tr.appendChild(tdFile);
      tr.appendChild(tdSize);
      tr.appendChild(tdDate);
      tr.appendChild(tdStatus);
      tbody.appendChild(tr);
    });
  }

  async function refreshAllAdminData() {
    const btn = document.getElementById("btnConnect");
    setButtonBusy(btn, true, "Conectando...");
    try {
      const [dashRes, accRes, catRes] = await Promise.all([
        adminFetch("/admin/dashboard", { method: "GET" }),
        adminFetch("/admin/accounts", { method: "GET" }),
        adminFetch("/admin/catalogs", { method: "GET" })
      ]);

      if (!dashRes.response.ok) {
        notifyToast(dashRes.data.error || "Llave incorrecta o límite excedido.", "error");
        return;
      }

      adminTokenInput.value = "";
      renderDashboard(dashRes.data);
      if (accRes.response.ok) renderAccounts(accRes.data.accounts || []);
      if (catRes.response.ok) renderCatalogs(catRes.data.catalogs || []);
      notifyToast("Panel conectado y actualizado.", "info");
    } catch (_err) {
      // Manejado por adminFetch
    } finally {
      setButtonBusy(btn, false);
    }
  }

  document.getElementById("btnConnect").addEventListener("click", refreshAllAdminData);
  document.getElementById("btnRefreshDashboard").addEventListener("click", refreshAllAdminData);
  document.getElementById("btnRefreshAccounts").addEventListener("click", refreshAllAdminData);

  document.getElementById("btnClearSession").addEventListener("click", () => {
    volatileAdminToken = "";
    adminTokenInput.value = "";
    clearSecretInputs();
    document.getElementById("kpiBotStatus").textContent = "Sesión cerrada";
    notifyToast("Se cerró la sesión y se limpiaron los datos en memoria.", "info");
  });

  // -------------------------------------------------------------------------
  // Validación en vivo y guardado de Cuentas
  // -------------------------------------------------------------------------
  function validateLiveField(id, validator, message) {
    const input = document.getElementById(id);
    const err = document.getElementById(`err-${id}`);
    if (!input || !err) return true;
    const val = input.value.trim();
    if (!validator(val)) {
      err.textContent = message;
      input.classList.add("is-invalid");
      return false;
    }
    err.textContent = "";
    input.classList.remove("is-invalid");
    return true;
  }

  document.getElementById("phone").addEventListener("blur", () => {
    validateLiveField("phone", (v) => E164_WITH_PLUS_RE.test(v), "Empieza con + seguido del código de país y número (ej. +51927301122).");
  });
  document.getElementById("phone_number_id").addEventListener("blur", () => {
    validateLiveField("phone_number_id", (v) => DIGITS_ONLY_RE.test(v), "Escribe únicamente números, sin espacios.");
  });
  document.getElementById("waba_id").addEventListener("blur", () => {
    validateLiveField("waba_id", (v) => DIGITS_ONLY_RE.test(v), "Escribe únicamente números, sin espacios.");
  });
  document.getElementById("verify_token").addEventListener("blur", () => {
    validateLiveField("verify_token", (v) => v.length >= 16, "Usa al menos 16 letras o números.");
  });

  document.getElementById("configForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const ok1 = validateLiveField("phone", (v) => E164_WITH_PLUS_RE.test(v), "Formato esperado: +51927301122.");
    const ok2 = validateLiveField("phone_number_id", (v) => DIGITS_ONLY_RE.test(v), "Solo dígitos numéricos.");
    const ok3 = validateLiveField("waba_id", (v) => DIGITS_ONLY_RE.test(v), "Solo dígitos numéricos.");
    const ok4 = validateLiveField("access_token", (v) => v.length >= 10 && !/\s/.test(v), "Ingresa el token permanente sin espacios.");
    const ok5 = validateLiveField("app_secret", (v) => v.length >= 8 && !/\s/.test(v), "Ingresa la clave secreta de la App.");
    const ok6 = validateLiveField("verify_token", (v) => v.length >= 16, "Debe tener al menos 16 caracteres.");
    if (!(ok1 && ok2 && ok3 && ok4 && ok5 && ok6)) return;

    const payload = {
      phone: document.getElementById("phone").value.trim(),
      phone_number_id: document.getElementById("phone_number_id").value.trim(),
      waba_id: document.getElementById("waba_id").value.trim(),
      access_token: document.getElementById("access_token").value.trim(),
      app_secret: document.getElementById("app_secret").value.trim(),
      verify_token: document.getElementById("verify_token").value.trim()
    };

    const btn = document.getElementById("btnSaveConfig");
    setButtonBusy(btn, true, "Comprobando con Meta...");
    try {
      const { response, data } = await adminFetch("/admin/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });

      // Limpia inmediatamente las claves secretas del formulario
      clearSecretInputs();

      if (!response.ok) {
        if (data.errors) {
          Object.entries(data.errors).forEach(([field, msg]) => {
            const errSpan = document.getElementById(`err-${field}`);
            if (errSpan) errSpan.textContent = String(msg);
          });
        }
        notifyToast(data.error || "Revisa los campos marcados en rojo.", "error");
        return;
      }

      document.getElementById("configForm").reset();
      notifyToast(`Número ${data.phone_masked} verificado y guardado correctamente.`, "info");
      await refreshAllAdminData();
    } catch (_err) {
      clearSecretInputs();
    } finally {
      setButtonBusy(btn, false);
    }
  });

  async function deactivateAccount(phoneNumberId) {
    try {
      const { response, data } = await adminFetch(`/admin/accounts/${encodeURIComponent(phoneNumberId)}`, {
        method: "DELETE"
      });
      if (!response.ok) {
        notifyToast(data.error || "No se pudo dar de baja el número.", "error");
        return;
      }
      notifyToast(`Número ${phoneNumberId} desactivado y claves eliminadas.`, "info");
      await refreshAllAdminData();
    } catch (_err) {
      // Manejado
    }
  }

  // -------------------------------------------------------------------------
  // Drag & Drop de Catálogos + Modal de Confirmación y Barra de Progreso
  // -------------------------------------------------------------------------
  const dropZone = document.getElementById("dropZone");
  const fileInput = document.getElementById("catalogFileInput");

  async function uploadCatalogFile(file) {
    if (!file) return;
    const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    if (![".pdf", ".doc", ".docx"].includes(ext)) {
      notifyToast("Formato no válido. Elige un archivo PDF, DOC o DOCX.", "error");
      return;
    }

    const formData = new FormData();
    formData.append("file", file);
    const targetId = document.getElementById("uploadCatalogTarget").value;
    const caption = document.getElementById("uploadCaption").value.trim();
    if (targetId) formData.append("catalog_id", targetId);
    if (caption) formData.append("caption", caption);

    notifyToast(`Subiendo ${file.name}...`, "info");
    try {
      const { response, data } = await adminFetch("/admin/catalogs/upload", {
        method: "POST",
        body: formData
      });
      if (!response.ok) {
        notifyToast(data.error || "No se pudo guardar el archivo.", "error");
        return;
      }
      document.getElementById("uploadCaption").value = "";
      notifyToast(`Archivo ${data.filename} guardado (${data.size_mb} MB). Ahora pulsa «Sincronizar con WhatsApp».`, "info");
      await refreshAllAdminData();
    } catch (_err) {
      // Manejado
    }
  }

  dropZone.addEventListener("click", () => fileInput.click());
  dropZone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files[0]) {
      uploadCatalogFile(fileInput.files[0]);
      fileInput.value = "";
    }
  });
  dropZone.addEventListener("dragover", (ev) => {
    ev.preventDefault();
    dropZone.classList.add("is-dragover");
  });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("is-dragover"));
  dropZone.addEventListener("drop", (ev) => {
    ev.preventDefault();
    dropZone.classList.remove("is-dragover");
    if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0]) {
      uploadCatalogFile(ev.dataTransfer.files[0]);
    }
  });

  document.getElementById("btnAskSyncConfirm").addEventListener("click", () => {
    syncModal.classList.remove("hidden");
    document.getElementById("btnConfirmSyncModal").focus();
  });

  document.getElementById("btnCancelSyncModal").addEventListener("click", () => {
    syncModal.classList.add("hidden");
  });

  document.getElementById("btnConfirmSyncModal").addEventListener("click", async () => {
    syncModal.classList.add("hidden");
    const progWrap = document.getElementById("syncProgressWrap");
    const progBar = document.getElementById("syncProgressBar");
    const progText = document.getElementById("syncProgressText");
    const btnSync = document.getElementById("btnAskSyncConfirm");

    progWrap.classList.remove("hidden");
    progBar.className = "progress-fill progress-40";
    progText.textContent = "Limpiando datos anteriores y subiendo catálogos a WhatsApp...";
    setButtonBusy(btnSync, true, "Sincronizando...");

    try {
      const { response, data } = await adminFetch("/admin/sync-catalogs", { method: "POST" });
      progBar.className = "progress-fill progress-80";
      if (!response.ok) {
        notifyToast(data.error || "Error durante la sincronización.", "error");
        progWrap.classList.add("hidden");
        return;
      }
      progBar.className = "progress-fill progress-100";
      progText.textContent = "¡Sincronización completada con éxito!";
      notifyToast("Catálogos actualizados en todas tus cuentas de WhatsApp.", "info");
      await refreshAllAdminData();
      window.setTimeout(() => progWrap.classList.add("hidden"), 2800);
    } catch (_err) {
      progWrap.classList.add("hidden");
    } finally {
      setButtonBusy(btnSync, false);
    }
  });

  // -------------------------------------------------------------------------
  // Exportar e Importar configuración (sin secretos)
  // -------------------------------------------------------------------------
  document.getElementById("btnExportConfig").addEventListener("click", async () => {
    try {
      const { response, data } = await adminFetch("/admin/export-config", { method: "GET" });
      if (!response.ok) {
        notifyToast(data.error || "No se pudo exportar la configuración.", "error");
        return;
      }
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "configuracion_bot_sin_secretos.json";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      notifyToast("Archivo de configuración descargado (sin claves secretas).", "info");
    } catch (_err) {
      // Manejado
    }
  });

  document.getElementById("importConfigFile").addEventListener("change", async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      const { response, data } = await adminFetch("/admin/import-config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: text
      });
      ev.target.value = "";
      if (!response.ok) {
        notifyToast(data.error || "Archivo de configuración no válido.", "error");
        return;
      }
      notifyToast("Configuración importada correctamente.", "info");
      await loadPublicMeta();
      await refreshAllAdminData();
    } catch (_err) {
      ev.target.value = "";
    }
  });

  // -------------------------------------------------------------------------
  // Pestaña Pruebas: Mensaje real y Simulador
  // -------------------------------------------------------------------------
  document.getElementById("testMsgForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const ok = validateLiveField("testTo", (v) => E164_DIGITS_RE.test(v), "Escribe solo números con código de país sin '+' (ej. 51987654321).");
    if (!ok) return;

    const btn = document.getElementById("btnSendTestMsg");
    const out = document.getElementById("testMsgOutput");
    setButtonBusy(btn, true, "Enviando...");
    out.classList.remove("hidden");
    out.textContent = "Enviando mensaje a través de WhatsApp...";

    const payload = { to: document.getElementById("testTo").value.trim() };
    const pid = document.getElementById("testPhoneId").value.trim();
    if (pid) payload.phone_number_id = pid;

    try {
      const { response, data } = await adminFetch("/admin/test-message", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      out.textContent = response.ok
        ? `Enviado con éxito al número ${data.to_masked} desde la cuenta ${data.phone_number_id}.`
        : `No se pudo enviar: ${data.error || "Revisa los permisos del número en Meta."}`;
      notifyToast(response.ok ? "Mensaje de prueba enviado." : (data.error || "Error al enviar prueba."), response.ok ? "info" : "error");
    } catch (_err) {
      out.textContent = "Error de conexión.";
    } finally {
      setButtonBusy(btn, false);
    }
  });

  async function executeSimulation(msgText) {
    if (!msgText) return;
    const btn = document.getElementById("btnRunSim");
    const out = document.getElementById("simOutput");
    setButtonBusy(btn, true, "Consultando...");
    out.classList.remove("hidden");
    out.textContent = "Generando respuesta...";

    try {
      const { response, data } = await adminFetch("/admin/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: msgText })
      });
      if (!response.ok) {
        out.textContent = data.error || "No se pudo simular.";
        return;
      }
      let lines = [`Tema detectado: ${data.intent}`];
      if (data.document_name) {
        lines.push(`Archivo que envía el bot: ${data.document_name} (${data.filename})`);
        lines.push(`Texto junto al archivo: "${data.caption}"`);
      }
      lines.push(`\nRespuesta al cliente:\n${data.reply_text}`);
      if (data.options && data.options.length > 0) {
        lines.push(`\nBotones mostrados: ${data.options.join(" · ")}`);
      }
      out.textContent = lines.join("\n");
    } catch (_err) {
      out.textContent = "Conecta primero tu llave de administrador arriba.";
    } finally {
      setButtonBusy(btn, false);
    }
  }

  document.getElementById("simForm").addEventListener("submit", (ev) => {
    ev.preventDefault();
    executeSimulation(document.getElementById("simText").value.trim());
  });

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const sample = chip.getAttribute("data-sim");
      document.getElementById("simText").value = sample;
      executeSimulation(sample);
    });
  });

  loadPublicMeta();
})();
