/* База цен — одностраничное приложение поверх data.json.
   Карточка = позиция (вид + размер): внутри все цены поставщиков,
   разбитые на подгруппы по марке и ГОСТу. Минимальная цена подсвечена
   внутри каждой марки и каждой единицы измерения.
   Фильтры: каскад вид → размер → марка + единица + поставщик + свободный
   поиск. Применённые фильтры видны пилюлями, состояние живёт в URL —
   подборку можно переслать ссылкой или пережить F5. */
"use strict";

const PAGE = 60;
let DB = null, groups = [], filtered = [], shown = 0;

const $ = s => document.querySelector(s);
const fmt = n => n.toLocaleString("ru-RU", {maximumFractionDigits: 2});

function buildGroups() {
  const {keys, suppliers, units, rows} = DB;
  const cards = new Map();
  rows.forEach(r => {
    const [ki, si, price, ui, raw, src, len] = r;
    const k = keys[ki];
    const ck = k[1] + "|" + k[2];
    if (!cards.has(ck))
      cards.set(ck, {key: ck, vid: k[1], size: k[2], items: [],
                     _vidWords: new Set((k[1] || "").toLowerCase().split(/\s+/))});
    cards.get(ck).items.push({si, price, ui, raw, src, len,
                              mark: k[3], gost: k[4]});
  });
  groups = [...cards.values()];
  groups.forEach(g => {
    g.nsup = new Set(g.items.map(i => i.si)).size;
    const ton = g.items.filter(i => units[i.ui] === "тонна").map(i => i.price);
    g.minT = ton.length ? Math.min(...ton) : null;
  });
  sortGroups("nsup");
}

function sortGroups(mode) {
  if (mode === "price")
    groups.sort((a, b) =>
      (a.minT === null ? Infinity : a.minT) - (b.minT === null ? Infinity : b.minT) ||
      a.key.localeCompare(b.key, "ru"));
  else if (mode === "alpha")
    groups.sort((a, b) => a.key.localeCompare(b.key, "ru"));
  else
    groups.sort((a, b) => b.nsup - a.nsup || a.key.localeCompare(b.key, "ru"));
}

function hay(g) {
  if (!g._h) {
    const supNames = g.items.map(i => DB.suppliers[i.si][0]).join(" ");
    const attrs = g.items.map(i =>
      (i.mark || "") + " " + (i.mark || "").replace(/[\s.]/g, "") +
      " " + (i.gost || "")).join(" ");
    g._h = (g.vid + " " + g.size + " " + attrs + " " +
            g.items.map(i => i.raw).join(" ") + " " + supNames)
             .toLowerCase().replace(/,/g, ".");
  }
  return g._h;
}

// Слова-токены, обозначающие вид сортамента («лист», «г/к», «труба», «б/ш»…).
// Они обязаны совпадать с видом карточки, а не с любым упоминанием в тексте —
// иначе «лист г/к» вытаскивал полосу и круг, где «г/к» встречается в сыром
// наименовании.
const TYPE_TOKENS = new Set();

const CONTROLS = ["q", "fVid", "fSize", "fMark", "fUnit", "fSup", "fSort"];

function readState() {
  return Object.fromEntries(CONTROLS.map(id => [id, $("#" + id).value]));
}

// Состояние подборки — в хэше URL: ссылку можно переслать, F5 ничего не теряет.
function saveURL() {
  const st = readState();
  const p = new URLSearchParams();
  Object.entries(st).forEach(([k, v]) => { if (v) p.set(k, v); });
  history.replaceState(null, "", p.toString() ? "#" + p : location.pathname);
}

function loadURL() {
  const p = new URLSearchParams(location.hash.slice(1));
  const st = {};
  CONTROLS.forEach(id => { if (p.get(id)) st[id] = p.get(id); });
  return st;
}

