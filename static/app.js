"use strict";

// ---------- Utilitaires ----------
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/** Crée un élément DOM. Le texte passe toujours par textContent (contenu externe non fiable). */
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers = { "Content-Type": "application/json" };
    delete init.json;
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), 3500);
}

function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleDateString("fr-FR", { day: "numeric", month: "short", year: "numeric" });
}
function fmtDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });
}
function daysAgo(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "";
  const n = Math.floor((Date.now() - d) / 86400000);
  return n <= 0 ? "aujourd'hui" : n === 1 ? "hier" : `il y a ${n} jours`;
}
const SOURCE_LABELS = {
  france_travail: "France Travail", adzuna: "Adzuna", hellowork: "HelloWork", freework: "Free-Work",
  service_public: "Choisir le service public", email: "Alerte e-mail",
};

/** Libellé lisible d'une source (« site:Thales » -> « Site carrière · Thales »). */
function sourceLabel(name, origin = "") {
  if (!name) return "";
  if (name.startsWith("site:")) return `Site carrière · ${name.slice(5)}`;
  if (name === "manual") return `Ajout manuel${origin ? ` · ${origin}` : ""}`;
  return SOURCE_LABELS[name] || name;
}

// ---------- Onglets ----------
const loaders = {};
function showTab(name) {
  $$(".tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach(t => t.classList.toggle("active", t.id === `tab-${name}`));
  try { localStorage.setItem("tab", name); } catch (_) {}
  loaders[name]?.();
}
$$(".tabs button").forEach(b => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------- Statut / collecte ----------
let wasCollecting = false;
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    $("#count-new").textContent = s.offers.new || 0;
    $("#count-liked").textContent = s.to_apply || 0;
    $("#count-tracked").textContent = s.tracked || 0;
    $("#count-followups").textContent = s.followups_due ? `🔔 ${s.followups_due}` : "";
    $("#count-followups").classList.toggle("hidden", !s.followups_due);
    const nxt = s.agenda && s.agenda.next;
    $("#next-interview").classList.toggle("hidden", !nxt);
    if (nxt) $("#next-interview").textContent = `📅 ${nxt.offer_company || nxt.title || "Entretien"} · ${fmtDate(nxt.start)} ${fmtTime(nxt.start)}`;
    showClaudeSites(s.claude_sites_pending || []);
    const paused = $("#generation-paused");
    paused.classList.toggle("hidden", !s.generation_paused_until);
    if (s.generation_paused_until) paused.textContent = `⏸ Claude est temporairement indisponible (limite d'usage). La rédaction reprendra automatiquement vers ${new Date(s.generation_paused_until * 1000).toLocaleTimeString("fr-FR", { timeStyle: "short" })}.`;
    const btn = $("#btn-collect");
    btn.disabled = s.collecting;
    btn.textContent = s.collecting ? "Collecte en cours…" : "Collecter maintenant";
    const info = s.last_run
      ? `Dernière collecte : ${fmtDateTime(s.last_run.finished_at || s.last_run.started_at)}${s.last_run.message ? " · " + s.last_run.message : ""}`
      : "Aucune collecte pour l'instant";
    $("#collect-info").textContent = info;
    $("#next-run").textContent = s.next_run ? `Prochaine collecte automatique : ${fmtDateTime(s.next_run)}` : "";
    if (wasCollecting && !s.collecting) {
      toast(`Collecte terminée : ${s.last_run?.message || ""}`);
      if (!deckState.offers.length) loadDeck();
      if ($("#tab-runs").classList.contains("active")) loadRuns();
    }
    wasCollecting = s.collecting;
  } catch (e) { console.error(e); }
}
$("#btn-collect").addEventListener("click", async () => {
  await api("/api/collect", { method: "POST" });
  wasCollecting = true;
  toast("Collecte lancée…");
  refreshStatus();
});
setInterval(refreshStatus, 4000);

// ---------- Swipe ----------
const deckState = { offers: [], busy: false };

async function loadDeck() {
  const data = await api("/api/offers/next?limit=6");
  deckState.offers = data.offers;
  renderDeck();
}

function offerCard(o) {
  const tags = [o.location && `📍 ${o.location}`, o.contract && `📄 ${o.contract}`, o.salary && `💶 ${o.salary}`].filter(Boolean);
  const sources = [sourceLabel(o.source), ...(o.other_sources ? o.other_sources.split(",").map(s => sourceLabel(s)) : [])];
  return h("div", { class: "card", "data-id": o.id },
    h("div", { class: "stamp yes" }, "OUI"),
    h("div", { class: "stamp no" }, "NON"),
    h("div", { class: "card-head" },
      h("div", { class: "source" }, sources.join(" · ")),
      h("h3", {}, o.title),
      h("div", { class: "company" }, o.company || "Entreprise non précisée"),
      h("div", { class: "tags" }, tags.map(t => h("span", { class: "tag" }, t))),
    ),
    h("div", { class: "card-body" }, o.description || "Pas de description disponible. Ouvre l'offre d'origine pour la lire."),
    h("div", { class: "card-foot" },
      h("span", { class: "muted" }, o.published_at ? `Publiée ${daysAgo(o.published_at)}` : ""),
      o.url ? h("a", { href: o.url, target: "_blank", rel: "noopener noreferrer" }, "Voir l'offre d'origine ↗") : "",
    ),
  );
}

function renderDeck() {
  const deck = $("#deck");
  deck.replaceChildren();
  const [top, next] = deckState.offers;
  $("#deck-empty").classList.toggle("hidden", !!top);
  $("#deck").classList.toggle("hidden", !top);
  $$(".controls .no, .controls .yes").forEach(b => (b.disabled = !top));
  if (next) {
    const c = offerCard(next);
    c.classList.add("behind");
    deck.append(c);
  }
  if (top) {
    const c = offerCard(top);
    deck.append(c);
    enableDrag(c);
  }
}

function enableDrag(card) {
  let startX = 0, startY = 0, dx = 0, dragging = false, pointerId = null;
  const stampYes = $(".stamp.yes", card), stampNo = $(".stamp.no", card);
  card.addEventListener("pointerdown", e => {
    if (e.target.closest("a") || e.button !== 0) return;
    startX = e.clientX; startY = e.clientY; dx = 0; pointerId = e.pointerId; dragging = false;
  });
  card.addEventListener("pointermove", e => {
    if (pointerId !== e.pointerId) return;
    const mx = e.clientX - startX, my = e.clientY - startY;
    if (!dragging) {
      if (Math.abs(mx) < 8 || Math.abs(mx) < Math.abs(my)) return; // laisse défiler verticalement
      dragging = true;
      card.setPointerCapture(e.pointerId);
      card.classList.add("dragging");
    }
    dx = mx;
    card.style.transform = `translateX(${dx}px) rotate(${dx / 18}deg)`;
    stampYes.style.opacity = Math.max(0, Math.min(1, dx / 120));
    stampNo.style.opacity = Math.max(0, Math.min(1, -dx / 120));
  });
  const end = () => {
    if (pointerId === null) return;
    pointerId = null;
    if (!dragging) return;
    card.classList.remove("dragging");
    if (Math.abs(dx) > 120) decide(dx > 0 ? "right" : "left");
    else { card.style.transform = ""; stampYes.style.opacity = 0; stampNo.style.opacity = 0; }
  };
  card.addEventListener("pointerup", end);
  card.addEventListener("pointercancel", end);
}

async function decide(direction) {
  const offer = deckState.offers[0];
  if (!offer || deckState.busy) return;
  deckState.busy = true;
  const card = $(`.card[data-id="${offer.id}"]:not(.behind)`);
  if (card) {
    card.style.transform = `translateX(${direction === "right" ? 700 : -700}px) rotate(${direction === "right" ? 25 : -25}deg)`;
    card.style.opacity = 0;
    $(`.stamp.${direction === "right" ? "yes" : "no"}`, card).style.opacity = 1;
  }
  try {
    await api(`/api/offers/${offer.id}/swipe`, { method: "POST", json: { direction } });
    if (direction === "right") toast("Retenue ! Claude prépare ton CV et ta lettre adaptés.");
    deckState.offers.shift();
    await new Promise(r => setTimeout(r, 200));
    if (deckState.offers.length < 3) await loadDeck(); else renderDeck();
    refreshStatus();
  } catch (e) {
    toast(`Erreur : ${e.message}`);
    renderDeck();
  } finally {
    deckState.busy = false;
  }
}

