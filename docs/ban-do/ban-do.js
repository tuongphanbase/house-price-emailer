// Bản đồ giá nhà: đọc tin.json (tools/ban_do.py viết) và quan.json (ranh giới), không gọi ra ngoài.
{
const LOAI = { canho: "căn hộ", nha: "nhà" };
const BAC = { canho: [50, 60, 70, 80], nha: [75, 100, 150, 200] }; // mốc đổi màu, triệu/m²
const DU_TIN = 3; // dưới số này thì chỉ kẻ sọc
const NGAY = 864e5;
const $ = id => document.getElementById(id);
const so = (v, le = 0) => v.toLocaleString("vi-VN", { maximumFractionDigits: le });
const giaM2 = v => so(v, v < 100 ? 1 : 0);
const tien = v => v >= 1000 ? so(v / 1000, 3) + " tỷ" : so(v) + " triệu";
const moc = s => Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10));
const iso = ms => new Date(ms).toISOString().slice(0, 10);
const ngay = s => s.slice(8, 10) + "/" + s.slice(5, 7) + "/" + s.slice(0, 4);
const ngan = q => q.replace(/^(Quận|Huyện|Thị xã)\s+/i, "");
const khoa = q => q.normalize("NFC").toLowerCase();
const giua = a => { const s = [...a].sort((x, y) => x - y), n = s.length; return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2; };

const the = (ten, thuoc = {}, ...con) => { // phần tử HTML, chữ luôn là chữ
  const e = document.createElement(ten);
  for (const [k, v] of Object.entries(thuoc)) v === true ? e.setAttribute(k, "") : v != null && v !== false && e.setAttribute(k, v);
  e.append(...con.flat().filter(c => c != null && c !== false));
  return e;
};
const ve = (ten, thuoc = {}, ...con) => {
  const e = document.createElementNS("http://www.w3.org/2000/svg", ten);
  for (const [k, v] of Object.entries(thuoc)) e.setAttribute(k, v);
  e.append(...con);
  return e;
};

let tin, vung, dl;
const xem = { loai: "canho", khung: "gan", quan: null, ngay: null };

const giaNgay = (t, d) => { let g = t.gia[0][1]; for (const [n, v] of t.gia) if (n <= d) g = v; return g; };
const con = (t, d) => t.tu <= d && d <= t.den;
const m2 = (t, d) => giaNgay(t, d) / t.dt;
const loc = (d, quan, loai = xem.loai) => tin.filter(t => t.loai === loai && !t.bo && con(t, d) && (!quan || khoa(t.quan) === khoa(quan)));
const bac = v => BAC[xem.loai].filter(m => v >= m).length;
const tom = ds => ds.length ? { n: ds.length, v: giua(ds.map(t => m2(t, xem.ngay))) } : null;

// Quận, huyện bot chỉ bắt đầu tìm sau này: tin ở đó mới với bot, không phải mới trên thị trường.
function khuMoi(quan) {
  const m = dl.moc?.[0];
  return m && tin.filter(t => khoa(t.quan) === khoa(quan)).every(t => t.tu >= m.ngay) ? m.ngay : null;
}

// Vì sao giá giữa khác ngày đầu: tin mới, tin hết, hay chính tin đó đổi giá.
function viSao(quan) {
  const a = loc(dl.tu, quan), b = loc(xem.ngay, quan), id = x => new Set(x.map(t => t.id));
  const A = id(a), B = id(b);
  return { a, b, moi: b.filter(t => !A.has(t.id)).length, het: a.filter(t => !B.has(t.id)).length,
    doi: b.filter(t => giaNgay(t, xem.ngay) !== giaNgay(t, t.tu)).length };
}
function cau({ a, b, moi, het, doi }) {
  if (xem.ngay === dl.tu) return "Đây là ngày đầu bot có số liệu.";
  const xa = b.filter(t => khuMoi(t.quan)).length;
  if (xa && xa === b.length && !a.length) return `Bot chỉ tìm ở đây từ ${ngay(khuMoi(b[0].quan))}.`;
  const y = [moi && `${moi} tin mới` + (xa ? ` (${xa} ở khu bot mới tìm)` : ""), het && `${het} tin không còn`, doi && `${doi} tin đổi giá`].filter(Boolean);
  if (!y.length) return "Vẫn những tin cũ, giá không đổi.";
  const s = y.join(", ") + (doi ? "" : ", không tin nào đổi giá") + ".";
  return s[0].toUpperCase() + s.slice(1);
}