// Применённые фильтры — пилюлями: видно, что включено, снимается одним кликом.
function renderPills() {
  const st = readState();
  const labels = {
    q: v => `поиск: ${v}`,
    fVid: v => `вид: ${v}`,
    fSize: v => `размер: ${v}`,
    fMark: v => `марка: ${v === "__none__" ? "без марки" : v}`,
    fUnit: v => `ед.: ${DB.units[+v]}`,
    fSup: v => DB.suppliers[+v][0],
  };
  const active = Object.keys(labels).filter(id => st[id]);
  $("#pills").innerHTML = active.map(id =>
    `<span class="pill">${esc(labels[id](st[id]))}` +
    `<button data-clear="${id}" title="Снять фильтр">✕</button></span>`).join("") +
    (active.length > 1
      ? `<span class="pill clear" data-clear="__all__">Сбросить всё</span>` : "");
  $("#pills").querySelectorAll("[data-clear]").forEach(el => {
    el.onclick = () => {
      const id = el.dataset.clear;
      if (id === "__all__")
        CONTROLS.forEach(c => { $("#" + c).value = c === "fSort" ? "nsup" : ""; });
      else $("#" + id).value = id === "fSort" ? "nsup" : "";
      refillFacets();
      applyFilter();
    };
  });
}

function applyFilter() {
  const toks = $("#q").value.toLowerCase().replace(/,/g, ".")
               .split(/\s+/).filter(Boolean);
  const fv = $("#fVid").value, fu = $("#fUnit").value, fs = $("#fSup").value;
  const fz = $("#fSize").value.toLowerCase().replace(/,/g, ".").trim();
  const fm = $("#fMark").value;
  const fsN = fs === "" ? -1 : +fs;
  filtered = groups.filter(g => {
    if (fv && g.vid !== fv) return false;
    // размер — подстрочное совпадение: «25х25» находит «25х25х1.5» и «25х25х2»
    if (fz && !(g.size || "").toLowerCase().includes(fz)) return false;
    // фильтр по марке действует на уровне цен внутри карточки
    g._show = fm ? g.items.filter(i =>
                     fm === "__none__" ? !i.mark : i.mark === fm)
                 : g.items;
    if (!g._show.length) return false;
    if (fsN >= 0 && !g._show.some(i => i.si === fsN)) return false;
    if (fu !== "" && !g._show.some(i => i.ui === +fu)) return false;
    if (toks.length) {
      const h = hay(g);
      if (!toks.every(t => TYPE_TOKENS.has(t)
            ? g._vidWords.has(t)
            : h.includes(t))) return false;
    }
    return true;
  });
  shown = 0;
  $("#list").innerHTML = "";
  renderStats(toks.length || fv || fz || fm || fu !== "" || fs);
  renderPills();
  saveURL();
  renderMore();
}

// «натуральная» сортировка размеров: 4 < 5 < 10, 25х25 < 32х3
function natSort(a, b) {
  const p = s => s.replace(/\d+(?:\.\d+)?/g, m => m.padStart(9, "0"));
  return p(a).localeCompare(p(b), "ru");
}

// Каскад фасетов: вид ограничивает список размеров, вид+размер — список марок.
// Свободный поиск работает независимо (условие И поверх фасетов).
function refillFacets() {
  const fv = $("#fVid").value;
  const sizeInp = $("#fSize"), markSel = $("#fMark");
  const keepS = sizeInp.value, keepM = markSel.value;
  const inVid = groups.filter(g => !fv || g.vid === fv);
  const sizes = [...new Set(inVid.map(g => g.size).filter(Boolean))]
                .sort(natSort);
  $("#sizeList").innerHTML =
    sizes.map(s => `<option value="${esc(s)}">`).join("");
  const fz = keepS.toLowerCase().replace(/,/g, ".").trim();
  const inSize = inVid.filter(g =>
    !fz || (g.size || "").toLowerCase().includes(fz));
  const allItems = inSize.flatMap(g => g.items);
  const cnt = {};
  allItems.forEach(i => { if (i.mark) cnt[i.mark] = (cnt[i.mark] || 0) + 1; });
  const marks = Object.keys(cnt).sort((a, b) => a.localeCompare(b, "ru"));
  const nEmpty = allItems.filter(i => !i.mark).length;
  markSel.innerHTML = `<option value="">Марка — все</option>` +
    marks.map(m => `<option value="${esc(m)}">${esc(m)} (${cnt[m]})</option>`)
         .join("") +
    (nEmpty ? `<option value="__none__">· без марки (${nEmpty})</option>` : "");
  if ([...markSel.options].some(o => o.value === keepM)) markSel.value = keepM;
}