async function undo() {
  try {
    await api("/api/offers/undo", { method: "POST" });
    toast("Dernier choix annulé");
    await loadDeck();
    refreshStatus();
  } catch (e) { toast(e.message); }
}

$("#btn-yes").addEventListener("click", () => decide("right"));
$("#btn-no").addEventListener("click", () => decide("left"));
$("#btn-undo").addEventListener("click", undo);
document.addEventListener("keydown", e => {
  if (!$("#tab-swipe").classList.contains("active") || e.target.closest("input, textarea")) return;
  if (e.key === "ArrowRight") decide("right");
  else if (e.key === "ArrowLeft") decide("left");
  else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); undo(); }
});
loaders.swipe = loadDeck;

// ---------- Retenues ----------
const STATUS_LABELS = { pending: "En attente", running: "Claude rédige…", ready: "Prêt", error: "Erreur", none: "Non généré" };
const FILE_LABELS = { cv: "CV .docx", letter: "Lettre .docx", cv_pdf: "CV .pdf", letter_pdf: "Lettre .pdf" };
const STAGE_LABELS = {
  to_apply: "À envoyer", sent: "Envoyée", followed_up: "Relancée", interview: "Entretien", offer: "Offre reçue",
  accepted: "Acceptée", rejected: "Refusée", withdrawn: "Abandonnée", no_response: "Sans réponse",
};
const CHANNEL_LABELS = { site: "Site de l'offre", email: "E-mail", linkedin: "LinkedIn", other: "Autre" };
const KIND_LABELS = { phone: "Téléphone", visio: "Visio", onsite: "Sur site", test: "Test technique" };
const OUTCOME_LABELS = { "": "À compléter", waiting: "En attente", positive: "Positif", negative: "Négatif" };
const todayIso = () => new Date().toISOString().slice(0, 10);
const fmtTime = iso => iso ? iso.slice(11, 16).replace(":", " h ") : "";
let likedTimer;
const likedState = { items: [], selected: new Set(), trash: false };

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast("Texte copié"); }
  catch (_) { toast("Copie impossible dans ce navigateur"); }
}

async function loadLiked() {
  const filter = $("#liked-filter").value;
  const trash = filter === "trash";
  if (trash !== likedState.trash) likedState.selected.clear();
  likedState.trash = trash;
  likedState.items = await api(`/api/applications${trash ? "?trash=true" : ""}`);
  renderLiked();
  clearTimeout(likedTimer);
  if (!trash && likedState.items.some(it => ["pending", "running"].includes(it.status)) && $("#tab-liked").classList.contains("active")) {
    likedTimer = setTimeout(loadLiked, 5000);
  }
}

/** Offres affichées après recherche, filtre et tri. */
function visibleLiked() {
  const q = $("#liked-search").value.trim().toLowerCase();
  const filter = $("#liked-filter").value;
  const sort = $("#liked-sort").value;
  let items = likedState.items.filter(it => !q || `${it.title} ${it.company}`.toLowerCase().includes(q));
  if (filter === "ready") items = items.filter(it => it.status === "ready");
  if (filter === "none") items = items.filter(it => it.status === "none");
  if (filter === "waiting") items = items.filter(it => ["pending", "running"].includes(it.status));
  if (filter === "error") items = items.filter(it => it.status === "error");
  const key = { swiped: it => it.swiped_at || "", published: it => it.published_at || "", company: it => (it.company || "").toLowerCase() }[sort];
  return items.sort((a, b) => sort === "company" ? key(a).localeCompare(key(b)) : key(b).localeCompare(key(a)));
}

function renderLiked() {
  const { trash } = likedState;
  const items = visibleLiked();
  // ne garder sélectionnées que les offres visibles
  const visible = new Set(items.map(it => it.id));
  [...likedState.selected].forEach(id => { if (!visible.has(id)) likedState.selected.delete(id); });

  const errors = likedState.items.filter(it => it.status === "error").length;
  $("#btn-retry-errors").classList.toggle("hidden", trash || !errors);
  $("#btn-retry-errors").textContent = `↻ Relancer les erreurs (${errors})`;
  const n = likedState.selected.size;
  $("#liked-count").textContent = `${items.length} offre(s)${n ? ` · ${n} sélectionnée(s)` : ""}`;
  $("#liked-select-all").checked = items.length > 0 && n === items.length;
  $("#btn-remove-selected").classList.toggle("hidden", trash || !n);
  $("#btn-generate-selected").classList.toggle("hidden", trash || !n);
  $("#btn-restore-selected").classList.toggle("hidden", !trash || !n);
  $("#btn-purge-selected").classList.toggle("hidden", !trash || !n);

  const list = $("#liked-list");
  if (!items.length) {
    list.replaceChildren(h("p", { class: "muted" }, trash ? "La corbeille est vide."
      : likedState.items.length ? "Aucune offre ne correspond à ta recherche." : "Aucune offre à envoyer. Swipe à droite dans « Découvrir » !"));
    return;
  }
  list.replaceChildren(...items.map(it => h("div", {
    class: `row clickable${likedState.selected.has(it.id) ? " selected" : ""}`,
    title: trash ? "" : "Voir l'offre, le CV et la lettre",
    onclick: e => { if (!trash && !e.target.closest("a, button, input, label")) openDetail(it.id); },
  },
    h("div", { class: "row-head" },
      h("label", { class: "row-select", title: "Sélectionner" },
        h("input", { type: "checkbox", checked: likedState.selected.has(it.id), onchange: e => {
          e.target.checked ? likedState.selected.add(it.id) : likedState.selected.delete(it.id);
          renderLiked();
        } })),
      h("div", { class: "grow" },
        h("div", { class: "row-title" }, it.title),
        h("div", { class: "muted small" }, [it.company, it.location, it.contract, it.salary].filter(Boolean).join(" · ")),
      ),
      trash ? null : h("span", { class: `badge ${it.status}` }, STATUS_LABELS[it.status] || it.status),
    ),
    !trash && it.error ? h("div", { class: "err" }, it.error) : null,
    h("div", { class: "row-actions" },
      trash ? [
        h("button", { class: "btn ghost", onclick: () => bulk("restore", [it.id]) }, "↩ Restaurer"),
        h("button", { class: "btn ghost danger", onclick: () => bulk("purge", [it.id]) }, "Supprimer définitivement"),
      ] : [
        it.status === "ready" ? h("button", { class: "btn primary", onclick: () => openDetail(it.id, "tracking") }, "✉ Marquer comme envoyée") : null,
        ...it.files.map(k => h("a", { class: "btn", href: `/api/applications/${it.id}/file/${k}` }, `⬇ ${FILE_LABELS[k] || k}`)),
        it.url ? h("a", { class: "btn ghost", href: it.url, target: "_blank", rel: "noopener noreferrer" }, "Offre ↗") : null,
        genButton(it.id, it.status, loadLiked),
        h("button", { class: "btn ghost danger", onclick: () => bulk("remove", [it.id]) }, "Retirer"),
      ],
    ),
  )));
}

/** Bouton de rédaction par Claude selon l'état : Générer, Régénérer ou Annuler (en attente). */
function genButton(id, status, after) {
  const call = (path, msg) => async () => {
    try { await api(path, { method: "POST" }); toast(msg); } catch (e) { toast(e.message); }
    after();
    refreshStatus();
  };
  if (status === "none") return h("button", { class: "btn primary", onclick: call(`/api/applications/${id}/regenerate`, "Claude va rédiger le CV et la lettre") }, "✨ Générer CV et lettre");
  if (status === "pending") return h("button", { class: "btn ghost", onclick: call(`/api/applications/${id}/cancel-generation`, "Rédaction annulée") }, "Annuler la rédaction");
  if (["ready", "error"].includes(status)) return h("button", { class: "btn ghost", onclick: call(`/api/applications/${id}/regenerate`, "Nouvelle rédaction demandée") }, "↻ Régénérer");
  return null;
}

/** Retirer / restaurer / supprimer définitivement une ou plusieurs offres. */
async function bulk(action, ids) {
  if (!ids.length) return;
  if (action === "purge" && !confirm(`Supprimer définitivement ${ids.length} offre(s) ? Leurs CV et lettres générés seront effacés. Cette action est irréversible.`)) return;
  await api(`/api/applications/${action}`, { method: "POST", json: { ids } });
  ids.forEach(id => likedState.selected.delete(id));
  if (action === "remove") {
    toastAction(`${ids.length} offre(s) retirée(s)`, "Annuler", async () => {
      await api("/api/applications/restore", { method: "POST", json: { ids } });
      loadLiked();
      refreshStatus();
    });
  } else {
    toast(action === "restore" ? "Offre(s) restaurée(s)" : "Offre(s) supprimée(s) définitivement");
  }
  loadLiked();
  refreshStatus();
}

