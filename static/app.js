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
    $("#count-liked").textContent = s.offers.liked || 0;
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
  const sources = [SOURCE_LABELS[o.source] || o.source, ...(o.other_sources ? o.other_sources.split(",").map(s => SOURCE_LABELS[s] || s) : [])];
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
let likedTimer;

async function loadLiked() {
  const items = await api("/api/applications");
  const list = $("#liked-list");
  if (!items.length) {
    list.replaceChildren(h("p", { class: "muted" }, "Aucune offre retenue pour l'instant. Swipe à droite dans « Découvrir » !"));
    return;
  }
  list.replaceChildren(...items.map(it => h("div", {
    class: `row clickable${it.sent ? " sent" : ""}`,
    title: "Voir l'offre, le CV et la lettre",
    onclick: e => { if (!e.target.closest("a, button, input, label")) openDetail(it.id); },
  },
    h("div", { class: "row-head" },
      h("div", {},
        h("div", { class: "row-title" }, it.title),
        h("div", { class: "muted small" }, [it.company, it.location, it.contract, it.salary].filter(Boolean).join(" · ")),
      ),
      h("span", { class: `badge ${it.status}` }, STATUS_LABELS[it.status] || it.status),
    ),
    it.notes ? h("div", { class: "notes" }, it.notes) : null,
    it.error ? h("div", { class: "err" }, it.error) : null,
    h("div", { class: "row-actions" },
      it.files.map(k => h("a", { class: "btn", href: `/api/applications/${it.id}/file/${k}` }, `⬇ ${FILE_LABELS[k] || k}`)),
      it.url ? h("a", { class: "btn ghost", href: it.url, target: "_blank", rel: "noopener noreferrer" }, "Offre ↗") : null,
      ["ready", "error", "none"].includes(it.status)
        ? h("button", { class: "btn ghost", onclick: async () => { await api(`/api/applications/${it.id}/regenerate`, { method: "POST" }); loadLiked(); } }, "↻ Régénérer")
        : null,
      it.status !== "none" ? h("span", { class: "checks" }, h("label", {},
        h("input", { type: "checkbox", checked: !!it.sent, onchange: async e => { await api(`/api/applications/${it.id}/sent`, { method: "POST", json: { sent: e.target.checked } }); loadLiked(); } }),
        "Candidature envoyée")) : null,
    ),
  )));
  clearTimeout(likedTimer);
  if (items.some(it => ["pending", "running"].includes(it.status)) && $("#tab-liked").classList.contains("active")) {
    likedTimer = setTimeout(loadLiked, 4000);
  }
}
loaders.liked = loadLiked;

const detailState = { id: null, data: null, pane: "cv", timer: null };

async function openDetail(id) {
  detailState.id = id;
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
  if ($("#tab-liked").classList.contains("active")) loadLiked();
}

function renderDetail() {
  const { offer: o, application: a, documents: docs } = detailState.data;
  const status = a ? a.status : "none";
  $("#detail-source").textContent = [SOURCE_LABELS[o.source] || o.source, o.published_at && `publiée ${daysAgo(o.published_at)}`].filter(Boolean).join(" · ");
  $("#detail-title").textContent = o.title;
  $("#detail-company").textContent = o.company || "Entreprise non précisée";
  $("#detail-tags").replaceChildren(...[o.location && `📍 ${o.location}`, o.contract && `📄 ${o.contract}`, o.salary && `💶 ${o.salary}`]
    .filter(Boolean).map(t => h("span", { class: "tag" }, t)));

  const files = a ? a.files : [];
  $("#detail-actions").replaceChildren(
    h("span", { class: `badge ${status}` }, STATUS_LABELS[status] || status),
    ...files.map(k => h("a", { class: "btn", href: `/api/applications/${o.id}/file/${k}` }, `⬇ ${FILE_LABELS[k] || k}`)),
    o.url ? h("a", { class: "btn ghost", href: o.url, target: "_blank", rel: "noopener noreferrer" }, "Offre d'origine ↗") : "",
    ["ready", "error", "none"].includes(status)
      ? h("button", { class: "btn ghost", onclick: async () => { await api(`/api/applications/${o.id}/regenerate`, { method: "POST" }); openDetail(o.id); } }, "↻ Régénérer")
      : "",
    a ? h("span", { class: "checks" }, h("label", {},
      h("input", { type: "checkbox", checked: !!a.sent, onchange: async e => { await api(`/api/applications/${o.id}/sent`, { method: "POST", json: { sent: e.target.checked } }); } }),
      "Candidature envoyée")) : "",
  );

  $$("#detail-tabs button").forEach(b => b.classList.toggle("active", b.dataset.pane === detailState.pane));
  const body = $("#detail-body");
  const pane = detailState.pane;
  const waiting = ["pending", "running"].includes(status);

  if (pane === "offer") {
    body.replaceChildren(h("div", { class: "offer-text" }, o.description || "Pas de description. Ouvre l'offre d'origine."));
  } else if (pane === "notes") {
    body.replaceChildren(a && a.notes ? h("div", { class: "notes" }, a.notes)
      : h("p", { class: "muted" }, waiting ? "Claude rédige… les notes arrivent avec les documents." : "Pas de notes."));
    if (a && a.error) body.append(h("div", { class: "err" }, a.error));
  } else {
    const paras = docs[pane];
    if (!paras) {
      body.replaceChildren(h("p", { class: "muted" }, waiting ? "Claude rédige ce document… (1 à 2 minutes)"
        : status === "error" ? "La génération a échoué : voir « Notes de Claude »." : "Document non disponible."));
    } else {
      const changed = paras.filter(p => p.changed).length;
      body.replaceChildren(
        h("div", { class: "doc-tools" },
          h("span", { class: "muted small" }, `${changed} paragraphe(s) adapté(s), surlignés ci-dessous. Mise en page complète dans le .docx.`),
          h("button", { class: "btn ghost", onclick: async () => {
            try { await navigator.clipboard.writeText(paras.map(x => x.text).join("\n\n")); toast("Texte copié"); }
            catch (_) { toast("Copie impossible dans ce navigateur"); }
          } }, "📋 Copier le texte"),
        ),
        h("div", { class: "doc-view" }, paras.map(x => h("p", { class: x.changed ? "changed" : "" }, x.text))),
      );
    }
  }
  clearTimeout(detailState.timer);
  if (waiting) detailState.timer = setTimeout(() => { if (detailState.id) openDetail(detailState.id); }, 5000);
}

$$("#detail-tabs button").forEach(b => b.addEventListener("click", () => { detailState.pane = b.dataset.pane; renderDetail(); }));
$("#detail-close").addEventListener("click", closeDetail);
$("#detail").addEventListener("click", e => { if (e.target.id === "detail") closeDetail(); });
document.addEventListener("keydown", e => { if (e.key === "Escape" && detailState.id) closeDetail(); });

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
const NUM_FIELDS = ["radius_km", "max_age_days", "collect_hour", "email_days"];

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
loaders.settings = loadSettings;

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
        h("td", {}, SOURCE_LABELS[s.source] || s.source), h("td", {}, s.fetched), h("td", {}, s.kept), h("td", {}, s.new),
        h("td", { class: s.error ? "err" : "" }, s.error || "—")))) : null,
  )) : [h("p", { class: "muted" }, "Aucune collecte pour l'instant.")]));
}
loaders.runs = loadRuns;

// ---------- Démarrage ----------
let initial = "swipe";
try { initial = localStorage.getItem("tab") || "swipe"; } catch (_) {}
showTab(loaders[initial] ? initial : "swipe");
refreshStatus();