function renderStats(isFiltered) {
  const rows = filtered.reduce((s, g) => s + (g._show || g.items).length, 0);
  $("#stats").innerHTML =
    `показано <b>${filtered.length}</b> позиций · <b>${rows}</b> цен ` +
    (isFiltered
      ? `(всего в базе ${groups.length} позиций · ${DB.rows.length} цен · ` +
        `${DB.suppliers.length} поставщиков)`
      : `· ${DB.suppliers.length} поставщиков`);
}

function groupHtml(g) {
  const items = g._show || g.items;
  // подгруппы по марке и ГОСТу — точный эталон внутри карточки размера
  const subs = new Map();
  items.forEach(i => {
    const sk = (i.mark || "") + "|" + (i.gost || "");
    if (!subs.has(sk)) subs.set(sk, {mark: i.mark, gost: i.gost, items: []});
    subs.get(sk).items.push(i);
  });
  const subList = [...subs.values()].sort((a, b) =>
    (a.mark ? 0 : 1) - (b.mark ? 0 : 1) ||
    (a.mark || "").localeCompare(b.mark || "", "ru") ||
    (a.gost || "").localeCompare(b.gost || "", "ru"));

  // нормализованная форма размера для проверки «размер уже есть в raw»
  const sizeN = (g.size || "").toLowerCase().replace(/,/g, ".")
                .replace(/[\s*x]/g, "х");
  const body = subList.map(sub => {
    // минимум — отдельно в каждой единице внутри марки
    const minByUnit = {};
    sub.items.forEach(i => {
      if (!(i.ui in minByUnit) || i.price < minByUnit[i.ui])
        minByUnit[i.ui] = i.price;
    });
    const rows = [...sub.items]
      .sort((a, b) => (a.ui === 1 ? 0 : 1) - (b.ui === 1 ? 0 : 1) ||
                      a.price - b.price ||
                      DB.suppliers[a.si][0].localeCompare(DB.suppliers[b.si][0], "ru"))
      .map(i => {
        const u = DB.units[i.ui] || "?";
        const cls = i.price === minByUnit[i.ui] ? "price min" : "price";
        // если в «как в прайсе» нет размера/марки (в прайсе они в отдельных
        // колонках) — показываем эталонную позицию перед сырым наименованием
        const rawN = i.raw.toLowerCase().replace(/,/g, ".")
                     .replace(/[\s*]/g, "х").replace(/x/g, "х");
        const needSize = sizeN && !rawN.includes(sizeN);
        const markN = (i.mark || "").toLowerCase().replace(/[\s.]/g, "");
        const needMark = markN && !rawN.replace(/\./g, "").includes(markN);
        const tag = (needSize || needMark)
          ? `<div class="keytag">${esc(g.vid)}` +
            `${needSize ? " " + esc(g.size) : ""}` +
            `${needMark ? " " + esc(i.mark) : ""}</div>` : "";
        return `<tr>
          <td class="raw">${tag}<div class="rawtxt">${esc(i.raw)}${i.len ? ` · дл. ${i.len}` : ""}</div></td>
          <td class="${cls}">${fmt(i.price)} ₽/${u}</td>
          <td class="sup">${esc(DB.suppliers[i.si][0])}</td>
          <td class="src">${esc(i.src)}</td></tr>`;
      }).join("");
    const head = `<div class="sub-h">` +
      (sub.mark ? esc(sub.mark) : `<span class="dim">марка не указана</span>`) +
      (sub.gost ? ` · <span class="dim">${esc(sub.gost)}</span>` : "") +
      `</div>`;
    return head + `<table><tr><th>Позиция</th><th>Цена</th>` +
                  `<th>Поставщик</th><th>Источник</th></tr>${rows}</table>`;
  }).join("");

  const marks = [...new Set(g.items.map(i => i.mark).filter(Boolean))];
  const ton = items.filter(i => DB.units[i.ui] === "тонна").map(i => i.price);
  const ns = new Set(items.map(i => i.si)).size;
  const spread = ton.length
    ? `<span class="spread">от <b>${fmt(Math.min(...ton))}</b> до ` +
      `${fmt(Math.max(...ton))} ₽/т · поставщиков: ${ns}</span>`
    : `<span class="spread">поставщиков: ${ns}</span>`;
  return `<details class="key" ${g.nsup >= 2 ? "open" : ""}>
    <summary class="key-h">
      <span class="arr">▸</span>
      <span class="nm">${esc(g.vid)}${g.size ? " " + esc(g.size) : ""}</span>
      ${marks.slice(0, 4).map(m => `<span class="chip">${esc(m)}</span>`).join("")}
      ${marks.length > 4 ? `<span class="chip">+${marks.length - 4}</span>` : ""}
      <span class="chip"><b>${items.length}</b> цен</span>
      ${spread}
    </summary>
    ${body}</details>`;
}

