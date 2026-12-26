/**
 * Alpine.js components for Edito.
 *
 * Global event contract: mutating components dispatch a 'saved' custom event
 * (bubbles to window). savedBanner(), mounted on <body>, listens with
 * @saved.window and shows a confirmation message.
 * Event detail: { label: string }
 *
 * Failed requests that have no place of their own to show an error call
 * showRequestError(), which dispatches 'request-error' to errorBanner().
 * Event detail: { message: string }
 */

const NETWORK_ERROR = "Erreur réseau. Vérifiez votre connexion, puis réessayez.";
const PENDING_ERROR_KEY = "edito-pending-error";

function getCsrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return match ? match[1] : "";
}

function showRequestError(message) {
  window.dispatchEvent(new CustomEvent("request-error", { detail: { message } }));
}

/** Reload the page to restore the server's state, then show the message. */
function reloadWithError(message) {
  try { sessionStorage.setItem(PENDING_ERROR_KEY, message); } catch (e) {}
  window.location.reload();
}

/** Message sent by the server ({error} or {errors}), or a generic one. */
function errorMessage(body, status) {
  let data = null;
  try { data = JSON.parse(body); } catch (e) {}
  const details = data && (data.error || Object.values(data.errors || {}).flat().join(" "));
  return details || `L'action n'a pas pu être effectuée (erreur ${status}).`;
}

/** POST without a body, then reload the page; show the error if it fails. */
async function postAndReload(url) {
  try {
    const res = await fetch(url, { method: "POST", headers: { "X-CSRFToken": getCsrfToken() } });
    if (res.ok) window.location.reload();
    else showRequestError(errorMessage(await res.text(), res.status));
  } catch (e) {
    showRequestError(NETWORK_ERROR);
  }
}

document.addEventListener("htmx:responseError", (e) => {
  showRequestError(errorMessage(e.detail.xhr.responseText, e.detail.xhr.status));
});

document.addEventListener("htmx:sendError", () => showRequestError(NETWORK_ERROR));

document.addEventListener("htmx:configRequest", (e) => {
  if (e.detail.verb === "get") return;
  e.detail.headers["X-CSRFToken"] = getCsrfToken();
  // Après une reconnexion dans un autre onglet, le jeton écrit dans la page n'est plus valable.
  // `in` ne marche pas ici : htmx donne un proxy de FormData.
  if (e.detail.parameters.csrfmiddlewaretoken) e.detail.parameters.csrfmiddlewaretoken = getCsrfToken();
});

// Page d'un article : après un envoi, un avis saisi ou un relecteur ajouté, le bandeau
// « à faire » se recharge. Les relances et les notes ne le changent pas.
document.addEventListener("htmx:afterRequest", (e) => {
  const { successful, requestConfig } = e.detail;
  if (!successful || requestConfig.verb === "get" || !document.getElementById("article-band")) return;
  if (/\/reviews\/(?!.*reminder)/.test(requestConfig.path)) {
    document.body.dispatchEvent(new CustomEvent("article-changed"));
  }
});

/**
 * Relie chaque message d'erreur (.form-msg.err) au champ qui le contient, pour
 * les lecteurs d'écran : aria-invalid et aria-describedby sur le champ. Vaut
 * pour les erreurs rendues par le serveur et pour celles ajoutées par Alpine.
 */