/** Message temporaire avec un bouton (ex. « Annuler »). */
function toastAction(msg, label, onClick) {
  const t = $("#toast");
  t.replaceChildren(msg, " ", h("button", { class: "toast-btn", onclick: () => { t.classList.add("hidden"); onClick(); } }, label));
  t.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), 7000);
}

$("#liked-search").addEventListener("input", renderLiked);
$("#liked-sort").addEventListener("change", renderLiked);
$("#liked-filter").addEventListener("change", loadLiked);
$("#liked-select-all").addEventListener("change", e => {
  likedState.selected.clear();
  if (e.target.checked) visibleLiked().forEach(it => likedState.selected.add(it.id));
  renderLiked();
});
$("#btn-remove-selected").addEventListener("click", () => bulk("remove", [...likedState.selected]));
$("#btn-generate-selected").addEventListener("click", async () => {
  const ids = [...likedState.selected];
  try {
    const r = await api("/api/applications/generate", { method: "POST", json: { ids } });
    toast(r.queued ? `${r.queued} rédaction(s) lancée(s)` : "Déjà en cours pour ces offres");
  } catch (e) { toast(e.message); }
  likedState.selected.clear();
  loadLiked();
  refreshStatus();
});
$("#btn-restore-selected").addEventListener("click", () => bulk("restore", [...likedState.selected]));
$("#btn-purge-selected").addEventListener("click", () => bulk("purge", [...likedState.selected]));
$("#btn-retry-errors").addEventListener("click", async () => {
  const r = await api("/api/applications/retry-errors", { method: "POST" });
  toast(`${r.retried} génération(s) relancée(s)`);
  loadLiked();
});
loaders.liked = loadLiked;

// ---------- Fiche détaillée d'une offre ----------
const detailState = { id: null, data: null, pane: "cv", timer: null, followup: null };

async function openDetail(id, pane) {
  if (detailState.id !== id) detailState.followup = null;
  detailState.id = id;
  if (pane) detailState.pane = pane;
  try {
    detailState.data = await api(`/api/applications/${id}`);
  } catch (e) { toast(e.message); return; }
  renderDetail();
  $("#detail").classList.remove("hidden");
  document.body.style.overflow = "hidden";
}

function closeDetail() {
  $("#detail").classList.add("hidden");
  document.body.style.overflow = "";
  clearTimeout(detailState.timer);
  detailState.id = null;
  refreshActiveTab();
  refreshStatus();
}

function refreshActiveTab() {
  const active = $(".tabs button.active")?.dataset.tab;
  if (["liked", "tracking", "agenda"].includes(active)) loaders[active]();
}

function renderDetail() {
  const { offer: o, application: a, documents: docs, tracking: t } = detailState.data;
  const status = a ? a.status : "none";
  const stage = t.stage || "to_apply";
  $("#detail-source").textContent = [sourceLabel(o.source, o.origin), o.published_at && `publiée ${daysAgo(o.published_at)}`].filter(Boolean).join(" · ");
  $("#detail-title").textContent = o.title;
  $("#detail-company").textContent = o.company || "Entreprise non précisée";
  $("#detail-tags").replaceChildren(...[o.location && `📍 ${o.location}`, o.contract && `📄 ${o.contract}`, o.salary && `💶 ${o.salary}`]
    .filter(Boolean).map(x => h("span", { class: "tag" }, x)));

  const files = a ? a.files : [];
  $("#detail-actions").replaceChildren(
    h("span", { class: `badge stage-${stage}` }, STAGE_LABELS[stage]),
    h("span", { class: `badge ${status}` }, `Documents : ${STATUS_LABELS[status] || status}`),
    stage === "to_apply" && o.status === "liked"
      ? h("button", { class: "btn primary", onclick: () => { detailState.pane = "tracking"; renderDetail(); } }, "✉ Marquer comme envoyée") : "",
    ...files.map(k => h("a", { class: "btn", href: `/api/applications/${o.id}/file/${k}` }, `⬇ ${FILE_LABELS[k] || k}`)),
    o.url ? h("a", { class: "btn ghost", href: o.url, target: "_blank", rel: "noopener noreferrer" }, "Offre d'origine ↗") : "",
    o.source === "manual" ? h("button", { class: "btn ghost", onclick: () => openManual("edit", o) }, "✎ Modifier l'offre") : "",
    o.status === "liked" ? genButton(o.id, status, () => openDetail(o.id)) || "" : "",
    stage === "to_apply" && o.status === "liked"
      ? h("button", { class: "btn ghost danger", onclick: async () => { await bulk("remove", [o.id]); closeDetail(); } }, "Retirer") : "",
  );

  $$("#detail-tabs button").forEach(b => b.classList.toggle("active", b.dataset.pane === detailState.pane));
  const body = $("#detail-body");
  const pane = detailState.pane;
  const waiting = ["pending", "running"].includes(status);

  if (pane === "tracking") {
    body.replaceChildren(trackingPane(o, t));
  } else if (pane === "offer") {
    body.replaceChildren(h("div", { class: "offer-text" }, o.description || "Pas de description. Ouvre l'offre d'origine."));
  } else if (pane === "notes") {
    body.replaceChildren(a && a.notes ? h("div", { class: "notes" }, a.notes)
      : h("p", { class: "muted" }, waiting ? "Claude rédige… les notes arrivent avec les documents." : "Pas de notes."));
    if (a && a.error) body.append(h("div", { class: "err" }, a.error));
  } else {
    const paras = docs[pane];
    if (!paras) {
      body.replaceChildren(h("p", { class: "muted" }, waiting ? "Claude rédige ce document… (1 à 2 minutes)"
        : status === "error" ? "La génération a échoué : voir « Notes de Claude »."
        : status === "none" ? "Pas encore généré. Clique sur « ✨ Générer CV et lettre » quand tu veux que Claude s'en occupe."
        : "Document non disponible."));
      if (status === "none" && o.status === "liked") body.append(genButton(o.id, status, () => openDetail(o.id)));
    } else {
      const changed = paras.filter(p => p.changed).length;
      body.replaceChildren(
        h("div", { class: "doc-tools" },
          h("span", { class: "muted small" }, `${changed} paragraphe(s) adapté(s), surlignés ci-dessous. Mise en page complète dans le .docx.`),
          h("button", { class: "btn ghost", onclick: () => copyText(paras.map(x => x.text).join("\n\n")) }, "📋 Copier le texte"),
        ),
        h("div", { class: "doc-view" }, paras.map(x => h("p", { class: x.changed ? "changed" : "" }, x.text))),
      );
    }
  }
  clearTimeout(detailState.timer);
  if (waiting && pane !== "tracking") detailState.timer = setTimeout(() => { if (detailState.id) openDetail(detailState.id); }, 5000);
}

function select(name, options, value) {
  return h("select", { name }, Object.entries(options).map(([k, label]) => h("option", { value: k, selected: k === value }, label)));
}

async function changeStage(offerId, stage, date, note) {
  try {
    await api(`/api/tracking/${offerId}/stage`, { method: "POST", json: { stage, date: date || null, note: note || "" } });
    toast(`Étape : ${STAGE_LABELS[stage]}`);
    openDetail(offerId);
    refreshStatus();
  } catch (e) { toast(e.message); }
}