// ---------- bản đồ ----------
const COS = Math.cos(21 * Math.PI / 180);
const khungCua = ds => { const x = [], y = []; ds.forEach(q => q.vung.forEach(r => r.forEach(p => { x.push(p[0] * COS); y.push(-p[1]); }))); return [Math.min(...x), Math.min(...y), Math.max(...x), Math.max(...y)]; };

function tam(vong) { // điểm nằm sâu nhất trong hình, để đặt chữ
  const xs = vong.map(p => p[0]), ys = vong.map(p => p[1]), x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  let tot = { d: -1 };
  for (let i = 1; i < 26; i++) for (let j = 1; j < 26; j++) {
    const x = x0 + (x1 - x0) * i / 26, y = y0 + (y1 - y0) * j / 26;
    let trong = false, d = Infinity, trai = -Infinity, phai = Infinity;
    for (let k = 0, h = vong.length - 1; k < vong.length; h = k++) {
      const [ax, ay] = vong[h], [bx, by] = vong[k];
      if ((ay > y) !== (by > y)) { const cx = (bx - ax) * (y - ay) / (by - ay) + ax; if (x < cx) { trong = !trong; phai = Math.min(phai, cx); } else trai = Math.max(trai, cx); }
      const dx = bx - ax, dy = by - ay, t = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1)));
      d = Math.min(d, Math.hypot(x - ax - t * dx, y - ay - t * dy));
    }
    if (trong && d > tot.d) tot = { d, x, y, rong: 2 * Math.min(x - trai, phai - x) };
  }
  return tot;
}

let nho = { khoa: "" }; // chỗ đặt chữ chỉ đổi khi khung hoặc cỡ bản đồ đổi
function veBanDo() {
  const svg = $("map"), W = svg.clientWidth, H = svg.clientHeight;
  if (!W || !H) return;
  const coTin = new Set(tin.map(t => khoa(t.quan)));
  const [x0, y0, x1, y1] = khungCua(xem.khung === "gan" ? vung.filter(q => coTin.has(khoa(q.ten))) : vung);
  const s = Math.min((W - 12) / (x1 - x0), (H - 12) / (y1 - y0)), dx = (W - s * (x1 - x0)) / 2, dy = (H - s * (y1 - y0)) / 2;
  const chieu = ([x, y]) => [(x * COS - x0) * s + dx, (-y - y0) * s + dy];
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const dau = [W, H, xem.khung].join();
  if (nho.khoa !== dau) nho = { khoa: dau, hinh: new Map(vung.map(q => { const v = q.vung.map(r => r.map(chieu)); return [q, { vong: v, c: tam(v.reduce((a, b) => b.length > a.length ? b : a)) }]; })) };
  const defs = ve("defs");
  for (let i = 0; i < 5; i++) defs.append(ve("pattern", { id: "soc" + i, width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" },
    ve("rect", { width: 7, height: 7, style: "fill:var(--bg)" }), ve("rect", { width: 2.6, height: 7, style: `fill:var(--c${i})` })));
  const hinh = ve("g"), tren = ve("g"), chu = ve("g");
  const nhan = []; // chữ đặt sau cùng, để hai tên quận không đè lên nhau
  for (const q of vung) {
    const r = tom(loc(xem.ngay, q.ten)), it = r && r.n < DU_TIN, b = r && bac(r.v);
    const { vong, c } = nho.hinh.get(q), chon = xem.quan && khoa(xem.quan) === khoa(q.ten);
    const p = ve("path", { d: vong.map(v => "M" + v.map(c => c[0].toFixed(1) + " " + c[1].toFixed(1)).join("L") + "Z").join(""),
      class: "q" + (!r ? " none" : it ? " few" : "") + (chon ? " on" : ""), "data-quan": q.ten,
      "aria-label": r ? `${q.ten}: ${giaM2(r.v)} triệu mỗi mét vuông, ${r.n} tin` : `${q.ten}: chưa có tin` });
    if (it) p.setAttribute("fill", `url(#soc${b})`); else if (r) p.style.fill = `var(--c${b})`;
    if (r || chon) { p.setAttribute("tabindex", 0); p.setAttribute("role", "button"); p.setAttribute("aria-pressed", String(!!chon)); }
    (chon ? tren : hinh).append(p);
    if (c.x < 20 || c.x > W - 20 || c.y < 14 || c.y > H - 14) continue;
    const ten = ngan(q.ten), dong = [];
    if (r) {
      const n = `${r.n} tin`, vua = c.rong * 1.5 >= ten.length * 6;
      if (vua && c.d > 24) dong.push([ten], [giaM2(r.v), "v"], [n]);
      else if (vua && c.d > 12) dong.push([ten], [giaM2(r.v), "v"]);
      else if (c.d > 8) dong.push([giaM2(r.v), "v"]);
    } else if (c.rong >= ten.length * 6.4 && c.d > 9) dong.push([ten]);
    if (dong.length) nhan.push({ c, dong, r, it, b, ten: q.ten });
  }
  const o = [], rongChu = ([w, k]) => w.length * (k ? 8.6 : 6.2);
  const hop = ({ c }, d) => { const w = Math.max(...d.map(rongChu)) / 2, h = d.length * 7.5; return [c.x - w, c.y - h, c.x + w, c.y + h]; };
  const trung = a => o.some(b => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]);
  const gia = d => d.filter(x => x[1]);
  // Số giá của mọi quận giữ chỗ trước, rồi mới tới tên quận nào còn chỗ.
  for (const n of nhan) if (n.r) o.push(n.o = hop(n, gia(n.dong)));
  for (const n of nhan) {
    if (n.o) o.splice(o.indexOf(n.o), 1);
    let dong = [n.dong, n.dong.slice(0, 2), gia(n.dong)].find(d => d.length && !trung(hop(n, d)));
    if (!dong && n.r) dong = gia(n.dong);
    if (!dong) continue;
    o.push(hop(n, dong));
    const { c, r, it, b } = n;
    const t = ve("text", { class: "lab" + (!r ? " none" : it ? " few" : "") });
    if (r && !it) { t.style.fill = `var(--t${b})`; t.style.stroke = `var(--c${b})`; }
    dong.forEach(([w, k], i) => t.append(ve("tspan", { x: c.x.toFixed(1), y: (c.y + 4 + (i - (dong.length - 1) / 2) * 15).toFixed(1), ...(k ? { class: k } : {}) }, w)));
    chu.append(t);
  }
  const dang = document.activeElement?.dataset?.quan;
  svg.replaceChildren(defs, hinh, tren, chu);
  if (dang) [...svg.querySelectorAll(".q")].find(p => p.dataset.quan === dang)?.focus();
}

