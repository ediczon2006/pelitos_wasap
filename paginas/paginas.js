(() => {
  "use strict";

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // -------------------------------------------------------------------------
  // 1. Notificaciones Toast accesibles compartidas (window.PelitosUI.toast)
  // -------------------------------------------------------------------------
  function showToast(message) {
    const region = document.getElementById("toastRegion");
    if (!region || !message) return;
    const item = document.createElement("div");
    item.className = "toast-item";
    item.textContent = message;
    region.appendChild(item);
    window.setTimeout(() => {
      if (item.parentNode) item.parentNode.removeChild(item);
    }, 3200);
  }

  // -------------------------------------------------------------------------
  // 2. Estado horario oficial en vivo (America/Lima · Huánuco, Perú)
  //    Lunes a sábado: 08:30 – 19:30 | Domingos: 09:00 – 14:00
  // -------------------------------------------------------------------------
  function computeClinicStatus() {
    try {
      const now = new Date();
      const parts = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/Lima",
        weekday: "short",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
      }).formatToParts(now);

      const map = {};
      parts.forEach((p) => {
        map[p.type] = p.value;
      });
      const day = map.weekday || "Mon";
      const mins = Number(map.hour || 0) * 60 + Number(map.minute || 0);
      const isSun = day === "Sun";
      const openMins = isSun ? 9 * 60 : 8 * 60 + 30;
      const closeMins = isSun ? 14 * 60 : 19 * 60 + 30;
      const isOpen = mins >= openMins && mins < closeMins;
      const hh = String(map.hour || "00").padStart(2, "0");
      const mm = String(map.minute || "00").padStart(2, "0");

      return {
        isOpen,
        shortText: isOpen ? "Abierto ahora · Huánuco" : "Bot 24/7 · Clínica cerrada",
        clockText: `${hh}:${mm} (Lima)`
      };
    } catch (_err) {
      return {
        isOpen: true,
        shortText: "Huánuco · Atención 24/7",
        clockText: "America/Lima"
      };
    }
  }

  function renderClinicStatus() {
    const status = computeClinicStatus();
    document.querySelectorAll("[data-clinic-status]").forEach((el) => {
      el.textContent = status.shortText;
    });
    document.querySelectorAll("[data-clinic-dot]").forEach((dot) => {
      dot.classList.toggle("is-closed", !status.isOpen);
    });
    document.querySelectorAll("[data-clinic-clock]").forEach((el) => {
      el.textContent = status.clockText;
    });
  }

  renderClinicStatus();
  window.setInterval(renderClinicStatus, 60000);

  // -------------------------------------------------------------------------
  // 3. Alternar tema claro / oscuro en todas las páginas (sin storage invasivo)
  // -------------------------------------------------------------------------
  const themeBtn = document.getElementById("btnThemeToggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const root = document.documentElement;
      const isDark = root.getAttribute("data-theme") === "dark";
      const next = isDark ? "light" : "dark";
      root.setAttribute("data-theme", next);
      themeBtn.setAttribute("aria-pressed", next === "dark" ? "true" : "false");
      themeBtn.title = next === "dark" ? "Cambiar a modo claro clínico" : "Cambiar a modo oscuro";
      showToast(next === "dark" ? "Modo oscuro activado" : "Modo claro clínico activado");
    });
  }

  // -------------------------------------------------------------------------
  // 4. Menú móvil cápsula unificado (clic, Escape, redimensión)
  // -------------------------------------------------------------------------
  const menuBtn = document.getElementById("btnMobileMenu");
  const drawer = document.getElementById("mobileDrawer");
  if (menuBtn && drawer) {
    const closeDrawer = () => {
      drawer.classList.remove("is-open");
      menuBtn.setAttribute("aria-expanded", "false");
    };

    menuBtn.addEventListener("click", () => {
      const open = drawer.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    });

    drawer.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", closeDrawer);
    });

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && drawer.classList.contains("is-open")) {
        closeDrawer();
        menuBtn.focus();
      }
    });

    window.addEventListener("resize", () => {
      if (window.innerWidth > 860 && drawer.classList.contains("is-open")) {
        closeDrawer();
      }
    });
  }

  // -------------------------------------------------------------------------
  // 5. Botón flotante Volver Arriba
  // -------------------------------------------------------------------------
  const backTop = document.getElementById("btnBackTop");
  if (backTop) {
    window.addEventListener(
      "scroll",
      () => {
        backTop.classList.toggle("is-visible", window.scrollY > 300);
      },
      { passive: true }
    );
    backTop.addEventListener("click", () => {
      window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
    });
  }

  // -------------------------------------------------------------------------
  // 6. Filtros + Buscador en tiempo real (servicios.html y casos.html)
  // -------------------------------------------------------------------------
  const filterBtns = Array.from(document.querySelectorAll("[data-filter]"));
  const filterCards = Array.from(document.querySelectorAll("[data-category]"));
  const pageSearch = document.getElementById("pageSearchInput");
  const emptyNotice = document.getElementById("filterEmptyState");

  if (filterCards.length) {
    let activeCategory = "all";

    function applyFilterAndSearch() {
      const query = pageSearch ? pageSearch.value.trim().toLowerCase() : "";
      let visibleCount = 0;

      filterCards.forEach((card) => {
        const cat = card.getAttribute("data-category") || "";
        const text = (card.textContent || "").toLowerCase();
        const catMatch = activeCategory === "all" || cat === activeCategory;
        const textMatch = !query || text.includes(query);
        const show = catMatch && textMatch;
        card.classList.toggle("hidden", !show);
        if (show) visibleCount += 1;
      });

      if (emptyNotice) {
        emptyNotice.classList.toggle("hidden", visibleCount > 0);
      }
    }

    filterBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        activeCategory = btn.getAttribute("data-filter") || "all";
        filterBtns.forEach((b) => {
          const active = b === btn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-pressed", active ? "true" : "false");
        });
        applyFilterAndSearch();
      });
    });

    if (pageSearch) {
      pageSearch.addEventListener("input", applyFilterAndSearch);
    }
  }

  // -------------------------------------------------------------------------
  // 7. Generador de citas y mensajes WhatsApp en contacto.html
  // -------------------------------------------------------------------------
  const contactForm = document.getElementById("pelitosContactForm");
  if (contactForm) {
    const CHANNEL_PHONES = {
      recepcion: "51927301122",
      consultorio: "51939356376",
      estetica: "51948426656"
    };

    const areaSelect = document.getElementById("serviceArea");
    const typeSelect = document.getElementById("serviceType");
    const previewEl = document.getElementById("waPreview");
    const waBtn = document.getElementById("btnSendWhatsApp");
    const copyBtn = document.getElementById("btnCopyMessage");

    // Preseleccionar si se llegó desde otra página (?area=estetica&motivo=...)
    try {
      const params = new URLSearchParams(window.location.search);
      const pArea = params.get("area");
      const pMotivo = params.get("motivo");
      if (pArea && CHANNEL_PHONES[pArea] && areaSelect) {
        areaSelect.value = pArea;
      }
      if (pMotivo && typeSelect) {
        const matchOpt = Array.from(typeSelect.options).find((o) =>
          o.value.toLowerCase().includes(pMotivo.toLowerCase())
        );
        if (matchOpt) typeSelect.value = matchOpt.value;
      }
    } catch (_err) {
      // Ignorar si la URL no tiene parámetros
    }

    function buildMessage() {
      const owner = (document.getElementById("ownerName").value || "").trim() || "Cliente";
      const pet = (document.getElementById("petInfo").value || "").trim() || "Mi mascota";
      const area = areaSelect.value;
      const service = typeSelect.value;
      const scheduleEl = document.getElementById("preferredSlot");
      const schedule = scheduleEl ? scheduleEl.value : "";
      const detail = (document.getElementById("detailText").value || "").trim();

      const areaLabels = {
        recepcion: "Recepción / Petshop y Farmacia (Diego)",
        consultorio: "Consultorio Médico (Dra. Julia)",
        estetica: "Estética y Spa (Antonella)"
      };

      const lines = [
        "¡Hola Pelitos Veterinaria!",
        `Soy ${owner}.`,
        `Área: ${areaLabels[area] || areaLabels.recepcion}`,
        `Mascota: ${pet}`,
        `Motivo: ${service}`
      ];
      if (schedule) lines.push(`Turno preferido: ${schedule}`);
      if (detail) lines.push(`Detalle: ${detail}`);
      lines.push("Quedo atento(a) para coordinar. ¡Gracias!");

      const text = lines.join("\n");
      previewEl.textContent = text;

      const phone = CHANNEL_PHONES[area] || CHANNEL_PHONES.recepcion;
      waBtn.href = `https://wa.me/${phone}?text=${encodeURIComponent(text)}`;
    }

    contactForm.addEventListener("input", buildMessage);
    contactForm.addEventListener("change", buildMessage);

    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        if (navigator.clipboard) {
          await navigator.clipboard.writeText(previewEl.textContent);
          showToast("Mensaje copiado al portapapeles");
        }
      });
    }

    buildMessage();
  }

  window.PelitosUI = {
    toast: showToast,
    getClinicStatus: computeClinicStatus
  };
})();