function esc(t) {
  return String(t).replace(/[&<>"]/g, c =>
    ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
}

function renderMore() {
  const old = $("#more"); if (old) old.remove();
  if (!filtered.length) {
    $("#list").innerHTML = `<div class="empty">Ничего не найдено — попробуй смягчить запрос</div>`;
    return;
  }
  const part = filtered.slice(shown, shown + PAGE);
  $("#list").insertAdjacentHTML("beforeend", part.map(groupHtml).join(""));
  shown += part.length;
  if (shown < filtered.length) {
    $("#list").insertAdjacentHTML("beforeend",
      `<button class="more" id="more">Показать ещё ${Math.min(PAGE, filtered.length - shown)} из ${filtered.length - shown}</button>`);
    $("#more").onclick = renderMore;
  }
}

async function boot() {
  const r = await fetch("data.json");
  DB = await r.json();
  DB.keys.forEach(k => (k[1] || "").toLowerCase().split(/\s+/)
              .forEach(w => TYPE_TOKENS.add(w)));
  buildGroups();
  const cnt = {};
  groups.forEach(g => { cnt[g.vid] = (cnt[g.vid] || 0) + 1; });
  const vids = Object.keys(cnt).sort((a, b) => a.localeCompare(b, "ru"));
  $("#fVid").innerHTML += vids.map(v =>
    `<option>${esc(v)} (${cnt[v]})</option>`).join("");
  // значение опции вида — сам вид, счётчик только подпись
  [...$("#fVid").options].forEach((o, i) => { if (i) o.value = vids[i - 1]; });
  $("#fUnit").innerHTML += DB.units.map((u, i) =>
    u ? `<option value="${i}">${esc(u)}</option>` : "").join("");
  $("#fSup").innerHTML += DB.suppliers.map((s, i) =>
    `<option value="${i}">${esc(s[0])}${s[2] ? " · " + esc(s[2]) : ""}</option>`).join("");
  refillFacets();
  // восстанавливаем подборку из URL
  const st = loadURL();
  Object.entries(st).forEach(([id, v]) => { $("#" + id).value = v; });
  refillFacets();
  Object.entries(st).forEach(([id, v]) => {
    const el = $("#" + id);
    if (id === "fMark" && ![...el.options].some(o => o.value === v)) return;
    el.value = v;
  });
  if (st.fSort) { sortGroups(st.fSort); }
  const onChange = id => {
    if (id === "fSort") { sortGroups($("#fSort").value); applyFilter(); }
    else if (id === "fVid" || id === "fSize") { refillFacets(); applyFilter(); }
    else applyFilter();
  };
  CONTROLS.forEach(id => $("#" + id).addEventListener("input", () => onChange(id)));
  applyFilter();
}

boot();