function veChuGiai() {
  const m = BAC[xem.loai];
  const nhan = i => i === 0 ? `dưới ${m[0]}` : i === 4 ? `từ ${m[3]}` : `${m[i - 1]}–${m[i]}`;
  const o = [0, 1, 2, 3, 4].map(i => { const v = the("i"); v.style.background = `var(--c${i})`; return the("span", {}, v, nhan(i)); });
  $("legend").replaceChildren(the("span", {}, "Triệu đồng mỗi m²"), the("span", { class: "scale" }, o),
    the("span", { class: "key few" }, the("i"), `Dưới ${DU_TIN} tin`), the("span", { class: "key none" }, the("i"), "Chưa có tin"));
}

// ---------- bảng bên phải ----------
function dong(t) {
  const tong = moc(dl.den) - moc(dl.tu) || 1, vt = d => Math.max(0, Math.min(100, (moc(d) - moc(dl.tu)) / tong * 100));
  const g = giaNgay(t, xem.ngay < t.tu ? t.tu : xem.ngay > t.den ? t.den : xem.ngay), dau = t.gia[0][1];
  const ct = [!xem.quan && ngan(t.quan), t.dt && so(t.dt, 1) + " m²", t.pn && t.pn + " PN", t.dang && t.dang <= xem.ngay && "đăng " + ngay(t.dang)].filter(Boolean).join(" · ");
  const thanh = the("div", { class: "strip", title: `Bot thấy từ ${ngay(t.tu)} đến ${ngay(t.den)}` });
  const doan = the("i"); doan.style.left = vt(t.tu) + "%"; doan.style.width = Math.max(1, vt(t.den) - vt(t.tu)) + "%"; thanh.append(doan);
  t.gia.slice(1).forEach(([d]) => { const x = the("i", { class: "step" }); x.style.left = vt(d) + "%"; thanh.append(x); });
  const nay = the("i", { class: "now" }); nay.style.left = `calc(${vt(xem.ngay)}% - ${vt(xem.ngay) / 50}px)`; thanh.append(nay);
  return the("li", {},
    t.url ? the("a", { href: t.url, target: "_blank", rel: "noopener" }, t.ten) : the("span", { class: "ten" }, t.ten),
    the("div", { class: "r" }, t.bo || !t.dt ? tien(g) : giaM2(g / t.dt) + " tr/m²", !t.bo && t.dt ? the("small", {}, tien(g)) : null),
    the("div", { class: "m" }, ct),
    g !== dau && the("div", { class: "m" }, the("b", {}, `${g < dau ? "Giảm" : "Tăng"} từ ${tien(dau)} ngày ${ngay(t.gia.filter(x => x[0] <= xem.ngay).at(-1)[0])}`)),
    t.co?.includes("muc-nha") && the("div", { class: "m" }, "Đăng ở mục Nhà, tiêu đề ghi là căn hộ"),
    t.bo && the("div", { class: "m" }, t.bo),
    thanh);
}