function trackingPane(o, t) {
  const stage = t.stage || "to_apply";
  const wrap = h("div", { class: "tracking-pane" });

  // 1) Envoi, ou changement d'étape
  if (stage === "to_apply") {
    const date = h("input", { type: "date", value: todayIso() });
    const channel = select("channel", CHANNEL_LABELS, "site");
    wrap.append(h("div", { class: "panel tight" },
      h("h3", {}, "Marquer comme envoyée"),
      h("div", { class: "grid2" }, h("label", {}, "Date d'envoi", date), h("label", {}, "Canal", channel)),
      h("button", { class: "btn primary", onclick: async () => {
        await api(`/api/tracking/${o.id}`, { method: "PUT", json: { channel: channel.value } });
        changeStage(o.id, "sent", date.value);
      } }, "✉ Candidature envoyée"),
    ));
  } else {
    const sel = select("stage", STAGE_LABELS, stage);
    const date = h("input", { type: "date", value: todayIso() });
    const note = h("input", { placeholder: "Précision (facultatif) : ex. refus par e-mail" });
    wrap.append(h("div", { class: "panel tight" },
      h("h3", {}, "Étape"),
      h("div", { class: "grid3" }, h("label", {}, "Nouvelle étape", sel), h("label", {}, "Date", date), h("label", {}, "Précision", note)),
      h("button", { class: "btn primary", onclick: () => changeStage(o.id, sel.value, date.value, note.value) }, "Mettre à jour l'étape"),
    ));
  }

  // 2) Rappels de relance
  if (t.followup_due || t.suggest_no_response || ["sent", "followed_up"].includes(stage)) {
    const box = h("div", { class: `panel tight ${t.followup_due || t.suggest_no_response ? "reminder" : ""}` });
    if (t.suggest_no_response) box.append(h("p", {}, `⏳ Envoyée il y a ${t.days_since_sent} jours, toujours sans réponse.`),
      h("button", { class: "btn", onclick: () => changeStage(o.id, "no_response") }, "Passer en « Sans réponse »"));
    else if (t.followup_due) box.append(h("p", {}, `🔔 Pas de nouvelles depuis un moment : c'est le bon moment pour relancer.`));
    else box.append(h("h3", {}, "Relance"));
    const text = detailState.followup ?? t.followup_text;
    const msg = h("span", { class: "muted small" });
    box.append(h("div", { class: "item-actions" },
      h("button", { class: "btn", onclick: async e => {
        e.target.disabled = true; msg.textContent = "Claude rédige la relance…";
        const r = await api(`/api/tracking/${o.id}/followup`, { method: "POST" });
        e.target.disabled = false;
        if (r.ok) { detailState.followup = r.text; detailState.data.tracking.followup_text = r.text; renderDetail(); }
        else msg.textContent = r.message;
      } }, text ? "↻ Rédiger une autre relance" : "✉ Rédiger une relance avec Claude"),
      stage === "sent" ? h("button", { class: "btn ghost", onclick: () => changeStage(o.id, "followed_up") }, "J'ai relancé") : "",
      msg));
    if (text) box.append(h("div", { class: "notes" }, text), h("button", { class: "btn ghost", onclick: () => copyText(text) }, "📋 Copier"));
    wrap.append(box);
  }

  // 3) Informations de suivi
  const inputs = {
    sent_at: h("input", { type: "date", value: t.sent_at || "" }),
    channel: select("channel", { "": "—", ...CHANNEL_LABELS }, t.channel || ""),
    contact_name: h("input", { value: t.contact_name || "", placeholder: "Nom, fonction" }),
    contact_email: h("input", { type: "email", value: t.contact_email || "" }),
    contact_phone: h("input", { type: "tel", value: t.contact_phone || "" }),
    tracking_notes: h("textarea", { rows: 3, placeholder: "Notes libres" }, t.tracking_notes || ""),
  };
  const saved = h("span", { class: "muted small" });
  wrap.append(h("div", { class: "panel tight" },
    h("h3", {}, "Informations"),
    h("div", { class: "grid2" },
      h("label", {}, "Date d'envoi", inputs.sent_at), h("label", {}, "Canal", inputs.channel),
      h("label", {}, "Contact", inputs.contact_name), h("label", {}, "E-mail du contact", inputs.contact_email),
      h("label", {}, "Téléphone du contact", inputs.contact_phone)),
    h("label", {}, "Notes", inputs.tracking_notes),
    h("div", { class: "item-actions" }, h("button", { class: "btn primary", onclick: async () => {
      const data = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value]));
      detailState.data.tracking = await api(`/api/tracking/${o.id}`, { method: "PUT", json: data });
      saved.textContent = "Enregistré ✓";
      setTimeout(() => (saved.textContent = ""), 2000);
    } }, "Enregistrer"), saved),
  ));

  // 4) Entretiens
  wrap.append(h("div", { class: "panel tight" },
    h("div", { class: "panel-head" }, h("h3", {}, "Entretiens"),
      h("button", { class: "btn", onclick: () => openInterview(null, { offer_id: o.id }) }, "+ Planifier un entretien")),
    t.interviews.length ? h("div", { class: "mini-list" }, t.interviews.map(iv => interviewItem(iv)))
      : h("p", { class: "muted small" }, "Aucun entretien pour l'instant."),
  ));

  // 5) Historique
  const evText = h("input", { placeholder: "Ajouter un événement : ex. appel de la RH" });
  const evDate = h("input", { type: "date", value: todayIso() });
  wrap.append(h("div", { class: "panel tight" },
    h("h3", {}, "Historique"),
    h("div", { class: "event-add" }, evText, evDate, h("button", { class: "btn", onclick: async () => {
      if (!evText.value.trim()) return;
      detailState.data.tracking = await api(`/api/tracking/${o.id}/events`, { method: "POST", json: { text: evText.value, date: evDate.value } });
      renderDetail();
    } }, "Ajouter")),
    t.events.length ? h("ul", { class: "timeline" }, t.events.map(ev => h("li", { class: `ev-${ev.kind}` },
      h("span", { class: "muted small" }, fmtDate(ev.at)), " ", ev.text,
      h("button", { class: "link-btn", title: "Supprimer", onclick: async () => {
        await api(`/api/tracking/events/${ev.id}`, { method: "DELETE" });
        openDetail(o.id);
      } }, "×"))))
      : h("p", { class: "muted small" }, "Rien pour l'instant."),
  ));
  return wrap;
}

$$("#detail-tabs button").forEach(b => b.addEventListener("click", () => { detailState.pane = b.dataset.pane; renderDetail(); }));
$("#detail-close").addEventListener("click", closeDetail);
$("#detail").addEventListener("click", e => { if (e.target.id === "detail") closeDetail(); });

// ---------- Candidatures ----------
const trackingState = { stage: "all" };

async function quickStage(it, stage, msg) {
  try {
    await api(`/api/tracking/${it.id}/stage`, { method: "POST", json: { stage } });
  } catch (e) { toast(e.message); return; }
  loadTracking();
  refreshStatus();
  const previous = it.stage;
  toastAction(msg, "Annuler", async () => {
    try { await api(`/api/tracking/${it.id}/stage`, { method: "POST", json: { stage: previous } }); } catch (e) { toast(e.message); }
    loadTracking();
    refreshStatus();
  });
}

async function loadTracking() {
  const { items, stats } = await api("/api/tracking");
  const st = stats;
  $("#tracking-stats").replaceChildren(
    statCard(st.total, "candidatures envoyées"),
    statCard(st.this_week, "cette semaine", `${st.this_month} ce mois-ci`),
    statCard(`${st.response_rate} %`, "taux de réponse", st.avg_response_days !== null ? `réponse en ${st.avg_response_days} j en moyenne` : ""),
    statCard(`${st.interview_rate} %`, "décrochent un entretien"),
    statCard(st.followups_due, "relances à faire", st.no_response_suggested ? `${st.no_response_suggested} sans réponse ?` : "", st.followups_due ? "warn" : ""),
  );
  const nRejected = st.by_stage.rejected || 0;
  const chips = [["all", "En cours", st.total - nRejected], ["followup", "🔔 À relancer", st.followups_due],
    ...Object.entries(st.by_stage).filter(([k, n]) => n && k !== "rejected").map(([k, n]) => [k, STAGE_LABELS[k], n]),
    ["rejected", "✕ Refusées", nRejected]];
  if (!chips.some(([k]) => k === trackingState.stage)) trackingState.stage = "all";
  $("#tracking-stages").replaceChildren(...chips.map(([k, label, n]) => h("button", {
    class: `chip${trackingState.stage === k ? " active" : ""}`,
    onclick: () => { trackingState.stage = k; loadTracking(); },
  }, `${label} `, h("span", { class: "chip-n" }, n))));

  const shown = items.filter(it => trackingState.stage === "all" ? it.stage !== "rejected"
    : trackingState.stage === "followup" ? it.followup_due || it.suggest_no_response : it.stage === trackingState.stage);
  const list = $("#tracking-list");
  if (!items.length) {
    list.replaceChildren(h("p", { class: "muted" }, "Aucune candidature envoyée pour l'instant. Dans « Retenues », ouvre une offre et clique sur « Marquer comme envoyée »."));
    return;
  }
  if (!shown.length) {
    list.replaceChildren(h("p", { class: "muted" }, trackingState.stage === "rejected" ? "Aucune candidature refusée." : "Aucune candidature ici."));
    return;
  }
  list.replaceChildren(...shown.map(it => h("div", { class: "row clickable", onclick: () => openDetail(it.id, "tracking") },
    h("div", { class: "row-head" },
      h("div", { class: "grow" },
        h("div", { class: "row-title" }, `${it.company || "Entreprise non précisée"} — ${it.title}`),
        h("div", { class: "muted small" }, [
          it.sent_at && `envoyée le ${fmtDate(it.sent_at)}${it.days_since_sent !== null ? ` (il y a ${it.days_since_sent} j)` : ""}`,
          it.channel && CHANNEL_LABELS[it.channel], it.contact_name && `contact : ${it.contact_name}`,
        ].filter(Boolean).join(" · ")),
        it.next_interview ? h("div", { class: "small" }, `📅 Entretien le ${fmtDate(it.next_interview)} à ${fmtTime(it.next_interview)}`) : null,
      ),
      h("div", { class: "badges" },
        it.followup_due ? h("span", { class: "badge warn" }, "🔔 À relancer") : null,
        it.suggest_no_response ? h("span", { class: "badge warn" }, "⏳ Sans réponse ?") : null,
        h("span", { class: `badge stage-${it.stage}` }, STAGE_LABELS[it.stage] || it.stage),
        it.stage === "rejected"
          ? h("button", { class: "btn tiny", title: "Remettre en « Envoyée »",
              onclick: e => { e.stopPropagation(); quickStage(it, "sent", "Candidature rétablie"); } }, "↩ Rétablir")
          : h("button", { class: "btn tiny reject", title: "J'ai reçu un refus",
              onclick: e => { e.stopPropagation(); quickStage(it, "rejected", "Candidature déplacée dans Refusées"); } }, "✕ Refusé")),
    ),
  )));
}

