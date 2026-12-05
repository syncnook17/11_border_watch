/* S.BorderWatch – หน้าจอโปรแกรม (ดาวเทียม + โดรน + GeoAI + MGRS) */
"use strict";

const TH_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."];
const TH_MONTHS_FULL = ["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"];
const BE = 543;
const BRAND = {
  app: "S.BorderWatch",
  unit: "กองกำลังสุรศักดิ์มนตรี",
  team: "RAVEN UAV TEAM",
  dev: "บริษัท เดฟโดรนแมพเปอร์ จำกัด",
  black: "#0d0d0d", red: "#c8102e", redLight: "#ff6b7d",
};
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const S = {
  step: 1, maxStep: 1, info: null,
  mode: "pair",                       // pair | timeseries
  src: { old: { kind: "sat" }, new: { kind: "sat" } },   // + drone/dsm info
  aoi: null, aoiCheck: null,
  picks: { old: null, new: null },
  result: null,
  gis: [], pins: [],
  classOn: {},
  settings: loadSettings(),
  vis: {},          // การแสดงชั้นข้อมูลบนแผนที่ (key → true/false)
  objOn: {},        // ชนิดวัตถุ AI ที่แสดง
};

// ---------------------------------------------------------------------------
// ตั้งค่าพิกัด (MGRS เป็นค่าหลัก)
// ---------------------------------------------------------------------------
function loadSettings() {
  const d = { fmt: "mgrs", prec: 5, grid: false };
  try { return Object.assign(d, JSON.parse(localStorage.getItem("bw_settings") || "{}")); } catch (e) { return d; }
}
function saveSettings() { try { localStorage.setItem("bw_settings", JSON.stringify(S.settings)); } catch (e) { /* ignore */ } }

/** พิกัดหลักตามที่ตั้งค่า (รับ {lat, lon} หรือผลจาก backend) */
function fmtCoord(c) {
  const lat = c.lat, lon = c.lon;
  switch (S.settings.fmt) {
    case "utm": { const u = Geo.utm(lat, lon); return `${u.zone}${u.hemi} ${Math.round(u.E).toLocaleString("en")}E ${Math.round(u.N).toLocaleString("en")}N`; }
    case "dd": return `${lat.toFixed(6)}, ${lon.toFixed(6)}`;
    case "dms": return `${Geo.dms(lat, "N", "S")} ${Geo.dms(lon, "E", "W")}`;
    default: return Geo.mgrs(lat, lon, S.settings.prec);
  }
}
const fmtName = () => ({ mgrs: "MGRS", utm: "UTM", dd: "ละติจูด/ลองจิจูด", dms: "องศา-ลิปดา-ฟิลิปดา" }[S.settings.fmt]);

// ---------------------------------------------------------------------------
// ยูทิลิตี้
// ---------------------------------------------------------------------------
async function api(path, body, method) {
  const opt = body !== undefined
    ? { method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : { method: method || "GET" };
  const r = await fetch(path, opt);
  let data = null;
  try { data = await r.json(); } catch (e) { /* ignore */ }
  if (!r.ok) throw new Error((data && (data.detail || data.message)) || `ผิดพลาด (${r.status})`);
  return data;
}

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), ms);
}

function modal(title, body, actions = [{ label: "ตกลง", primary: true }]) {
  return new Promise((resolve) => {
    $("#modalTitle").textContent = title;
    const mb = $("#modalBody");
    mb.innerHTML = "";
    if (typeof body === "string") mb.textContent = body; else mb.appendChild(body);
    const box = $("#modalActions");
    box.innerHTML = "";
    actions.forEach((a) => {
      const b = document.createElement("button");
      b.className = "btn" + (a.primary ? " primary" : "");
      b.textContent = a.label;
      b.onclick = () => { $("#modal").hidden = true; resolve(a.value !== undefined ? a.value : a.label); };
      box.appendChild(b);
    });
    $("#modal").hidden = false;
  });
}

// ---------------------------------------------------------------------------
// หน้าจอรอ (loader) + progress bar: บังทั้งหน้าระหว่างทำงาน กันผู้ใช้กดอย่างอื่น
// ---------------------------------------------------------------------------
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const newTid = () => Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
const mb = (b) => (b / 1048576).toLocaleString("th-TH", { maximumFractionDigits: 1 });

const Busy = {
  n: 0, t0: 0, timer: null, showT: null,
  show(title, msg = "", opts = {}) {
    this.n++;
    $("#busyTitle").textContent = title;
    $("#busyMsg").textContent = msg;
    $("#busyLog").hidden = true;
    const c = $("#busyCancel");
    c.hidden = !opts.onCancel; c.disabled = false; c.textContent = "ยกเลิก";
    c.onclick = opts.onCancel ? () => { c.disabled = true; c.textContent = "กำลังยกเลิก…"; opts.onCancel(); } : null;
    this.set(null);
    if (this.n > 1) return;
    // บังการคลิก/คีย์บอร์ดทันที แต่แสดงกล่องหลัง 150 ms (งานสั้นมากจะไม่กะพริบ)
    this.t0 = Date.now();
    const el = $("#busy");
    el.hidden = false; el.classList.remove("show");
    ["header", "main", "footer"].forEach((s) => { const x = $(s); if (x) x.inert = true; });
    if (document.activeElement) document.activeElement.blur();
    clearTimeout(this.showT);
    this.showT = setTimeout(() => el.classList.add("show"), opts.instant ? 0 : 150);
    clearInterval(this.timer);
    this.timer = setInterval(() => this.tick(), 500);
    this.tick();
  },
  // frac = null → ไม่ทราบความคืบหน้า (แถบวิ่ง)
  set(frac, msg) {
    const track = $("#busyTrack");
    if (frac === null || frac === undefined) {
      track.classList.add("indet"); $("#busyBar").style.width = ""; $("#busyPct").textContent = "";
    } else {
      const p = Math.max(0, Math.min(100, Math.round(frac * 100)));
      track.classList.remove("indet"); $("#busyBar").style.width = `${p}%`; $("#busyPct").textContent = `${p}%`;
    }
    if (msg) $("#busyMsg").textContent = msg;
  },
  log(lines) {
    const el = $("#busyLog");
    el.hidden = !lines || !lines.length;
    if (lines) el.textContent = lines.slice(-6).join("\n");
  },
  tick() {
    const s = Math.floor((Date.now() - this.t0) / 1000);
    $("#busyTime").textContent = `เวลาที่ใช้ ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  },
  hide() {
    this.n = Math.max(0, this.n - 1);
    if (this.n) return;
    clearInterval(this.timer); clearTimeout(this.showT);
    const el = $("#busy");
    el.hidden = true; el.classList.remove("show");
    ["header", "main", "footer"].forEach((s) => { const x = $(s); if (x) x.inert = false; });
  },
};

// งานที่ไม่รู้ความคืบหน้า (เช่น ค้นหาภาพ ตรวจพื้นที่)
async function withBusy(title, msg, fn) {
  Busy.show(title, msg);
  try { return await fn(); } finally { Busy.hide(); }
}

// ดึงความคืบหน้าของงาน tid จาก server มาแสดง (map: frac จาก server → ช่วงบนแถบ)
function pollTask(tid, a = 0, b = 1) {
  let stop = false;
  (async () => {
    while (!stop) {
      await sleep(400);
      if (stop) break;
      try {
        const t = await api(`/api/task/${tid}`);
        if (!stop && t.msg) Busy.set(a + (b - a) * t.frac, t.msg);
      } catch (e) { /* ignore */ }
    }
  })();
  return () => { stop = true; };
}

// เรียก API ที่รายงานความคืบหน้าได้
async function apiTask(title, path, body, msg = "") {
  const tid = newTid();
  Busy.show(title, msg);
  const stop = pollTask(tid);
  try { return await api(path, { ...body, task: tid }); } finally { stop(); Busy.hide(); }
}

// ส่งไฟล์จากเบราว์เซอร์ (แสดง MB ที่ส่งแล้ว) แล้วรอ server ประมวลผลต่อ
function uploadTask(title, url, files) {
  const tid = newTid();
  Busy.show(title, "กำลังส่งไฟล์…");
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    const x = new XMLHttpRequest();
    x.open("POST", url + (url.includes("?") ? "&" : "?") + "task=" + tid);
    let stop = () => {};
    const done = () => { stop(); Busy.hide(); };
    x.upload.onprogress = (e) => {
      if (e.lengthComputable) Busy.set(e.loaded / e.total * 0.3, `กำลังส่งไฟล์ ${mb(e.loaded)} / ${mb(e.total)} MB`);
    };
    x.upload.onload = () => { Busy.set(0.3, "ส่งไฟล์ครบแล้ว กำลังเปิดไฟล์…"); stop = pollTask(tid, 0.3, 1); };
    x.onload = () => {
      done();
      let d = null;
      try { d = JSON.parse(x.responseText); } catch (e) { /* ignore */ }
      if (x.status >= 200 && x.status < 300) resolve(d);
      else reject(new Error((d && (d.detail || d.message)) || `ผิดพลาด (${x.status})`));
    };
    x.onerror = () => { done(); reject(new Error("ส่งไฟล์ไม่สำเร็จ")); };
    x.send(fd);
  });
}

async function promptText(title, label, value = "") {
  const wrap = document.createElement("div");
  wrap.innerHTML = `<div>${label}</div>`;
  const inp = document.createElement("input");
  inp.value = value; inp.style.width = "100%"; inp.style.marginTop = "8px";
  wrap.appendChild(inp);
  setTimeout(() => inp.focus(), 50);
  const ok = await modal(title, wrap, [{ label: "ยกเลิก", value: false }, { label: "ตกลง", primary: true, value: true }]);
  return ok ? inp.value.trim() : null;
}

// พื้นที่: < 1 ไร่ แสดงเป็น ตร.ม. (จุดเปลี่ยนจากภาพโดรนมักเล็กมาก "0.01 ไร่" อ่านไม่รู้เรื่อง)
const fmtArea = (rai) => (rai >= 1 ? `${fmt(rai, 2)} ไร่` : `${fmt(rai * 1600, 0)} ตร.ม.`);
const fmt = (n, d = 1) => Number(n).toLocaleString("th-TH", { maximumFractionDigits: d, minimumFractionDigits: 0 });
const periodText = (p) => {
  if (!p) return "";
  const a = `${TH_MONTHS[p.m1 - 1]} ${p.y1 + BE}`, b = `${TH_MONTHS[p.m2 - 1]} ${p.y2 + BE}`;
  return a === b ? a : `${a} – ${b}`;
};
const dateTH = (iso) => {
  const [y, m, d] = iso.split("-").map(Number);
  return `${d} ${TH_MONTHS[m - 1]} ${y + BE}`;
};
const hasNative = () => !!(window.pywebview && window.pywebview.api);

// หน้าต่างเลือกไฟล์ของ Windows (ถ้าเกิดข้อผิดพลาดให้แจ้ง ไม่เงียบ)
async function nativeOpenFiles() {
  try { return await window.pywebview.api.open_files(); } catch (e) {
    modal("เปิดหน้าต่างเลือกไฟล์ไม่ได้", String(e && e.message || e));
    return [];
  }
}

async function copyText(t) {
  try { await navigator.clipboard.writeText(t); toast("คัดลอกแล้ว: " + t); }
  catch (e) {
    const ta = document.createElement("textarea"); ta.value = t; document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); ta.remove(); toast("คัดลอกแล้ว: " + t);
  }
}

// ---------------------------------------------------------------------------
// แผนที่พื้นฐาน: Google Hybrid (สำรอง Esri)
// ---------------------------------------------------------------------------
const BASEMAPS = {
  hybrid: "Google ภาพดาวเทียม + ชื่อสถานที่",
  sat: "Google ภาพดาวเทียม (ไม่มีชื่อ)",
  esri: "Esri ภาพดาวเทียม + ชื่อสถานที่",
  none: "ไม่แสดงแผนที่พื้นหลัง",
};

function baseLayer(kind) {
  const g = (lyrs) => L.tileLayer(`https://mt{s}.google.com/vt/lyrs=${lyrs}&hl=th&x={x}&y={y}&z={z}`, {
    subdomains: "0123", maxZoom: 22, maxNativeZoom: 20, attribution: "ภาพ Google",
  });
  if (kind === "sat") return g("s");
  if (kind === "esri") return L.layerGroup([
    L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", { maxZoom: 22, maxNativeZoom: 19, attribution: "ภาพ Esri" }),
    L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", { maxZoom: 22, maxNativeZoom: 19 }),
  ]);
  if (kind === "none") return L.layerGroup();
  return g("y");
}

function makeBase(map) {
  setBase(map, S.settings.base || "hybrid");
}

// เปลี่ยนแผนที่พื้นหลังของ "ทุก" แผนที่พร้อมกัน และจำค่าไว้
function applyBase(kind) {
  S.settings.base = kind; saveSettings();
  [mapAoi, mapRes, mapRes2, C.map].forEach((m) => m && setBase(m, kind));
  $$(".base-ctl select").forEach((s) => (s.value = kind));
  if (S.lp && S.result) renderLayerPanel();
}

// ปุ่มเลือกแผนที่พื้นหลังบนแผนที่ (หน้า 2 / หน้าแปลงไฟล์ ซึ่งไม่มีแผงชั้นข้อมูล)
function addBaseControl(map) {
  const Ctl = L.Control.extend({
    options: { position: "topright" },
    onAdd() {
      const d = L.DomUtil.create("div", "base-ctl");
      d.innerHTML = `<select title="แผนที่พื้นหลัง">${Object.entries(BASEMAPS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>`;
      L.DomEvent.disableClickPropagation(d);
      const sel = $("select", d);
      sel.value = S.settings.base || "hybrid";
      sel.onchange = () => applyBase(sel.value);
      return d;
    },
  });
  new Ctl().addTo(map);
}

function setBase(map, kind) {
  if (map._base) map.removeLayer(map._base);
  const lyr = baseLayer(kind);
  map._base = lyr;
  if (kind === "hybrid" || kind === "sat") {
    let errors = 0;
    lyr.on("tileerror", () => {
      if (++errors === 8 && map._base === lyr) { setBase(map, "esri"); toast("ใช้แผนที่พื้นหลังสำรอง (Esri)"); }
    });
  }
  lyr.addTo(map);
}


function coordHtml(c, title) {
  const m10 = Geo.mgrs(c.lat, c.lon, 5), u = Geo.utm(c.lat, c.lon);
  const utmT = `${u.zone}${u.hemi} ${Math.round(u.E)}E ${Math.round(u.N)}N`;
  return `<div class="coord-pop">${title ? `<div class="cp-title">${title}</div>` : ""}
    <div class="cp-row"><b>MGRS</b><span class="cp">${m10}</span><button class="cp-copy" data-copy="${m10}">คัดลอก</button></div>
    <div class="cp-row"><b>UTM</b><span class="cp">${utmT}</span><button class="cp-copy" data-copy="${utmT}">คัดลอก</button></div>
    <div class="cp-row"><b>Lat/Lon</b><span class="cp">${c.lat.toFixed(6)}, ${c.lon.toFixed(6)}</span><button class="cp-copy" data-copy="${c.lat.toFixed(6)}, ${c.lon.toFixed(6)}">คัดลอก</button></div>
    <div class="cp-row"><b>DMS</b><span class="cp">${Geo.dms(c.lat, "N", "S")} ${Geo.dms(c.lon, "E", "W")}</span></div></div>`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest(".cp-copy");
  if (b) copyText(b.dataset.copy);
});

function addCoordTools(map) {
  L.control.scale({ metric: true, imperial: false, position: "bottomleft" }).addTo(map);
  const C = L.Control.extend({
    options: { position: "bottomright" },
    onAdd() { const d = L.DomUtil.create("div", "coord-bar"); d.textContent = "—"; this._d = d; return d; },
  });
  const c = new C(); c.addTo(map);
  map.on("mousemove", (e) => { c._d.textContent = `${fmtName()}  ${fmtCoord({ lat: e.latlng.lat, lon: e.latlng.lng })}`; });
  map.on("contextmenu", (e) => {
    if (map._tool) return;
    L.popup().setLatLng(e.latlng).setContent(coordHtml({ lat: e.latlng.lat, lon: e.latlng.lng }, "พิกัด ณ จุดนี้")).openOn(map);
  });
}

// ---------------------------------------------------------------------------
// เส้นกริด MGRS
// ---------------------------------------------------------------------------
class MgrsGrid {
  constructor(map) {
    this.map = map; this.on = false;
    map.createPane("gridPane").style.zIndex = 460;
    map.getPane("gridPane").style.pointerEvents = "none";
    this.layer = L.layerGroup();
    map.on("moveend zoomend", () => this.on && this.refresh());
  }
  enable(v) { this.on = v; if (v) { this.layer.addTo(this.map); this.refresh(); } else this.map.removeLayer(this.layer); }
  async refresh() {
    const b = this.map.getBounds(), z = this.map.getZoom();
    const q = `w=${b.getWest()}&s=${Math.max(b.getSouth(), -79)}&e=${b.getEast()}&n=${Math.min(b.getNorth(), 83)}&z=${z}`;
    let g;
    try { g = await api(`/api/mgrs_grid?${q}`); } catch (e) { return; }
    this.layer.clearLayers();
    L.geoJSON(g, {
      pane: "gridPane",
      filter: (f) => f.properties.kind === "E" || f.properties.kind === "N",
      style: () => ({ color: "#ffeb3b", weight: g.step >= 10000 ? 1.6 : 1.1, opacity: 0.85, interactive: false }),
    }).addTo(this.layer);
    g.features.filter((f) => f.properties.kind.startsWith("label") || f.properties.kind === "square").forEach((f) => {
      const [lon, lat] = f.geometry.coordinates;
      L.marker([lat, lon], {
        pane: "gridPane", interactive: false,
        icon: L.divIcon({ className: f.properties.kind === "square" ? "grid-sq" : "grid-lab", html: f.properties.label, iconSize: null }),
      }).addTo(this.layer);
    });
  }
}

// ---------------------------------------------------------------------------
// ขั้นที่ 1: ข้อมูล
// ---------------------------------------------------------------------------
function initPeriods() {
  const yNow = new Date().getFullYear();
  const years = []; for (let y = yNow; y >= 2013; y--) years.push(y);
  const monthOpts = TH_MONTHS_FULL.map((n, i) => `<option value="${i + 1}">${n}</option>`).join("");
  const yearOpts = years.map((v) => `<option value="${v}">พ.ศ. ${v + BE}</option>`).join("");
  ["old", "new"].forEach((k) => {
    ["m1", "m2"].forEach((m) => ($(`#${k}_${m}`).innerHTML = monthOpts));
    ["y1", "y2"].forEach((y) => ($(`#${k}_${y}`).innerHTML = yearOpts));
  });
  $("#ts_m1").innerHTML = monthOpts; $("#ts_m2").innerHTML = monthOpts;
  $("#ts_y1").innerHTML = years.slice().reverse().map((v) => `<option value="${v}">พ.ศ. ${v + BE}</option>`).join("");
  $("#ts_y2").innerHTML = yearOpts;
  $("#ts_y1").value = Math.max(2017, yNow - 8); $("#ts_y2").value = yNow; $("#ts_m1").value = 2; $("#ts_m2").value = 3;
  initQuickPeriods();
  $$("#page1 select, #page1 input").forEach((el) => el.addEventListener("change", checkPeriods));
  // โหมด
  $$("#modeSeg button").forEach((b) => b.onclick = () => {
    S.mode = b.dataset.mode;
    $$("#modeSeg button").forEach((x) => x.classList.toggle("on", x === b));
    $("#pairBox").hidden = S.mode !== "pair"; $("#tsBox").hidden = S.mode !== "timeseries";
    invalidateResult(); checkPeriods(); refreshAoiHint();
  });
  // แหล่งภาพแต่ละห้วง
  $$(".src-seg").forEach((seg) => {
    const side = seg.dataset.side;
    $$("button", seg).forEach((b) => b.onclick = () => {
      S.src[side].kind = b.dataset.kind;
      $$("button", seg).forEach((x) => x.classList.toggle("on", x === b));
      const card = $(`#card_${side}`);
      $(".sat-box", card).hidden = b.dataset.kind !== "sat";
      $(".drone-box", card).hidden = b.dataset.kind !== "drone";
      invalidateResult(); checkPeriods(); refreshAoiHint();
    });
    const card = $(`#card_${side}`);
    $$("[data-pick]", card).forEach((btn) => btn.onclick = () => pickDrone(side, btn.dataset.pick));
    $("[data-date]", card).onchange = (e) => { S.src[side].date = e.target.value; checkPeriods(); };
  });
  checkPeriods();
}

async function pickDrone(side, what) {
  let res;
  try {
    if (hasNative()) {
      const paths = await nativeOpenFiles();
      if (!paths || !paths.length) return;
      res = await apiTask("กำลังเปิดภาพโดรน", "/api/drone/add", { paths: [paths[0]] }, "อ่านไฟล์…");
    } else {
      const inp = document.createElement("input"); inp.type = "file";
      const file = await new Promise((r) => { inp.onchange = () => r(inp.files[0]); inp.click(); });
      if (!file) return;
      res = await uploadTask("กำลังเปิดภาพโดรน", "/api/drone/upload", [file]);
    }
  } catch (e) { modal("เปิดไฟล์ไม่ได้", e.message); return; }
  if (res.errors && res.errors.length) { modal("เปิดไฟล์ไม่ได้", res.errors.map((e) => `${e.file}\n${e.message}`).join("\n\n")); return; }
  const f = res.files[0];
  if (what === "ortho" && f.kind !== "ortho") { modal("ไฟล์ไม่ถูกต้อง", "ไฟล์นี้เป็นภาพ 1 แบนด์ (น่าจะเป็น DSM) กรุณาเลือกภาพสี Orthomosaic"); return; }
  if (what === "dsm" && f.kind !== "dsm") { modal("ไฟล์ไม่ถูกต้อง", "ไฟล์ DSM ต้องเป็นภาพความสูง 1 แบนด์"); return; }
  S.src[side][what] = f;
  if (what === "ortho" && f.date && !S.src[side].date) { S.src[side].date = f.date; $(`#card_${side} [data-date]`).value = f.date; }
  const box = $(`#card_${side} [data-info="${what}"]`);
  box.innerHTML = `<b>${f.name}</b><br>${fmt(f.gsd * 100, 1)} ซม./พิกเซล · ${fmt(f.area_km2, 2)} ตร.กม. · ${fmt(f.size_mb, 0)} MB`;
  invalidateResult(); checkPeriods(); refreshDroneFootprints();
}