function veBang() {
  const ds = loc(xem.ngay, xem.quan).sort((a, b) => m2(a, xem.ngay) - m2(b, xem.ngay)), r = tom(ds);
  const cung = t => t.loai === xem.loai && (!xem.quan || khoa(t.quan) === khoa(xem.quan));
  $("pTen").textContent = (xem.quan || "Tất cả quận, huyện") + ", " + LOAI[xem.loai];
  $("boChon").hidden = !xem.quan;
  const o = (b, s) => the("div", {}, the("b", {}, b), the("span", {}, s));
  $("pSo").replaceChildren(...(r ? [
    o(giaM2(r.v), r.n > 1 ? "triệu/m², giá ở giữa" : "triệu/m², của một tin"),
    r.n > 1 && o(giaM2(m2(ds[0], xem.ngay)) + "–" + giaM2(m2(ds.at(-1), xem.ngay)), "thấp nhất và cao nhất"),
    o(String(r.n), "tin đang rao")].filter(Boolean) : [the("span", {}, `Không có tin ${LOAI[xem.loai]} nào vào ngày này.`)]));
  const vs = viSao(xem.quan), vi = cau(vs), rieng = !vs.a.length || xem.ngay === dl.tu;
  $("pVi").textContent = !r ? "" : (r.n < DU_TIN ? "Ít tin quá nên chỉ để tham khảo. " : "") + (rieng ? vi : `So với ${ngay(dl.tu)}: ${vi[0].toLowerCase()}${vi.slice(1)}`);
  $("pTin").replaceChildren(...ds.map(dong));
  const gap = (id, ten, l) => { $(id).hidden = !l.length; $(id).querySelector("summary").textContent = `${ten} (${l.length})`; $(id).querySelector("ul").replaceChildren(...l.map(dong)); };
  gap("pHet", "Tin không còn trước ngày này", tin.filter(t => cung(t) && !t.bo && t.den < xem.ngay));
  gap("pBo", "Tin không tính vào giá", tin.filter(t => cung(t) && t.bo && t.tu <= xem.ngay));
}

function veSoSanh() {
  const doi = tin.filter(t => t.gia.length > 1), t = doi[0];
  $("dTieuDe").textContent = `Giá rao từ ${ngay(dl.tu)} đến ${ngay(dl.den)}`;
  $("dTomTat").textContent = !doi.length ? `Trong ${tin.length} tin bot từng thấy, chưa tin nào đổi giá.`
    : `Trong ${tin.length} tin bot từng thấy, chỉ ${doi.length} tin đổi giá` + (doi.length === 1 ? `: ${t.quan}, ${so(t.dt, 1)} m², từ ${tien(t.gia[0][1])} thành ${tien(t.gia.at(-1)[1])} ngày ${ngay(t.gia.at(-1)[0])}. ` : ". ")
      + "Vì vậy giá giữa của một quận khác đi chủ yếu do có tin mới đăng hoặc tin cũ không còn.";
  $("thDau").textContent = ngay(dl.tu); $("thNay").textContent = ngay(xem.ngay);
  const o = (ds, d) => the("td", { class: "r", "data-l": ngay(d) }, ds.length ? [giaM2(giua(ds.map(x => m2(x, d)))) + " ", the("small", {}, `tr/m² · ${ds.length} tin`)] : the("small", {}, "chưa có tin"));
  const hang = vung.map(q => ({ q: q.ten, v: viSao(q.ten) })).filter(x => x.v.a.length || x.v.b.length)
    .sort((a, b) => (b.v.b.length ? giua(b.v.b.map(x => m2(x, xem.ngay))) : 0) - (a.v.b.length ? giua(a.v.b.map(x => m2(x, xem.ngay))) : 0));
  $("bang").replaceChildren(...hang.map(({ q, v }) => the("tr", {}, the("td", {}, the("button", { type: "button", class: "link", "data-chon": q }, q)),
    o(v.a, dl.tu), o(v.b, xem.ngay), the("td", {}, cau(v)))));
}

