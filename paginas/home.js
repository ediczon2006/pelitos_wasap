(() => {
  "use strict";

  const CHANNELS = {
    recepcion: {
      id: "recepcion",
      name: "Recepción, Farmacia y Petshop",
      lead: "Diego",
      phone: "51927301122",
      phonePretty: "+51 927 301 122"
    },
    consultorio: {
      id: "consultorio",
      name: "Consultorio Médico Veterinario",
      lead: "Dra. Julia",
      phone: "51939356376",
      phonePretty: "+51 939 356 376"
    },
    estetica: {
      id: "estetica",
      name: "Estética & Spa Canino y Felino",
      lead: "Antonella",
      phone: "51948426656",
      phonePretty: "+51 948 426 656"
    }
  };

  const CATALOGS = {
    medico: {
      title: "Catálogo de Servicios Médicos 2026",
      file: "catalogos/Catalogo_Servicios_Medicos_Pelitos_2026_corregido.pdf",
      channel: CHANNELS.consultorio,
      summary: "Consultas preventivas, vacunación certificada, desparasitación, laboratorio clínico, profilaxis dental y cirugías."
    },
    petshop: {
      title: "Catálogo Petshop y Farmacia 2026",
      file: "catalogos/Catalogo_Petshop_Pelitos_2026_corregido.pdf",
      channel: CHANNELS.recepcion,
      summary: "Alimentos super premium y medicados, snacks, antipulgas, pipetas, accesorios y farmacia veterinaria."
    },
    estetica: {
      title: "Catálogo Estética & Spa 2026",
      file: "catalogos/Catalogo_Estetica_Pelitos_2026_corregido.pdf",
      channel: CHANNELS.estetica,
      summary: "Baños tibios relajantes y medicados, hidromasaje, deslanado profesional y cortes de raza sin estrés."
    },
    qr: {
      title: "Documento QR y Catálogos Generales",
      file: "catalogos/Documento_QR_Catalogos_Pelitos_2026.pdf",
      channel: CHANNELS.recepcion,
      summary: "Directorio unificado en PDF con códigos QR y accesos oficiales a las 3 líneas de Pelitos Veterinaria."
    }
  };

  function toast(msg) {
    if (window.PelitosUI && typeof window.PelitosUI.toast === "function") {
      window.PelitosUI.toast(msg);
    }
  }

  function normalizeText(raw) {
    return (raw || "")
      .toLowerCase()
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9\s]/g, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  function makeWaUrl(phone, text) {
    return `https://wa.me/${phone}?text=${encodeURIComponent(text)}`;
  }

  // -------------------------------------------------------------------------
  // 1. Conmutador de Módulos de Pelitos App (4 vistas interactivas)
  // -------------------------------------------------------------------------
  const appNavBtns = Array.from(document.querySelectorAll("[data-app-tab]"));
  const appPanels = Array.from(document.querySelectorAll("[data-app-panel]"));

  function switchAppModule(moduleKey) {
    appNavBtns.forEach((btn) => {
      const active = btn.getAttribute("data-app-tab") === moduleKey;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    appPanels.forEach((panel) => {
      const match = panel.getAttribute("data-app-panel") === moduleKey;
      panel.classList.toggle("is-active", match);
    });
  }

  appNavBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      switchAppModule(btn.getAttribute("data-app-tab"));
    });
  });

  // Botones externos que saltan directo a un módulo de la App
  document.querySelectorAll("[data-jump-app]").forEach((el) => {
    el.addEventListener("click", () => {
      const target = el.getAttribute("data-jump-app");
      const area = el.getAttribute("data-preset-area");
      const service = el.getAttribute("data-preset-service");
      if (target) switchAppModule(target);
      if (area) presetBooking(area, service);
      const appShell = document.getElementById("pelitosApp");
      if (appShell) appShell.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });

  // -------------------------------------------------------------------------
  // 2. Módulo 1: Asistente Inteligente tipo WhatsApp (en vivo, tolerante a errores)
  // -------------------------------------------------------------------------
  const chatFeed = document.getElementById("appChatFeed");
  const chatForm = document.getElementById("appChatForm");
  const chatInput = document.getElementById("appChatInput");
  const btnResetChat = document.getElementById("btnResetChat");

  function appendChatMessage(role, text, options = {}) {
    if (!chatFeed) return;
    const msg = document.createElement("div");
    msg.className = `chat-msg ${role === "user" ? "chat-msg--user" : "chat-msg--bot"}`;
    if (options.urgent) msg.classList.add("chat-msg--urgent");

    const meta = document.createElement("span");
    meta.className = "chat-msg-meta";
    meta.textContent = role === "user" ? "Tú" : (options.sender || "Asistente Pelitos · IA");
    msg.appendChild(meta);

    const body = document.createElement("div");
    body.className = "chat-msg-text";
    body.textContent = text;
    msg.appendChild(body);

    if (options.actions && options.actions.length) {
      const row = document.createElement("div");
      row.className = "chat-msg-actions";
      options.actions.forEach((act) => {
        if (act.href) {
          const a = document.createElement("a");
          a.className = `btn btn-sm ${act.variant || "btn-outline"}`;
          a.href = act.href;
          a.textContent = act.label;
          if (act.external) {
            a.target = "_blank";
            a.rel = "noopener noreferrer";
          }
          row.appendChild(a);
        } else if (act.onClick) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = `btn btn-sm ${act.variant || "btn-outline"}`;
          b.textContent = act.label;
          b.addEventListener("click", act.onClick);
          row.appendChild(b);
        }
      });
      msg.appendChild(row);
    }

    chatFeed.appendChild(msg);
    chatFeed.scrollTop = chatFeed.scrollHeight;
  }

  function analyzeMessage(rawText) {
    const q = normalizeText(rawText);

    // Urgencia médica o emergencia
    if (/(urgenc|emergenc|convuls|sangr|accidente|atropell|envenen|vomita|no respira|muy mal|grave)/.test(q)) {
      return {
        urgent: true,
        sender: "Prioridad Clínica · Dra. Julia",
        text:
          "Detectamos una posible emergencia veterinaria. Por seguridad médica no diagnosticamos ni recetamos por chat.\nComunícate de inmediato con Consultorio Médico (Dra. Julia) o acude a Jr. Dos de Mayo N.° 1234, Huánuco.",
        actions: [
          {
            label: "WhatsApp Urgente · Dra. Julia",
            href: makeWaUrl(
              CHANNELS.consultorio.phone,
              `¡URGENTE Pelitos! Necesito atención veterinaria inmediata: ${rawText}`
            ),
            variant: "btn-cta",
            external: true
          }
        ]
      };
    }

    // Estética / Baño / Corte / Spa (tolera errores: estetika, bano, kortes)
    if (/(estetic|estetik|spa|bano|banar|groom|corte|korte|peluqu|deslan|hidromasaj|shih|poodle|schnauzer)/.test(q)) {
      return {
        text:
          "¡Claro que sí! En Estética & Spa Pelitos (Antonella) cotizamos según raza, peso y estado del pelaje para un baño sin estrés.\nAquí tienes el Catálogo Estética 2026 o puedes armar tu cotización en segundos:",
        actions: [
          { label: "Abrir PDF Estética", href: CATALOGS.estetica.file, variant: "btn-primary", external: true },
          {
            label: "Cotizar en la App",
            variant: "btn-cta",
            onClick: () => {
              switchAppModule("agendar");
              presetBooking("estetica", "Cotizar baño, spa o corte de raza");
            }
          },
          {
            label: "WhatsApp Antonella",
            href: makeWaUrl(CHANNELS.estetica.phone, `¡Hola Estética Pelitos! ${rawText}`),
            variant: "btn-wa",
            external: true
          }
        ]
      };
    }

    // Consultorio / Vacunas / Servicios médicos (tolera servicos medikos, vakuna)
    if (/(medic|medik|consult|vacun|vakun|desparasit|laborator|cirug|profilax|diente|veterinar|doctora|julia|cita)/.test(q)) {
      return {
        text:
          "En nuestro Consultorio Médico (Dra. Julia) atendemos consultas preventivas, vacunación certificada, desparasitación, laboratorio clínico, profilaxis dental y cirugías previa evaluación.",
        actions: [
          { label: "Abrir PDF Médico", href: CATALOGS.medico.file, variant: "btn-primary", external: true },
          {
            label: "Agendar cita ahora",
            variant: "btn-cta",
            onClick: () => {
              switchAppModule("agendar");
              presetBooking("consultorio", "Agendar cita médica o vacunación");
            }
          },
          {
            label: "WhatsApp Dra. Julia",
            href: makeWaUrl(CHANNELS.consultorio.phone, `¡Hola Consultorio Pelitos! ${rawText}`),
            variant: "btn-wa",
            external: true
          }
        ]
      };
    }

    // Petshop / Farmacia / Alimento / Antipulgas
    if (/(petshop|pet shop|tienda|alimento|comida|croquet|antipulg|pipet|farmac|snack|juguete|cama|correa|producto)/.test(q)) {
      return {
        text:
          "En Petshop y Farmacia Veterinaria (Diego) tenemos alimentos super premium y medicados, antipulgas, pipetas, snacks y accesorios para perros y gatos.",
        actions: [
          { label: "Abrir PDF Petshop", href: CATALOGS.petshop.file, variant: "btn-primary", external: true },
          {
            label: "Hacer pedido en la App",
            variant: "btn-cta",
            onClick: () => {
              switchAppModule("agendar");
              presetBooking("recepcion", "Pedido de alimento, antipulgas o petshop");
            }
          },
          {
            label: "WhatsApp Diego",
            href: makeWaUrl(CHANNELS.recepcion.phone, `¡Hola Pelitos! ${rawText}`),
            variant: "btn-wa",
            external: true
          }
        ]
      };
    }

    // Catálogos generales / QR (tolera katalogo, catlogo)
    if (/(catalog|katalog|catlogo|pdf|qr|precio|lista)/.test(q)) {
      return {
        text:
          "Tenemos 4 documentos oficiales 2026 listos para abrir o recibir por WhatsApp:\n1. Servicios Médicos\n2. Petshop y Farmacia\n3. Estética y Spa\n4. Documento QR General",
        actions: [
          {
            label: "Ver los 4 Catálogos",
            variant: "btn-primary",
            onClick: () => switchAppModule("catalogos")
          },
          { label: "Abrir Documento QR", href: CATALOGS.qr.file, variant: "btn-outline", external: true }
        ]
      };
    }

    // Horarios / Dirección / Pagos
    if (/(horar|abiert|direccion|ubicac|donde|pago|yape|plin|tarjeta|efectivo)/.test(q)) {
      return {
        text:
          "📍 Dirección: Jr. Dos de Mayo N.° 1234, Huánuco, Perú.\n🕒 Horario: Lunes a sábado 8:30 a. m. – 7:30 p. m. | Domingos 9:00 a. m. – 2:00 p. m.\n💳 Pagos: Efectivo, Yape, Plin, transferencias bancarias y tarjetas.",
        actions: [
          {
            label: "Agendar visita",
            variant: "btn-cta",
            onClick: () => switchAppModule("agendar")
          }
        ]
      };
    }

    // Respuesta por defecto amable
    return {
      text:
        "¡Hola! Soy el asistente digital de Pelitos Veterinaria en Huánuco. Puedo mostrarte nuestros catálogos PDF 2026, ayudarte a agendar una cita con Dra. Julia, cotizar un baño con Antonella o hacer pedidos de Petshop con Diego.",
      actions: [
        { label: "Explorar Catálogos", variant: "btn-primary", onClick: () => switchAppModule("catalogos") },
        { label: "Agendar / Cotizar", variant: "btn-cta", onClick: () => switchAppModule("agendar") },
        { label: "Ver Canales", variant: "btn-outline", onClick: () => switchAppModule("canales") }
      ]
    };
  }

  function seedWelcomeChat() {
    if (!chatFeed) return;
    chatFeed.textContent = "";
    appendChatMessage(
      "bot",
      "¡Hola! Bienvenido(a) a Pelitos App. Pregúntame por catálogos PDF, citas médicas, baños & spa, horarios, pagos o escribe como si estuvieras en nuestro WhatsApp oficial.",
      {
        actions: [
          { label: "Catálogos PDF 2026", variant: "btn-outline", onClick: () => switchAppModule("catalogos") },
          { label: "Agendar cita rápida", variant: "btn-cta", onClick: () => switchAppModule("agendar") }
        ]
      }
    );
  }

  function handleUserChat(text) {
    const clean = (text || "").trim();
    if (!clean) return;
    appendChatMessage("user", clean);
    const reply = analyzeMessage(clean);
    appendChatMessage("bot", reply.text, reply);
  }

  if (chatForm && chatInput) {
    chatForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const val = chatInput.value.trim();
      if (!val) return;
      chatInput.value = "";
      handleUserChat(val);
    });
  }

  document.querySelectorAll("[data-chat-prompt]").forEach((chip) => {
    chip.addEventListener("click", () => {
      handleUserChat(chip.getAttribute("data-chat-prompt"));
    });
  });

  if (btnResetChat) {
    btnResetChat.addEventListener("click", () => {
      seedWelcomeChat();
      toast("Conversación reiniciada");
    });
  }

  seedWelcomeChat();

  // -------------------------------------------------------------------------
  // 3. Módulo 2: Agendar Cita & Cotizador Express (dentro de la App)
  // -------------------------------------------------------------------------
  const appBookingForm = document.getElementById("appBookingForm");
  const bkArea = document.getElementById("bkArea");
  const bkService = document.getElementById("bkService");
  const bkOwner = document.getElementById("bkOwner");
  const bkPet = document.getElementById("bkPet");
  const bkSize = document.getElementById("bkSize");
  const bkSlot = document.getElementById("bkSlot");
  const bkNotes = document.getElementById("bkNotes");
  const bkPreview = document.getElementById("bkPreview");
  const bkWaBtn = document.getElementById("bkWaBtn");
  const bkCopyBtn = document.getElementById("bkCopyBtn");
  const bkChannelBadge = document.getElementById("bkChannelBadge");
  const speciesBtns = Array.from(document.querySelectorAll("[data-species]"));

  let selectedSpecies = "Perro";

  function presetBooking(areaKey, serviceText) {
    if (bkArea && CHANNELS[areaKey]) {
      bkArea.value = areaKey;
    }
    if (bkService && serviceText) {
      const opt = Array.from(bkService.options).find((o) => o.value === serviceText);
      if (opt) bkService.value = serviceText;
    }
    updateBookingPreview();
  }

  function updateBookingPreview() {
    if (!appBookingForm || !bkPreview || !bkWaBtn) return;
    const ch = CHANNELS[bkArea.value] || CHANNELS.consultorio;
    const owner = (bkOwner.value || "").trim() || "Cliente";
    const pet = (bkPet.value || "").trim() || "Mi engreído";
    const size = bkSize.value;
    const service = bkService.value;
    const slot = bkSlot.value;
    const notes = (bkNotes.value || "").trim();

    if (bkChannelBadge) {
      bkChannelBadge.textContent = `${ch.name} · ${ch.lead} (${ch.phonePretty})`;
    }

    const lines = [
      "¡Hola Pelitos Veterinaria!",
      `Soy ${owner} y solicito atención en: ${ch.name}.`,
      `Mascota: ${pet} (${selectedSpecies}, tamaño ${size}).`,
      `Servicio: ${service}.`,
      `Turno preferido: ${slot}.`
    ];
    if (notes) lines.push(`Notas adicionales: ${notes}`);
    lines.push("Enviado desde Pelitos App. ¡Muchas gracias!");

    const text = lines.join("\n");
    bkPreview.textContent = text;
    bkWaBtn.href = makeWaUrl(ch.phone, text);
  }

  if (appBookingForm) {
    speciesBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        selectedSpecies = btn.getAttribute("data-species") || "Perro";
        speciesBtns.forEach((b) => {
          const active = b === btn;
          b.classList.toggle("is-selected", active);
          b.setAttribute("aria-pressed", active ? "true" : "false");
        });
        updateBookingPreview();
      });
    });

    appBookingForm.addEventListener("input", updateBookingPreview);
    appBookingForm.addEventListener("change", updateBookingPreview);

    if (bkCopyBtn) {
      bkCopyBtn.addEventListener("click", async () => {
        if (navigator.clipboard) {
          await navigator.clipboard.writeText(bkPreview.textContent);
          toast("Solicitud copiada al portapapeles");
        }
      });
    }

    updateBookingPreview();
  }

  // -------------------------------------------------------------------------
  // 4. Módulo 3: Buscador y Filtro de Catálogos dentro de la App
  // -------------------------------------------------------------------------
  const appCatSearch = document.getElementById("appCatalogSearch");
  const appCatBtns = Array.from(document.querySelectorAll("[data-app-cat-filter]"));
  const appCatCards = Array.from(document.querySelectorAll("[data-app-cat]"));
  const appCatEmpty = document.getElementById("appCatalogEmpty");

  if (appCatCards.length) {
    let activeCat = "all";

    function filterAppCatalogs() {
      const q = appCatSearch ? normalizeText(appCatSearch.value) : "";
      let count = 0;
      appCatCards.forEach((card) => {
        const cat = card.getAttribute("data-app-cat") || "";
        const txt = normalizeText(card.textContent || "");
        const show = (activeCat === "all" || cat === activeCat) && (!q || txt.includes(q));
        card.classList.toggle("hidden", !show);
        if (show) count += 1;
      });
      if (appCatEmpty) appCatEmpty.classList.toggle("hidden", count > 0);
    }

    appCatBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        activeCat = btn.getAttribute("data-app-cat-filter") || "all";
        appCatBtns.forEach((b) => {
          const active = b === btn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-pressed", active ? "true" : "false");
        });
        filterAppCatalogs();
      });
    });

    if (appCatSearch) appCatSearch.addEventListener("input", filterAppCatalogs);
  }

  // -------------------------------------------------------------------------
  // 5. Verificación en vivo del backend (/health) solo bajo HTTP(S)
  // -------------------------------------------------------------------------
  const backendStatusEl = document.getElementById("appBackendStatus");
  const backendDetailEl = document.getElementById("appBackendDetail");

  async function probeBackendHealth() {
    if (!backendStatusEl) return;
    if (window.location.protocol === "file:") {
      backendStatusEl.textContent = "App local (sin servidor)";
      if (backendDetailEl) {
        backendDetailEl.textContent =
          "Ejecutando en modo vista previa local. Inicia install.bat para activar el webhook y el panel administrativo en http://localhost:8000.";
      }
      return;
    }
    try {
      const res = await fetch("health", { cache: "no-store", credentials: "omit" });
      if (!res.ok) throw new Error("not ok");
      const data = await res.json();
      backendStatusEl.textContent = `Servidor activo · v${data.version || "2.0.0"}`;
      if (backendDetailEl) {
        backendDetailEl.textContent = `Base de datos: ${data.database || "connected"} · Negocio: ${data.business_name || "Pelitos Veterinaria"}.`;
      }
    } catch (_err) {
      backendStatusEl.textContent = "Modo estático";
    }
  }

  probeBackendHealth();
})();