function setPeriod(k, y1, m1, y2, m2) {
  $(`#${k}_y1`).value = y1; $(`#${k}_m1`).value = m1; $(`#${k}_y2`).value = y2; $(`#${k}_m2`).value = m2;
}
// ---- ช่วงเวลาสำเร็จรูป: ฤดู + ปีย้อนหลัง แยกภาพก่อน/หลัง (เลือกแล้วตั้งเดือน/ปีด้านบนให้ · แก้ด้านบนเอง = "กำหนดเอง")
const QP_SEASONS = {
  dry: { label: "หน้าแล้ง", m: [1, 4], tip: "ม.ค.–เม.ย. เมฆน้อย ภาพชัดที่สุด (แนะนำ)" },
  rain: { label: "ต้นฝน", m: [5, 7], tip: "พ.ค.–ก.ค. เริ่มมีเมฆ ภาพอาจไม่ครบบางส่วน" },
  flood: { label: "หน้าน้ำ", m: [8, 10], tip: "ส.ค.–ต.ค. เมฆมาก แต่เห็นระดับน้ำสูง / พื้นที่น้ำท่วม" },
  cool: { label: "หน้าหนาว", m: [11, 12], tip: "พ.ย.–ธ.ค. เมฆน้อย พืชยังเขียว" },
  last3: { label: "3 เดือนล่าสุด", tip: "นับย้อน 3 เดือนจากเดือนปัจจุบัน" },
  year: { label: "ทั้งปี", m: [1, 12], tip: "ม.ค.–ธ.ค. รวมภาพทั้งปี เมฆน้อยลงแต่ปนหลายฤดู" },
};
const QP_YEARS = 8;

// ช่วงเดือนของฤดู s ย้อนหลัง off ปี · ปีนี้ตัดถึงเดือนปัจจุบัน · ยังไม่ถึงฤดู = null
function qpPeriod(s, off) {
  const now = new Date(), m = now.getMonth() + 1, y = now.getFullYear() - off;
  if (s === "last3") { let m1 = m - 2, y1 = y; if (m1 < 1) { m1 += 12; y1 -= 1; } return { y1, m1, y2: y, m2: m }; }
  const [a, b] = QP_SEASONS[s].m;
  if (off === 0 && a > m) return null;
  return { y1: y, m1: a, y2: y, m2: off === 0 ? Math.min(b, m) : b };
}

function qpYears(k, s) {
  const sel = $(`#pre_${k}_y`), keep = sel.value, y = new Date().getFullYear();
  sel.innerHTML = Array.from({ length: QP_YEARS + 1 }, (_, off) => {
    const p = s === "custom" ? {} : qpPeriod(s, off);
    const name = off === 0 ? (s === "last3" ? "ล่าสุด" : "ปีนี้") : `${off} ปีก่อน`;
    let note = "";
    if (!p) note = " · ยังไม่ถึง";
    else if (off === 0 && s !== "last3" && s !== "custom" && p.m2 < QP_SEASONS[s].m[1]) note = " · ถึงเดือนนี้";
    return `<option value="${off}" ${p ? "" : "disabled"}>${name} ${y - off + BE}${note}</option>`;
  }).join("");
  sel.value = keep || "0";
  sel.disabled = s === "custom";
}

function qpApply(k) {
  const s = $(`#pre_${k}_s`).value;
  qpYears(k, s);
  if (s === "custom") return;
  let off = +$(`#pre_${k}_y`).value, p = qpPeriod(s, off);
  if (!p) { off = 1; $(`#pre_${k}_y`).value = "1"; p = qpPeriod(s, off); }
  setPeriod(k, p.y1, p.m1, p.y2, p.m2);
}

// เดือน/ปีด้านบนตรงกับตัวเลือกไหน (ผู้ใช้แก้เอง → "กำหนดเอง")
function qpSync() {
  ["old", "new"].forEach((k) => {
    const p = getPeriod(k), same = (q) => q && q.y1 === p.y1 && q.m1 === p.m1 && q.y2 === p.y2 && q.m2 === p.m2;
    let hit = ["custom", ""];
    for (const s of Object.keys(QP_SEASONS)) {
      for (let off = 0; off <= QP_YEARS; off++) if (same(qpPeriod(s, off))) { hit = [s, String(off)]; break; }
      if (hit[0] !== "custom") break;
    }
    $(`#pre_${k}_s`).value = hit[0];
    qpYears(k, hit[0]);
    if (hit[1]) $(`#pre_${k}_y`).value = hit[1];
  });
  const so = $("#pre_old_s").value, sn = $("#pre_new_s").value;
  const tip = (s) => (QP_SEASONS[s] ? `${QP_SEASONS[s].label}: ${QP_SEASONS[s].tip}` : "");
  $("#preHint").textContent = so === sn ? tip(sn) : [tip(so), tip(sn)].filter(Boolean).join(" · ");
}

function initQuickPeriods() {
  const opts = Object.entries(QP_SEASONS).map(([k, v]) => `<option value="${k}">${v.label}</option>`).join("")
    + `<option value="custom" hidden>กำหนดเอง</option>`;
  ["old", "new"].forEach((k) => {
    $(`#pre_${k}_s`).innerHTML = opts;
    $(`#pre_${k}_s`).addEventListener("change", (e) => {
      // เปลี่ยนฤดูของภาพหลัง: ถ้าภาพก่อนเป็นฤดูเดียวกันอยู่ ให้ตามไปด้วย (เทียบฤดูเดียวกันผลแม่นกว่า)
      if (k === "new" && $("#pre_old_s").value === e.target.dataset.prev) { $("#pre_old_s").value = e.target.value; qpApply("old"); }
      qpApply(k); checkPeriods();
    });
    $(`#pre_${k}_s`).addEventListener("focus", (e) => { e.target.dataset.prev = e.target.value; });
    $(`#pre_${k}_y`).addEventListener("change", () => { qpApply(k); checkPeriods(); });
  });
  // ค่าเริ่มต้น: หน้าแล้งล่าสุดที่ครบฤดู เทียบกับปีก่อนหน้า
  const offNew = new Date().getMonth() + 1 >= 5 ? 0 : 1;
  ["old", "new"].forEach((k) => { $(`#pre_${k}_s`).value = "dry"; qpYears(k, "dry"); });
  $("#pre_new_y").value = String(offNew); $("#pre_old_y").value = String(offNew + 1);
  qpApply("new"); qpApply("old");
}
function getPeriod(k) {
  return { y1: +$(`#${k}_y1`).value, m1: +$(`#${k}_m1`).value, y2: +$(`#${k}_y2`).value, m2: +$(`#${k}_m2`).value };
}
const pIndex = (y, m) => y * 12 + (m - 1);
function season(p) {
  const mid = (Math.round((pIndex(p.y1, p.m1) + pIndex(p.y2, p.m2)) / 2) % 12) + 1;
  return mid >= 5 && mid <= 10 ? "ฝน" : "แล้ง";
}
const anyDrone = () => S.mode === "pair" && (S.src.old.kind === "drone" || S.src.new.kind === "drone");
const anySat = () => S.mode === "timeseries" || S.src.old.kind === "sat" || S.src.new.kind === "sat";

function checkPeriods() {
  const msgs = [];
  let ok = true;
  const now = new Date(), nowI = pIndex(now.getFullYear(), now.getMonth() + 1);
  if (S.mode === "timeseries") {
    const y1 = +$("#ts_y1").value, y2 = +$("#ts_y2").value;
    if (y2 <= y1) { msgs.push("ปีสิ้นสุดต้องมากกว่าปีเริ่มต้น"); ok = false; }
    if (y2 - y1 > 12) msgs.push("ช่วงปียาว ใช้เวลานาน (ประมาณ 30–40 วินาทีต่อปี)");
    if (y1 < 2016) msgs.push("ปีก่อน พ.ศ. 2559 ใช้ภาพ Landsat (30 ม.)");
  } else {
    ["old", "new"].forEach((k) => {
      const s = S.src[k], name = k === "old" ? "ภาพเก่า" : "ภาพใหม่";
      if (s.kind === "drone") {
        if (!s.ortho) { msgs.push(`${name}: ยังไม่ได้เลือกไฟล์ภาพโดรน`); ok = false; }
        if (!s.date) msgs.push(`${name}: ใส่วันที่บินโดรนด้วย (ใช้ในรายงานและการหาน้ำ)`);
      } else {
        const p = getPeriod(k);
        if (pIndex(p.y2, p.m2) < pIndex(p.y1, p.m1)) { msgs.push(`${name}: เดือน 'ถึง' ต้องไม่ก่อนเดือน 'ตั้งแต่'`); ok = false; }
        if (pIndex(p.y1, p.m1) > nowI) { msgs.push(`${name}: เลือกเดือนในอนาคตไม่ได้`); ok = false; }
      }
    });
    if (S.src.old.kind === "sat" && S.src.new.kind === "sat") {
      const o = getPeriod("old"), n = getPeriod("new");
      if (pIndex(n.y1, n.m1) <= pIndex(o.y2, o.m2)) { msgs.push("ช่วงภาพใหม่ต้องอยู่หลังช่วงภาพเก่า"); ok = false; }
      if (ok && season(o) !== season(n)) msgs.push(`ภาพเก่าเป็นหน้า${season(o)} แต่ภาพใหม่เป็นหน้า${season(n)} ผล "เกษตร/น้ำ" อาจคลาดเคลื่อน`);
    }
    if (S.src.old.kind === "drone" && S.src.new.kind === "drone" && S.src.old.ortho && S.src.new.ortho && S.src.old.ortho.id === S.src.new.ortho.id) {
      msgs.push("เลือกไฟล์โดรนเดียวกันทั้ง 2 ห้วง"); ok = false;
    }
    if (anyDrone() && S.src.old.kind !== S.src.new.kind) msgs.push("เทียบดาวเทียมกับโดรน: เหมาะกับการเปลี่ยนแปลงขนาดใหญ่ เช่น ขอบเกาะ ตลิ่ง การถางพื้นที่");
  }
  $("#satPresets").hidden = S.mode !== "pair" || !(S.src.old.kind === "sat" || S.src.new.kind === "sat");
  ["old", "new"].forEach((k) => { $(`#pre_${k}`).style.visibility = S.src[k].kind === "sat" ? "" : "hidden"; });
  qpSync();
  $("#sensorCard").hidden = S.mode === "pair" && !anySat();
  const w = $("#periodWarn");
  w.hidden = !msgs.length; w.innerHTML = msgs.join("<br>");
  S.periodsOk = ok;
  S.picks = { old: null, new: null };
  updateNav();
  return ok;
}

function invalidateResult() { if (S.result && !S.running) { S.result = null; updateNav(); } }

// ---------------------------------------------------------------------------
// ขั้นที่ 2: พื้นที่
// ---------------------------------------------------------------------------
let mapAoi, aoiLayer, drawHandler, footLayer;

function localizeDraw() {
  const h = L.drawLocal.draw.handlers;
  h.rectangle.tooltip.start = "กดค้างแล้วลากเพื่อวาดสี่เหลี่ยม";
  h.simpleshape.tooltip.end = "ปล่อยเมาส์เพื่อจบการวาด";
  h.polygon.tooltip.start = "คลิกเพื่อเริ่มวาด";
  h.polygon.tooltip.cont = "คลิกเพื่อวาดต่อ";
  h.polygon.tooltip.end = "คลิกที่จุดแรกเพื่อปิดรูป";
  h.polyline.tooltip.start = "คลิกเพื่อเริ่มวาดเส้น";
  h.polyline.tooltip.cont = "คลิกเพื่อวาดต่อ";
  h.polyline.tooltip.end = "คลิกจุดสุดท้ายซ้ำเพื่อจบเส้น";
  h.polyline.error = "<b>ผิดพลาด:</b> เส้นขอบห้ามตัดกัน";
}

function initAoiMap() {
  localizeDraw();
  mapAoi = L.map("mapAoi", { zoomControl: true, maxZoom: 22 }).setView([15.2, 101.0], 6);
  makeBase(mapAoi);
  addBaseControl(mapAoi);
  addCoordTools(mapAoi);
  mapAoi._grid = new MgrsGrid(mapAoi);
  if (S.settings.grid) mapAoi._grid.enable(true);
  initSketch(mapAoi);
  footLayer = L.featureGroup().addTo(mapAoi);
  aoiLayer = L.featureGroup().addTo(mapAoi);
  const shapeOpts = { color: "#f4a300", weight: 3, fillOpacity: 0.08 };
  const startDraw = (kind) => {
    skStopAll();
    stopDraw();
    drawHandler = kind === "rect"
      ? new L.Draw.Rectangle(mapAoi, { shapeOptions: shapeOpts, showArea: false })
      : new L.Draw.Polygon(mapAoi, { shapeOptions: shapeOpts, allowIntersection: false, showArea: false });
    drawHandler.enable();
    mapAoi._tool = "draw";
    $(kind === "rect" ? "#drawRect" : "#drawPoly").classList.add("active-draw");
  };
  const stopDraw = () => {
    if (drawHandler) drawHandler.disable();
    mapAoi._tool = null;
    $$("#drawRect,#drawPoly").forEach((b) => b.classList.remove("active-draw"));
  };
  $("#drawRect").onclick = () => startDraw("rect");
  $("#drawPoly").onclick = () => startDraw("poly");
  $("#clearAoi").onclick = () => { aoiLayer.clearLayers(); setAoi(null); };
  $("#useDroneAoi").onclick = useDroneAoi;
  mapAoi.on(L.Draw.Event.CREATED, (e) => {
    if (mapAoi._tool !== "draw") return;   // รูปที่วาดด้วยแถบ "วาดข้อมูล" ไม่ใช่พื้นที่ศึกษา
    aoiLayer.clearLayers(); aoiLayer.addLayer(e.layer); stopDraw();
    setAoi(e.layer.toGeoJSON().geometry); invalidateResult();
  });
  mapAoi.on(L.Draw.Event.DRAWSTOP, () => { if (mapAoi._tool !== "draw") return; mapAoi._tool = null; $$("#drawRect,#drawPoly").forEach((b) => b.classList.remove("active-draw")); });
  $("#gotoBtn").onclick = gotoCoord;
  initPlaceSearch();
}

function droneFiles() { return ["old", "new"].filter((k) => S.mode === "pair" && S.src[k].kind === "drone" && S.src[k].ortho).map((k) => S.src[k].ortho); }

function refreshDroneFootprints() {
  if (!footLayer) return;
  footLayer.clearLayers();
  droneFiles().forEach((f, i) => {
    L.geoJSON(f.footprint, { style: { color: i ? "#10b981" : "#8b5cf6", weight: 2, dashArray: "5 4", fillOpacity: 0.05 }, interactive: false })
      .addTo(footLayer);
    if (f.layer) L.tileLayer(`/tiles/${f.layer}/{z}/{x}/{y}.png`, { maxZoom: 22, maxNativeZoom: 21, bounds: L.latLngBounds(f.bounds), opacity: 0.9 }).addTo(footLayer);
  });
  refreshAoiHint();
}

function refreshAoiHint() {
  const d = anyDrone();
  $("#useDroneAoi").hidden = !droneFiles().length;
  $("#aoiLimitHint").innerHTML = d ? "โดรน: เลือกได้ทั้งภาพ (โปรแกรมปรับความละเอียดให้เอง)" : "ดาวเทียม: ไม่เกิน <b>15 × 15 กม.</b>";
}

function useDroneAoi() {
  const fs = droneFiles();
  if (!fs.length) return;
  // ใช้กรอบสี่เหลี่ยมของส่วนซ้อนทับ (คำนวณจริงที่ backend อีกครั้ง)
  let b = L.latLngBounds(fs[0].bounds);
  fs.slice(1).forEach((f) => {
    const o = L.latLngBounds(f.bounds);
    b = L.latLngBounds([Math.max(b.getSouth(), o.getSouth()), Math.max(b.getWest(), o.getWest())],
      [Math.min(b.getNorth(), o.getNorth()), Math.min(b.getEast(), o.getEast())]);
  });
  const geom = fs.length === 1 ? fs[0].footprint : L.rectangle(b).toGeoJSON().geometry;
  aoiLayer.clearLayers();
  L.geoJSON(geom, { style: { color: "#f4a300", weight: 3, fillOpacity: 0.08 } }).addTo(aoiLayer);
  mapAoi.fitBounds(b.pad(0.1));
  setAoi(geom); invalidateResult();
}