function veHet() {
  document.querySelectorAll("#loai button").forEach(b => { const n = loc(xem.ngay, null, b.dataset.loai).length;
    b.setAttribute("aria-pressed", String(b.dataset.loai === xem.loai)); b.replaceChildren(b.dataset.loai === "canho" ? "Căn hộ" : "Nhà", the("span", { class: "n" }, String(n))); });
  document.querySelectorAll("#khung button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.khung === xem.khung)));
  $("ngayChu").textContent = ngay(xem.ngay); $("ngay").setAttribute("aria-valuetext", ngay(xem.ngay));
  $("homNay").hidden = xem.ngay === dl.den;
  const m = (dl.moc || []).filter(x => xem.ngay < x.ngay)[0];
  $("moc").hidden = !m; if (m) $("moc").textContent = `Từ ${ngay(m.ngay)}: ${m.chu}`;
  veChuGiai(); veBanDo(); veBang(); veSoSanh();
}
const chon = q => { xem.quan = q; veHet(); };

function goi(e) { // ô chú thích theo chuột
  const p = e.target.closest?.(".q"), o = $("tip");
  if (!p || e.pointerType === "touch") { o.hidden = true; return; }
  const ds = loc(xem.ngay, p.dataset.quan), r = tom(ds), g = ds.map(t => m2(t, xem.ngay)), k = $("canvas").getBoundingClientRect();
  o.replaceChildren(the("strong", {}, p.dataset.quan), r ? `${giaM2(r.v)} triệu/m², ${r.n} tin` + (r.n > 1 ? `, từ ${giaM2(Math.min(...g))} đến ${giaM2(Math.max(...g))}` : "") : `Chưa có tin ${LOAI[xem.loai]}`);
  o.hidden = false;
  const x = e.clientX - k.left, y = e.clientY - k.top;
  o.style.left = Math.max(0, Math.min(x + 14, k.width - o.offsetWidth)) + "px";
  o.style.top = (y + 18 + o.offsetHeight > k.height ? y - o.offsetHeight - 10 : y + 18) + "px";
}

async function chay() {
  const lay = async f => { const r = await fetch(f, { cache: "no-cache" }); if (!r.ok) throw new Error(f + " " + r.status); return r.json(); };
  const [d, q] = await Promise.all([lay("tin.json"), lay("quan.json")]);
  dl = d; tin = d.tin; vung = q.quan; xem.ngay = d.den;
  const cu = Math.floor((Date.now() - moc(d.den)) / NGAY);
  $("moi").textContent = `Bot đọc Mogi gần nhất: ${ngay(d.den)}` + (cu > 3 ? `, đã ${cu} ngày` : "");
  $("moi").classList.toggle("old", cu > 3);
  const r = $("ngay"); r.max = (moc(d.den) - moc(d.tu)) / NGAY; r.value = r.max;
  $("dau").textContent = ngay(d.tu); $("cuoi").textContent = ngay(d.den);
  r.addEventListener("input", () => { xem.ngay = iso(moc(d.tu) + r.value * NGAY); veHet(); });
  $("homNay").addEventListener("click", () => { r.value = r.max; xem.ngay = d.den; veHet(); r.focus(); });
  $("loai").addEventListener("click", e => { const b = e.target.closest("button"); if (b) { xem.loai = b.dataset.loai; veHet(); } });
  $("khung").addEventListener("click", e => { const b = e.target.closest("button"); if (b) { xem.khung = b.dataset.khung; veHet(); } });
  $("boChon").addEventListener("click", () => chon(null));
  $("bang").addEventListener("click", e => { const b = e.target.closest("[data-chon]"); if (b) { chon(b.dataset.chon); document.querySelector("main").scrollIntoView({ block: "start" }); } });
  const bam = p => p && p.hasAttribute("tabindex") && chon(xem.quan === p.dataset.quan ? null : p.dataset.quan);
  $("map").addEventListener("click", e => bam(e.target.closest(".q")));
  $("map").addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { const p = e.target.closest(".q"); if (p) { e.preventDefault(); bam(p); } } });
  $("canvas").addEventListener("pointermove", goi); $("canvas").addEventListener("pointerleave", () => { $("tip").hidden = true; });
  veHet();
  const co = new ResizeObserver(() => veBanDo()); co.observe($("canvas"));
}
chay().catch(e => { console.error(e); $("moi").textContent = "Không tải được số liệu, bạn thử tải lại trang."; $("moi").classList.add("old"); });
}