const FieldErrors = {
  selector: ":is(.field, fieldset) .form-msg.err",
  count: 0,

  target(message) {
    const group = message.closest(".field, fieldset");
    if (group.matches("fieldset")) return group;
    return group.querySelector("input:not([type=hidden]), select, textarea");
  },

  link(message) {
    const target = this.target(message);
    if (!target) return;
    if (!message.id) message.id = `field-error-${++this.count}`;
    message.setAttribute("role", "alert");
    const ids = (target.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
    if (!ids.includes(message.id)) target.setAttribute("aria-describedby", [...ids, message.id].join(" "));
    if (!target.matches("fieldset")) target.setAttribute("aria-invalid", "true");
  },

  unlink(id) {
    const target = document.querySelector(`[aria-describedby~="${id}"]`);
    if (!target) return;
    const ids = target.getAttribute("aria-describedby").split(/\s+/).filter((other) => other && other !== id);
    if (ids.length) target.setAttribute("aria-describedby", ids.join(" "));
    else target.removeAttribute("aria-describedby");
    target.removeAttribute("aria-invalid");
  },

  matching(node, selector) {
    if (node.nodeType !== Node.ELEMENT_NODE) return [];
    return [...(node.matches(selector) ? [node] : []), ...node.querySelectorAll(selector)];
  },

  start() {
    const messages = [...document.querySelectorAll(this.selector)];
    messages.forEach((message) => this.link(message));
    // Après un envoi refusé, le curseur va au premier champ à corriger.
    const first = messages.length && this.target(messages[0]);
    if (first) (first.matches("fieldset") ? first.querySelector("input") : first)?.focus();

    new MutationObserver((records) => {
      for (const { addedNodes, removedNodes } of records) {
        removedNodes.forEach((node) => this.matching(node, ".form-msg.err[id]").forEach((message) => {
          if (!message.isConnected) this.unlink(message.id);
        }));
        addedNodes.forEach((node) => this.matching(node, this.selector).forEach((message) => this.link(message)));
      }
    }).observe(document.body, { childList: true, subtree: true });
  },
};

document.addEventListener("DOMContentLoaded", () => FieldErrors.start());

document.addEventListener("alpine:init", () => {

  Alpine.store("nav", {
    open: false,
    toggle() { this.open = !this.open; },
    close() { if (this.open) this.open = false; },
  });

  Alpine.data("inlineEdit", (value, patchUrl, fieldName, inputType = "text", options = [], requireConfirm = false) => ({
    editing: false,
    confirming: false,
    draft: value,
    type: inputType,
    saving: false,
    justSaved: false,
    error: null,
    notice: "",

    get displayDraft() {
      if (options.length) {
        const match = options.find(o => String(o[0]) === String(this.draft));
        return match ? match[1] : this.draft;
      }
      if (this.type === "date" && this.draft) {
        const date = new Date(`${this.draft}T12:00`);
        const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
        return date.toLocaleDateString("fr-FR", { day: "numeric", month: "short", year });
      }
      return this.draft;
    },

    startEdit() {
      this.editing = true;
      this.$nextTick(() => {
        const ref =
          this.type === "textarea" ? this.$refs.inputTextarea :
          this.type === "select"   ? this.$refs.inputSelect   :
                                     this.$refs.inputText;
        if (ref) { ref.focus(); if (ref.select) ref.select(); }
      });
    },

    cancel() {
      this.draft = value;
      this.editing = false;
      this.confirming = false;
      this.error = null;
    },

    async commit() {
      if (this.draft === value) { this.editing = false; return; }
      if (requireConfirm && !this.confirming) {
        this.confirming = true;
        return;
      }
      await this._save();
    },

    async confirmAndSave() {
      await this._save();
    },

    async _save() {
      this.saving = true;
      this.error = null;
      this.notice = "";
      try {
        const res = await fetch(patchUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
          body: JSON.stringify({ field: fieldName, value: this.draft }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          this.error = data.error || "Erreur lors de l'enregistrement.";
          this.confirming = false;
        } else if (data.notice) {
          // Rien n'est encore changé : le serveur attend une confirmation.
          this.cancel();
          this.notice = data.notice;
        } else {
          value = this.draft;
          this.justSaved = true;
          this.confirming = false;
          this.editing = false;
          setTimeout(() => { this.justSaved = false; }, 1200);
          this.$dispatch("saved", { label: "Enregistré" });
        }
      } catch (e) {
        this.error = "Erreur lors de l'enregistrement.";
        this.confirming = false;
      } finally {
        this.saving = false;
      }
    },
  }));


  Alpine.data("imageUpload", (currentUrl, uploadUrl, fieldName) => {
    let uploadController = null;
    return {
      preview: currentUrl || null,
      dragOver: false,
      err: null,
      uploading: false,

      onDrop(e) {
        this.dragOver = false;
        const file = e.dataTransfer?.files?.[0];
        if (file) this.handleFile(file);
      },

      async handleFile(file) {
        if (!file) return;
        this.err = null;
        if (!/^image\//.test(file.type)) { this.err = "Format d'image non supporté."; return; }
        if (file.size > 5 * 1024 * 1024) { this.err = "Fichier trop volumineux (5 Mo max)."; return; }

        if (uploadController) uploadController.abort();
        uploadController = new AbortController();
        this.uploading = true;
        try {
          const formData = new FormData();
          formData.append(fieldName, file);
          const res = await fetch(uploadUrl, {
            method: "POST",
            headers: { "X-CSRFToken": getCsrfToken() },
            body: formData,
            signal: uploadController.signal,
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) { this.err = data.error || "Erreur lors de l'envoi."; return; }
          this.preview = data.url;
          this.$dispatch("saved", { label: "Image enregistrée" });
        } catch (e) {
          if (e.name !== "AbortError") this.err = "Erreur lors de l'envoi.";
        } finally {
          this.uploading = false;
        }
      },

      async remove() {
        this.uploading = true;
        this.err = null;
        try {
          const res = await fetch(uploadUrl, {
            method: "PATCH",
            headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
            body: JSON.stringify({ [fieldName]: null }),
          });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          this.preview = null;
          this.$dispatch("saved", { label: "Image retirée" });
        } catch (e) {
          this.err = "Erreur lors de la suppression.";
        } finally {
          this.uploading = false;
        }
      },
    };
  });


  Alpine.data("confirmDelete", (deleteUrl, requireTyping = null) => ({
    open: false,
    typed: "",
    deleting: false,
    error: null,

    get isDisabled() {
      return requireTyping ? this.typed.trim() !== requireTyping : false;
    },

    openModal() { this.typed = ""; this.error = null; this.open = true; },
    close() { this.open = false; },

    async confirm() {
      if (this.isDisabled) return;
      this.deleting = true;
      this.error = null;
      try {
        // Server must return JSON { "redirect_url": "/path/" } on success.
        const res = await fetch(deleteUrl, {
          method: "DELETE",
          headers: { "X-CSRFToken": getCsrfToken() },
        });
        if (!res.ok) {
          this.error = errorMessage(await res.text(), res.status);
          this.deleting = false;
          return;
        }
        const data = await res.json();
        this.$dispatch("saved", { label: "Supprimé" });
        if (data.redirect_url) window.location.href = data.redirect_url;
      } catch (e) {
        this.error = NETWORK_ERROR;
        this.deleting = false;
      }
    },
  }));


  Alpine.data("editModal", (editUrl) => ({
    open: false,
    errors: {},
    saving: false,

    changed: false,

    init() {
      // Un lien de l'accueil peut ouvrir la fenêtre d'emblée.
      if (location.hash === "#modifier") {
        history.replaceState(null, "", location.pathname + location.search);
        this.openModal();
      }
      window.addEventListener("saved", () => { this.changed = true; });
    },

    // focusId : champ à présenter d'emblée, par exemple une date cliquée dans la page.
    openModal(focusId = null) {
      // Un champ modifié directement dans la page : le formulaire doit repartir des valeurs à jour.
      if (this.changed) {
        location.hash = "modifier";
        location.reload();
        return;
      }
      this.errors = {};
      this.open = true;
      if (focusId) setTimeout(() => document.getElementById(focusId)?.focus(), 60);
    },
    close() { this.open = false; this.errors = {}; },

    fieldErrors(name) { return this.errors[name] || []; },

    async submit(form) {
      this.saving = true;
      this.errors = {};
      try {
        const body = new FormData(form);
        body.set("csrfmiddlewaretoken", getCsrfToken());
        const res = await fetch(editUrl, {
          method: "POST",
          headers: { "X-CSRFToken": getCsrfToken() },
          body,
        });
        let data;
        try {
          data = await res.json();
        } catch {
          this.errors = { __all__: [`Erreur serveur (${res.status}).`] };
          return;
        }
        if (res.ok) {
          window.location.href = data.redirect_url;
        } else {
          this.errors = data.errors || { __all__: [data.error || `Erreur (${res.status}).`] };
          // Le message peut être plus bas que la partie visible du formulaire.
          setTimeout(() => form.querySelector(".form-msg.err")?.scrollIntoView({ block: "center" }));
        }
      } catch (e) {
        this.errors = { __all__: ["Erreur réseau."] };
      } finally {
        this.saving = false;
      }
    },
  }));


  Alpine.data("transitionConfirm", (transitionUrl, transitionName) => ({
    open: false,
    note: "",
    submitting: false,
    error: null,

    show() { this.open = true; this.note = ""; this.error = null; },
    cancel() { this.open = false; },

    async confirm() {
      this.submitting = true;
      this.error = null;
      try {
        const body = new URLSearchParams({ transition: transitionName, note: this.note });
        const res = await fetch(transitionUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-CSRFToken": getCsrfToken(),
          },
          body,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          this.error = data.error || "Une erreur est survenue.";
          this.submitting = false;
          return;
        }
        window.location.href = data.redirect_url;
      } catch {
        this.error = "Erreur réseau.";
        this.submitting = false;
      }
    },
  }));


  Alpine.data("prefs", () => ({
    theme:    "chaleureuse",
    contrast: "normal",
    zoom:     "normal",
    open:     false,

    init() {
      const html = document.documentElement;
      this.theme    = html.getAttribute("data-theme")    || "chaleureuse";
      this.contrast = html.getAttribute("data-contrast") || "normal";
      this.zoom     = html.getAttribute("data-zoom")     || "normal";
    },

    openFromMenu() {
      this.open = true;
      this.$nextTick(() => this.$refs.close.focus());
    },

    applyPref(key, value) {
      this[key] = value;
      document.documentElement.setAttribute("data-" + key, value);
      try {
        const saved = JSON.parse(localStorage.getItem("edito-prefs") || "{}");
        saved[key] = value;
        localStorage.setItem("edito-prefs", JSON.stringify(saved));
      } catch (e) {}
    },
  }));



  Alpine.data("fileInput", () => ({
    fileName: null,
    isDragging: false,

    onFileChange(e) {
      const file = e.target.files[0] || null;
      this.fileName = file ? file.name : null;
    },

    onDrop(e) {
      this.isDragging = false;
      const file = e.dataTransfer.files[0] || null;
      if (file) {
        this.fileName = file.name;
        const input = this.$refs.fileInput;
        const dt = new DataTransfer();
        dt.items.add(file);
        input.files = dt.files;
      }
    },

    clear(e) {
      e.stopPropagation();
      this.fileName = null;
      this.$refs.fileInput.value = "";
      this.$refs.fileInput.focus();
    },
  }));

  let autocompleteCount = 0;

  Alpine.data("contactAutocomplete", ({ searchUrl, initialName = "", initialId = "" } = {}) => {
    let debounceTimer = null;
    const listId = `contact-list-${++autocompleteCount}`;
    return {
      listId,
      active: -1,
      status: "",
      query: initialName,
      selectedId: String(initialId),
      selectedName: initialName,
      results: [],
      open: false,
      loading: false,

      init() {
        this.$watch("query", (val) => {
          if (this.selectedId && val === this.selectedName) return;
          this.selectedId = "";
          this.selectedName = "";
          clearTimeout(debounceTimer);
          debounceTimer = setTimeout(() => this._search(val), 200);
        });
      },

      async _search(q) {
        if (!q.trim()) { this.results = []; this.open = false; this.status = ""; return; }
        this.loading = true;
        try {
          const url = new URL(searchUrl, window.location.origin);
          url.searchParams.set("q", q);
          const res = await fetch(url);
          const data = await res.json();
          this.results = data.results || [];
          this.open = this.results.length > 0;
          this.active = -1;
          const count = this.results.length;
          this.status = count ? `${count} contact${count > 1 ? "s" : ""} trouvé${count > 1 ? "s" : ""}` : "Aucun contact trouvé";
        } catch (_) {
          this.results = [];
          this.open = false;
          this.status = "";
        } finally {
          this.loading = false;
        }
      },

      select(item) {
        this.selectedId = String(item.id);
        this.selectedName = item.name;
        this.query = item.name;
        this.open = false;
        this.results = [];
        this.active = -1;
        this.status = `${item.name} choisi`;
      },

      optionId(index) { return `${listId}-${index}`; },

      move(step) {
        if (!this.results.length) return;
        if (!this.open) { this.open = true; this.active = -1; }
        const count = this.results.length;
        this.active = this.active < 0 ? (step > 0 ? 0 : count - 1) : (this.active + step + count) % count;
        this.$nextTick(() => document.getElementById(this.optionId(this.active))?.scrollIntoView({ block: "nearest" }));
      },

      /** Entrée choisit la proposition active ; sinon elle garde son effet habituel. */
      onEnter(e) {
        if (!this.open || this.active < 0) return;
        e.preventDefault();
        this.select(this.results[this.active]);
      },

      /** Échap ferme d'abord la liste, et seulement ensuite la fenêtre qui la contient. */
      onEscape(e) {
        if (!this.open) return;
        e.stopPropagation();
        this.open = false;
      },

      onBlur() {
        setTimeout(() => { this.open = false; }, 150);
      },
    };
  });


  Alpine.data("calendarView", (todayStr) => {
    const events = JSON.parse(document.getElementById("calendar-events").textContent);
    const [todayYear, todayMonth0, todayDay] = todayStr.split("-").map(Number);
    const todayMonth = todayMonth0 - 1; // 0-based

    const todayAbs = todayYear * 12 + todayMonth;
    const minAbs = todayAbs - 6;
    const maxAbs = todayAbs + 12;
    const MAX_VISIBLE = 3;

    const eventsByDate = new Map();
    for (const evt of events) {
      if (!eventsByDate.has(evt.date)) eventsByDate.set(evt.date, []);
      eventsByDate.get(evt.date).push(evt);
    }

    function isoDate(d) {
      return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    }

    return {
      year: todayYear,
      month: todayMonth,
      expandedDate: null,

      get isCurrentMonth() { return this.year === todayYear && this.month === todayMonth; },
      get canPrev() { return this.year * 12 + this.month > minAbs; },
      get canNext() { return this.year * 12 + this.month < maxAbs; },

      get monthLabel() {
        return new Date(this.year, this.month, 1)
          .toLocaleDateString("fr-FR", { month: "long", year: "numeric" });
      },

      prevMonth() {
        if (!this.canPrev) return;
        if (this.month === 0) { this.month = 11; this.year--; } else { this.month--; }
        this.expandedDate = null;
      },

      nextMonth() {
        if (!this.canNext) return;
        if (this.month === 11) { this.month = 0; this.year++; } else { this.month++; }
        this.expandedDate = null;
      },

      goToday() { this.year = todayYear; this.month = todayMonth; this.expandedDate = null; },

      toggleExpand(dateStr) {
        this.expandedDate = this.expandedDate === dateStr ? null : dateStr;
      },

      dayLabel(dateStr) {
        const [year, month, day] = dateStr.split("-").map(Number);
        return new Date(year, month - 1, day).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" });
      },

      overflowCount(cell) { return cell.events.length - MAX_VISIBLE; },

      get cells() {
        const year = this.year;
        const month = this.month;
        const daysInMonth = new Date(year, month + 1, 0).getDate();
        const startDow = (new Date(year, month, 1).getDay() + 6) % 7; // Mon=0…Sun=6

        const cells = [];

        for (let i = startDow; i > 0; i--) {
          const d = new Date(year, month, 1 - i);
          cells.push({ day: d.getDate(), inMonth: false, isToday: false, dateStr: isoDate(d), events: [] });
        }

        for (let d = 1; d <= daysInMonth; d++) {
          const dateStr = isoDate(new Date(year, month, d));
          const isToday = (year === todayYear && month === todayMonth && d === todayDay);
          cells.push({ day: d, inMonth: true, isToday, dateStr, events: eventsByDate.get(dateStr) ?? [] });
        }

        const trailing = (7 - cells.length % 7) % 7;
        for (let d = 1; d <= trailing; d++) {
          const dt = new Date(year, month + 1, d);
          cells.push({ day: dt.getDate(), inMonth: false, isToday: false, dateStr: isoDate(dt), events: [] });
        }

        return cells;
      },
    };
  });


  Alpine.data("reportModal", (baseUrl) => ({
    open: false,
    includeNotes: true,
    includeReviewsDetail: true,
    includeArticlesDetail: true,
    includeDocuments: true,
    openModal() { this.open = true; },
    close() { this.open = false; },
    generate() {
      const p = new URLSearchParams({
        include_notes:           this.includeNotes           ? "1" : "0",
        include_reviews_detail:  this.includeReviewsDetail   ? "1" : "0",
        include_articles_detail: this.includeArticlesDetail  ? "1" : "0",
        include_documents:       this.includeDocuments       ? "1" : "0",
      });
      window.location.href = `${baseUrl}?${p}`;
    },
  }));

  // Menu de la barre du haut : Échap le referme et rend le focus à son bouton.
  Alpine.data("dropdown", () => ({
    open: false,
    close(button) {
      if (!this.open) return;
      this.open = false;
      button?.focus();
    },
  }));

  Alpine.data("kebabMenu", () => ({
    open: false,
    x: 0,
    y: 0,

    init() {
      window.addEventListener("kebab-close-all", (e) => {
        if (e.detail !== this) this.open = false;
      });
    },

    toggle(btn) {
      if (this.open) { this.open = false; return; }
      const rect = btn.getBoundingClientRect();
      this.x = window.innerWidth - rect.right;
      this.y = rect.bottom + 4;
      window.dispatchEvent(new CustomEvent("kebab-close-all", { detail: this }));
      this.open = true;
    },

    close() { this.open = false; },
  }));

  Alpine.data("errorBanner", () => ({
    message: null,

    init() {
      try {
        const pending = sessionStorage.getItem(PENDING_ERROR_KEY);
        sessionStorage.removeItem(PENDING_ERROR_KEY);
        if (pending) this.message = pending;
      } catch (e) {}
    },

    show(message) { this.message = message; },
    hide() { this.message = null; },
  }));

  // Message affiché au chargement de la page. Une erreur ou un avertissement reste jusqu'à ce qu'on le ferme.
  Alpine.data("flashMessage", (sticky) => ({
    visible: true,

    init() {
      if (!sticky) setTimeout(() => { this.visible = false; }, 6000);
    },
  }));

  Alpine.data("savedBanner", () => {
    let timer = null;
    return {
      visible: false,
      message: "Enregistré",

      show(label) {
        this.message = label || "Enregistré";
        this.visible = true;
        clearTimeout(timer);
        timer = setTimeout(() => { this.visible = false; }, 2000);
      },

      hide() {
        clearTimeout(timer);
        this.visible = false;
      },
    };
  });

});

// Idem pour le choix d'un relecteur, sur la page d'un article.
document.addEventListener("alpine:initialized", () => {
  if (location.hash === "#relecteur") window.dispatchEvent(new CustomEvent("open-reviewer"));
});