// ---------------------------------------------------------------------------
// ค้นหาสถานที่ / พิกัด (ช่อง "ค้นหาสถานที่ / พิกัด" ในขั้นที่ 2)
// พิมพ์ชื่อ → รายการแนะนำจาก OpenStreetMap · พิมพ์ MGRS/UTM/ละติจูด-ลองจิจูด → ไปที่พิกัดทันที
// ---------------------------------------------------------------------------
const GEO = { items: [], sel: -1, timer: null, seq: 0 };
const looksCoord = (q) => /^[\d\s.,°'"NSEWnsew+-]+$/.test(q) || /^\d{1,2}\s*[C-Xc-x]\s*[A-Za-z]{2}[\s\d]*$/.test(q);

function initPlaceSearch() {
  const inp = $("#gotoInput");
  inp.addEventListener("input", () => {
    clearTimeout(GEO.timer);
    const q = inp.value.trim();
    if (q.length < 2 || looksCoord(q)) { hidePlaces(); return; }
    GEO.timer = setTimeout(() => suggestPlaces(q), 350);
  });
  inp.addEventListener("keydown", (e) => {
    const open = !$("#geoList").hidden && GEO.items.length;
    if (e.key === "ArrowDown" && open) { e.preventDefault(); markPlace(Math.min(GEO.sel + 1, GEO.items.length - 1)); }
    else if (e.key === "ArrowUp" && open) { e.preventDefault(); markPlace(Math.max(GEO.sel - 1, 0)); }
    else if (e.key === "Escape") hidePlaces();
    else if (e.key === "Enter") {
      e.preventDefault();
      if (open && GEO.sel >= 0) pickPlace(GEO.items[GEO.sel]); else gotoCoord();
    }
  });
  inp.addEventListener("blur", () => setTimeout(hidePlaces, 200));
}

function geoRef() {
  if (!mapAoi || mapAoi.getZoom() < 9) return "";
  const c = mapAoi.getCenter();
  return `&lat=${c.lat.toFixed(3)}&lon=${c.lng.toFixed(3)}`;
}

async function suggestPlaces(q) {
  const seq = ++GEO.seq;
  try {
    const r = await api(`/api/geocode?mode=suggest&q=${encodeURIComponent(q)}${geoRef()}`);
    if (seq === GEO.seq && $("#gotoInput").value.trim() === q) showPlaces(r.results);
  } catch (e) { /* ระหว่างพิมพ์ไม่ต้องแจ้งเตือน */ }
}

function showPlaces(items, note) {
  GEO.items = items; GEO.sel = -1;
  const box = $("#geoList");
  box.innerHTML = items.length
    ? items.map((p, i) => `<div class="geo-item" data-i="${i}"><b>${esc(p.name)}</b><small>${esc(p.detail)}</small></div>`).join("")
    : `<div class="geo-note">${esc(note || "ไม่พบสถานที่")}</div>`;
  box.querySelectorAll(".geo-item").forEach((el) => {
    el.onmousedown = (e) => { e.preventDefault(); pickPlace(GEO.items[+el.dataset.i]); };
  });
  box.hidden = false;
}

function markPlace(i) {
  GEO.sel = i;
  $$("#geoList .geo-item").forEach((el, k) => el.classList.toggle("on", k === i));
  const el = $(`#geoList .geo-item[data-i="${i}"]`);
  if (el) el.scrollIntoView({ block: "nearest" });
}

function hidePlaces() { $("#geoList").hidden = true; GEO.sel = -1; }

function pickPlace(p) {
  hidePlaces();
  GEO.seq++;   // ไม่ต้องแสดงรายการแนะนำที่ตอบกลับมาทีหลัง
  $("#gotoInput").value = p.name;
  const b = p.bbox;   // [s, w, n, e]
  if (b && (b[2] - b[0] > 0.002 || b[3] - b[1] > 0.002)) mapAoi.fitBounds([[b[0], b[1]], [b[2], b[3]]], { maxZoom: 16 });
  else mapAoi.setView([p.lat, p.lon], 16);
  L.popup().setLatLng([p.lat, p.lon]).setContent(coordHtml({ lat: p.lat, lon: p.lon }, esc(p.name))).openOn(mapAoi);
}

async function gotoCoord() {
  const q = $("#gotoInput").value.trim();
  if (!q) return;
  hidePlaces();
  if (looksCoord(q)) {
    try {
      const r = await withBusy("กำลังค้นหาพิกัด", "", () => api(`/api/parse_coord?q=${encodeURIComponent(q)}`));
      mapAoi.setView([r.lat, r.lon], 15);
      L.popup().setLatLng([r.lat, r.lon]).setContent(coordHtml(r, "ตำแหน่งที่ค้นหา")).openOn(mapAoi);
      return;
    } catch (e) { /* อาจเป็นชื่อสถานที่ที่มีตัวเลข → ลองค้นชื่อ */ }
  }
  try {
    GEO.seq++;
    const r = await withBusy("กำลังค้นหาสถานที่", q, () => api(`/api/geocode?mode=search&q=${encodeURIComponent(q)}${geoRef()}`));
    const one = r.results.length === 1 && r.results[0].name.replace(/\s/g, "").includes(q.replace(/\s/g, "").slice(0, 4));
    if (one) pickPlace(r.results[0]);
    else showPlaces(r.results, "ไม่พบสถานที่ ลองพิมพ์ชื่ออื่น หรือใส่ชื่ออำเภอ/จังหวัดต่อท้าย");
  } catch (e) { toast(e.message, 4000); }
}

async function setAoi(geom) {
  S.aoi = geom; S.aoiCheck = null; S.picks = { old: null, new: null };
  const box = $("#aoiInfo");
  box.classList.remove("bad", "good");
  if (!geom) { box.innerHTML = `<div class="muted">ยังไม่ได้เลือกพื้นที่</div>`; updateNav(); return; }
  box.innerHTML = "กำลังคำนวณขนาด…";
  try {
    const c = await withBusy("กำลังตรวจสอบพื้นที่", "คำนวณขนาดพื้นที่ที่เลือก", () => api("/api/aoi/check", { aoi: geom, drone: anyDrone() }));
    S.aoiCheck = c;
    box.classList.add(c.ok ? "good" : "bad");
    const big = c.area_km2 < 1 ? `${fmt(c.area_km2 * 1e6, 0)} ตร.ม.` : `${fmt(c.width_km, 1)} × ${fmt(c.height_km, 1)} กม.`;
    box.innerHTML = `<div class="card-title">${c.ok ? "พื้นที่ที่เลือก" : (c.area_km2 * 1e6 < 100 ? "พื้นที่เล็กเกินไป" : "พื้นที่ใหญ่เกินไป")}</div>
      <div class="big-num">${big}</div><div>${fmt(c.area_km2, 3)} ตร.กม. (ประมาณ ${fmt(c.area_rai, 0)} ไร่)</div>
      ${c.ok ? "" : `<div style="color:var(--danger);margin-top:6px">${c.message}</div>`}`;
  } catch (e) { box.textContent = e.message; }
  updateNav();
}

// ---------------------------------------------------------------------------
// ขั้นที่ 3: ประมวลผล
// ---------------------------------------------------------------------------
function sideText(k) {
  const s = S.src[k];
  if (s.kind === "drone") return `โดรน ${s.date ? dateTH(s.date) : ""} · ${s.ortho ? s.ortho.name : "-"}${s.dsm ? " + DSM" : ""}`;
  return `ดาวเทียม ${periodText(getPeriod(k))}${S.picks[k] ? ` (เลือกเอง ${S.picks[k].length} ภาพ)` : ""}`;
}

function renderSummary() {
  const c = S.aoiCheck || {};
  const sensor = { auto: "อัตโนมัติ (Sentinel-2 + Landsat)", S2: "Sentinel-2", LS: "Landsat 8/9" }[$("input[name=sensor]:checked").value];
  let rows;
  if (S.mode === "timeseries") {
    rows = `<div class="row"><b>ย้อนหลัง</b><span>พ.ศ. ${+$("#ts_y1").value + BE} – ${+$("#ts_y2").value + BE} · เดือน ${TH_MONTHS[$("#ts_m1").value - 1]}–${TH_MONTHS[$("#ts_m2").value - 1]} ทุกปี</span></div>`;
  } else {
    rows = `<div class="row"><b>ภาพเก่า</b><span>${sideText("old")}</span></div>
      <div class="row"><b>ภาพใหม่</b><span>${sideText("new")}</span></div>`;
    if (anySat()) rows += `<div class="row"><b>ดาวเทียม</b><span>${sensor}</span></div>`;
  }
  $("#jobSummary").innerHTML = `<div class="card-title">สรุปงาน</div>${rows}
    <div class="row"><b>พื้นที่</b><span>${fmt(c.area_km2 || 0, 3)} ตร.กม. (${fmt(c.area_rai || 0, 0)} ไร่)</span></div>`;
  const ts = S.mode === "timeseries";
  $("#optSr").hidden = ts || !anySat();
  $("#optGeoai").hidden = ts || !anyDrone();
  $("#optMinSat").hidden = ts || anyDrone() && S.src.old.kind === "drone" && S.src.new.kind === "drone";
  $("#optMinDrone").hidden = ts || !(S.src.old.kind === "drone" && S.src.new.kind === "drone");
  $("#scenePick").hidden = ts || !(S.src.old.kind === "sat" && S.src.new.kind === "sat");
  $("#doShore").closest("label").hidden = ts;
}

async function loadScenes() {
  $("#sceneStatus").textContent = "กำลังค้นหา… (อาจใช้เวลาสักครู่ถ้าเน็ตช้า)";
  $("#loadScenes").disabled = true;
  const sensor = $("input[name=sensor]:checked").value;
  try {
    const [o, n] = await withBusy("กำลังค้นหาภาพดาวเทียม", "ค้นหาภาพห้วงเวลาเก่าและใหม่ (อาจใช้เวลาสักครู่ถ้าเน็ตช้า)", () => Promise.all([
      api("/api/scenes", { aoi: S.aoi, period: getPeriod("old"), sensor }),
      api("/api/scenes", { aoi: S.aoi, period: getPeriod("new"), sensor }),
    ]));
    fillScenes("old", o.scenes); fillScenes("new", n.scenes);
    $("#sceneStatus").textContent = `พบภาพเก่า ${o.scenes.length} วัน, ภาพใหม่ ${n.scenes.length} วัน (เรียงจากเมฆน้อยไปมาก)`;
  } catch (e) {
    $("#sceneStatus").textContent = "ค้นหาไม่สำเร็จ: " + e.message;
  } finally { $("#loadScenes").disabled = false; }
}

function fillScenes(k, list) {
  const box = $(k === "old" ? "#scenesOld" : "#scenesNew");
  box.innerHTML = list.length ? "" : `<div class="muted">ไม่พบภาพ</div>`;
  list.forEach((s) => {
    const d = document.createElement("div");
    d.className = "scene";
    d.innerHTML = `${s.preview ? `<img loading="lazy" src="${s.preview}" onerror="this.style.visibility='hidden'">` : `<img>`}
      <div class="meta"><b>${dateTH(s.date)}</b><br>${s.sensor} · เมฆ ${fmt(s.cloud, 0)}%</div>`;
    d.dataset.key = s.key;
    d.onclick = () => {
      d.classList.toggle("sel");
      const sel = $$(".scene.sel", box).map((x) => x.dataset.key);
      S.picks[k] = sel.length ? sel : null;
      renderSummary();
    };
    box.appendChild(d);
  });
  S.picks[k] = null;
}

function buildRequest() {
  const base = {
    mode: S.mode, aoi: S.aoi, sensor: $("input[name=sensor]:checked").value,
    sensitivity: +$("#sensitivity").value, min_area_rai: +$("#minArea").value, drone_min_m2: +$("#minDrone").value,
    use_ai: $("#useAi").checked, detect_buildings: anyDrone() && $("#detBld").checked, detect_objects: anyDrone() && $("#detObj").checked,
    shoreline: $("#doShore").checked,
  };
  if (S.mode === "timeseries") {
    base.ts = { y1: +$("#ts_y1").value, y2: +$("#ts_y2").value, m1: +$("#ts_m1").value, m2: +$("#ts_m2").value };
    return base;
  }
  ["old", "new"].forEach((k) => {
    const s = S.src[k];
    base[k] = s.kind === "drone"
      ? { kind: "drone", drone_id: s.ortho && s.ortho.id, dsm_id: s.dsm ? s.dsm.id : null, date: s.date || null }
      : { kind: "sat", ...getPeriod(k), picks: S.picks[k] };
  });
  return base;
}

let pollTimer = null;
async function runJob() {
  $("#errorBox").hidden = true;
  try { await withBusy("กำลังเริ่มประมวลผล", "", () => api("/api/process", buildRequest())); } catch (e) { showError(e.message); return; }
  $("#runBtn").hidden = true; $("#cancelBtn").hidden = false; $("#progressCard").hidden = false;
  S.running = true; updateNav();
  Busy.show("กำลังวิเคราะห์การเปลี่ยนแปลง", "เตรียมข้อมูล…", { instant: true, onCancel: () => api("/api/cancel", {}).catch(() => {}) });
  Busy.set(0);
  pollTimer = setInterval(poll, 800);
}

async function poll() {
  if (poll.lock || !S.running) return;   // กันเรียกซ้อนกันตอนเครือข่ายช้า
  poll.lock = true;
  try { await pollOnce(); } finally { poll.lock = false; }
}

async function pollOnce() {
  let s;
  try { s = await api("/api/status"); } catch (e) { return; }
  $("#progBar").style.width = `${Math.round(s.progress * 100)}%`;
  $("#progPct").textContent = `${Math.round(s.progress * 100)}% · ${Math.floor(s.elapsed / 60)}:${String(s.elapsed % 60).padStart(2, "0")}`;
  $("#progStep").textContent = s.step || "";
  $("#progLog").textContent = (s.log || []).join("\n");
  Busy.set(s.progress, s.step || "กำลังประมวลผล…");
  Busy.log(s.log || []);
  if (s.state === "running") return;
  clearInterval(pollTimer);
  if (s.state === "done") Busy.set(1, "เปิดผลลัพธ์…");
  try { if (s.state === "done") S.result = await api("/api/result"); } finally { Busy.hide(); }
  S.running = false;
  $("#runBtn").hidden = false; $("#cancelBtn").hidden = true;
  if (s.state === "done") {
    S.maxStep = 4;
    goStep(4);
    showResult();
  } else if (s.state === "error") showError(s.error || "เกิดข้อผิดพลาด");
  else if (s.state === "cancelled") toast("ยกเลิกแล้ว");
  updateNav();
}

function showError(msg) { const e = $("#errorBox"); e.hidden = false; e.textContent = msg; }

// ---------------------------------------------------------------------------
// ขั้นที่ 4: ผลลัพธ์
// ---------------------------------------------------------------------------
let mapRes, mapRes2, oldLyr, newLyr, newLyr2, chgLyr, chgLyr2, swipe, objLyr, shoreLyr, zoneLyr, pinLyr, measureLyr, tsLyr, tsShoreLyr;
let shoreOldG, shoreNewG, islandG;
const vis = (k) => S.vis[k] !== false;

function initResultMap() {
  mapRes = L.map("mapRes", { zoomControl: true, maxZoom: 22 });
  mapRes2 = L.map("mapRes2", { zoomControl: false, maxZoom: 22, attributionControl: false });
  [mapRes, mapRes2].forEach((m) => {
    m.createPane("oldPane").style.zIndex = 250;
    m.createPane("newPane").style.zIndex = 260;
    m.createPane("gisRaster").style.zIndex = 300;
    m.createPane("labels").style.zIndex = 450;
    m.getPane("labels").style.pointerEvents = "none";
    makeBase(m);
  });
  addCoordTools(mapRes);
  mapRes._grid = new MgrsGrid(mapRes);
  if (S.settings.grid) mapRes._grid.enable(true);
  initSketch(mapRes);
  let syncing = false;
  const sync = (a, b) => a.on("move", () => {
    if (syncing || $("#mapRes2").hidden) return;
    syncing = true; b.setView(a.getCenter(), a.getZoom(), { animate: false }); syncing = false;
  });
  sync(mapRes, mapRes2); sync(mapRes2, mapRes);
  swipe = new Swipe(mapRes);
  pinLyr = L.layerGroup().addTo(mapRes);
  measureLyr = L.layerGroup().addTo(mapRes);

  $$("#viewMode button").forEach((b) => b.onclick = () => setViewMode(b.dataset.mode));
  initLayerPanel();
  $$("#resTabs button").forEach((b) => b.onclick = () => openTab(b.dataset.tab));
  $("#importBtn").onclick = importGis;
  $$(".exp-btn").forEach((b) => b.onclick = () => doExport(b.dataset.exp, b));
  $("#linePrev").onclick = () => previewLine();
  $("#kmzBtn").onclick = doKmz;
  $("#pinBtn").onclick = () => setTool(mapRes._tool === "pin" ? null : "pin");
  $("#measureBtn").onclick = () => setTool(mapRes._tool === "measure" ? null : "measure");
  $("#clearMeasure").onclick = () => { measure.pts = []; drawMeasure(); };
  $("#copyPins").onclick = () => copyText(S.pins.map((p) => `${p.name}\t${Geo.mgrs(p.lat, p.lon, 5)}\t${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}`).join("\n") || "-");
  $("#zoneDraw").onclick = drawZoneLine;
  $("#zoneRun").onclick = runZone;
  mapRes.on("click", onMapClick);
  mapRes.on("dblclick", (e) => { if (mapRes._tool === "measure") { L.DomEvent.stop(e); setTool(null); } });
  mapRes.on("zoomend", () => $("#mapRes").classList.toggle("hide-labels", mapRes.getZoom() < 10));
  $("#tsSlider").oninput = () => showTsYear(+$("#tsSlider").value);
  $("#tsPlay").onclick = toggleTsPlay;
  $("#tsShore").onchange = () => showTsYear(+$("#tsSlider").value);
  initDrop();
}

// ---------------------------------------------------------------------------
// แผงชั้นข้อมูลบนแผนที่ (เปิด/ปิดทุกชั้น)
// ---------------------------------------------------------------------------
function initLayerPanel() {
  // วางไว้มุมขวาบนของพื้นที่แผนที่ทั้งหมด (โหมด 2 จอก็ไม่ทับแถบเครื่องมือ)
  const d = document.createElement("div");
  d.className = "lp";
  d.innerHTML = `<div class="lp-head"><b>ชั้นข้อมูล</b><button class="lp-btn" data-act="fold">ย่อ</button></div><div class="lp-body"></div>`;
  L.DomEvent.disableClickPropagation(d);
  L.DomEvent.disableScrollPropagation(d);
  $("#page4 .map-wrap").appendChild(d);
  S.lp = d;
  $("[data-act=fold]", S.lp).onclick = (e) => {
    const body = $(".lp-body", S.lp);
    body.hidden = !body.hidden;
    e.target.textContent = body.hidden ? "แสดง" : "ย่อ";
  };
}

function lpRow(key, label, on, opts = {}) {
  const sw = opts.color ? `<span class="lp-sw" style="background:${opts.color}"></span>` : "";
  return `<label class="lp-row ${opts.sub ? "sub" : ""} ${opts.disabled ? "dis" : ""}"><input type="checkbox" data-k="${key}" ${on ? "checked" : ""} ${opts.disabled ? "disabled" : ""}>${sw}<span>${label}</span>${opts.extra || ""}</label>`;
}

function renderLayerPanel() {
  if (!S.lp || !S.result) return;
  const R = S.result, body = $(".lp-body", S.lp);
  const base = S.settings.base || "hybrid";
  let h = `<div class="lp-sec">แผนที่พื้นหลัง</div>` + Object.entries(BASEMAPS).map(([k, v]) =>
    `<label class="lp-row"><input type="radio" name="lpbase" value="${k}" ${k === base ? "checked" : ""}><span>${v}</span></label>`).join("");
  h += `<div class="lp-sec">ผลการวิเคราะห์ <span class="lp-all"><button class="lp-btn" data-act="all-on">เปิดทั้งหมด</button><button class="lp-btn" data-act="all-off">ปิดทั้งหมด</button></span></div>`;
  if (R.mode === "pair") {
    h += `<div class="lp-row note">ภาพเก่า/ใหม่ เลือกจากแถบด้านบน (เลื่อนเทียบ / 2 จอ / เก่า / ใหม่)</div>`;
    const cls = R.summary.filter((c) => c.count);
    h += lpRow("chg", `จุดเปลี่ยนแปลง (${R.changes.features.length})`, vis("chg"));
    cls.forEach((c) => (h += lpRow(`cls:${c.cls}`, `${c.name} (${c.count})`, S.classOn[c.cls] !== false, { sub: true, color: c.color, disabled: !vis("chg") })));
    if (R.objects) {
      const which = S.aiWhich || "new";
      const sm = (R.objects[which] || { summary: [] }).summary;
      h += lpRow("obj", `วัตถุที่ AI ตรวจพบ (ภาพ${which === "old" ? "เก่า" : "ใหม่"})`, vis("obj"));
      sm.forEach((s) => (h += lpRow(`objcls:${s.cls}`, `${s.name} (${s.count})`, S.objOn[s.cls] !== false, { sub: true, color: s.color, disabled: !vis("obj") })));
    }
  }
  if (R.shoreline) {
    h += lpRow("shore_old", "แนวน้ำ/ตลิ่ง เดิม", vis("shore_old"), { color: "#ffd60a" });
    h += lpRow("shore_new", "แนวน้ำ/ตลิ่ง ใหม่", vis("shore_new"), { color: "#00e5ff" });
    h += lpRow("islands", `เกาะ / ดอน (${R.shoreline.islands.length})`, vis("islands"), { color: "#c49a6c" });
  }
  if (zoneLyr) h += lpRow("zone", "แนวกันชน", vis("zone"), { color: "#ff0000" });
  h += lpRow("aoi", "ขอบเขตพื้นที่วิเคราะห์", vis("aoi"), { color: "#f4a300" });
  h += `<div class="lp-sec">เครื่องมือ</div>`;
  h += lpRow("grid", "กริด MGRS", !!S.settings.grid);
  h += lpRow("pins", `หมุด (${S.pins.length})`, vis("pins"), { color: "#d1242f" });
  h += lpRow("measure", "เส้นวัดระยะ", vis("measure"));
  if (S.gis.length) {
    h += `<div class="lp-sec">ข้อมูลที่นำเข้า</div>`;
    S.gis.forEach((g) => (h += lpRow(`gis:${g.id}`, g.name, g.visible, { color: g.type === "raster" ? "#8c959f" : g.color })));
  }
  body.innerHTML = h;
  $$("input[name=lpbase]", body).forEach((r) => r.onchange = () => {
    applyBase(r.value);
  });
  $$("input[data-k]", body).forEach((cb) => cb.onchange = () => setLayerVis(cb.dataset.k, cb.checked));
  $("[data-act=all-on]", body).onclick = () => setAllVis(true);
  $("[data-act=all-off]", body).onclick = () => setAllVis(false);
}

function setLayerVis(k, on) {
  const toggle = (lyr, m = mapRes) => lyr && (on ? lyr.addTo(m) : m.removeLayer(lyr));
  if (k.startsWith("cls:")) { S.classOn[+k.slice(4)] = on; renderLegend(); refreshChanges(); }
  else if (k.startsWith("objcls:")) { S.objOn[k.slice(7)] = on; refreshObjects(); }
  else if (k.startsWith("gis:")) {
    const g = S.gis.find((x) => x.id === k.slice(4));
    if (g) { g.visible = on; toggle(g.layer); renderLayerList(); }
  } else if (k === "grid") { S.settings.grid = on; saveSettings(); mapRes._grid.enable(on); }
  else {
    S.vis[k] = on;
    if (k === "chg") refreshChanges();
    else if (k === "obj") refreshObjects();
    else if (k === "shore_old") toggle(shoreOldG);
    else if (k === "shore_new") toggle(shoreNewG);
    else if (k === "islands") toggle(islandG);
    else if (k === "zone") toggle(zoneLyr);
    else if (k === "pins") toggle(pinLyr);
    else if (k === "measure") toggle(measureLyr);
    else if (k === "aoi") S.aoiOutline.forEach((l, i) => toggle(l, i ? mapRes2 : mapRes));
  }
  renderLayerPanel();
}

function setAllVis(on) {
  ["chg", "obj", "shore_old", "shore_new", "islands", "zone", "aoi", "pins", "measure"].forEach((k) => (S.vis[k] = on));
  Object.keys(S.classOn).forEach((c) => (S.classOn[c] = on));
  Object.keys(S.objOn).forEach((c) => (S.objOn[c] = on));
  S.gis.forEach((g) => { g.visible = on; on ? g.layer.addTo(mapRes) : mapRes.removeLayer(g.layer); });
  const t = (l, m = mapRes) => l && (on ? l.addTo(m) : m.removeLayer(l));
  [shoreOldG, shoreNewG, islandG, zoneLyr, pinLyr, measureLyr].forEach((l) => t(l));
  (S.aoiOutline || []).forEach((l, i) => t(l, i ? mapRes2 : mapRes));
  S.settings.grid = on; saveSettings(); mapRes._grid.enable(on);
  if (S.result && S.result.mode === "pair") { renderLegend(); refreshChanges(); refreshObjects(); }
  renderLayerList(); renderLayerPanel();
}

// tile ของผลลัพธ์โหลดไม่ได้: ตรวจว่าเซิร์ฟเวอร์ยังมีผลลัพธ์อยู่ไหม (เริ่มใหม่ = ข้อมูลในหน่วยความจำหาย)
let _lostChecked = 0;
async function checkLayerLost(ev) {
  if (Date.now() - _lostChecked < 30000) return;
  _lostChecked = Date.now();
  const r = await fetch(ev.tile.src, { cache: "no-store" }).catch(() => null);
  if (r && r.status === 404) {
    modal("ผลลัพธ์บนเซิร์ฟเวอร์หายไป",
      "เซิร์ฟเวอร์ถูกเริ่มใหม่ (เช่น ปิด-เปิดโปรแกรม หรือแก้โค้ดในโหมดพัฒนา) ภาพผลลัพธ์บนแผนที่จึงแสดงไม่ครบ กรุณากดประมวลผลใหม่");
  }
}

function openTab(name) {
  $$("#resTabs button").forEach((x) => x.classList.toggle("on", x.dataset.tab === name));
  $$(".tab-body").forEach((t) => (t.hidden = t.id !== `tab-${name}`));
  if (name === "exp") { renderKmzItems(); initLineArea(); }
  if (name === "zone") renderZoneLayers();
}

class Swipe {
  constructor(map) {
    this.map = map; this.pos = 0.5; this.on = false;
    const d = L.DomUtil.create("div", "swipe-divider", map.getContainer());
    d.innerHTML = `<div class="swipe-handle"></div>`;
    this.el = d; d.style.display = "none";
    L.DomEvent.disableClickPropagation(d);
    let drag = false;
    const move = (x) => {
      const r = map.getContainer().getBoundingClientRect();
      this.pos = Math.min(0.98, Math.max(0.02, (x - r.left) / r.width));
      this.update();
    };
    d.addEventListener("pointerdown", (e) => { drag = true; d.setPointerCapture(e.pointerId); map.dragging.disable(); });
    d.addEventListener("pointermove", (e) => { if (drag) move(e.clientX); });
    d.addEventListener("pointerup", () => { drag = false; map.dragging.enable(); });
    map.on("move zoom resize", () => this.update());
  }
  enable(v) { this.on = v; this.el.style.display = v ? "" : "none"; this.update(); }
  update() {
    const pane = this.map.getPane("newPane");
    const size = this.map.getSize();
    if (!this.on) { pane.style.clip = ""; return; }
    const x = size.x * this.pos;
    this.el.style.left = `${x}px`;
    const nw = this.map.containerPointToLayerPoint([0, 0]);
    const se = this.map.containerPointToLayerPoint(size);
    pane.style.clip = `rect(${nw.y}px, ${se.x}px, ${se.y}px, ${nw.x + x}px)`;
    $(".swipe-tag.left").style.display = this.pos > 0.12 ? "" : "none";
    $(".swipe-tag.right").style.display = this.pos < 0.88 ? "" : "none";
  }
}

function setViewMode(mode) {
  S.viewMode = mode;
  $$("#viewMode button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
  const dual = mode === "dual";
  $("#mapRes2").hidden = !dual;
  $("#mapsBox").classList.toggle("dual", dual);
  const show = (m, l, v) => l && (v ? l.addTo(m) : m.removeLayer(l));
  show(mapRes, oldLyr, mode === "swipe" || mode === "old" || dual);
  show(mapRes, newLyr, mode === "swipe" || mode === "new");
  swipe.enable(mode === "swipe");
  $$(".swipe-tag").forEach((t) => (t.style.display = mode === "swipe" ? "" : "none"));
  if (dual) {
    show(mapRes2, newLyr2, true);
    setTimeout(() => { mapRes.invalidateSize(); mapRes2.invalidateSize(); mapRes2.setView(mapRes.getCenter(), mapRes.getZoom(), { animate: false }); }, 50);
  } else setTimeout(() => mapRes.invalidateSize(), 50);
  refreshChanges();
}

function clearResultLayers() {
  [oldLyr, newLyr, newLyr2, chgLyr, chgLyr2, objLyr, shoreLyr, zoneLyr, tsLyr, tsShoreLyr].forEach((l) => l && l._map && l._map.removeLayer(l));
  oldLyr = newLyr = newLyr2 = chgLyr = chgLyr2 = objLyr = shoreLyr = zoneLyr = tsLyr = tsShoreLyr = null;
  if (S.aoiOutline) S.aoiOutline.forEach((l) => l.remove());
}

function showResult() {
  const R = S.result;
  if (!mapRes) initResultMap();
  clearResultLayers();
  S.classOn = {}; Object.keys((S.info && S.info.classes) || {}).forEach((k) => (S.classOn[k] = true));
  const b = L.latLngBounds(R.bounds);
  S.aoiOutline = [mapRes, mapRes2].map((m) => L.geoJSON(R.aoi, { style: { color: "#f4a300", weight: 2, dashArray: "6 4", fill: false }, interactive: false }).addTo(m));
  mapRes.invalidateSize();
  mapRes.fitBounds(b);
  const ts = R.mode === "timeseries";
  $(".view-toolbar").hidden = ts;
  S.objOn = {};
  if (!vis("aoi")) S.aoiOutline.forEach((l) => l.remove());
  $("#tsBar").hidden = !ts;
  $("#resTabs button[data-tab=ts]").hidden = !ts;
  $("#resTabs button[data-tab=ai]").hidden = ts || !R.objects;
  $("#resTabs button[data-tab=chg]").hidden = ts;
  $("#resTabs button[data-tab=shore]").hidden = !R.shoreline;
  $("#resTabs button[data-tab=zone]").hidden = ts;
  if (ts) {
    swipe.enable(false); $$(".swipe-tag").forEach((t) => (t.style.display = "none"));
    renderTimeseries(); renderShore(); openTab("ts"); renderLayerPanel();
    return;
  }
  const opt = (pane, k) => ({ pane, maxZoom: 22, maxNativeZoom: R.kinds[k] === "drone" ? 22 : 18, bounds: b.pad(0.02) });
  oldLyr = L.tileLayer(`/tiles/${R.layers.old}/{z}/{x}/{y}.png`, opt("oldPane", "old"));
  newLyr = L.tileLayer(`/tiles/${R.layers.new}/{z}/{x}/{y}.png`, opt("newPane", "new"));
  newLyr2 = L.tileLayer(`/tiles/${R.layers.new}/{z}/{x}/{y}.png`, opt("newPane", "new"));
  [oldLyr, newLyr, newLyr2].forEach((l) => l.on("tileerror", checkLayerLost));
  setViewMode("swipe");
  $("#tagOld").textContent = R.old.label;
  $("#tagNew").textContent = R.new.label;
  const sideHtml = (k) => {
    const s = R[k];
    const extra = s.kind === "drone" ? `${s.file || ""} · ${fmt((s.gsd || 0) * 100, 1)} ซม.` : `${(s.sensors || []).join(", ")} · ${(s.scenes || []).length} ภาพ`;
    return `<div>${k === "old" ? "เก่า" : "ใหม่"}: <b>${s.label}</b> · ${extra}</div>`;
  };
  const reg = R.registration ? `<div class="muted">จัดตำแหน่งภาพโดรน: เลื่อน ${R.registration.dx.toFixed(2)} ม. ตอ., ${R.registration.dy.toFixed(2)} ม. เหนือ ${R.registration.ok ? "" : "(ไม่มั่นใจ)"}</div>` : "";
  $("#resHead").innerHTML = `<div class="ttl">ผลการเปรียบเทียบ</div>${sideHtml("old")}${sideHtml("new")}
    <div class="muted">${R.use_ai ? "ภาพดาวเทียม AI 2.5 ม." : ""} ${R.device && R.device !== "-" ? "· AI: " + R.device : ""} · พื้นที่ ${fmt(R.area.area_rai, 0)} ไร่</div>
    ${reg}<div class="muted">ศูนย์กลาง ${fmtName()}: <b>${fmtCoord(R.center)}</b></div>`;
  const w = $("#resWarn");
  const warns = [...R.warnings];
  w.hidden = !warns.length; w.innerHTML = warns.join("<br>");
  renderLegend(); refreshChanges(); refreshObjects(); renderAi(); renderShore();
  $("#zoneBody").innerHTML = "";
  openTab("chg");
  renderLayerPanel();
}

function renderLegend() {
  const R = S.result;
  $("#legend").innerHTML = R.summary.filter((c) => c.count).map((c) => `
    <div class="leg ${S.classOn[c.cls] ? "" : "off"}" data-cls="${c.cls}">
      <span class="sw" style="border-color:${c.color};background:${c.color}44"></span>
      <span>${c.name}</span><span class="n">${c.count} จุด · ${fmtArea(c.area_rai)}</span>
    </div>`).join("") || `<div class="muted">ไม่พบจุดเปลี่ยนแปลง</div>`;
  $$("#legend .leg").forEach((el) => el.onclick = () => {
    const c = +el.dataset.cls; S.classOn[c] = !S.classOn[c]; renderLegend(); refreshChanges(); renderLayerPanel();
  });
}

function refreshChanges() {
  const R = S.result;
  if (!R || R.mode !== "pair") return;
  [chgLyr, chgLyr2].forEach((l) => l && l.remove());
  const feats = R.changes.features.filter((f) => S.classOn[f.properties.cls] !== false);
  const list = $("#featList");
  list.innerHTML = feats.length ? "" : `<div class="muted">ไม่พบจุดเปลี่ยนแปลง${R.changes.features.length ? "ในประเภทที่เลือก" : ""}</div>`;
  if (vis("chg")) {
    const mk = (withLabel) => L.geoJSON({ type: "FeatureCollection", features: feats }, {
      style: (f) => ({ color: f.properties.color, weight: 2.5, fillColor: f.properties.color, fillOpacity: 0.15 }),
      onEachFeature: (f, l) => {
        const p = f.properties;
        l.bindPopup(coordHtml(p.center, `#${p.id} ${p.name} · ${fmtArea(p.area_rai)}`));
        if (withLabel) l.bindTooltip(`#${p.id} ${p.name}`, { sticky: true });
      },
    });
    chgLyr = mk(true).addTo(mapRes);
    if (S.viewMode === "dual") chgLyr2 = mk(false).addTo(mapRes2);
  }
  const show = feats.slice(0, 300);
  show.forEach((f) => {
    const p = f.properties;
    const d = document.createElement("div");
    d.className = "feat";
    d.innerHTML = `<div class="id" style="background:${p.color}">${p.id}</div>
      <div><div class="t">${p.name}</div><div>${fmtArea(p.area_rai)} · <span class="cp">${fmtCoord(p.center)}</span></div></div>`;
    d.onclick = () => {
      mapRes.fitBounds(L.geoJSON(f).getBounds().pad(1.5), { maxZoom: 19 });
      chgLyr && chgLyr.eachLayer((x) => { if (x.feature.properties.id === p.id) x.openPopup(); });
    };
    list.appendChild(d);
  });
  if (feats.length > show.length) list.insertAdjacentHTML("beforeend", `<div class="muted">… และอีก ${feats.length - show.length} จุด (ดูทั้งหมดในไฟล์ที่ส่งออก)</div>`);
}

// ---------------- GeoAI ----------------
function refreshObjects() {
  const R = S.result;
  if (objLyr) { objLyr.remove(); objLyr = null; }
  if (!R || !R.objects || !vis("obj")) return;
  objLyr = L.layerGroup().addTo(mapRes);
  const which = S.aiWhich || "new";
  const o = R.objects[which];
  if (!o) return;
  L.geoJSON(o.features, {
    filter: (f) => S.objOn[f.properties.cls] !== false,
    style: (f) => ({ color: f.properties.color, weight: f.properties.cls === "building" ? 1.8 : 2.5, fillColor: f.properties.color, fillOpacity: f.properties.cls === "building" ? 0.12 : 0.35 }),
    onEachFeature: (f, l) => {
      const p = f.properties;
      l.bindPopup(coordHtml(p.center, `${p.name}${p.score ? ` · มั่นใจ ${Math.round(p.score * 100)}%` : ""} · ${fmt(p.area_m2, 0)} ตร.ม.`));
    },
  }).addTo(objLyr);
}

function renderAi() {
  const R = S.result, box = $("#aiBody");
  if (!R.objects) { box.innerHTML = `<div class="muted">ไม่มีผล GeoAI (ต้องใช้ภาพโดรน)</div>`; return; }
  const which = S.aiWhich || "new";
  const sides = Object.keys(R.objects);
  const tabs = sides.map((k) => `<button data-k="${k}" class="${k === which ? "on" : ""}">${k === "old" ? "ภาพเก่า" : "ภาพใหม่"}</button>`).join("");
  const cmp = {};
  sides.forEach((k) => R.objects[k].summary.forEach((s) => { cmp[s.cls] = cmp[s.cls] || { name: s.name, color: s.color }; cmp[s.cls][k] = s.count; }));
  const rows = Object.values(cmp).map((c) => {
    const d = (c.new || 0) - (c.old || 0);
    return `<tr><td><span class="sw2" style="background:${c.color}"></span>${c.name}</td>
      ${sides.includes("old") ? `<td>${c.old || 0}</td>` : ""}${sides.includes("new") ? `<td>${c.new || 0}</td>` : ""}
      ${sides.length === 2 ? `<td class="${d > 0 ? "up" : d < 0 ? "down" : ""}">${d > 0 ? "+" : ""}${d}</td>` : ""}</tr>`;
  }).join("");
  const feats = R.objects[which].features.features;
  box.innerHTML = `<div class="card compact"><div class="card-title">จำนวนวัตถุที่ AI ตรวจพบ</div>
    <table class="tbl"><tr><th>ชนิด</th>${sides.includes("old") ? "<th>เก่า</th>" : ""}${sides.includes("new") ? "<th>ใหม่</th>" : ""}${sides.length === 2 ? "<th>เปลี่ยน</th>" : ""}</tr>${rows || `<tr><td colspan=4 class="muted">ไม่พบวัตถุ</td></tr>`}</table>
    <small class="muted block">อาคาร: UNet++ (WHU) · ยานพาหนะ/เรือ: YOLO11-OBB (DOTA) · ผลจาก AI อาจผิดพลาด ควรตรวจด้วยตาก่อนรายงาน</small></div>
    ${sides.length > 1 ? `<div class="seg mini" id="aiSeg">${tabs}</div>` : ""}
    <div class="feat-list" id="aiList"></div>`;
  $$("#aiSeg button").forEach((b) => b.onclick = () => { S.aiWhich = b.dataset.k; renderAi(); refreshObjects(); renderLayerPanel(); });
  const list = $("#aiList");
  feats.filter((f) => f.properties.cls !== "building").concat(feats.filter((f) => f.properties.cls === "building")).slice(0, 300).forEach((f) => {
    const p = f.properties;
    const d = document.createElement("div");
    d.className = "feat";
    d.innerHTML = `<div class="id" style="background:${p.color}">${p.id}</div>
      <div><div class="t">${p.name}${p.score ? ` <small class="muted">${Math.round(p.score * 100)}%</small>` : ""}</div>
      <div><span class="cp">${fmtCoord(p.center)}</span> · ${fmt(p.area_m2, 0)} ตร.ม.</div></div>`;
    d.onclick = () => mapRes.fitBounds(L.geoJSON(f).getBounds().pad(3), { maxZoom: 21 });
    list.appendChild(d);
  });
}

// ---------------- ตลิ่ง / เกาะ ----------------
function renderShore() {
  const R = S.result, sh = R.shoreline, box = $("#shoreBody");
  [shoreLyr, shoreOldG, shoreNewG, islandG].forEach((l) => l && l.remove());
  shoreLyr = shoreOldG = shoreNewG = islandG = null;
  if (!sh) { box.innerHTML = `<div class="muted">ไม่มีผลวิเคราะห์ตลิ่ง (พื้นที่ไม่มีลำน้ำ หรือไม่ได้เลือก)</div>`; return; }
  shoreOldG = L.layerGroup(); shoreNewG = L.layerGroup(); islandG = L.layerGroup();
  const yrs = sh.years ? [`พ.ศ. ${sh.years[0] + BE}`, `พ.ศ. ${sh.years[1] + BE}`] : ["เก่า", "ใหม่"];
  if (sh.shore_old) L.geoJSON(sh.shore_old, { style: { color: "#ffd60a", weight: 2.5, dashArray: "6 4" }, interactive: false }).addTo(shoreOldG);
  if (sh.shore_new) L.geoJSON(sh.shore_new, { style: { color: "#00e5ff", weight: 2.5 }, interactive: false }).addTo(shoreNewG);
  [["shore_old", shoreOldG], ["shore_new", shoreNewG], ["islands", islandG]].forEach(([k, g]) => vis(k) && g.addTo(mapRes));
  shoreLyr = islandG;
  sh.islands.forEach((r) => {
    const g = r.geom_new || r.geom_old;
    if (g) L.geoJSON(g, { style: { color: "#c49a6c", weight: 2, fillOpacity: 0.1 } })
      .bindPopup(coordHtml(r.center, `${r.name}: ${r.status}<br>${yrs[0]} ${fmt(r.area_old_rai)} ไร่ → ${yrs[1]} ${fmt(r.area_new_rai)} ไร่`))
      .bindTooltip(r.name, { sticky: true }).addTo(islandG);
  });
  const s = sh.shift || {};
  box.innerHTML = `<div class="card compact"><div class="card-title">สรุปตลิ่ง / ลำน้ำ (${yrs[0]} → ${yrs[1]})</div>
    <table class="tbl">
      <tr><td>น้ำรุก / ตลิ่งถูกกัดเซาะ</td><td><b>${fmt(sh.erosion_rai, 1)}</b> ไร่</td></tr>
      <tr><td>ดินงอก / สันดอนเพิ่ม</td><td><b>${fmt(sh.accretion_rai, 1)}</b> ไร่</td></tr>
      <tr><td>พื้นที่น้ำ</td><td>${fmt(sh.water_old_rai, 0)} → ${fmt(sh.water_new_rai, 0)} ไร่</td></tr>
      ${s.mean_m !== undefined ? `<tr><td>ตลิ่งขยับเฉลี่ย / 90%</td><td>${fmt(s.mean_m, 0)} / ${fmt(s.p90_m, 0)} ม.</td></tr>
      <tr><td>ขยับมากสุด</td><td>${fmt(s.max_m, 0)} ม.<br><a href="#" id="maxShift">${fmtCoord(s.max_at)}</a></td></tr>` : ""}
    </table>
    <small class="muted block">เส้นประเหลือง = แนวน้ำเดิม · เส้นฟ้า = แนวน้ำใหม่ · ระดับน้ำต่างกันตามฤดูมีผลต่อแนวตลิ่ง</small></div>
    <div class="card-title" style="margin-top:10px">เกาะ / ดอน (${sh.islands.length})</div>
    <div class="feat-list" id="islandList"></div>`;
  if (s.max_at) $("#maxShift").onclick = (e) => { e.preventDefault(); mapRes.setView([s.max_at.lat, s.max_at.lon], 17); L.popup().setLatLng([s.max_at.lat, s.max_at.lon]).setContent(coordHtml(s.max_at, "ตลิ่งขยับมากสุด")).openOn(mapRes); };
  const list = $("#islandList");
  if (!sh.islands.length) list.innerHTML = `<div class="muted">ไม่พบเกาะกลางน้ำ (ผืนดินที่น้ำล้อมรอบ) ในพื้นที่</div>`;
  sh.islands.forEach((r) => {
    const d = document.createElement("div");
    d.className = "feat";
    const pct = r.change_pct !== null && r.change_pct !== undefined ? ` (${r.change_pct > 0 ? "+" : ""}${fmt(r.change_pct, 1)}%)` : "";
    d.innerHTML = `<div class="id" style="background:#c49a6c">${r.id}</div><div><div class="t">${r.name} · ${r.status}</div>
      <div>${fmt(r.area_old_rai)} → <b>${fmt(r.area_new_rai)}</b> ไร่${pct}</div><div class="cp">${fmtCoord(r.center)}</div></div>`;
    d.onclick = () => { const g = r.geom_new || r.geom_old; if (g) mapRes.fitBounds(L.geoJSON(g).getBounds().pad(0.5)); };
    list.appendChild(d);
  });
}

// ---------------- Time series ----------------
let tsTimer = null;
function renderTimeseries() {
  const T = S.result.timeseries;
  const rows = T.rows.filter((r) => r.ok);
  S.tsRows = rows;
  $("#tsSlider").max = Math.max(rows.length - 1, 0);
  $("#tsSlider").value = rows.length - 1;
  showTsYear(rows.length - 1);
  const W = 360, H = 190, P = 34;
  const ys = rows.map((r) => r.water_rai), ls = rows.map((r) => r.island_rai);
  const maxW = Math.max(...ys, 1), maxI = Math.max(...ls, 1);
  const x = (i) => P + (W - P - 10) * (rows.length > 1 ? i / (rows.length - 1) : 0.5);
  const yW = (v) => H - 24 - (H - 40) * (v / maxW), yI = (v) => H - 24 - (H - 40) * (v / maxI);
  const path = (f, arr) => arr.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${f(v).toFixed(1)}`).join(" ");
  const svg = `<svg viewBox="0 0 ${W} ${H}" class="chart">
    <line x1="${P}" y1="${H - 24}" x2="${W - 10}" y2="${H - 24}" stroke="#ccd"/>
    <path d="${path(yW, ys)}" fill="none" stroke="#2ec4ff" stroke-width="2.5"/>
    <path d="${path(yI, ls)}" fill="none" stroke="#c49a6c" stroke-width="2.5"/>
    ${rows.map((r, i) => `<circle cx="${x(i)}" cy="${yW(r.water_rai)}" r="3.5" fill="#2ec4ff"/><circle cx="${x(i)}" cy="${yI(r.island_rai)}" r="3.5" fill="#c49a6c"/>
      <text x="${x(i)}" y="${H - 8}" font-size="10" text-anchor="middle" fill="#567">${String(r.year + BE).slice(2)}</text>`).join("")}
    <text x="${P}" y="12" font-size="11" fill="#1a9fd0">พื้นที่น้ำ (สูงสุด ${fmt(maxW, 0)} ไร่)</text>
    <text x="${P + 175}" y="12" font-size="11" fill="#a07850">พื้นที่เกาะ (สูงสุด ${fmt(maxI, 0)} ไร่)</text></svg>`;
  const tbl = T.rows.map((r) => r.ok
    ? `<tr data-y="${r.year}"><td>${r.year + BE}</td><td>${fmt(r.water_rai, 0)}</td><td>${r.island_count}</td><td>${fmt(r.island_rai, 1)}</td><td class="muted">${r.sensor}</td></tr>`
    : `<tr><td>${r.year + BE}</td><td colspan="4" class="muted">${r.message}</td></tr>`).join("");
  $("#tsBody").innerHTML = `<div class="card compact"><div class="card-title">แนวโน้มรายปี</div>${svg}</div>
    <table class="tbl"><tr><th>ปี</th><th>น้ำ (ไร่)</th><th>เกาะ</th><th>เกาะ (ไร่)</th><th>ดาวเทียม</th></tr>${tbl}</table>
    <div class="warn small">${S.result.warnings.join("<br>")}</div>`;
  $$("#tsBody tr[data-y]").forEach((tr) => tr.onclick = () => { const i = rows.findIndex((r) => r.year === +tr.dataset.y); $("#tsSlider").value = i; showTsYear(i); });
}

function showTsYear(i) {
  const rows = S.tsRows || [], r = rows[i];
  if (!r) return;
  const b = L.latLngBounds(S.result.timeseries.bounds);
  const lay = L.imageOverlay(`/ts/${r.image}`, b, { opacity: 1, pane: "oldPane" }).addTo(mapRes);
  const prev = tsLyr; tsLyr = lay;
  lay.once("load", () => prev && prev.remove());
  setTimeout(() => prev && prev._map && prev.remove(), 1500);
  if (tsShoreLyr) tsShoreLyr.remove();
  tsShoreLyr = $("#tsShore").checked && r.shore ? L.geoJSON(r.shore, { style: { color: "#00e5ff", weight: 1.8 }, interactive: false }).addTo(mapRes) : null;
  $("#tsYear").textContent = `พ.ศ. ${r.year + BE} · น้ำ ${fmt(r.water_rai, 0)} ไร่ · เกาะ ${fmt(r.island_rai, 1)} ไร่`;
  $$("#tsBody tr[data-y]").forEach((tr) => tr.classList.toggle("sel", +tr.dataset.y === r.year));
}

function toggleTsPlay() {
  if (tsTimer) { clearInterval(tsTimer); tsTimer = null; $("#tsPlay").textContent = "เล่น"; return; }
  $("#tsPlay").textContent = "หยุด";
  tsTimer = setInterval(() => {
    const n = (S.tsRows || []).length;
    if (!n) return;
    const i = (+$("#tsSlider").value + 1) % n;
    $("#tsSlider").value = i; showTsYear(i);
  }, 1400);
}

// ---------------- เครื่องมือ: หมุด / วัดระยะ ----------------
const measure = { pts: [] };

function setTool(t) {
  if (t) skStopAll();
  mapRes._tool = t;
  $("#pinBtn").classList.toggle("active-draw", t === "pin");
  $("#measureBtn").classList.toggle("active-draw", t === "measure");
  $("#mapRes").classList.toggle("crosshair", !!t);
  const hint = $("#toolHint");
  hint.hidden = !t;
  hint.textContent = t === "pin" ? "คลิกบนแผนที่เพื่อปักหมุด (กด 'ปักหมุด' อีกครั้งเพื่อหยุด)"
    : t === "measure" ? "คลิกจุดต่อๆ ไปเพื่อวัดระยะ · ดับเบิลคลิกเพื่อจบ" : "";
  if (t === "measure") { measure.pts = []; drawMeasure(); }
  if (t) openTab("tools");
  mapRes.doubleClickZoom[t === "measure" ? "disable" : "enable"]();
}

async function onMapClick(e) {
  if (mapRes._tool === "pin") {
    const name = await promptText("ปักหมุด", `ชื่อจุด (${fmtCoord({ lat: e.latlng.lat, lon: e.latlng.lng })})`, `จุดที่ ${S.pins.length + 1}`);
    if (name === null) return;
    S.pins.push({ name: name || `จุดที่ ${S.pins.length + 1}`, lat: e.latlng.lat, lon: e.latlng.lng });
    renderPins();
  } else if (mapRes._tool === "measure") {
    const last = measure.pts[measure.pts.length - 1];
    if (last && mapRes.latLngToContainerPoint(last).distanceTo(e.containerPoint) < 6) return;  // ดับเบิลคลิกจบ
    measure.pts.push(e.latlng); drawMeasure();
  } else if (mapRes._tool === "zone") {
    const last = zoneDraft[zoneDraft.length - 1];
    if (last && mapRes.latLngToContainerPoint(last).distanceTo(e.containerPoint) < 6) return;
    zoneDraft.push(e.latlng); drawZoneDraft();
  }
}

function renderPins() {
  pinLyr.clearLayers();
  const list = $("#pinList"); list.innerHTML = "";
  $("#pinCount").textContent = S.pins.length ? `(${S.pins.length})` : "";
  renderLayerPanel();
  S.pins.forEach((p, i) => {
    const m10 = Geo.mgrs(p.lat, p.lon, 5);
    L.circleMarker([p.lat, p.lon], { radius: 6, color: "#fff", weight: 2, fillColor: "#d1242f", fillOpacity: 1 })
      .bindTooltip(p.name, { permanent: true, direction: "right", offset: [6, 0], className: "pin-lab" })
      .bindPopup(coordHtml(p, p.name)).addTo(pinLyr);
    const d = document.createElement("div");
    d.className = "feat";
    d.innerHTML = `<div class="id" style="background:#ff3b30;color:#fff">${i + 1}</div>
      <div><div class="t">${p.name}</div><div class="cp">${fmtCoord(p)}</div>
      <div class="row-btns"><button class="icon-btn" data-a="copy">คัดลอก MGRS</button><button class="icon-btn" data-a="go">ไปที่จุด</button><button class="icon-btn" data-a="del">ลบ</button></div></div>`;
    $("[data-a=copy]", d).onclick = (ev) => { ev.stopPropagation(); copyText(m10); };
    $("[data-a=go]", d).onclick = (ev) => { ev.stopPropagation(); mapRes.setView([p.lat, p.lon], Math.max(mapRes.getZoom(), 17)); };
    $("[data-a=del]", d).onclick = (ev) => { ev.stopPropagation(); S.pins.splice(i, 1); renderPins(); };
    list.appendChild(d);
  });
}

function drawMeasure() {
  measureLyr.clearLayers();
  const pts = measure.pts, out = $("#measureOut");
  if (!pts.length) { out.hidden = true; return; }
  L.polyline(pts, { color: "#ff3b30", weight: 3, dashArray: "8 5", interactive: false }).addTo(measureLyr);
  let total = 0;
  pts.forEach((p, i) => {
    L.circleMarker(p, { radius: 5, color: "#fff", weight: 2, fillColor: "#ff3b30", fillOpacity: 1, interactive: false }).addTo(measureLyr);
    if (i) {
      const { d } = Geo.distBearing(pts[i - 1].lat, pts[i - 1].lng, p.lat, p.lng);
      total += d;
      L.marker(p, { interactive: false, icon: L.divIcon({ className: "measure-lab", html: total >= 1000 ? `${(total / 1000).toFixed(2)} กม.` : `${total.toFixed(0)} ม.`, iconSize: null }) }).addTo(measureLyr);
    }
  });
  const a = pts[0], b = pts[pts.length - 1];
  const { d, brg } = Geo.distBearing(a.lat, a.lng, b.lat, b.lng);
  const ua = Geo.utm(a.lat, a.lng), ub = Geo.utm(b.lat, b.lng, ua.zone);
  const grid = (Math.atan2(ub.E - ua.E, ub.N - ua.N) * 180 / Math.PI + 360) % 360;
  const mil = (deg) => Math.round(deg * 6400 / 360) % 6400;
  out.hidden = false;
  out.innerHTML = `<div class="card-title">ผลการวัด</div>
    <table class="tbl">
      <tr><td>ระยะรวม (ตามเส้น)</td><td><b>${total >= 1000 ? (total / 1000).toFixed(3) + " กม." : total.toFixed(1) + " ม."}</b></td></tr>
      ${pts.length > 1 ? `<tr><td>ระยะตรง จุดแรก→สุดท้าย</td><td>${d >= 1000 ? (d / 1000).toFixed(3) + " กม." : d.toFixed(1) + " ม."}</td></tr>
      <tr><td>มุมภาคทิศจริง</td><td><b>${brg.toFixed(1)}°</b> · <b>${mil(brg)} มิล</b></td></tr>
      <tr><td>มุมภาคกริด (UTM)</td><td>${grid.toFixed(1)}° · ${mil(grid)} มิล</td></tr>` : ""}
      <tr><td>จุดเริ่ม</td><td class="cp">${Geo.mgrs(a.lat, a.lng, 5)}</td></tr>
      ${pts.length > 1 ? `<tr><td>จุดปลาย</td><td class="cp">${Geo.mgrs(b.lat, b.lng, 5)}</td></tr>` : ""}
    </table><small class="muted">มิล = ระบบ 6400 มิล/รอบ · มุมภาคกริดใช้ทิศเหนือกริด UTM</small>`;
}

// ---------------- แนวกันชน ----------------
let zoneDraft = [], zoneDraftLyr = null;
function renderZoneLayers() {
  const sel = $("#zoneLayer"), cur = sel.value;
  sel.innerHTML = `<option value="">วาดเส้นเองบนแผนที่</option>` + S.gis.filter((g) => g.type === "vector")
    .map((g) => `<option value="${g.id}">${g.name}</option>`).join("");
  sel.value = cur;
}
function drawZoneLine() {
  zoneDraft = []; drawZoneDraft();
  mapRes._tool = "zone"; $("#mapRes").classList.add("crosshair");
  $("#toolHint").hidden = false; $("#toolHint").textContent = "คลิกตามแนวเขต ดับเบิลคลิกเพื่อจบ";
  mapRes.doubleClickZoom.disable();
  mapRes.once("dblclick", () => {
    mapRes._tool = null; $("#mapRes").classList.remove("crosshair"); $("#toolHint").hidden = true;
    mapRes.doubleClickZoom.enable(); $("#zoneLayer").value = "";
  });
}
function drawZoneDraft() {
  if (zoneDraftLyr) zoneDraftLyr.remove();
  zoneDraftLyr = zoneDraft.length ? L.polyline(zoneDraft, { color: "#ff0000", weight: 3, interactive: false }).addTo(mapRes) : null;
}
async function runZone() {
  const body = { buffer_m: +$("#zoneBuf").value };
  if ($("#zoneLayer").value) body.layer_id = $("#zoneLayer").value;
  else if (zoneDraft.length >= 2) body.zone = { type: "LineString", coordinates: zoneDraft.map((p) => [p.lng, p.lat]) };
  else { toast("เลือกชั้นเส้นเขต หรือวาดเส้นก่อน", 3500); return; }
  let r;
  try { r = await withBusy("กำลังตรวจสอบแนวกันชน", "คำนวณระยะจากแนวเขต", () => api("/api/zones", body)); } catch (e) { modal("ตรวจสอบไม่ได้", e.message); return; }
  if (zoneLyr) zoneLyr.remove();
  zoneLyr = L.geoJSON(r.buffer, { style: { color: "#ff0000", weight: 2, dashArray: "4 4", fillColor: "#ff0000", fillOpacity: 0.07 }, interactive: false });
  S.vis.zone = true; zoneLyr.addTo(mapRes); renderLayerPanel();
  const item = (a) => `<div class="feat" data-lat="${a.center.lat}" data-lon="${a.center.lon}"><div class="id" style="background:${a.color}">${a.group === "object" ? "AI" : "#"}</div>
      <div><div class="t">${a.name}</div><div>ห่างเส้นเขต <b>${fmt(a.dist_m, 0)} ม.</b>${a.inside ? " · <b style='color:var(--danger)'>อยู่ในเขต</b>" : ""}</div><div class="cp">${fmtCoord(a.center)}</div></div></div>`;
  $("#zoneBody").innerHTML = `<div class="alert-head ${r.alerts.length ? "hot" : ""}">พบ ${r.alerts.length} รายการ ภายใน ${fmt(r.buffer_m, 0)} ม. จากแนวเขต</div>
    <div class="feat-list">${r.alerts.slice(0, 300).map(item).join("")}</div>
    ${r.island_hits.length ? `<div class="alert-head">การเปลี่ยนแปลง/วัตถุบนเกาะดอน: ${r.island_hits.length} รายการ</div>
    <div class="feat-list">${r.island_hits.slice(0, 200).map((a) => item({ ...a, dist_m: 0 }).replace(/ห่างเส้นเขต[^<]*<b>[^<]*<\/b>/, `บนเกาะ/ดอน ${a.island}`)).join("")}</div>` : ""}`;
  $$("#zoneBody .feat").forEach((d) => d.onclick = () => mapRes.setView([+d.dataset.lat, +d.dataset.lon], 18));
  mapRes.fitBounds(zoneLyr.getBounds());
  renderLayerPanel();
}

// ---------------------------------------------------------------------------
// นำเข้าข้อมูล GIS / มือถือ
// ---------------------------------------------------------------------------
const GIS_COLORS = ["#ffea00", "#00e5ff", "#ff4081", "#76ff03", "#ff9100", "#e040fb", "#ffffff", "#40c4ff"];

async function importGis() {
  if (hasNative()) {
    const paths = await nativeOpenFiles();
    if (!paths || !paths.length) return;
    await importPaths(paths);
  } else {
    const inp = document.createElement("input");
    inp.type = "file"; inp.multiple = true;
    inp.onchange = () => uploadFiles([...inp.files]);
    inp.click();
  }
}

async function importPaths(paths, crs) {
  let r;
  try { r = await apiTask("กำลังนำเข้าข้อมูล", "/api/import", { paths, crs }, "เปิดไฟล์…"); }
  catch (e) { modal("นำเข้าไม่สำเร็จ", e.message); return; }
  await handleImport(r, (c, p) => importPaths(p, c));
}

async function uploadFiles(files, crs) {
  if (!files.length) return;
  let r;
  try { r = await uploadTask("กำลังนำเข้าข้อมูล", "/api/import_upload" + (crs ? `?crs=${encodeURIComponent(crs)}` : ""), files); }
  catch (e) { modal("นำเข้าไม่สำเร็จ", e.message); return; }
  await handleImport(r, (c, p) => importPaths(p, c));
}

async function handleImport(r, retryWithCrs) {
  r.layers.forEach(addGisLayer);
  if (r.layers.length) {
    toast(`นำเข้าแล้ว ${r.layers.length} ชั้นข้อมูล`);
    const last = r.layers[r.layers.length - 1];
    openTab("gis");
    if (!L.latLngBounds(last.bounds).intersects(mapRes.getBounds())) mapRes.fitBounds(last.bounds);
  }
  if (r.errors.length) await modal("บางไฟล์นำเข้าไม่ได้", r.errors.map((e) => `${e.file}\n${e.message}`).join("\n\n"));
  await askCrs(r, retryWithCrs);
}

async function askCrs(r, retryWithCrs) {
  if (r.need_crs.length) {
    const wrap = document.createElement("div");
    wrap.innerHTML = `ไฟล์ต่อไปนี้ไม่ได้ระบุระบบพิกัด กรุณาเลือกระบบพิกัดของไฟล์:\n<b>${r.need_crs.map((p) => p.split(/[\\/]/).pop()).join(", ")}</b>`;
    const sel = document.createElement("select");
    sel.innerHTML = Object.entries(r.crs_choices).map(([k, v]) => `<option value="${k}">${v} (${k})</option>`).join("");
    wrap.appendChild(sel);
    const ok = await modal("เลือกระบบพิกัด", wrap, [{ label: "ยกเลิก", value: false }, { label: "ตกลง", primary: true, value: true }]);
    if (ok) await retryWithCrs(sel.value, r.need_crs);
  }
}

function addGisLayer(info) {
  const color = GIS_COLORS[S.gis.length % GIS_COLORS.length];
  const g = { ...info, color, visible: true, opacity: info.type === "raster" ? 1 : 0.9 };
  if (info.type === "raster") {
    g.layer = L.tileLayer(`/tiles/${info.id}/{z}/{x}/{y}.png`, { pane: "gisRaster", maxZoom: 22, maxNativeZoom: 21, bounds: L.latLngBounds(info.bounds) });
  } else g.layer = buildVector(g);
  g.layer.addTo(mapRes);
  S.gis.push(g);
  renderLayerList(); renderLayerPanel();
}

function buildVector(g) {
  return L.geoJSON(g.geojson, {
    style: () => ({ color: g.color, weight: 2, fillOpacity: 0.05, opacity: g.opacity }),
    pointToLayer: (f, ll) => g.kind === "photos"
      ? L.circleMarker(ll, { radius: 6, color: "#000", weight: 1, fillColor: "#ffffff", fillOpacity: 1 })
      : L.circleMarker(ll, { radius: 6, color: "#000", weight: 1, fillColor: g.color, fillOpacity: 0.95 }),
    onEachFeature: (f, l) => {
      const props = f.properties || {};
      const rows = Object.entries(props).filter(([k]) => !k.startsWith("_") && k !== "photo").slice(0, 25)
        .map(([k, v]) => `<tr><td><b>${k}</b></td><td>${v === null || v === undefined ? "" : v}</td></tr>`).join("");
      const img = props.photo ? `<img src="${props.photo}" class="pop-photo">` : "";
      const c = f.geometry && f.geometry.type === "Point" ? { lat: f.geometry.coordinates[1], lon: f.geometry.coordinates[0] } : null;
      l.bindPopup(`<div class="gis-pop"><div><b>${g.name}</b></div>${img}<table>${rows}</table>${c ? coordHtml(c) : ""}</div>`, { maxWidth: 380 });
      if (g.label_field && props[g.label_field] !== null && props[g.label_field] !== undefined && props[g.label_field] !== "") {
        l.bindTooltip(String(props[g.label_field]), { permanent: true, direction: "center", className: "gis-label" });
      }
    },
  });
}

function renderLayerList() {
  const box = $("#layerList");
  box.innerHTML = S.gis.length ? "" : `<div class="muted" style="margin-top:10px">ยังไม่มีชั้นข้อมูลที่นำเข้า</div>`;
  S.gis.slice().reverse().forEach((g) => {
    const d = document.createElement("div");
    d.className = "layer";
    const fields = g.type === "vector" ? `<option value="">ไม่แสดง</option>` + g.fields.map((f) => `<option ${f === g.label_field ? "selected" : ""}>${f}</option>`).join("") : "";
    d.innerHTML = `<div class="lh">
        <input type="checkbox" ${g.visible ? "checked" : ""} class="vis">
        <span class="sw" style="background:${g.type === "raster" ? "linear-gradient(135deg,#7a8,#345)" : g.color}"></span>
        <span class="nm">${g.name}</span>
        <button class="icon-btn zoom">ซูม</button>
        <button class="icon-btn up">บนสุด</button>
        <button class="icon-btn del">ลบ</button></div>
      <div class="ctl"><span>ความทึบ</span><input type="range" min="0" max="1" step="0.05" value="${g.opacity}" class="op"></div>
      ${g.type === "vector" ? `<div class="ctl"><span>ป้ายชื่อ</span><select class="lbl">${fields}</select></div>
        <div class="ctl"><span>สีเส้น</span><input type="color" value="${g.color}" class="col"></div>
        <div class="muted" style="font-size:13px">${g.count} รายการ</div>` : ""}`;
    $(".vis", d).onchange = (e) => { g.visible = e.target.checked; g.visible ? g.layer.addTo(mapRes) : mapRes.removeLayer(g.layer); renderLayerPanel(); };
    $(".zoom", d).onclick = () => mapRes.fitBounds(g.bounds);
    $(".up", d).onclick = () => { if (g.layer.bringToFront) g.layer.bringToFront(); S.gis = S.gis.filter((x) => x !== g).concat([g]); renderLayerList(); };
    $(".del", d).onclick = () => { mapRes.removeLayer(g.layer); S.gis = S.gis.filter((x) => x !== g); renderLayerList(); renderLayerPanel(); };
    $(".op", d).oninput = (e) => {
      g.opacity = +e.target.value;
      if (g.type === "raster") g.layer.setOpacity(g.opacity); else g.layer.setStyle({ opacity: g.opacity, fillOpacity: g.opacity * 0.06 });
    };
    if (g.type === "vector") {
      const rebuild = () => { const was = mapRes.hasLayer(g.layer); mapRes.removeLayer(g.layer); g.layer = buildVector(g); if (was) g.layer.addTo(mapRes); };
      $(".lbl", d).onchange = (e) => { g.label_field = e.target.value || null; rebuild(); };
      $(".col", d).onchange = (e) => { g.color = e.target.value; rebuild(); renderLayerList(); };
    }
    box.appendChild(d);
  });
}

function initDrop() {
  const wrap = $("#page4 .map-wrap");
  let depth = 0;
  wrap.addEventListener("dragenter", (e) => { e.preventDefault(); depth++; $("#dropHint").classList.add("show"); });
  wrap.addEventListener("dragleave", () => { depth--; if (depth <= 0) $("#dropHint").classList.remove("show"); });
  wrap.addEventListener("dragover", (e) => e.preventDefault());
  wrap.addEventListener("drop", (e) => {
    e.preventDefault(); depth = 0; $("#dropHint").classList.remove("show");
    uploadFiles([...e.dataTransfer.files]);
  });
}

// ---------------------------------------------------------------------------
// ส่งออก
// ---------------------------------------------------------------------------
async function chooseFolder() {
  let last = null;
  try { last = localStorage.getItem("bw_folder"); } catch (e) { /* ignore */ }
  let f;
  if (hasNative()) {
    try { f = await window.pywebview.api.choose_folder(); } catch (e) { modal("เปิดหน้าต่างเลือกโฟลเดอร์ไม่ได้", String(e && e.message || e)); return null; }
  } else {
    // เปิดผ่านเบราว์เซอร์: ให้เซิร์ฟเวอร์ในเครื่องเปิดหน้าต่างเลือกโฟลเดอร์ของ Windows (ไม่ได้ค่อยพิมพ์เอง)
    toast("เลือกโฟลเดอร์ในหน้าต่างที่เปิดขึ้น (ถ้าไม่เห็น ดูที่แถบงาน)", 5000);
    try { f = (await api("/api/pick_folder", { last })).folder; } catch (e) {
      f = prompt(`เปิดหน้าต่างเลือกโฟลเดอร์ไม่ได้ (${e.message})\nพิมพ์ตำแหน่งโฟลเดอร์ที่จะบันทึก`, last || "C:\\Users\\Public\\Documents");
    }
  }
  if (f) { try { localStorage.setItem("bw_folder", f); } catch (e) { /* ignore */ } }
  return f;
}

function showSaved(r, extra = "") {
  const box = $("#expResult");
  box.hidden = false;
  box.innerHTML = `<div class="card-title">บันทึกแล้ว</div><div style="word-break:break-all">${r.folder}</div>
    <ul>${r.files.map((f) => `<li>${f}</li>`).join("")}</ul>${extra}
    <button class="btn" id="openFolder">เปิดโฟลเดอร์</button>`;
  $("#openFolder").onclick = () => api("/api/open_folder", { folder: r.folder });
}

function renderKmzItems() {
  const R = S.result;
  if (!R) return;
  const pair = R.mode === "pair";
  const items = [];
  if (pair) {
    items.push(["img:old", `ภาพเก่า (${R.old.label})`, true], ["img:new", `ภาพใหม่ (${R.new.label})`, true]);
    items.push(["changes", "จุดเปลี่ยนแปลง", true]);
    if (R.objects) items.push(["objects", "วัตถุที่ AI ตรวจพบ", true]);
  }
  if (R.shoreline) items.push(["shoreline", "แนวตลิ่ง / เกาะดอน", true]);
  items.push(["pins", `หมุด (${S.pins.length})`, true], ["grid", "เส้นกริด MGRS", true]);
  if (SK.feats.length) items.push(["sketch", `สิ่งที่วาดบนแผนที่ (${SK.feats.length})`, true]);
  S.gis.forEach((g) => items.push([`${g.type === "raster" ? "img" : "vec"}:${g.id}`, `${g.type === "raster" ? "ภาพ" : "ชั้น"}: ${g.name}`, g.type === "vector"]));
  $("#kmzItems").innerHTML = items.map(([k, label, on]) => `<label class="tog"><input type="checkbox" data-k="${k}" ${on ? "checked" : ""}> ${label}</label>`).join("");
}

async function doKmz() {
  const folder = await chooseFolder();
  if (!folder) return;
  const on = (k) => { const el = $(`#kmzItems [data-k="${k}"]`); return el ? el.checked : false; };
  const keys = $$("#kmzItems input").filter((i) => i.checked).map((i) => i.dataset.k);
  const body = {
    folder, budget_mb: $("#kmzSize").value ? +$("#kmzSize").value : null, mode: $("#kmzMode").value,
    images: keys.filter((k) => k.startsWith("img:")).map((k) => k.slice(4)),
    vector_ids: keys.filter((k) => k.startsWith("vec:")).map((k) => k.slice(4)),
    changes: on("changes"), objects: on("objects"), shoreline: on("shoreline"), grid: on("grid"),
    sketch: on("sketch") ? skGeoJSON() : null,
    pins: on("pins") ? { type: "FeatureCollection", features: S.pins.map((p) => ({ type: "Feature", geometry: { type: "Point", coordinates: [p.lon, p.lat] }, properties: { name: p.name } })) } : null,
  };
  try {
    const r = await apiTask("กำลังสร้าง KMZ", "/api/export_kmz", body, "เตรียมข้อมูล…");
    showSaved(r, `<div>ขนาด <b>${r.size_mb} MB</b>${r.rasters.map((x) => `<br>· ${x.name}: ${x.gsd_m} ม./พิกเซล`).join("")}</div>
      <small class="muted">เปิดด้วย Google Earth Pro หรือส่งเข้ามือถือ (Google Earth) ได้ทันที</small>`);
  } catch (e) { modal("สร้าง KMZ ไม่สำเร็จ", e.message); }
}

async function doExport(kind, btn) {
  const folder = await chooseFolder();
  if (!folder) return;
  Busy.show("กำลังส่งออกไฟล์", "เตรียมข้อมูล…");
  try {
    const body = { kind, folder };
    if (kind === "png" || kind === "all") {
      if (S.result.mode === "timeseries") { Busy.set(0.05, "สร้างภาพสำหรับส่ง LINE"); body.png = await makeLinePng(); }
      else { body.area_name = $("#lineArea").value.trim(); body.sketch = SK.feats.length ? skGeoJSON() : null; }
    }
    if (kind === "pdf" || kind === "all") { Busy.set(0.15, "สร้างหน้ารายงาน PDF"); body.pages = await makeReportPages(); }
    showSaved(await apiTask("กำลังส่งออกไฟล์", "/api/export", body, "บันทึกไฟล์…"));
  } catch (e) { modal("ส่งออกไม่สำเร็จ", e.message); }
  finally { Busy.hide(); }
}

function loadImg(src) { return new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = src; }); }

function wrapText(ctx, text, x, y, maxW, lh) {
  let line = "";
  for (const w of text.split(" ")) {
    const t = line ? line + " " + w : w;
    if (ctx.measureText(t).width > maxW && line) { ctx.fillText(line, x, y); y += lh; line = w; } else line = t;
  }
  if (line) ctx.fillText(line, x, y);
  return y + lh;
}

function fitImage(ctx, img, x, y, w, h) {
  const s = Math.min(w / img.width, h / img.height);
  const dw = img.width * s, dh = img.height * s;
  ctx.fillStyle = "#222"; ctx.fillRect(x, y, w, h);
  ctx.drawImage(img, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh);
}

function svgToImg(svg) { return loadImg("data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg)); }

const _brandImgs = {};
async function brandImg(name) {
  if (!(name in _brandImgs)) _brandImgs[name] = await loadImg(`img/${name}.png`).catch(() => null);
  return _brandImgs[name];
}

// หัวรายงาน: พื้นดำ เส้นแดงด้านล่าง ตรากองกำลังฯ + ตรา RAVEN UAV TEAM มุมขวา
async function drawReportHead(ctx, W, h) {
  ctx.fillStyle = BRAND.black; ctx.fillRect(0, 0, W, h);
  ctx.fillStyle = BRAND.red; ctx.fillRect(0, h - 6, W, 6);
  const [emb, raven] = await Promise.all([brandImg("emblem"), brandImg("raven")]);
  const lh = h - 46;
  let x = W - 20;
  for (const im of [raven, emb]) {
    if (!im) continue;
    const w = lh * im.width / im.height;
    x -= w; ctx.drawImage(im, x, 20, w, lh); x -= 14;
  }
}

// แผนที่ส่ง LINE: โหมดเทียบ 2 ช่วงเวลา เซิร์ฟเวอร์สร้างเอง ภาพเดียว ก่อนบน หลังล่าง (core/linemap.py) · ที่นี่เฉพาะโหมดย้อนหลังหลายปี
async function makeLinePng() {
  await document.fonts.load("700 20px Sarabun");
  const c = $("#reportCanvas");
  return makeTsPng(c.getContext("2d"), c);
}

// ชื่อบริเวณบนหัวแผนที่ LINE: เติมจากพิกัดกลางให้ก่อน (ครั้งเดียวต่อผลลัพธ์) ผู้ใช้แก้ได้
async function initLineArea() {
  const R = S.result, card = $("#lineCard");
  card.hidden = !R || R.mode !== "pair";
  if (card.hidden || S.lineAreaFor === R) return;
  S.lineAreaFor = R;
  const inp = $("#lineArea"), ph = inp.placeholder;
  inp.value = ""; inp.placeholder = "กำลังหาชื่อบริเวณจากพิกัด…";
  try {
    const r = await api("/api/area_name");
    if (S.lineAreaFor === R && !inp.value) inp.value = r.name;
  } catch (e) { /* ออฟไลน์: ให้ผู้ใช้พิมพ์เอง */ } finally { inp.placeholder = ph; }
}

async function previewLine() {
  Busy.show("กำลังสร้างแผนที่ส่ง LINE", "ภาพก่อน + ภาพหลัง");
  let img;
  try {
    const r = await fetch("/api/line_map", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ area_name: $("#lineArea").value.trim(), sketch: SK.feats.length ? skGeoJSON() : null }),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `ผิดพลาด (${r.status})`);
    img = await loadImg(URL.createObjectURL(await r.blob()));
  } catch (e) {
    Busy.hide();
    modal("สร้างแผนที่ไม่สำเร็จ", e.message);
    return;
  }
  Busy.hide();
  img.className = "line-prev"; img.alt = "แผนที่ส่ง LINE";
  img.title = "คลิกเพื่อสลับขยายเต็มขนาด";
  img.addEventListener("click", () => img.classList.toggle("full"));
  const wrap = document.createElement("div");
  wrap.className = "line-prev-wrap";
  wrap.append(img);
  modal("ตัวอย่างแผนที่ส่ง LINE (คลิกภาพเพื่อขยาย)", wrap);
}

function tsChartSvg(w, h) {
  const rows = S.tsRows || [];
  const P = 60;
  const ys = rows.map((r) => r.water_rai), ls = rows.map((r) => r.island_rai);
  const maxW = Math.max(...ys, 1), maxI = Math.max(...ls, 1);
  const x = (i) => P + (w - P - 30) * (rows.length > 1 ? i / (rows.length - 1) : 0.5);
  const yW = (v) => h - 50 - (h - 100) * (v / maxW), yI = (v) => h - 50 - (h - 100) * (v / maxI);
  const path = (f, arr) => arr.map((v, i) => `${i ? "L" : "M"}${x(i)},${f(v)}`).join(" ");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><rect width="100%" height="100%" fill="#fff"/>
    <line x1="${P}" y1="${h - 50}" x2="${w - 30}" y2="${h - 50}" stroke="#999"/>
    <path d="${path(yW, ys)}" fill="none" stroke="#2ec4ff" stroke-width="5"/><path d="${path(yI, ls)}" fill="none" stroke="#c49a6c" stroke-width="5"/>
    ${rows.map((r, i) => `<circle cx="${x(i)}" cy="${yW(r.water_rai)}" r="7" fill="#2ec4ff"/><circle cx="${x(i)}" cy="${yI(r.island_rai)}" r="7" fill="#c49a6c"/>
    <text x="${x(i)}" y="${h - 18}" font-size="22" text-anchor="middle" font-family="Sarabun">${r.year + BE}</text>`).join("")}
    <text x="${P}" y="30" font-size="24" fill="#1a9fd0" font-family="Sarabun">น้ำ (สูงสุด ${fmt(maxW, 0)} ไร่)</text>
    <text x="${P + 380}" y="30" font-size="24" fill="#a07850" font-family="Sarabun">เกาะ/ดอน (สูงสุด ${fmt(maxI, 0)} ไร่)</text></svg>`;
}

async function makeTsPng(ctx, c) {
  const R = S.result, rows = S.tsRows || [], W = 1080;
  const [a, b] = await Promise.all([loadImg(`/ts/${rows[0].image}`), loadImg(`/ts/${rows[rows.length - 1].image}`)]);
  const ih = Math.round((W / 2) * (a.height / a.width));
  const chart = await svgToImg(tsChartSvg(W, 380));
  c.width = W; c.height = 150 + ih + 46 + 380 + 40;
  ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, c.width, c.height);
  await drawReportHead(ctx, W, 150);
  ctx.fillStyle = "#fff"; ctx.font = "700 38px Sarabun"; ctx.fillText("แนวโน้มเกาะ/ลำน้ำ ย้อนหลังหลายปี", 28, 54);
  ctx.font = "600 24px Sarabun"; ctx.fillText(`MGRS ${Geo.mgrs(R.center.lat, R.center.lon, 5)} · พ.ศ. ${rows[0].year + BE}–${rows[rows.length - 1].year + BE}`, 28, 96);
  ctx.font = "20px Sarabun"; ctx.fillStyle = BRAND.redLight; ctx.fillText(`สร้างเมื่อ ${R.created}`, 28, 132);
  fitImage(ctx, a, 0, 150, W / 2 - 2, ih); fitImage(ctx, b, W / 2 + 2, 150, W / 2 - 2, ih);
  ctx.fillStyle = BRAND.black; ctx.fillRect(0, 150 + ih, W, 46);
  ctx.fillStyle = "#fff"; ctx.font = "700 24px Sarabun";
  ctx.fillText(`พ.ศ. ${rows[0].year + BE}`, 16, 150 + ih + 32); ctx.fillText(`พ.ศ. ${rows[rows.length - 1].year + BE}`, W / 2 + 16, 150 + ih + 32);
  ctx.drawImage(chart, 0, 150 + ih + 46);
  return c.toDataURL("image/png");
}

async function makeReportPages() {
  await document.fonts.load("700 20px Sarabun");
  const R = S.result;
  const W = 1240, H = 1754, M = 70;
  const pages = [];
  const c = $("#reportCanvas");
  const newPage = () => {
    c.width = W; c.height = H;
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = BRAND.black; ctx.fillRect(0, 0, W, 16);
    ctx.fillStyle = BRAND.red; ctx.fillRect(0, 16, W, 5);
    return ctx;
  };
  const footer = (ctx, n) => {
    ctx.fillStyle = "#666"; ctx.font = "16px Sarabun";
    ctx.fillText(`${BRAND.app} · ${BRAND.unit} · ${BRAND.team} · พิกัดอ้างอิง MGRS / WGS84 · ผล AI ควรตรวจสอบด้วยตาก่อนใช้งาน`, M, H - 36);
    ctx.textAlign = "right"; ctx.fillText(`หน้า ${n}`, W - M, H - 36); ctx.textAlign = "left";
  };
  const table = (ctx, y, head, rows, cols) => {
    ctx.fillStyle = "#ececec"; ctx.fillRect(M, y, W - 2 * M, 40);
    ctx.fillStyle = "#111"; ctx.font = "700 19px Sarabun";
    head.forEach((t, k) => ctx.fillText(t, cols[k] + 8, y + 27));
    y += 40; ctx.font = "18px Sarabun";
    rows.forEach((r, i) => {
      if (i % 2) { ctx.fillStyle = "#f6f6f6"; ctx.fillRect(M, y, W - 2 * M, 36); }
      r.forEach((v, k) => {
        if (k === 0 && r.color) { ctx.fillStyle = r.color; ctx.fillRect(cols[0] + 8, y + 9, 18, 18); }
        ctx.fillStyle = "#111"; ctx.fillText(String(v), cols[k] + 8 + (k === 0 && r.color ? 26 : 0), y + 25);
      });
      y += 36;
    });
    return y;
  };
  const title = R.mode === "timeseries" ? "รายงานแนวโน้มเกาะ/ลำน้ำ ย้อนหลังหลายปี" : "รายงานการเปลี่ยนแปลงพื้นที่ชายแดน";
  let ctx = newPage();
  const emb = await brandImg("emblem");
  if (emb) ctx.drawImage(emb, W - M - 66, 36, 66, 66 * emb.height / emb.width);
  ctx.fillStyle = BRAND.black; ctx.font = "700 40px Sarabun"; ctx.fillText(title, M, 86);
  ctx.font = "20px Sarabun"; ctx.fillStyle = "#555";
  ctx.fillText(`จัดทำเมื่อ ${R.created} ด้วยโปรแกรม ${BRAND.app} · ${BRAND.unit} · ${BRAND.team}`, M, 120);
  const info = [
    ["ศูนย์กลาง (MGRS)", Geo.mgrs(R.center.lat, R.center.lon, 5)],
    ["UTM / Lat-Lon", `${R.center.utm}   ·   ${R.center.latlon}`],
    ["ขนาดพื้นที่", `${fmt(R.area.area_km2, 3)} ตร.กม. (ประมาณ ${fmt(R.area.area_rai, 0)} ไร่)`],
  ];
  if (R.mode === "pair") {
    info.push(["ภาพเก่า", `${R.old.label}${R.old.kind === "drone" ? ` · ${R.old.file}` : ` · ${(R.old.sensors || []).join(", ")}`}`]);
    info.push(["ภาพใหม่", `${R.new.label}${R.new.kind === "drone" ? ` · ${R.new.file}` : ` · ${(R.new.sensors || []).join(", ")}`}`]);
    if (R.registration) info.push(["จัดตำแหน่งภาพโดรน", `เลื่อน ${R.registration.dx.toFixed(2)} ม. ตะวันออก, ${R.registration.dy.toFixed(2)} ม. เหนือ`]);
  } else {
    const rr = S.tsRows || [];
    info.push(["ช่วงปี", `พ.ศ. ${rr[0].year + BE} – ${rr[rr.length - 1].year + BE} (${rr.length} ปี)`]);
  }
  let y = 170;
  info.forEach(([k, v]) => {
    ctx.font = "700 22px Sarabun"; ctx.fillStyle = BRAND.red; ctx.fillText(k, M, y);
    ctx.font = "22px Sarabun"; ctx.fillStyle = "#111"; ctx.fillText(v, M + 250, y); y += 36;
  });
  y += 10;
  if (R.mode === "pair") {
    const [io, inew] = await Promise.all([loadImg("/api/report_image/old?max_size=1400&outline=0"), loadImg("/api/report_image/new?max_size=1400&outline=1")]);
    const iw = (W - 2 * M - 20) / 2, ih = Math.min(560, iw * (io.height / io.width));
    fitImage(ctx, io, M, y, iw, ih); fitImage(ctx, inew, M + iw + 20, y, iw, ih);
    ctx.font = "700 22px Sarabun";
    ctx.fillStyle = "#8b5cf6"; ctx.fillText(`ภาพเก่า ${R.old.label}`, M, y + ih + 32);
    ctx.fillStyle = "#10b981"; ctx.fillText(`ภาพใหม่ ${R.new.label} + จุดเปลี่ยน`, M + iw + 20, y + ih + 32);
    y += ih + 80;
    ctx.fillStyle = BRAND.red; ctx.font = "700 28px Sarabun"; ctx.fillText("สรุปการเปลี่ยนแปลง", M, y); y += 16;
    const rows = R.summary.filter((s) => s.count).map((s) => Object.assign([s.name, fmt(s.count, 0), fmt(s.area_rai, 1), fmt(s.area_rai * 1600, 0)], { color: s.color }));
    y = table(ctx, y, ["ประเภท", "จำนวน (จุด)", "พื้นที่ (ไร่)", "พื้นที่ (ตร.ม.)"], rows.length ? rows : [["ไม่พบการเปลี่ยนแปลง", "", "", ""]], [M, M + 520, M + 720, M + 920]);
    if (R.objects) {
      y += 30; ctx.fillStyle = BRAND.red; ctx.font = "700 28px Sarabun"; ctx.fillText("วัตถุที่ GeoAI ตรวจพบ", M, y); y += 16;
      const cmp = {};
      Object.keys(R.objects).forEach((k) => R.objects[k].summary.forEach((s) => { cmp[s.cls] = cmp[s.cls] || { name: s.name, color: s.color }; cmp[s.cls][k] = s.count; }));
      const rows2 = Object.values(cmp).map((c2) => Object.assign([c2.name, c2.old ?? "-", c2.new ?? "-", c2.old !== undefined && c2.new !== undefined ? (c2.new - c2.old > 0 ? "+" : "") + (c2.new - c2.old) : "-"], { color: c2.color }));
      y = table(ctx, y, ["ชนิด", "ภาพเก่า", "ภาพใหม่", "เปลี่ยน"], rows2, [M, M + 520, M + 720, M + 920]);
    }
  } else {
    const rr = S.tsRows;
    const [a, b] = await Promise.all([loadImg(`/ts/${rr[0].image}`), loadImg(`/ts/${rr[rr.length - 1].image}`)]);
    const iw = (W - 2 * M - 20) / 2, ih = Math.min(520, iw * (a.height / a.width));
    fitImage(ctx, a, M, y, iw, ih); fitImage(ctx, b, M + iw + 20, y, iw, ih);
    ctx.font = "700 22px Sarabun"; ctx.fillStyle = BRAND.red;
    ctx.fillText(`พ.ศ. ${rr[0].year + BE}`, M, y + ih + 30); ctx.fillText(`พ.ศ. ${rr[rr.length - 1].year + BE}`, M + iw + 20, y + ih + 30);
    y += ih + 50;
    ctx.drawImage(await svgToImg(tsChartSvg(W - 2 * M, 360)), M, y); y += 380;
  }
  if (R.shoreline) {
    const sh = R.shoreline, s = sh.shift || {};
    y += 30; ctx.fillStyle = BRAND.red; ctx.font = "700 28px Sarabun"; ctx.fillText("ตลิ่ง / เกาะดอน", M, y); y += 16;
    const rows = [["น้ำรุก / ตลิ่งถูกกัดเซาะ", `${fmt(sh.erosion_rai, 1)} ไร่`], ["ดินงอก / สันดอนเพิ่ม", `${fmt(sh.accretion_rai, 1)} ไร่`]];
    if (s.mean_m !== undefined) rows.push(["ตลิ่งขยับ เฉลี่ย / มากสุด", `${fmt(s.mean_m, 0)} / ${fmt(s.max_m, 0)} ม. (${Geo.mgrs(s.max_at.lat, s.max_at.lon, 5)})`]);
    sh.islands.slice(0, 6).forEach((r) => rows.push([`${r.name} (${r.status})`, `${fmt(r.area_old_rai)} → ${fmt(r.area_new_rai)} ไร่ · ${Geo.mgrs(r.center.lat, r.center.lon, 4)}`]));
    y = table(ctx, y, ["รายการ", "ค่า"], rows, [M, M + 420]);
  }
  if (y < H - 140 && R.warnings.length) {
    y += 30; ctx.fillStyle = "#7a5200"; ctx.font = "19px Sarabun";
    R.warnings.forEach((w) => { y = wrapText(ctx, "หมายเหตุ: " + w, M, y, W - 2 * M, 28); });
  }
  footer(ctx, 1);
  pages.push(c.toDataURL("image/jpeg", 0.92));

  if (R.mode === "pair") {
    ctx = newPage();
    const inew = await loadImg("/api/report_image/new?max_size=1400&outline=1");
    ctx.fillStyle = BRAND.red; ctx.font = "700 30px Sarabun"; ctx.fillText(`ภาพใหม่ ${R.new.label} พร้อมหมายเลขจุดเปลี่ยนแปลง`, M, 80);
    const bw = W - 2 * M, bh = Math.min(H - 260, bw * (inew.height / inew.width));
    fitImage(ctx, inew, M, 110, bw, bh);
    footer(ctx, 2);
    pages.push(c.toDataURL("image/jpeg", 0.92));
    // ตารางพิกัด MGRS
    const lists = [["ตารางพิกัดจุดเปลี่ยนแปลง (MGRS)", R.changes.features.map((f) => f.properties), (p) => fmtArea(p.area_rai)]];
    if (R.objects && R.objects.new) lists.push(["ตารางพิกัดวัตถุที่ AI ตรวจพบ (ภาพใหม่)", R.objects.new.features.features.map((f) => f.properties), (p) => fmt(p.area_m2, 0) + " ตร.ม."]);
    for (const [ttl, feats, sizeF] of lists) {
      for (let i = 0; i < Math.max(feats.length, 1); i += 36) {
        ctx = newPage();
        ctx.fillStyle = BRAND.red; ctx.font = "700 30px Sarabun"; ctx.fillText(ttl, M, 80);
        const rows = feats.slice(i, i + 36).map((p) => Object.assign([`${p.id}  ${p.name}`, sizeF(p), Geo.mgrs(p.center.lat, p.center.lon, 5), p.center.latlon], { color: p.color }));
        table(ctx, 110, ["# ประเภท", "ขนาด", "MGRS", "ละติจูด, ลองจิจูด"], rows.length ? rows : [["ไม่พบ", "", "", ""]], [M, M + 400, M + 560, M + 820]);
        footer(ctx, pages.length + 1);
        pages.push(c.toDataURL("image/jpeg", 0.92));
        if (pages.length >= 40) break;
      }
    }
  }
  if (S.pins.length) {
    ctx = newPage();
    ctx.fillStyle = BRAND.red; ctx.font = "700 30px Sarabun"; ctx.fillText("หมุดที่บันทึก", M, 80);
    table(ctx, 110, ["ชื่อ", "MGRS", "ละติจูด, ลองจิจูด"], S.pins.slice(0, 40).map((p) => [p.name, Geo.mgrs(p.lat, p.lon, 5), `${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}`]), [M, M + 420, M + 760]);
    footer(ctx, pages.length + 1);
    pages.push(c.toDataURL("image/jpeg", 0.92));
  }
  return pages;
}

// ---------------------------------------------------------------------------
// วาดข้อมูล GIS บนแผนที่ (จุด / เส้น / รูปปิด) — ชุดเดียวกันทุกหน้าแผนที่ ส่งออก KMZ ไฟล์เดียว
// ---------------------------------------------------------------------------
const SK = { feats: [], maps: [], seq: 0, drawMap: null, handler: null, editMap: null };
const SK_TYPES = {
  Point: { th: "จุด", color: "#ff3b30" },
  LineString: { th: "เส้น", color: "#ffd60a" },
  Polygon: { th: "พื้นที่", color: "#00e5ff" },
};
const esc = (t) => String(t === null || t === undefined ? "" : t).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function skGeoJSON() {
  return {
    type: "FeatureCollection",
    features: SK.feats.map((f) => ({
      type: "Feature", geometry: f.geometry,
      // stroke / fill / marker-color = รูปแบบ simplestyle (QGIS, geojson.io อ่านสีได้)
      properties: { name: f.name, description: f.desc, color: f.color, stroke: f.color, fill: f.color, "marker-color": f.color },
    })),
  };
}

function skCenter(f) {
  const g = f.geometry;
  if (g.type === "Point") return { lat: g.coordinates[1], lon: g.coordinates[0] };
  const ll = (g.type === "Polygon" ? g.coordinates[0] : g.coordinates);
  const b = L.latLngBounds(ll.map(([x, y]) => [y, x]));
  return { lat: b.getCenter().lat, lon: b.getCenter().lng };
}

function skMeasure(f) {
  const g = f.geometry;
  if (g.type === "LineString") {
    let d = 0;
    for (let i = 1; i < g.coordinates.length; i++) d += L.latLng(g.coordinates[i - 1][1], g.coordinates[i - 1][0]).distanceTo(L.latLng(g.coordinates[i][1], g.coordinates[i][0]));
    return `ยาว ${d >= 1000 ? fmt(d / 1000, 2) + " กม." : fmt(d, 0) + " ม."}`;
  }
  if (g.type === "Polygon") {
    const a = L.GeometryUtil.geodesicArea(g.coordinates[0].map(([x, y]) => L.latLng(y, x)));
    return `พื้นที่ ${a >= 1600 ? fmt(a / 1600, 2) + " ไร่" : fmt(a, 0) + " ตร.ม."}`;
  }
  return "";
}

// ---- แสดงผลบนทุกแผนที่
function skPointIcon(color) {
  return L.divIcon({ className: "sk-pt", html: `<span style="background:${color}"></span>`, iconSize: [16, 16], iconAnchor: [8, 8] });
}

function skLayer(f) {
  const g = f.geometry;
  let l;
  if (g.type === "Point") l = L.marker([g.coordinates[1], g.coordinates[0]], { icon: skPointIcon(f.color) });
  else if (g.type === "LineString") l = L.polyline(g.coordinates.map(([x, y]) => [y, x]), { color: f.color, weight: 3 });
  else l = L.polygon(g.coordinates[0].slice(0, -1).map(([x, y]) => [y, x]), { color: f.color, weight: 2.5, fillOpacity: 0.15 });
  l._skId = f.id;
  if (f.name) l.bindTooltip(esc(f.name), { permanent: true, direction: g.type === "Point" ? "right" : "center", className: "gis-label sk-label", offset: g.type === "Point" ? [8, 0] : [0, 0] });
  l.bindPopup(() => skPopup(f), { maxWidth: 340 });
  return l;
}

function skPopup(f) {
  const c = skCenter(f);
  const m = skMeasure(f);
  return `<div class="gis-pop"><div><b>${esc(f.name) || "(ไม่มีชื่อ)"}</b> <span class="muted">${SK_TYPES[f.geometry.type].th}</span></div>
    ${f.desc ? `<div style="white-space:pre-wrap">${esc(f.desc)}</div>` : ""}${m ? `<div>${m}</div>` : ""}
    ${coordHtml(c, f.geometry.type === "Point" ? "" : "จุดกึ่งกลาง")}
    <div style="margin-top:6px;display:flex;gap:6px"><button class="btn small" data-sk-act="edit" data-sk-id="${f.id}">แก้ไขข้อมูล</button>
    <button class="btn small danger" data-sk-act="del" data-sk-id="${f.id}">ลบ</button></div></div>`;
}

function skRender(map) {
  if (!map || !map._sk) return;
  map._sk.clearLayers();
  SK.feats.forEach((f) => map._sk.addLayer(skLayer(f)));
  const b = map._skBar && $("[data-a=list]", map._skBar);
  if (b) b.textContent = `รายการ (${SK.feats.length})`;
}

function skRenderAll() {
  SK.maps.forEach(skRender);
  if (typeof renderConvList === "function" && C.map) renderConvList();
  if (S.result) renderKmzItems();
}

// ---- แถบเครื่องมือบนแผนที่
function initSketch(map) {
  map._sk = L.featureGroup().addTo(map);
  const Bar = L.Control.extend({
    options: { position: "topleft" },
    onAdd() {
      const d = L.DomUtil.create("div", "sk-bar");
      d.innerHTML = `<div class="sk-h">วาดข้อมูล</div>
        <button data-a="Point">จุด</button><button data-a="LineString">เส้น</button><button data-a="Polygon">รูปปิด</button>
        <button data-a="coord">พิมพ์พิกัด</button><button data-a="edit">แก้ไขรูป</button><button data-a="list">รายการ (0)</button>`;
      L.DomEvent.disableClickPropagation(d); L.DomEvent.disableScrollPropagation(d);
      d.addEventListener("click", (e) => {
        const a = e.target.closest("button") && e.target.closest("button").dataset.a;
        if (!a) return;
        if (a === "Point" || a === "LineString" || a === "Polygon") skStartDraw(map, a);
        else if (a === "coord") skCoordDialog(map);
        else if (a === "edit") SK.editMap === map ? skStopEdit() : skStartEdit(map);
        else if (a === "list") skList(map);
      });
      return d;
    },
  });
  map._skBar = new Bar().addTo(map).getContainer();
  map.on(L.Draw.Event.CREATED, (e) => {
    if (map._tool !== "sketch") return;
    const gj = e.layer.toGeoJSON().geometry;
    skStopDraw();
    skAdd(gj, map);
  });
  map.on(L.Draw.Event.DRAWSTOP, () => { if (map._tool === "sketch") skStopDraw(); });
  SK.maps.push(map);
  skRender(map);
}

function skSetActive(map, a) {
  SK.maps.forEach((m) => m._skBar && $$("button", m._skBar).forEach((b) => b.classList.toggle("on", m === map && b.dataset.a === a)));
  const eb = SK.editMap && $("[data-a=edit]", SK.editMap._skBar);
  SK.maps.forEach((m) => { const b = $("[data-a=edit]", m._skBar); if (b) b.textContent = m === SK.editMap ? "เสร็จสิ้นการแก้ไข" : "แก้ไขรูป"; });
  if (eb) eb.classList.add("on");
}

function skStartDraw(map, type) {
  skStopAll();
  if (map === mapRes && typeof setTool === "function") setTool(null);
  const color = SK_TYPES[type].color;
  SK.handler = type === "Point"
    ? new L.Draw.Marker(map, { icon: skPointIcon(color) })
    : type === "LineString"
      ? new L.Draw.Polyline(map, { shapeOptions: { color, weight: 3 }, metric: true, showLength: true })
      : new L.Draw.Polygon(map, { shapeOptions: { color, weight: 2.5 }, allowIntersection: false, showArea: false, metric: true, showLength: true });
  SK.handler.enable();
  SK.drawMap = map; map._tool = "sketch";
  skSetActive(map, type);
  toast(type === "Point" ? "คลิกบนแผนที่เพื่อวางจุด (Esc = ยกเลิก)" : type === "LineString" ? "คลิกทีละจุด · คลิกจุดสุดท้ายซ้ำเพื่อจบเส้น (Esc = ยกเลิก)" : "คลิกทีละมุม · คลิกจุดแรกเพื่อปิดรูป (Esc = ยกเลิก)", 4000);
}

function skStopDraw() {
  if (SK.handler) { const h = SK.handler; SK.handler = null; h.disable(); }
  if (SK.drawMap && SK.drawMap._tool === "sketch") SK.drawMap._tool = null;
  SK.drawMap = null;
  skSetActive(null, null);
}

function skStopAll() { skStopDraw(); if (SK.editMap) skStopEdit(); }

// ---- เพิ่ม / แก้ไขข้อมูลรายการ
async function skAdd(geometry, map) {
  const type = geometry.type;
  const n = SK.feats.filter((f) => f.geometry.type === type).length + 1;
  const f = { id: ++SK.seq, geometry, name: `${SK_TYPES[type].th} ${n}`, desc: "", color: SK_TYPES[type].color };
  SK.feats.push(f);
  skRenderAll();
  const keep = await skEditProps(f, true);
  if (!keep) { SK.feats = SK.feats.filter((x) => x !== f); skRenderAll(); }
}

async function skEditProps(f, isNew = false) {
  const wrap = document.createElement("div");
  const c = skCenter(f);
  wrap.innerHTML = `<div class="opt-row conv-row"><label>ชื่อ</label><input id="skName" value="${esc(f.name)}"></div>
    <div class="opt-row conv-row"><label>คำอธิบาย</label><textarea id="skDesc" rows="3" class="sk-ta">${esc(f.desc)}</textarea></div>
    <div class="opt-row conv-row"><label>สี</label><input type="color" id="skColor" value="${f.color}"></div>
    <small class="muted block">${SK_TYPES[f.geometry.type].th} · MGRS ${f.geometry.type === "Point" ? "" : "จุดกึ่งกลาง "}${Geo.mgrs(c.lat, c.lon, 5)} ${skMeasure(f) ? "· " + skMeasure(f) : ""}</small>`;
  setTimeout(() => { const i = $("#skName", wrap); i.focus(); i.select(); }, 50);
  const ok = await modal(isNew ? `เพิ่ม${SK_TYPES[f.geometry.type].th}` : "แก้ไขข้อมูล", wrap,
    [{ label: isNew ? "ลบทิ้ง" : "ยกเลิก", value: false }, { label: "บันทึก", primary: true, value: true }]);
  if (!ok) return false;
  f.name = $("#skName", wrap).value.trim() || f.name;
  f.desc = $("#skDesc", wrap).value.trim();
  f.color = $("#skColor", wrap).value;
  skRenderAll();
  return true;
}

function skDelete(id) {
  SK.maps.forEach((m) => m.closePopup());
  SK.feats = SK.feats.filter((f) => f.id !== id);
  skRenderAll();
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-sk-act]");
  if (!b) return;
  const f = SK.feats.find((x) => x.id === +b.dataset.skId);
  if (!f) return;
  if (b.dataset.skAct === "edit") { SK.maps.forEach((m) => m.closePopup()); await skEditProps(f); }
  if (b.dataset.skAct === "del") {
    const ok = await modal("ลบรายการ", `ลบ "${f.name}" ใช่ไหม?`, [{ label: "ยกเลิก", value: false }, { label: "ลบ", primary: true, value: true }]);
    if (ok) skDelete(f.id);
  }
});

// ---- แก้ไขรูป (ลากจุด / จุดยอด)
function skStartEdit(map) {
  skStopAll();
  if (!SK.feats.length) { toast("ยังไม่มีสิ่งที่วาด"); return; }
  if (map === mapRes && typeof setTool === "function") setTool(null);
  SK.editMap = map; map._tool = "sketch-edit";
  map.closePopup();
  map._sk.eachLayer((l) => {
    l.unbindPopup();
    if (l.dragging && l instanceof L.Marker) l.dragging.enable();
    else if (l.editing) l.editing.enable();
  });
  skSetActive(map, "edit");
  toast("ลากจุดหรือจุดยอดเพื่อแก้รูป · คลิกจุดยอดเพื่อลบจุดนั้น · กด 'เสร็จสิ้นการแก้ไข' เมื่อเสร็จ", 5000);
}

function skStopEdit() {
  const map = SK.editMap;
  if (!map) return;
  map._sk.eachLayer((l) => {
    const f = SK.feats.find((x) => x.id === l._skId);
    if (f) {
      const g = l.toGeoJSON().geometry;
      if (g && g.type === f.geometry.type) f.geometry = g;
    }
    if (l.dragging && l instanceof L.Marker) l.dragging.disable();
    else if (l.editing) l.editing.disable();
  });
  map._tool = null; SK.editMap = null;
  skSetActive(null, null);
  skRenderAll();
}

// ---- พิมพ์พิกัดสร้างจุด/เส้น/รูปปิด
async function skCoordDialog(map) {
  skStopAll();
  const wrap = document.createElement("div");
  wrap.innerHTML = `<div class="opt-row conv-row"><label>สร้างเป็น</label><select id="skCType">
      <option value="Point">จุด (1 บรรทัด = 1 จุด)</option><option value="LineString">เส้น (เรียงตามบรรทัด)</option><option value="Polygon">รูปปิด (เรียงตามบรรทัด)</option></select></div>
    <textarea id="skCText" rows="7" class="sk-ta" placeholder="48Q TE 57725 78061&#10;ป้อม 1 | 48Q TE 57100 78500&#10;17.8770, 102.7135&#10;48 257725 1978062"></textarea>
    <small class="muted block">รองรับ MGRS, UTM, ละติจูด/ลองจิจูด · ใส่ชื่อจุดได้ด้วย "ชื่อ | พิกัด"</small>
    <div class="opt-row conv-row"><label>ชื่อเส้น/รูป</label><input id="skCName" placeholder="(ใช้ชื่ออัตโนมัติ)"></div>`;
  setTimeout(() => $("#skCText", wrap).focus(), 50);
  const ok = await modal("พิมพ์พิกัด", wrap, [{ label: "ยกเลิก", value: false }, { label: "สร้าง", primary: true, value: true }]);
  if (!ok) return;
  const type = $("#skCType", wrap).value;
  const lines = $("#skCText", wrap).value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  if (!lines.length) return;
  const pts = [], bad = [];
  await withBusy("กำลังแปลงพิกัด", `${lines.length} บรรทัด`, async () => {
    for (let i = 0; i < lines.length; i++) {
      const [nm, q] = lines[i].includes("|") ? lines[i].split("|").map((s) => s.trim()) : ["", lines[i]];
      try { const r = await api(`/api/parse_coord?q=${encodeURIComponent(q)}`); pts.push({ name: nm, lon: r.lon, lat: r.lat }); }
      catch (e) { bad.push(`บรรทัด ${i + 1}: ${lines[i]}`); }
    }
  });
  if (bad.length) await modal("บางบรรทัดอ่านพิกัดไม่ได้", bad.join("\n") + "\n\nตัวอย่าง: 48Q TE 57725 78061 หรือ 17.8770, 102.7135");
  const need = { Point: 1, LineString: 2, Polygon: 3 }[type];
  if (pts.length < need) { if (pts.length || !bad.length) toast(`ต้องมีพิกัดอย่างน้อย ${need} จุด`, 3500); return; }
  const nm = $("#skCName", wrap).value.trim();
  const add = (geometry, name) => {
    const n = SK.feats.filter((f) => f.geometry.type === geometry.type).length + 1;
    SK.feats.push({ id: ++SK.seq, geometry, name: name || `${SK_TYPES[geometry.type].th} ${n}`, desc: "", color: SK_TYPES[geometry.type].color });
  };
  if (type === "Point") pts.forEach((p) => add({ type: "Point", coordinates: [p.lon, p.lat] }, p.name));
  else if (type === "LineString") add({ type: "LineString", coordinates: pts.map((p) => [p.lon, p.lat]) }, nm);
  else {
    const ring = pts.map((p) => [p.lon, p.lat]);
    ring.push(ring[0]);
    add({ type: "Polygon", coordinates: [ring] }, nm);
  }
  skRenderAll();
  const b = L.latLngBounds(pts.map((p) => [p.lat, p.lon]));
  map.fitBounds(b.pad(0.3), { maxZoom: 17 });
  toast(`เพิ่มแล้ว ${type === "Point" ? pts.length + " จุด" : "1 " + SK_TYPES[type].th}`);
}

// ---- รายการ + บันทึก/เปิด/ส่งออก
async function skList(map) {
  skStopAll();
  const wrap = document.createElement("div");
  const draw = () => {
    wrap.innerHTML = SK.feats.length ? `<div class="sk-list">${SK.feats.map((f) => {
      const c = skCenter(f);
      return `<div class="sk-row"><span class="sw" style="background:${f.color}"></span>
        <span class="conv-kind">${SK_TYPES[f.geometry.type].th}</span>
        <div class="sk-nm"><b>${esc(f.name)}</b><div class="muted cp">${Geo.mgrs(c.lat, c.lon, 5)} ${skMeasure(f) ? "· " + skMeasure(f) : ""}</div></div>
        <button class="icon-btn" data-z="${f.id}">ซูม</button><button class="icon-btn" data-e="${f.id}">แก้ไข</button><button class="icon-btn" data-d="${f.id}">ลบ</button></div>`;
    }).join("")}</div>` : `<div class="muted">ยังไม่มีสิ่งที่วาด · ใช้ปุ่ม จุด / เส้น / รูปปิด / พิมพ์พิกัด บนแผนที่ หรือกด "เปิด GeoJSON"</div>`;
  };
  draw();
  let picked = null;
  wrap.addEventListener("click", async (e) => {
    const t = e.target;
    const id = +(t.dataset.z || t.dataset.e || t.dataset.d || 0);
    if (!id) return;
    const f = SK.feats.find((x) => x.id === id);
    if (t.dataset.d) { SK.feats = SK.feats.filter((x) => x !== f); skRenderAll(); draw(); }
    if (t.dataset.z) {
      picked = "zoom";
      $("#modal").hidden = true;
      const l = map._sk.getLayers().find((x) => x._skId === id);
      if (l) { l.getBounds ? map.fitBounds(l.getBounds().pad(0.3), { maxZoom: 18 }) : map.setView(l.getLatLng(), Math.max(map.getZoom(), 16)); l.openPopup(); }
    }
    if (t.dataset.e) { picked = "edit"; await skEditProps(f); skList(map); }
  });
  const a = await modal(`สิ่งที่วาดบนแผนที่ (${SK.feats.length})`, wrap, [
    { label: "ปิด", value: "close" },
    { label: "เปิด GeoJSON", value: "open" },
    { label: "บันทึก GeoJSON", value: "save" },
    { label: "ล้างทั้งหมด", value: "clear" },
    { label: "ส่งออก KMZ", primary: true, value: "kmz" },
  ]);
  if (picked) return;
  if (a === "open") await skOpenGeoJSON(map);
  if (a === "save") await skSaveGeoJSON();
  if (a === "kmz") await skExportKmz();
  if (a === "clear" && SK.feats.length) {
    const ok = await modal("ล้างทั้งหมด", `ลบสิ่งที่วาดทั้ง ${SK.feats.length} รายการ ใช่ไหม? (ควรบันทึก GeoJSON ไว้ก่อน)`,
      [{ label: "ยกเลิก", value: false }, { label: "ลบทั้งหมด", primary: true, value: true }]);
    if (ok) { SK.feats = []; skRenderAll(); }
  }
}

async function skExportKmz() {
  if (!SK.feats.length) { toast("ยังไม่มีสิ่งที่วาด"); return; }
  const wrap = document.createElement("div");
  wrap.innerHTML = `<div class="opt-row conv-row"><label>ชื่อไฟล์</label><input id="skKTitle" placeholder="(ตั้งชื่ออัตโนมัติ)"></div>
    <label class="check"><input type="checkbox" id="skKMgrs" checked> <span>แสดง MGRS ต่อท้ายชื่อ</span></label>
    <label class="check"><input type="checkbox" id="skKGrid" checked> <span>ใส่เส้นกริด MGRS</span></label>
    <small class="muted block">จุด ${SK.feats.filter((f) => f.geometry.type === "Point").length} · เส้น ${SK.feats.filter((f) => f.geometry.type === "LineString").length} · พื้นที่ ${SK.feats.filter((f) => f.geometry.type === "Polygon").length} รายการ รวมในไฟล์เดียว</small>`;
  const ok = await modal("ส่งออก KMZ", wrap, [{ label: "ยกเลิก", value: false }, { label: "เลือกโฟลเดอร์และบันทึก", primary: true, value: true }]);
  if (!ok) return;
  const folder = await chooseFolder();
  if (!folder) return;
  try {
    const r = await apiTask("กำลังสร้าง KMZ", "/api/sketch_kmz", {
      folder, title: $("#skKTitle", wrap).value.trim(), sketch: skGeoJSON(),
      grid: $("#skKGrid", wrap).checked, mgrs_in_name: $("#skKMgrs", wrap).checked,
    });
    skSaved(r, `${r.count} รายการ · ${r.size_mb} MB · ส่ง LINE แล้วเปิดด้วยแอป Google Earth ได้`);
  } catch (e) { modal("ส่งออกไม่สำเร็จ", e.message); }
}

async function skSaveGeoJSON() {
  if (!SK.feats.length) { toast("ยังไม่มีสิ่งที่วาด"); return; }
  const name = await promptText("บันทึก GeoJSON", "ชื่อไฟล์ (เว้นว่าง = ตั้งชื่ออัตโนมัติ)", "");
  if (name === null) return;
  const folder = await chooseFolder();
  if (!folder) return;
  try {
    const r = await withBusy("กำลังบันทึก GeoJSON", "", () => api("/api/save_geojson", { folder, name, geojson: skGeoJSON() }));
    skSaved(r, `${SK.feats.length} รายการ · เปิดต่อได้ด้วยปุ่ม "เปิด GeoJSON" หรือใน QGIS`);
  } catch (e) { modal("บันทึกไม่สำเร็จ", e.message); }
}

async function skSaved(r, extra) {
  const a = await modal("บันทึกแล้ว", `${r.folder}\n${r.files[0]}\n\n${extra}`, [{ label: "ปิด", value: false }, { label: "เปิดโฟลเดอร์", primary: true, value: true }]);
  if (a) api("/api/open_folder", { folder: r.folder });
}

async function skOpenGeoJSON(map) {
  let gj = null;
  try {
    if (hasNative()) {
      const paths = await nativeOpenFiles();
      if (!paths || !paths.length) return;
      gj = await withBusy("กำลังเปิด GeoJSON", "", () => api("/api/read_geojson", { path: paths[0] }));
    } else {
      const inp = document.createElement("input");
      inp.type = "file"; inp.accept = ".geojson,.json";
      const file = await new Promise((r) => { inp.onchange = () => r(inp.files[0]); inp.click(); });
      if (!file) return;
      gj = JSON.parse(await file.text());
    }
  } catch (e) { modal("เปิดไฟล์ไม่ได้", e.message); return; }
  const n = skImport(gj);
  if (!n) { modal("เปิดไฟล์ไม่ได้", "ไม่พบจุด/เส้น/รูปปิดในไฟล์นี้"); return; }
  skRenderAll();
  const all = L.featureGroup(map._sk.getLayers());
  if (all.getLayers().length) map.fitBounds(all.getBounds().pad(0.2), { maxZoom: 17 });
  toast(`เปิดแล้ว ${n} รายการ`);
}

function skImport(gj) {
  const feats = gj && gj.type === "FeatureCollection" ? gj.features : gj && gj.type === "Feature" ? [gj] : [];
  let n = 0;
  const hex = (c) => (typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c) ? c : null);
  (feats || []).forEach((ft) => {
    const g = ft && ft.geometry;
    if (!g) return;
    const p = ft.properties || {};
    const parts = g.type === "MultiPoint" ? g.coordinates.map((c) => ({ type: "Point", coordinates: c }))
      : g.type === "MultiLineString" ? g.coordinates.map((c) => ({ type: "LineString", coordinates: c }))
        : g.type === "MultiPolygon" ? g.coordinates.map((c) => ({ type: "Polygon", coordinates: [c[0]] }))
          : g.type === "Polygon" ? [{ type: "Polygon", coordinates: [g.coordinates[0]] }]
            : ["Point", "LineString"].includes(g.type) ? [g] : [];
    parts.forEach((geometry) => {
      geometry = JSON.parse(JSON.stringify(geometry));
      // ตัดค่าความสูง (Z) ออก
      if (geometry.type === "Point") geometry.coordinates = geometry.coordinates.slice(0, 2);
      else if (geometry.type === "LineString") geometry.coordinates = geometry.coordinates.map((c) => c.slice(0, 2));
      else geometry.coordinates = [geometry.coordinates[0].map((c) => c.slice(0, 2))];
      const type = geometry.type;
      const k = SK.feats.filter((f) => f.geometry.type === type).length + 1;
      SK.feats.push({
        id: ++SK.seq, geometry,
        name: String(p.name || p.Name || p.NAME || p["ชื่อ"] || `${SK_TYPES[type].th} ${k}`),
        desc: String(p.description || p.Description || p.desc || ""),
        color: hex(p.color) || hex(p.stroke) || hex(p["marker-color"]) || SK_TYPES[type].color,
      });
      n++;
    });
  });
  return n;
}

// ---------------------------------------------------------------------------
// เครื่องมือแปลงไฟล์ (ภาพ → KMZ SuperOverlay, เวกเตอร์ → KML/KMZ + MGRS)
// ---------------------------------------------------------------------------
const C = { items: [], map: null, active: false, skOn: true };

function initConvMap() {
  if (C.map) return;
  C.map = L.map("mapConv", { zoomControl: true, maxZoom: 22 }).setView([15.2, 101.0], 6);
  C.map.createPane("convRaster").style.zIndex = 300;
  makeBase(C.map);
  addBaseControl(C.map);
  addCoordTools(C.map);
  C.map._grid = new MgrsGrid(C.map);
  if (S.settings.grid) C.map._grid.enable(true);
  initSketch(C.map);
  const wrap = $("#convMapWrap");
  let depth = 0;
  wrap.addEventListener("dragenter", (e) => { e.preventDefault(); depth++; $("#convDrop").classList.add("show"); });
  wrap.addEventListener("dragleave", () => { depth--; if (depth <= 0) $("#convDrop").classList.remove("show"); });
  wrap.addEventListener("dragover", (e) => e.preventDefault());
  wrap.addEventListener("drop", (e) => {
    e.preventDefault(); depth = 0; $("#convDrop").classList.remove("show");
    convUpload([...e.dataTransfer.files]);
  });
}

function openConvert(on = !C.active) {
  if (!on) { goStep(S.step); return; }
  if (S.running) { toast("กำลังประมวลผลอยู่ กรุณารอให้เสร็จก่อน"); return; }
  skStopAll();
  C.active = true;
  $("#convBtn").classList.add("on");
  $("#convBtn").textContent = "กลับหน้าหลัก";
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === "pageConv"));
  $$(".step").forEach((b) => b.classList.remove("active"));
  $("#navbar").hidden = true;
  initConvMap();
  setTimeout(() => C.map.invalidateSize(), 30);
}

function closeConvert() {
  skStopAll();
  C.active = false;
  $("#convBtn").classList.remove("on");
  $("#convBtn").textContent = "แปลงไฟล์";
  $("#navbar").hidden = false;
}

async function convAdd() {
  if (hasNative()) {
    const paths = await nativeOpenFiles();
    if (paths && paths.length) await convImport(paths);
  } else {
    const inp = document.createElement("input");
    inp.type = "file"; inp.multiple = true;
    inp.onchange = () => convUpload([...inp.files]);
    inp.click();
  }
}

async function convImport(paths, crs) {
  let r;
  try { r = await apiTask("กำลังเปิดไฟล์", "/api/import", { paths, crs }, "เปิดไฟล์…"); }
  catch (e) { modal("เปิดไฟล์ไม่ได้", e.message); return; }
  await convHandle(r);
}

async function convUpload(files, crs) {
  if (!files.length) return;
  let r;
  try { r = await uploadTask("กำลังเปิดไฟล์", "/api/import_upload" + (crs ? `?crs=${encodeURIComponent(crs)}` : ""), files); }
  catch (e) { modal("เปิดไฟล์ไม่ได้", e.message); return; }
  await convHandle(r);
}

async function convHandle(r) {
  r.layers.forEach((info) => {
    const g = { ...info, color: GIS_COLORS[C.items.length % GIS_COLORS.length], on: true, opacity: 0.9 };
    if (g.type === "vector") g.label_auto = g.label_field;
    g.layer = g.type === "raster"
      ? L.tileLayer(`/tiles/${g.id}/{z}/{x}/{y}.png`, { pane: "convRaster", maxZoom: 22, maxNativeZoom: 21, bounds: L.latLngBounds(g.bounds) })
      : buildVector(g);
    g.layer.addTo(C.map);
    C.items.push(g);
  });
  if (r.layers.length) {
    toast(`เพิ่มแล้ว ${r.layers.length} รายการ`);
    convFit();
  }
  renderConvList();
  if (r.errors.length) await modal("บางไฟล์เปิดไม่ได้", r.errors.map((e) => `${e.file}\n${e.message}`).join("\n\n"));
  await askCrs(r, (c, p) => convImport(p, c));
}

function convFit(items = C.items.filter((g) => g.on)) {
  if (!items.length) return;
  const b = L.latLngBounds(items[0].bounds);
  items.slice(1).forEach((g) => b.extend(L.latLngBounds(g.bounds)));
  C.map.fitBounds(b, { maxZoom: 18 });
}

function renderConvList() {
  const box = $("#convList");
  box.innerHTML = C.items.length || SK.feats.length ? "" : `<div class="muted" style="margin-top:6px">ยังไม่มีไฟล์</div>`;
  if (SK.feats.length) {
    const d = document.createElement("div");
    d.className = "layer";
    d.innerHTML = `<div class="lh"><input type="checkbox" ${C.skOn ? "checked" : ""} class="vis" title="รวมในไฟล์ที่แปลง">
      <span class="sw" style="background:#ff3b30"></span><span class="conv-kind">วาด</span>
      <span class="nm">สิ่งที่วาดบนแผนที่ (${SK.feats.length} รายการ)</span>
      <button class="icon-btn zoom">ซูม</button><button class="icon-btn list">รายการ</button></div>`;
    $(".vis", d).onchange = (e) => { C.skOn = e.target.checked; updateConvOpts(); };
    $(".zoom", d).onclick = () => { const g = L.featureGroup(C.map._sk.getLayers()); if (g.getLayers().length) C.map.fitBounds(g.getBounds().pad(0.2), { maxZoom: 17 }); };
    $(".list", d).onclick = () => skList(C.map);
    box.appendChild(d);
  }
  C.items.forEach((g) => {
    const d = document.createElement("div");
    d.className = "layer";
    const vec = g.type === "vector";
    const fields = vec ? `<option value="">อัตโนมัติ</option>` + g.fields.map((f) => `<option ${f === g.label_pick ? "selected" : ""}>${f}</option>`).join("") : "";
    d.innerHTML = `<div class="lh">
        <input type="checkbox" ${g.on ? "checked" : ""} class="vis" title="รวมในไฟล์ที่แปลง">
        <span class="sw" style="background:${vec ? g.color : "linear-gradient(135deg,#7a8,#345)"}"></span>
        <span class="conv-kind">${vec ? "จุด/เส้น" : "ภาพ"}</span>
        <span class="nm">${g.name}</span>
        <button class="icon-btn zoom">ซูม</button>
        <button class="icon-btn del">เอาออก</button></div>
      ${vec ? `<div class="ctl"><span>ชื่อจุดจาก</span><select class="lbl">${fields}</select></div>
        <div class="ctl"><span>สีเส้น</span><input type="color" value="${g.color}" class="col"></div>
        <div class="muted" style="font-size:13px">${g.count} รายการ</div>` : ""}`;
    $(".vis", d).onchange = (e) => { g.on = e.target.checked; g.on ? g.layer.addTo(C.map) : C.map.removeLayer(g.layer); updateConvOpts(); };
    $(".zoom", d).onclick = () => C.map.fitBounds(g.bounds, { maxZoom: 18 });
    $(".del", d).onclick = () => { C.map.removeLayer(g.layer); C.items = C.items.filter((x) => x !== g); renderConvList(); };
    if (vec) {
      const rebuild = () => { const was = C.map.hasLayer(g.layer); C.map.removeLayer(g.layer); g.layer = buildVector(g); if (was) g.layer.addTo(C.map); };
      $(".lbl", d).onchange = (e) => { g.label_pick = e.target.value || null; g.label_field = g.label_pick || g.label_auto; rebuild(); };
      $(".col", d).onchange = (e) => { g.color = e.target.value; rebuild(); renderConvList(); };
    }
    box.appendChild(d);
  });
  updateConvOpts();
}

function updateConvOpts() {
  const sel = C.items.filter((g) => g.on);
  const hasRaster = sel.some((g) => g.type === "raster");
  const kml = $("#convFmt option[value=kml]");
  kml.disabled = hasRaster;
  kml.textContent = hasRaster ? "KML (ใช้ไม่ได้เมื่อมีภาพ)" : "KML";
  if (hasRaster) $("#convFmt").value = "kmz";
  $("#convSize").disabled = !hasRaster;
  $("#convMode").disabled = !hasRaster;
  $("#convRun").disabled = !sel.length && !(C.skOn && SK.feats.length);
}

async function convRun() {
  const sel = C.items.filter((g) => g.on);
  const withSk = C.skOn && SK.feats.length > 0;
  if (!sel.length && !withSk) return;
  const folder = await chooseFolder();
  if (!folder) return;
  const body = {
    folder, title: $("#convTitle").value.trim(),
    budget_mb: $("#convSize").value ? +$("#convSize").value : null,
    raster_ids: sel.filter((g) => g.type === "raster").map((g) => g.id),
    vectors: sel.filter((g) => g.type === "vector").map((g) => ({ id: g.id, color: g.color, label_field: g.label_pick || null })),
    grid: $("#convGrid").checked, mgrs_in_name: $("#convMgrsName").checked, fmt: $("#convFmt").value,
    mode: $("#convMode").value,
    sketch: withSk ? skGeoJSON() : null,
  };
  try {
    const r = await apiTask("กำลังแปลงไฟล์", "/api/convert", body, "เตรียมข้อมูล…");
    const box = $("#convResult");
    box.hidden = false;
    const over = body.raster_ids.length && body.budget_mb && r.size_mb > body.budget_mb;
    box.innerHTML = `<div class="card-title">แปลงไฟล์เสร็จแล้ว</div>
      <div style="word-break:break-all"><b>${r.files[0]}</b> · ${r.size_mb} MB</div>
      <div style="word-break:break-all" class="muted">${r.folder}</div>
      ${r.rasters.map((x) => `<div>ภาพ ${x.name}: ความละเอียด ${x.gsd_m} ม./พิกเซล</div>`).join("")}
      ${r.vectors.map((x) => `<div>${x.name}: ${x.count} รายการ (ใส่ MGRS แล้ว)</div>`).join("")}
      ${over ? `<div style="color:var(--danger)">ไฟล์ใหญ่กว่าที่เลือก ลองเลือกขนาดเล็กลง หรือแยกภาพเป็นหลายไฟล์</div>` : ""}
      <small class="muted block">ส่งไฟล์ทาง LINE แล้วเปิดด้วยแอป Google Earth บนมือถือ ·
        แตะที่จุดเพื่อดูพิกัด MGRS · เปิด/ปิดแต่ละชั้นได้ที่เมนูโปรเจ็กต์ของ Google Earth</small>
      <button class="btn" id="convOpen">เปิดโฟลเดอร์</button>`;
    $("#convOpen").onclick = () => api("/api/open_folder", { folder: r.folder });
  } catch (e) { modal("แปลงไฟล์ไม่สำเร็จ", e.message); }
}

// ---------------------------------------------------------------------------
// ตั้งค่า
// ---------------------------------------------------------------------------
function openAbout() {
  const d = document.createElement("div");
  d.className = "about";
  d.innerHTML = `
    <div class="about-logos"><img class="main" src="img/emblem.png" alt="ตรากองกำลังสุรศักดิ์มนตรี"><img class="sub" src="img/raven.png" alt="ตรา RAVEN UAV TEAM"></div>
    <div class="about-name"><span>S.</span>BorderWatch</div>
    <div>ระบบติดตามการเปลี่ยนแปลงพื้นที่ชายแดนจากภาพดาวเทียมและโดรน</div>
    <div class="about-unit">${BRAND.unit}</div>
    <div class="about-team">${BRAND.team}</div>
    <div class="about-dev">พัฒนาโดย <img src="img/ddm.png" alt="DDM"> ${BRAND.dev}</div>
    <small class="muted block">รุ่น ${(S.info && S.info.version) || "-"}</small>`;
  modal("เกี่ยวกับโปรแกรม", d);
}

async function openSettings() {
  const wrap = document.createElement("div");
  wrap.innerHTML = `<div class="opt-row"><label>รูปแบบพิกัดหลัก</label><select id="setFmt">
      <option value="mgrs">MGRS (WGS84) แนะนำสำหรับงานทหาร</option><option value="utm">UTM (WGS84)</option>
      <option value="dd">ละติจูด/ลองจิจูด (ทศนิยม)</option><option value="dms">องศา ลิปดา ฟิลิปดา</option></select></div>
    <div class="opt-row"><label>ความละเอียด MGRS</label><select id="setPrec">
      <option value="5">10 หลัก (1 ม.)</option><option value="4">8 หลัก (10 ม.)</option><option value="3">6 หลัก (100 ม.)</option></select></div>
    <label class="check"><input type="checkbox" id="setGrid"> <span>แสดงเส้นกริด MGRS บนแผนที่เสมอ</span></label>
    <small class="muted">ใช้กับแถบพิกัดตามเมาส์ รายการ และรายงาน · คลิกขวาบนแผนที่เพื่อดู/คัดลอกพิกัดทุกรูปแบบ</small>`;
  $("#setFmt", wrap).value = S.settings.fmt; $("#setPrec", wrap).value = S.settings.prec; $("#setGrid", wrap).checked = S.settings.grid;
  const ok = await modal("ตั้งค่าพิกัด", wrap, [{ label: "ยกเลิก", value: false }, { label: "บันทึก", primary: true, value: true }]);
  if (!ok) return;
  S.settings.fmt = $("#setFmt", wrap).value; S.settings.prec = +$("#setPrec", wrap).value; S.settings.grid = $("#setGrid", wrap).checked;
  saveSettings();
  [mapAoi, mapRes, C.map].forEach((m) => m && m._grid && m._grid.enable(S.settings.grid));
  renderLayerPanel();
  if (S.result && S.result.mode === "pair") showResult();
  renderPins && pinLyr && renderPins();
}

// ---------------------------------------------------------------------------
// การนำทาง
// ---------------------------------------------------------------------------
function canNext() {
  if (S.step === 1) return S.periodsOk;
  if (S.step === 2) return !!(S.aoiCheck && S.aoiCheck.ok);
  if (S.step === 3) return !!S.result && !S.running;
  return false;
}

function updateNav() {
  const back = $("#backBtn"), next = $("#nextBtn"), msg = $("#navMsg");
  back.style.visibility = S.step > 1 ? "visible" : "hidden";
  back.disabled = !!S.running;
  next.style.visibility = S.step < 4 ? "visible" : "hidden";
  next.disabled = !canNext();
  const m = {
    1: S.periodsOk ? "เลือกข้อมูลแล้ว กด 'ถัดไป' เพื่อเลือกพื้นที่" : "กรุณาเลือกข้อมูลให้ครบถ้วน",
    2: S.aoiCheck ? (S.aoiCheck.ok ? "เลือกพื้นที่แล้ว กด 'ถัดไป'" : "พื้นที่ใหญ่เกินไป กรุณาวาดใหม่") : (droneFiles().length ? "กด 'ใช้ขอบเขตภาพโดรน' หรือวาดพื้นที่" : "กดปุ่ม 'วาดสี่เหลี่ยม' แล้วลากบนแผนที่"),
    3: S.running ? "กำลังประมวลผล กรุณารอสักครู่…" : (S.result ? "มีผลลัพธ์แล้ว กด 'ถัดไป' เพื่อดู" : "กด 'เริ่มประมวลผล'"),
    4: "คลิกขวา = ดู/คัดลอกพิกัด · แท็บ 'หมุด/วัด' = ปักหมุด วัดระยะ/ทิศ (มิล)",
  };
  msg.textContent = m[S.step];
  if (S.step === 1 && S.periodsOk) S.maxStep = Math.max(S.maxStep, 2);
  if (S.step === 2 && S.aoiCheck && S.aoiCheck.ok) S.maxStep = Math.max(S.maxStep, 3);
  if (!S.periodsOk) S.maxStep = 1;
  else if (!(S.aoiCheck && S.aoiCheck.ok)) S.maxStep = Math.min(S.maxStep, 2);
  if (!S.result) S.maxStep = Math.min(S.maxStep, 3);
  $$(".step").forEach((b) => {
    const n = +b.dataset.step;
    b.disabled = n > S.maxStep || !!S.running;
    b.classList.toggle("active", n === S.step);
    b.classList.toggle("done", n < S.step);
  });
}

function goStep(n) {
  closeConvert();
  S.step = n;
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === `page${n}`));
  if (n === 2) { setTimeout(() => mapAoi.invalidateSize(), 30); refreshDroneFootprints(); if (S.aoi) setAoi(S.aoi); }
  if (n === 3) renderSummary();
  if (n === 4 && mapRes) setTimeout(() => { mapRes.invalidateSize(); mapRes2.invalidateSize(); }, 30);
  updateNav();
}

// ตรวจ server: ถูกรีสตาร์ต (ไฟล์ที่เปิดไว้หาย) หรือรันโค้ดเก่าอยู่ → แจ้งให้โหลดหน้าใหม่ แทนที่จะเงียบ
async function watchServer() {
  let first = null, warned = false;
  const check = async () => {
    let r;
    try { r = await api("/api/ping"); } catch (e) { return; }
    if (!first) first = r.instance;
    if (warned) return;
    if (r.instance !== first) {
      warned = true;
      modal("server เริ่มใหม่แล้ว", "server ถูกรีสตาร์ต (เช่น มีการแก้โค้ด) ไฟล์ที่เปิดไว้ในโปรแกรมหายไปแล้ว\n" +
        "กด F5 เพื่อโหลดหน้าใหม่ แล้วเพิ่มไฟล์อีกครั้ง\n(สิ่งที่วาดไว้: บันทึก GeoJSON ก่อนกด F5)");
    } else if (r.stale) {
      warned = true;
      modal("server ใช้โค้ดเก่า", "มีการแก้ไขโค้ดแต่ server ยังไม่ได้เริ่มใหม่ ผลลัพธ์อาจไม่ตรงกับโค้ดล่าสุด\n" +
        "ปิดหน้าต่าง dev.bat แล้วเปิดใหม่ จากนั้นกด F5");
    }
  };
  await check();
  setInterval(check, 4000);
}

async function init() {
  initPeriods();
  initAoiMap();
  $("#nextBtn").onclick = () => canNext() && goStep(S.step + 1);
  $("#backBtn").onclick = () => S.step > 1 && goStep(S.step - 1);
  $$(".step").forEach((b) => b.onclick = () => goStep(+b.dataset.step));
  $$("input[name=sensor]").forEach((r) => r.addEventListener("change", checkPeriods));
  $("#runBtn").onclick = runJob;
  $("#cancelBtn").onclick = () => api("/api/cancel", {});
  $("#loadScenes").onclick = loadScenes;
  $("#settingsBtn").onclick = openSettings;
  $("#aboutBtn").onclick = openAbout;
  $("#creditBtn").onclick = openAbout;
  watchServer();
  $("#convBtn").onclick = () => openConvert();
  $("#convAdd").onclick = convAdd;
  $("#convRun").onclick = convRun;
  $$("#page1 select, #page1 input").forEach((el) => el.addEventListener("change", invalidateResult));
  try {
    S.info = await api("/api/info");
    $("#deviceInfo").dataset.tip = `ประมวลผล AI: ${S.info.device}`;
    $("#deviceInfo").classList.toggle("gpu", /GPU/i.test(S.info.device));
  } catch (e) { $("#deviceInfo").dataset.tip = "ประมวลผล AI: -"; }
  updateNav();
}

document.addEventListener("DOMContentLoaded", init);
