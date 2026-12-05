/* แปลง ละติจูด/ลองจิจูด (WGS84) → UTM / MGRS ในหน้าจอ (ไม่ต้องถามเซิร์ฟเวอร์ ใช้กับแถบพิกัดตามเมาส์)
 * สูตร Transverse Mercator มาตรฐาน (ความแม่นระดับมิลลิเมตรในโซน) */
"use strict";
(function (g) {
  const a = 6378137.0, f = 1 / 298.257223563, k0 = 0.9996;
  const e2 = f * (2 - f), ep2 = e2 / (1 - e2);
  const e4 = e2 * e2, e6 = e4 * e2;
  const BANDS = "CDEFGHJKLMNPQRSTUVWXX";
  const SETS = ["STUVWXYZ", "ABCDEFGH", "JKLMNPQR"];
  const ROWS = "ABCDEFGHJKLMNPQRSTUV";

  function utm(lat, lon, forceZone) {
    const zone = forceZone || Math.floor((lon + 180) / 6) + 1;
    const lon0 = ((zone - 1) * 6 - 180 + 3) * Math.PI / 180;
    const phi = lat * Math.PI / 180, lam = lon * Math.PI / 180;
    const s = Math.sin(phi), c = Math.cos(phi), t = Math.tan(phi);
    const N = a / Math.sqrt(1 - e2 * s * s);
    const T = t * t, C = ep2 * c * c, A = c * (lam - lon0);
    const M = a * ((1 - e2 / 4 - 3 * e4 / 64 - 5 * e6 / 256) * phi
      - (3 * e2 / 8 + 3 * e4 / 32 + 45 * e6 / 1024) * Math.sin(2 * phi)
      + (15 * e4 / 256 + 45 * e6 / 1024) * Math.sin(4 * phi)
      - (35 * e6 / 3072) * Math.sin(6 * phi));
    const E = k0 * N * (A + (1 - T + C) * A ** 3 / 6 + (5 - 18 * T + T * T + 72 * C - 58 * ep2) * A ** 5 / 120) + 500000;
    let Nn = k0 * (M + N * t * (A * A / 2 + (5 - T + 9 * C + 4 * C * C) * A ** 4 / 24
      + (61 - 58 * T + T * T + 600 * C - 330 * ep2) * A ** 6 / 720));
    if (lat < 0) Nn += 10000000;
    // มุมบรรจบกริด (grid convergence) ใช้แปลงทิศจริง ↔ ทิศกริด
    const conv = Math.atan(Math.tan(lam - lon0) * s) * 180 / Math.PI;
    return { zone, hemi: lat >= 0 ? "N" : "S", E, N: Nn, conv };
  }

  function mgrs(lat, lon, digits) {
    digits = digits || 5;
    if (lat < -80 || lat > 84) return "—";
    const u = utm(lat, lon);
    const band = BANDS[Math.floor((lat + 80) / 8)];
    const col = SETS[u.zone % 3][Math.floor(u.E / 100000) - 1];
    const row = ROWS[(Math.floor(u.N / 100000) + (u.zone % 2 === 0 ? 5 : 0)) % 20];
    const div = 10 ** (5 - digits);
    const e = String(Math.floor((u.E % 100000) / div)).padStart(digits, "0");
    const n = String(Math.floor((u.N % 100000) / div)).padStart(digits, "0");
    return `${u.zone}${band} ${col}${row} ${e} ${n}`;
  }

  function dms(v, pos, neg) {
    const h = v >= 0 ? pos : neg;
    v = Math.abs(v);
    const d = Math.floor(v), m = Math.floor((v - d) * 60), s = ((v - d) * 60 - m) * 60;
    return `${d}°${String(m).padStart(2, "0")}'${s.toFixed(1).padStart(4, "0")}"${h}`;
  }

  /* ระยะทาง (เมตร) และทิศ (มุมภาคจริง) บนทรงรีโดยประมาณ (สูตร haversine บนรัศมีเฉลี่ย) */
  function distBearing(lat1, lon1, lat2, lon2) {
    const R = 6371008.8, r = Math.PI / 180;
    const p1 = lat1 * r, p2 = lat2 * r, dp = (lat2 - lat1) * r, dl = (lon2 - lon1) * r;
    const h = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    const d = 2 * R * Math.asin(Math.sqrt(h));
    const y = Math.sin(dl) * Math.cos(p2), x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    const brg = (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
    return { d, brg };
  }

  g.Geo = { utm, mgrs, dms, distBearing };
})(window);