function statCard(value, label, sub = "", cls = "") {
  return h("div", { class: `stat ${cls}` }, h("div", { class: "stat-v" }, String(value)), h("div", { class: "stat-l" }, label),
    sub ? h("div", { class: "muted small" }, sub) : null);
}
loaders.tracking = loadTracking;

// ---------- Agenda ----------
const MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"];
const agendaState = { month: new Date(new Date().getFullYear(), new Date().getMonth(), 1) };
const isoDay = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

function interviewItem(iv) {
  const past = iv.start < new Date().toISOString().slice(0, 16);
  return h("button", { class: `iv-item${past && !iv.outcome ? " todo" : ""}`, onclick: () => openInterview(iv.id) },
    h("span", { class: "iv-when" }, `${fmtDate(iv.start)} · ${fmtTime(iv.start)}`),
    h("span", { class: "iv-what" }, iv.offer_company ? `${iv.offer_company} — ${iv.offer_title}` : iv.title || "Entretien"),
    h("span", { class: "muted small" }, [KIND_LABELS[iv.kind], past ? OUTCOME_LABELS[iv.outcome || ""] : ""].filter(Boolean).join(" · ")));
}

async function loadAgenda() {
  const m = agendaState.month;
  const first = new Date(m.getFullYear(), m.getMonth(), 1);
  const next = new Date(m.getFullYear(), m.getMonth() + 1, 1);
  const gridStart = new Date(first);
  gridStart.setDate(first.getDate() - ((first.getDay() + 6) % 7));   // lundi
  const gridEnd = new Date(gridStart);
  gridEnd.setDate(gridStart.getDate() + 42);
  const data = await api(`/api/interviews?start=${isoDay(gridStart)}&end=${isoDay(gridEnd)}`);
  const upcoming = await api(`/api/interviews?start=${new Date().toISOString().slice(0, 16)}`);

  $("#cal-title").textContent = `${MONTHS[m.getMonth()]} ${m.getFullYear()}`;
  const byDay = {};
  data.items.forEach(iv => (byDay[iv.start.slice(0, 10)] ||= []).push(iv));
  const today = isoDay(new Date());
  const cells = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."].map(d => h("div", { class: "cal-dow" }, d));
  for (let i = 0; i < 42; i++) {
    const d = new Date(gridStart);
    d.setDate(gridStart.getDate() + i);
    const key = isoDay(d);
    cells.push(h("div", {
      class: `cal-day${d.getMonth() !== m.getMonth() ? " out" : ""}${key === today ? " today" : ""}`,
      title: "Ajouter un entretien ce jour-là",
      onclick: e => { if (!e.target.closest(".cal-ev")) openInterview(null, { date: key }); },
    },
      h("span", { class: "cal-num" }, d.getDate()),
      (byDay[key] || []).map(iv => h("button", {
        class: `cal-ev kind-${iv.kind}${iv.outcome ? ` out-${iv.outcome}` : ""}`,
        onclick: () => openInterview(iv.id),
        title: `${fmtTime(iv.start)} — ${iv.offer_company || iv.title}`,
      }, `${fmtTime(iv.start)} ${iv.offer_company || iv.title || "Entretien"}`)),
    ));
  }
  $("#cal-grid").replaceChildren(...cells);
  $("#agenda-todo-panel").classList.toggle("hidden", !data.to_complete.length);
  $("#agenda-todo").replaceChildren(...data.to_complete.map(interviewItem));
  $("#agenda-upcoming").replaceChildren(...(upcoming.items.length ? upcoming.items.slice(0, 12).map(interviewItem)
    : [h("p", { class: "muted small" }, "Aucun entretien prévu.")]));
}
$("#cal-prev").addEventListener("click", () => { const m = agendaState.month; agendaState.month = new Date(m.getFullYear(), m.getMonth() - 1, 1); loadAgenda(); });
$("#cal-next").addEventListener("click", () => { const m = agendaState.month; agendaState.month = new Date(m.getFullYear(), m.getMonth() + 1, 1); loadAgenda(); });
$("#cal-today").addEventListener("click", () => { const n = new Date(); agendaState.month = new Date(n.getFullYear(), n.getMonth(), 1); loadAgenda(); });
$("#btn-new-interview").addEventListener("click", () => openInterview(null, {}));
loaders.agenda = loadAgenda;

// ---------- Ajout manuel d'une offre ----------
const manualState = { mode: "create", editId: null, dest: "liked" };

function openManual(mode, offer = {}, dest = "liked") {
  const f = $("#manual-form");
  f.reset();
  manualState.mode = mode;
  manualState.editId = mode === "edit" ? offer.id : null;
  for (const k of ["title", "company", "location", "contract", "salary", "url", "description", "origin"]) {
    f[k].value = offer[k] || "";
  }
  if (offer.contract && ![...f.contract.options].some(o => o.value === offer.contract)) f.contract.value = "Autre";
  f.sent_at.value = todayIso();
  $("#manual-title").textContent = mode === "edit" ? "Modifier l'offre" : dest === "sent" ? "Ajouter une candidature déjà envoyée" : "Ajouter une offre";
  $("#manual-create-actions").classList.toggle("hidden", mode === "edit");
  $("#manual-edit-actions").classList.toggle("hidden", mode !== "edit");
  $("#manual-generate-line").classList.toggle("hidden", mode === "edit");
  $("#manual-error").classList.add("hidden");
  setManualDest(dest);
  $("#manual-modal").classList.remove("hidden");
  document.body.style.overflow = "hidden";
  f.title.focus();
}

function setManualDest(dest) {
  manualState.dest = dest;
  $("#manual-sent-fields").classList.toggle("hidden", dest !== "sent" || manualState.mode === "edit");
  $("#manual-form").generate.checked = false;   // rédaction par Claude seulement si cochée
  $$("#manual-create-actions button").forEach(b => b.classList.toggle("primary", b.dataset.dest === dest));
}

function closeManual() {
  $("#manual-modal").classList.add("hidden");
  if ($("#detail").classList.contains("hidden")) document.body.style.overflow = "";
}

function manualData() {
  const f = $("#manual-form");
  const data = Object.fromEntries(["title", "company", "location", "contract", "salary", "url", "description", "origin",
    "sent_at", "channel", "contact_name"].map(k => [k, f[k].value.trim()]));
  data.generate = f.generate.checked;
  return data;
}

async function submitManual(dest) {
  const f = $("#manual-form");
  const err = $("#manual-error");
  err.classList.add("hidden");
  if (!f.title.value.trim() || !f.company.value.trim()) {
    err.textContent = "L'intitulé du poste et l'entreprise sont obligatoires.";
    err.classList.remove("hidden");
    return;
  }
  const isEdit = manualState.mode === "edit";
  const res = await fetch(isEdit ? `/api/offers/${manualState.editId}/manual` : "/api/offers/manual", {
    method: isEdit ? "PUT" : "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...manualData(), destination: dest }),
  });
  const body = await res.json().catch(() => ({}));
  if (res.status === 409) {   // doublon : on propose d'ouvrir l'offre existante
    err.replaceChildren(body.detail.message, " ",
      h("button", { type: "button", class: "btn ghost", onclick: () => { closeManual(); openDetail(body.detail.offer_id, "tracking"); } },
        "Ouvrir l'offre existante"));
    err.classList.remove("hidden");
    return;
  }
  if (!res.ok) {
    err.textContent = typeof body.detail === "string" ? body.detail : "Erreur lors de l'enregistrement";
    err.classList.remove("hidden");
    return;
  }
  closeManual();
  if (isEdit) {
    toast("Offre modifiée");
    openDetail(manualState.editId);
  } else {
    toast(dest === "sent" ? "Candidature ajoutée au suivi" : "Offre ajoutée aux Retenues");
    openDetail(body.offer_id, dest === "sent" ? "tracking" : "cv");
  }
  refreshActiveTab();
  refreshStatus();
}

$$("[data-add-offer]").forEach(b => b.addEventListener("click", () => openManual("create", {}, b.dataset.addOffer)));
$$("#manual-create-actions button").forEach(b => b.addEventListener("click", () => {
  if (manualState.dest !== b.dataset.dest && b.dataset.dest === "sent" && $("#manual-sent-fields").classList.contains("hidden")) {
    setManualDest("sent");   // premier clic : affiche la date, le canal et le contact
    return;
  }
  submitManual(b.dataset.dest);
}));
$("#manual-form").addEventListener("submit", e => { e.preventDefault(); submitManual(manualState.dest); });
$("#manual-close").addEventListener("click", closeManual);
$("#manual-modal").addEventListener("click", e => { if (e.target.id === "manual-modal") closeManual(); });

// ---------- Fenêtre d'entretien ----------
const ivState = { id: null };

async function openInterview(id, defaults = {}) {
  ivState.id = id;
  const form = $("#iv-form");
  form.reset();
  $("#iv-texts").replaceChildren();
  $("#iv-ai-msg").textContent = "";
  // candidatures proposées : envoyées + retenues
  const [tracked, liked] = await Promise.all([api("/api/tracking"), api("/api/applications")]);
  const options = [["", "— Aucune —"],
    ...tracked.items.map(it => [it.id, `${it.company || "?"} — ${it.title}`]),
    ...liked.map(it => [it.id, `${it.company || "?"} — ${it.title} (à envoyer)`])];
  let iv = {};
  if (id) {
    const all = await api("/api/interviews");
    iv = all.items.find(x => x.id === id) || {};
    if (iv.offer_id && !options.some(([k]) => k === iv.offer_id)) options.push([iv.offer_id, `${iv.offer_company || "?"} — ${iv.offer_title || ""}`]);
  }
  $("#iv-offer").replaceChildren(...options.map(([k, label]) => h("option", { value: k }, label)));
  $("#iv-kind").replaceChildren(...Object.entries(KIND_LABELS).map(([k, l]) => h("option", { value: k }, l)));
  $("#iv-outcome").replaceChildren(...Object.entries(OUTCOME_LABELS).map(([k, l]) => h("option", { value: k }, k ? l : "—")));
  const v = { ...defaults, ...iv };
  form.offer_id.value = v.offer_id || "";
  form.title.value = v.title || "";
  form.date.value = v.start ? v.start.slice(0, 10) : v.date || todayIso();
  form.time.value = v.start ? v.start.slice(11, 16) : "10:00";
  form.duration_min.value = v.duration_min || 60;
  form.kind.value = v.kind || "visio";
  form.location.value = v.location || "";
  form.people.value = v.people || "";
  form.notes.value = v.notes || "";
  form.outcome.value = v.outcome || "";
  $("#iv-title").textContent = id ? "Entretien" : "Nouvel entretien";
  $("#iv-delete").classList.toggle("hidden", !id);
  $("#iv-ai").classList.toggle("hidden", !id);
  if (id) showIvTexts(iv);
  $("#iv-modal").classList.remove("hidden");
  document.body.style.overflow = "hidden";
}

function showIvTexts(iv) {
  const blocks = [];
  if (iv.prep_text) blocks.push(h("h4", {}, "Préparation"), h("div", { class: "notes" }, iv.prep_text),
    h("button", { type: "button", class: "btn ghost", onclick: () => copyText(iv.prep_text) }, "📋 Copier"));
  if (iv.thanks_text) blocks.push(h("h4", {}, "E-mail de remerciement"), h("div", { class: "notes" }, iv.thanks_text),
    h("button", { type: "button", class: "btn ghost", onclick: () => copyText(iv.thanks_text) }, "📋 Copier"));
  $("#iv-texts").replaceChildren(...blocks);
  $("#iv-prep").textContent = iv.prep_text ? "↻ Refaire la préparation" : "🧠 Préparer l'entretien avec Claude";
  $("#iv-thanks").textContent = iv.thanks_text ? "↻ Autre e-mail de remerciement" : "✉ E-mail de remerciement";
}

function closeInterview() {
  $("#iv-modal").classList.add("hidden");
  if ($("#detail").classList.contains("hidden")) document.body.style.overflow = "";
  ivState.id = null;
  if (detailState.id) openDetail(detailState.id);
  refreshActiveTab();
  refreshStatus();
}

$("#iv-form").addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target;
  const data = {
    offer_id: f.offer_id.value || null, title: f.title.value, start: `${f.date.value}T${f.time.value}`,
    duration_min: Number(f.duration_min.value) || 60, kind: f.kind.value, location: f.location.value,
    people: f.people.value, notes: f.notes.value, outcome: f.outcome.value,
  };
  if (!data.offer_id && !data.title.trim()) { toast("Choisis une candidature ou donne un intitulé"); return; }
  try {
    if (ivState.id) await api(`/api/interviews/${ivState.id}`, { method: "PUT", json: data });
    else await api("/api/interviews", { method: "POST", json: data });
    toast("Entretien enregistré");
    closeInterview();
  } catch (err) { toast(err.message); }
});
$("#iv-delete").addEventListener("click", async () => {
  if (!confirm("Supprimer cet entretien ?")) return;
  await api(`/api/interviews/${ivState.id}`, { method: "DELETE" });
  toast("Entretien supprimé");
  closeInterview();
});
for (const [btnId, path, wait] of [["#iv-prep", "prep", "Claude prépare ta fiche (jusqu'à 2 minutes)…"], ["#iv-thanks", "thanks", "Claude rédige l'e-mail…"]]) {
  $(btnId).addEventListener("click", async e => {
    const id = ivState.id;
    e.target.disabled = true;
    $("#iv-ai-msg").textContent = wait;
    const r = await api(`/api/interviews/${id}/${path}`, { method: "POST" });
    e.target.disabled = false;
    $("#iv-ai-msg").textContent = r.ok ? "" : r.message;
    if (r.ok && ivState.id === id) {
      const all = await api("/api/interviews");
      showIvTexts(all.items.find(x => x.id === id) || {});
    }
  });
}
$("#iv-close").addEventListener("click", closeInterview);
$("#iv-modal").addEventListener("click", e => { if (e.target.id === "iv-modal") closeInterview(); });
document.addEventListener("keydown", e => {
  if (e.key !== "Escape") return;
  if (!$("#manual-modal").classList.contains("hidden")) closeManual();
  else if (!$("#iv-modal").classList.contains("hidden")) closeInterview();
  else if (detailState.id) closeDetail();
});
$("#next-interview").addEventListener("click", () => showTab("agenda"));

// ---------- Profil ----------
const EXP_FIELDS = [
  ["title", "Poste"], ["company", "Entreprise"], ["sector", "Secteur"], ["location", "Lieu"],
  ["start", "Début (MM/AAAA)"], ["end", "Fin (ou « aujourd'hui »)"], ["contract", "Type de contrat"],
];
const EXP_LONG = [
  ["missions", "Missions et responsabilités"], ["achievements", "Réalisations chiffrées, résultats"],
  ["skills", "Compétences et outils mobilisés"],
];
const EDU_FIELDS = [
  ["degree", "Diplôme / intitulé"], ["school", "Établissement"], ["start", "Début"], ["end", "Fin"],
  ["specialty", "Spécialité"], ["honors", "Mention"],
];
const EDU_LONG = [["projects", "Projets, mémoire, stages marquants"], ["certifications", "Certifications"]];

function itemEditor(kind, item, shortFields, longFields, titleOf, all) {
  const box = h("div", { class: "item collapsed" });
  const title = h("span", { class: "t" }, titleOf(item));
  const head = h("div", { class: "item-head", onclick: () => box.classList.toggle("collapsed") },
    title, h("span", { class: "muted small" }, "modifier ▾"));
  const inputs = {};
  const grid = h("div", { class: "grid2" }, shortFields.map(([k, label]) =>
    h("label", {}, label, (inputs[k] = h("input", { value: item[k] || "" })))));
  const longs = longFields.map(([k, label]) =>
    h("label", {}, label, (inputs[k] = h("textarea", { rows: 4 }, item[k] || ""))));
  const saved = h("span", { class: "muted small" });
  const idx = all.findIndex(x => x.id === item.id);
  const move = async delta => {
    const ids = all.map(x => x.id);
    const j = idx + delta;
    if (j < 0 || j >= ids.length) return;
    [ids[idx], ids[j]] = [ids[j], ids[idx]];
    await api(`/api/profile/${kind}/reorder`, { method: "POST", json: ids });
    loadProfile();
  };
  const actions = h("div", { class: "item-actions" },
    h("button", { class: "btn primary", onclick: async () => {
      const data = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value]));
      const updated = await api(`/api/profile/${kind}/${item.id}`, { method: "PUT", json: data });
      title.textContent = titleOf(updated);
      saved.textContent = "Enregistré ✓";
      setTimeout(() => (saved.textContent = ""), 2000);
    } }, "Enregistrer"),
    saved,
    h("span", { class: "spacer" }),
    h("button", { class: "btn ghost", title: "Monter", disabled: idx === 0, onclick: () => move(-1) }, "↑"),
    h("button", { class: "btn ghost", title: "Descendre", disabled: idx === all.length - 1, onclick: () => move(1) }, "↓"),
    h("button", { class: "btn ghost danger", onclick: async () => {
      if (!confirm("Supprimer cette fiche ?")) return;
      await api(`/api/profile/${kind}/${item.id}`, { method: "DELETE" });
      loadProfile();
    } }, "Supprimer"),
  );
  box.append(head, h("div", { class: "item-body" }, grid, longs, actions));
  return box;
}

const expTitle = e => [e.title || "Nouvelle expérience", e.company].filter(Boolean).join(" — ") + (e.start || e.end ? `  (${[e.start, e.end].filter(Boolean).join(" – ")})` : "");
const eduTitle = e => [e.degree || "Nouvelle formation", e.school].filter(Boolean).join(" — ") + (e.start || e.end ? `  (${[e.start, e.end].filter(Boolean).join(" – ")})` : "");

async function loadProfile() {
  const [exps, edus, s, cv, letter] = await Promise.all([
    api("/api/profile/experiences"), api("/api/profile/educations"), api("/api/settings"),
    api("/api/documents/cv"), api("/api/documents/letter"),
  ]);
  $("#exp-list").replaceChildren(...(exps.length ? exps.map(e => itemEditor("experiences", e, EXP_FIELDS, EXP_LONG, expTitle, exps))
    : [h("p", { class: "muted" }, "Aucune expérience. Ajoute-les une par une, ou pré-remplis depuis ton CV.")]));
  $("#edu-list").replaceChildren(...(edus.length ? edus.map(e => itemEditor("educations", e, EDU_FIELDS, EDU_LONG, eduTitle, edus))
    : [h("p", { class: "muted" }, "Aucune formation.")]));
  $("#profile-extra").value = s.settings.profile_extra;
  renderDoc("cv", cv);
  renderDoc("letter", letter);
}

function renderDoc(kind, info) {
  const box = $(`.doc[data-kind="${kind}"]`);
  $(".doc-status", box).textContent = info.present ? `✓ ${info.filename} (${info.paragraphs.length} paragraphes)` : "Aucun fichier";
  $(".doc-delete", box).classList.toggle("hidden", !info.present);
  $(".doc-warning", box).textContent = info.warning ? `⚠ ${info.warning} Utilise « Inverser CV et lettre » si besoin.` : "";
  $(".doc-warning", box).classList.toggle("hidden", !info.warning);
  $(".doc-pdf-note", box).classList.toggle("hidden", !info.from_pdf);
  $(".doc-model", box).href = `/api/documents/${kind}/model.docx`;
  $(".doc-preview", box).classList.toggle("hidden", !info.present);
  $(".doc-preview ol", box).replaceChildren(...info.paragraphs.map(p => h("li", { value: p.index }, p.text)));
}

$$(".doc").forEach(box => {
  const kind = box.dataset.kind;
  $("input[type=file]", box).addEventListener("change", async e => {
    const file = e.target.files[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    $(".doc-status", box).textContent = file.name.toLowerCase().endsWith(".pdf") ? "Conversion du PDF en Word…" : "Import…";
    try {
      const info = await api(`/api/documents/${kind}`, { method: "POST", body: form });
      renderDoc(kind, info);
      toast(info.warning ? `⚠ ${info.warning}` : "Document importé");
    } catch (err) { toast(`Erreur : ${err.message}`); }
    e.target.value = "";
  });
  $(".doc-delete", box).addEventListener("click", async () => {
    if (!confirm("Retirer ce document ?")) return;
    await api(`/api/documents/${kind}`, { method: "DELETE" });
    loadProfile();
  });
});

$("#btn-swap").addEventListener("click", async () => {
  if (!confirm("Échanger le CV et la lettre de motivation ?")) return;
  const r = await api("/api/documents/swap", { method: "POST" });
  renderDoc("cv", r.cv);
  renderDoc("letter", r.letter);
  toast("CV et lettre échangés. Pense à régénérer les candidatures déjà produites.");
});

$("#add-exp").addEventListener("click", async () => {
  await api("/api/profile/experiences", { method: "POST", json: {} });
  await loadProfile();
  $("#exp-list .item:last-child")?.classList.remove("collapsed");
});
$("#add-edu").addEventListener("click", async () => {
  await api("/api/profile/educations", { method: "POST", json: {} });
  await loadProfile();
  $("#edu-list .item:last-child")?.classList.remove("collapsed");
});
$("#save-extra").addEventListener("click", async e => {
  await api("/api/settings", { method: "PUT", json: { profile_extra: $("#profile-extra").value } });
  const s = $(".saved", e.target.parentElement);
  s.textContent = "Enregistré ✓";
  setTimeout(() => (s.textContent = ""), 2000);
});
$("#btn-prefill").addEventListener("click", async e => {
  const btn = e.target;
  const msg = $("#prefill-msg");
  btn.disabled = true;
  msg.textContent = "Claude lit ton CV… (jusqu'à une minute)";
  try {
    const r = await api("/api/prefill", { method: "POST" });
    msg.textContent = r.ok
      ? `${r.added.experiences} expérience(s) et ${r.added.educations} formation(s) ajoutées. Relis-les et complète-les !`
      : r.message;
    loadProfile();
  } catch (err) { msg.textContent = err.message; }
  btn.disabled = false;
});
loaders.profile = loadProfile;

// ---------- Réglages ----------
const LIST_FIELDS = ["keywords", "excluded"];
const NUM_FIELDS = ["radius_km", "max_age_days", "collect_hour", "email_days", "followup_days", "no_response_days"];

async function loadSettings() {
  const { settings: s, contracts, sources } = await api("/api/settings");
  const form = $("#settings-form");
  for (const el of form.elements) {
    if (!el.name || !(el.name in s)) continue;
    el.value = LIST_FIELDS.includes(el.name) ? s[el.name].join("\n") : s[el.name];
  }
  $("#contracts").replaceChildren(...contracts.map(c => h("label", {},
    h("input", { type: "checkbox", name: "contract", value: c, checked: s.contracts.includes(c) }), c)));
  $("#sources").replaceChildren(...sources.map(src => h("label", {},
    h("input", { type: "checkbox", name: "source", value: src.name, checked: s.sources_enabled[src.name] !== false }), src.label)));
}

$("#settings-form").addEventListener("submit", async e => {
  e.preventDefault();
  const form = e.target;
  const patch = {};
  for (const el of form.elements) {
    if (!el.name || el.type === "checkbox") continue;
    if (LIST_FIELDS.includes(el.name)) patch[el.name] = el.value.split("\n").map(x => x.trim()).filter(Boolean);
    else if (NUM_FIELDS.includes(el.name)) patch[el.name] = Number(el.value) || 0;
    else patch[el.name] = el.value.trim();
  }
  patch.contracts = $$("input[name=contract]:checked", form).map(x => x.value);
  patch.sources_enabled = Object.fromEntries($$("input[name=source]", form).map(x => [x.value, x.checked]));
  await api("/api/settings", { method: "PUT", json: patch });
  const s = $(".saved", form);
  s.textContent = "Réglages enregistrés ✓";
  setTimeout(() => (s.textContent = ""), 2500);
  refreshStatus();
});

$("#btn-claude-test").addEventListener("click", async e => {
  const msg = $("#claude-test-msg");
  e.target.disabled = true;
  msg.textContent = "Test en cours…";
  // enregistre d'abord la commande/le modèle saisis
  const form = $("#settings-form");
  await api("/api/settings", { method: "PUT", json: { claude_command: form.claude_command.value.trim(), claude_model: form.claude_model.value.trim() } });
  const r = await api("/api/claude/test", { method: "POST" });
  msg.textContent = r.ok ? `✓ Claude répond : ${r.message}` : `✗ ${r.message}`;
  e.target.disabled = false;
});
$("#btn-mail-test").addEventListener("click", async e => {
  const msg = $("#mail-test-msg");
  const form = $("#settings-form");
  e.target.disabled = true;
  msg.textContent = "Connexion…";
  const patch = {};
  for (const k of ["imap_user", "imap_password", "imap_host", "imap_folder"]) patch[k] = form[k].value.trim();
  patch.email_days = Number(form.email_days.value) || 7;
  await api("/api/settings", { method: "PUT", json: patch });
  const r = await api("/api/email/test", { method: "POST" });
  msg.textContent = r.ok ? `✓ ${r.message}` : `✗ ${r.message}`;
  e.target.disabled = false;
});
loaders.settings = () => { loadSettings(); loadCompanies(); };

// ---------- Entreprises suivies ----------
const KIND_ICONS = { workday: "✅", smartrecruiters: "✅", greenhouse: "✅", lever: "✅", jsonld: "✅", claude: "🤖", blocked: "⛔" };
let companyAnalysis = null;

async function loadCompanies() {
  const items = await api("/api/companies");
  $("#companies-list").replaceChildren(...(items.length ? items.map(c => h("div", { class: `row company${c.enabled ? "" : " disabled"}` },
    h("div", { class: "row-head" },
      h("div", { class: "grow" },
        h("div", { class: "row-title" }, `${KIND_ICONS[c.kind] || ""} ${c.name}`),
        h("div", { class: "muted small" }, `${c.kind_label} · `, h("a", { href: c.url, target: "_blank", rel: "noopener noreferrer" }, c.url.replace(/^https?:\/\//, "").slice(0, 60))),
        c.kind === "blocked" ? h("div", { class: "small warn-text" },
          "⛔ Site bloqué pour les programmes automatiques : JobSwipe cherche les offres de cette entreprise sur les autres sources. ",
          "Conseil : crée une alerte e-mail sur leur site, elle sera lue automatiquement.") : null,
        c.kind === "claude" ? h("div", { class: "small muted" }, "🤖 Lu par Claude : ton accord est demandé à chaque collecte.") : null,
        c.last_checked ? h("div", { class: `small ${c.last_status === "error" ? "err" : "muted"}` },
          `Dernière collecte ${fmtDateTime(c.last_checked)} : ${c.last_count} nouvelle(s) offre(s)`,
          c.last_status === "error" ? ` — ${c.last_message}` : "") : null,
      ),
      h("div", { class: "badges" },
        h("label", { class: "checks", title: "Activer / désactiver" }, h("input", { type: "checkbox", checked: !!c.enabled, onchange: async e => {
          await api(`/api/companies/${c.id}`, { method: "PUT", json: { enabled: e.target.checked } });
          loadCompanies();
        } }), "Active"),
        h("button", { type: "button", class: "btn ghost", title: "Collecter maintenant", onclick: async () => {
          await api(`/api/companies/${c.id}/collect`, { method: "POST" });
          toast(`Collecte de ${c.name} lancée…`);
          setTimeout(loadCompanies, 8000);
        } }, "↻"),
        h("button", { type: "button", class: "btn ghost danger", onclick: async () => {
          if (!confirm(`Ne plus suivre ${c.name} ? Les offres déjà récupérées restent.`)) return;
          await api(`/api/companies/${c.id}`, { method: "DELETE" });
          loadCompanies();
        } }, "Supprimer"),
      ),
    ),
  )) : [h("p", { class: "muted small" }, "Aucune entreprise suivie.")]));
}

$("#company-analyze").addEventListener("click", async e => {
  const url = $("#company-url").value.trim();
  const out = $("#company-analysis");
  if (!url) { toast("Colle d'abord le lien du site carrière"); return; }
  e.target.disabled = true;
  out.classList.remove("hidden", "err");
  out.textContent = "Analyse du site…";
  const r = await api("/api/companies/analyze", { method: "POST", json: { url } });
  e.target.disabled = false;
  companyAnalysis = r.ok ? r : null;
  out.classList.toggle("err", !r.ok);
  out.textContent = r.ok ? `${KIND_ICONS[r.kind] || ""} ${r.message || ""}${r.kind === "blocked"
    ? " JobSwipe cherchera quand même cette entreprise sur les autres sources." : ""}` : r.message;
  $("#company-add").classList.toggle("hidden", !r.ok);
  if (r.ok && !$("#company-name").value.trim()) $("#company-name").focus();
});
$("#company-add").addEventListener("click", async () => {
  const name = $("#company-name").value.trim();
  if (!name) { toast("Indique le nom de l'entreprise"); $("#company-name").focus(); return; }
  try {
    await api("/api/companies", { method: "POST", json: { name, url: $("#company-url").value.trim() } });
    toast(`${name} ajoutée aux entreprises suivies`);
    $("#company-name").value = "";
    $("#company-url").value = "";
    $("#company-analysis").classList.add("hidden");
    $("#company-add").classList.add("hidden");
    loadCompanies();
  } catch (err) { toast(err.message); }
});
$("#company-url").addEventListener("input", () => $("#company-add").classList.add("hidden"));

// ---------- Accord pour la lecture par Claude ----------
let claudeSitesShown = "";
function showClaudeSites(pending) {
  const key = pending.map(c => c.id).join(",");
  if (!pending.length || key === claudeSitesShown) return;
  claudeSitesShown = key;
  $("#claude-sites-list").replaceChildren(...pending.map(c => h("label", {},
    h("input", { type: "checkbox", value: c.id, checked: true }), ` ${c.name} `, h("span", { class: "muted small" }, c.url))));
  $("#claude-sites-modal").classList.remove("hidden");
}
async function answerClaudeSites(run) {
  const boxes = $$("#claude-sites-list input");
  const chosen = boxes.filter(b => b.checked).map(b => Number(b.value));
  const skipped = boxes.filter(b => !b.checked || !run).map(b => Number(b.value));
  if (run && chosen.length) {
    await api("/api/companies/claude-run", { method: "POST", json: { ids: chosen } });
    toast("Claude lit les sites sélectionnés… les offres arriveront dans Découvrir.");
  }
  if (skipped.length) await api("/api/companies/claude-skip", { method: "POST", json: { ids: run ? skipped : boxes.map(b => Number(b.value)) } });
  $("#claude-sites-modal").classList.add("hidden");
}
$("#claude-sites-run").addEventListener("click", () => answerClaudeSites(true));
$("#claude-sites-skip").addEventListener("click", () => answerClaudeSites(false));

// ---------- Journal ----------
async function loadRuns() {
  const runs = await api("/api/runs");
  $("#runs-list").replaceChildren(...(runs.length ? runs.map(r => h("div", { class: "row" },
    h("div", { class: "row-head" },
      h("div", { class: "row-title" }, `${fmtDateTime(r.started_at)} — ${r.trigger}`),
      h("span", { class: "badge" }, r.finished_at ? r.message : "en cours…")),
    r.sources.length ? h("table", { class: "stats" },
      h("tr", {}, h("th", {}, "Source"), h("th", {}, "Récupérées"), h("th", {}, "Après filtres"), h("th", {}, "Nouvelles"), h("th", {}, "Erreur")),
      r.sources.map(s => h("tr", {},
        h("td", {}, sourceLabel(s.source)), h("td", {}, s.fetched), h("td", {}, s.kept), h("td", {}, s.new),
        h("td", { class: s.error ? "err" : "" }, s.error || "—")))) : null,
  )) : [h("p", { class: "muted" }, "Aucune collecte pour l'instant.")]));
}
loaders.runs = loadRuns;

// ---------- Démarrage ----------
let initial = "swipe";
try { initial = localStorage.getItem("tab") || "swipe"; } catch (_) {}
showTab(loaders[initial] ? initial : "swipe");
refreshStatus();
