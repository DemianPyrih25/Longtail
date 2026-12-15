/* M14 perforation, the "black holes" of design/refs/light-frame-0.png, as an animated overlay on existing elements
   (port of design/prototype/js/perforation.js; the fragment shader is the prototype's, unchanged).
   The Pearl light (static/img/pearl-field-own.png) seen through a black plate with a staggered grid of round holes;
   each hole shows the light through one subpixel tint, its radius follows the light. Animations: holes breathe (6 s),
   a light band passes behind the plate every 9 s, the dots melt into smooth light as the element scrolls away
   (u_resolve), a radial dissolve-in on first view, a cursor loupe over the host, and (REFUSE card) a blue-lavender
   cluster highlight once when the card is first seen (decorative, it plots nothing).
   Exactly three places, each a screen-blended, masked canvas behind the element's text (z-index -1), never changing
   layout: M15 the REFUSE verdict card on /policy/{id}; M16 the /proof header band; M17 the footer wordband.
   One WebGL context for all places: a shared offscreen canvas renders the visible place and copies it into the place's
   2D canvas. Pauses off screen and in hidden tabs. Not under reduced motion or on low-power devices. */
import { reduced, calm, lowPower, desktop, webglOK, addTick, observe, clamp, smooth, easeInOut, viewProgress, scroll,
  STATIC_URL, layer, bench, loadCSS, wake } from "./fx-core.js";

const VERT = "attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }";
const FRAG = `precision highp float;
uniform vec2 u_res;
uniform float u_dpr, u_time, u_pitch, u_resolve, u_breath, u_wave, u_lensR, u_gain, u_reveal, u_chroma, u_vr, u_vs, u_phase;
uniform vec2 u_lens, u_origin;
uniform vec3 u_fpos;
uniform vec4 u_flash;
uniform vec2 u_tri[9];
uniform float u_ntri;
uniform sampler2D u_field;
const float PI = 3.14159265;
const float N = 256.0;
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
vec2 rot(vec2 v, float a) { float c = cos(a), s = sin(a); return vec2(c * v.x - s * v.y, s * v.x + c * v.y); }
vec4 bw(float v) { vec4 n = vec4(1.0, 2.0, 3.0, 4.0) - v; vec4 s = n * n * n; float x = s.x; float y = s.y - 4.0 * s.x; float z = s.z - 4.0 * s.y + 6.0 * s.x; return vec4(x, y, z, 6.0 - x - y - z) / 6.0; }
vec3 tap(vec2 uv) { return texture2D(u_field, clamp(uv, vec2(0.5 / N), vec2(1.0 - 0.5 / N))).rgb; }
vec3 mesh(vec2 uv) {
  vec2 p = uv * N - 0.5; vec2 f = fract(p); p -= f;
  vec4 xc = bw(f.x), yc = bw(f.y);
  vec4 c = p.xxyy + vec2(-0.5, 1.5).xyxy;
  vec4 s = vec4(xc.xz + xc.yw, yc.xz + yc.yw);
  vec4 o = (c + vec4(xc.yw, yc.yw) / s) / N;
  float sx = s.x / (s.x + s.y), sy = s.z / (s.z + s.w);
  return mix(mix(tap(o.yw), tap(o.xw), sx), mix(tap(o.yz), tap(o.xz), sx), sy);
}
float z1(float tau, float a) { return sin(tau + a) - sin(a); }
vec3 field(vec2 p) {
  vec2 q = (p - u_fpos.xy) / u_fpos.z;
  q.y = 1.0 - q.y;
  float tau = 2.0 * PI * (u_phase + u_time / 24.0);
  vec2 qs = q;
  float wl = smoothstep(-0.1, 1.1, q.x);
  q += 0.05 * vec2(0.55 * z1(tau, 1.3) * (1.0 - wl) + 0.35 * z1(2.0 * tau, 0.2) * sin(PI * q.y),
                   0.80 * z1(tau, 2.1) * sin(PI * clamp(q.x, 0.0, 1.0)) + 0.30 * z1(2.0 * tau, 2.9) * (q.x - 0.5));
  q += 0.022 * vec2(sin(q.y * 3.1 + tau + 0.3) - sin(q.y * 3.1 + 0.3), sin(q.x * 2.7 - tau + 1.7) - sin(q.x * 2.7 + 1.7));
  vec3 col = mesh(q);
  vec2 o = max(max(-qs, qs - 1.0), 0.0);
  float fo = 1.0 - smoothstep(0.0, 0.25, length(o));
  return mix(vec3(0.055, 0.055, 0.063), col, fo);
}
float sdTri(vec2 p, vec2 p0, vec2 p1, vec2 p2) {
  vec2 e0 = p1 - p0, e1 = p2 - p1, e2 = p0 - p2, v0 = p - p0, v1 = p - p1, v2 = p - p2;
  vec2 pq0 = v0 - e0 * clamp(dot(v0, e0) / dot(e0, e0), 0.0, 1.0);
  vec2 pq1 = v1 - e1 * clamp(dot(v1, e1) / dot(e1, e1), 0.0, 1.0);
  vec2 pq2 = v2 - e2 * clamp(dot(v2, e2) / dot(e2, e2), 0.0, 1.0);
  float s = sign(e0.x * e2.y - e0.y * e2.x);
  vec2 d = min(min(vec2(dot(pq0, pq0), s * (v0.x * e0.y - v0.y * e0.x)), vec2(dot(pq1, pq1), s * (v1.x * e1.y - v1.y * e1.x))), vec2(dot(pq2, pq2), s * (v2.x * e2.y - v2.y * e2.x)));
  return -sqrt(d.x) * sign(d.y);
}
float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
vec3 tintN(vec3 t) { vec3 n = t / luma(t); return 1.0 + (n - 1.0) * u_chroma; }
void main() {
  vec2 WH = u_res / u_dpr;
  vec2 p = vec2(gl_FragCoord.x, u_res.y - gl_FragCoord.y) / u_dpr;
  // M12 glass panes: inside each DOM shard the holes melt back into smooth light (local resolve)
  float pane = 0.0;
  for (int i = 0; i < 3; i++) {
    if (float(i) >= u_ntri) break;
    pane = max(pane, 1.0 - smoothstep(-6.0, 1.0, sdTri(p, u_tri[i * 3], u_tri[i * 3 + 1], u_tri[i * 3 + 2])));
  }
  float RS = max(u_resolve, pane);
  float P = u_pitch;
  // cursor lens (loupe)
  float la = 0.0;
  vec2 pg = p;
  if (u_lensR > 0.0) {
    float d = length(p - u_lens);
    la = 1.0 - smoothstep(0.0, u_lensR, d);
    la = la * la * (3.0 - 2.0 * la);
    pg = u_lens + (p - u_lens) / (1.0 + 0.6 * la);
  }
  // grid space: barrel warp, 0.6 deg turn, 0.3 px/s slide
  vec2 c = pg - WH * 0.5;
  float R2 = dot(WH * 0.5, WH * 0.5);
  c *= 1.0 + 0.04 * dot(c, c) / R2;
  c = rot(c, radians(0.6)) + vec2(u_time * 0.3, 0.0);
  float rowH = P * 0.8660254;
  float fr = c.y / rowH;
  float r0 = floor(fr + 0.5);
  float r1 = r0 + (fr > r0 ? 1.0 : -1.0);
  float off0 = mod(r0, 2.0) * 0.5 * P, off1 = mod(r1, 2.0) * 0.5 * P;
  float k0 = floor((c.x - off0) / P + 0.5), k1 = floor((c.x - off1) / P + 0.5);
  vec2 c0 = vec2(k0 * P + off0, r0 * rowH), c1 = vec2(k1 * P + off1, r1 * rowH);
  float d0 = length(c - c0), d1 = length(c - c1);
  vec2 cen = d0 < d1 ? c0 : c1;
  float row = d0 < d1 ? r0 : r1;
  float col = d0 < d1 ? k0 : k1;
  vec2 dv = c - cen;
  vec2 cellP = pg - dv;                    // approx. the cell centre in page space
  vec2 sp = mix(cellP, pg, smoothstep(0.35, 1.0, RS));
  vec3 L = field(sp);
  // light wave passing behind the plate (diagonal band)
  float dg = dot(p / WH, vec2(0.62, 0.38));
  float band = exp(-pow((dg - u_wave) / 0.075, 2.0));
  L += band * vec3(0.604, 0.604, 0.573) * 0.32;
  // decorative cluster highlight (M15): some holes in a soft disc tint blue-lavender and brighten
  float fa = 0.0;
  if (u_flash.w > 0.0) {
    float fd = length((cellP - u_flash.xy * WH) / WH.y) / max(u_flash.z, 1e-3);
    fa = (1.0 - smoothstep(0.55, 1.0, fd)) * u_flash.w * step(0.42, hash(vec2(row, col)));
  }
  float l = luma(L) * 1.15 + fa * 0.22;
  // subpixel tint, a repeating triad per column with a warm-taupe fourth every other row
  float idx = mod(col + row * 2.0, 4.0);
  vec3 tr = tintN(vec3(0.522, 0.463, 0.471)), tg = tintN(vec3(0.420, 0.494, 0.455)), tb = tintN(vec3(0.400, 0.439, 0.541)), tt = tintN(vec3(0.376, 0.365, 0.329));
  vec3 tn = idx < 1.0 ? tr : idx < 2.0 ? tg : idx < 3.0 ? tb : (mod(row, 2.0) < 1.0 ? tt : tb);
  // per-hole jitter so neighbours differ like real subpixels (the reference is not a clean stripe pattern)
  float hj = hash(vec2(col * 1.7, row * 2.3));
  vec3 tj = hj < 0.33 ? tr : hj < 0.66 ? tg : tb;
  tn = mix(tn, tj, 0.38 * step(0.55, hash(vec2(row, col * 3.1))));
  tn = mix(tn, tb * vec3(0.9, 1.0, 1.1), fa);
  tn = mix(tn, vec3(1.0), RS);
  // hole radius follows the light; breathing; radial dissolve-in
  // holes stay clearly apart (dark web between them, as in the reference); radius follows the light
  float rr = mix(0.07, 0.37, smoothstep(0.04, 0.6, l)) * P;
  rr *= 1.0 + 0.08 * u_breath * sin(2.0 * PI * u_time / 6.0 + row * 0.45 + col * 0.15);
  vec2 asp = vec2(WH.x / WH.y, 1.0);
  float dn = length((cellP / WH - u_origin) * asp);
  rr *= smoothstep(dn, dn + 0.12, u_reveal * 1.6);
  rr = mix(rr, P * 0.8, RS);
  float aa = mix(0.8, P * 0.75, RS);
  float sep = la * 0.11 * P;               // lens: the triad separates slightly
  vec3 m = vec3(1.0 - smoothstep(rr - aa, rr + aa, length(dv + vec2(sep, 0.0))),
                1.0 - smoothstep(rr - aa, rr + aa, length(dv)),
                1.0 - smoothstep(rr - aa, rr + aa, length(dv - vec2(sep, 0.0))));
  vec3 dotc = mix(l * tn, L, 0.04 + 0.7 * RS) * mix(1.55, 1.0, RS);
  vec3 plate = vec3(0.043, 0.043, 0.047);
  vec3 bleed = L * 0.09 * (1.0 - RS);
  vec3 outc = plate + bleed + dotc * m;
  outc = mix(outc, L, smoothstep(0.7, 1.0, RS));
  outc = mix(plate, outc, u_gain);
  // rounded-rect vignette (bezel)
  if (u_vs > 0.0) {
    vec2 h = WH * 0.5 - vec2(u_vr);
    vec2 q = abs(p - WH * 0.5) - h;
    float sd = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - u_vr;
    outc = mix(plate * 0.8, outc, 1.0 - smoothstep(-u_vs, 0.0, sd));
  }
  // hue-preserving soft cap at the crest (#9A9A92): a per-channel min() greyed every bright hole
  float mxc = max(max(outc.r, outc.g), outc.b);
  float capc = mxc < 0.42 ? mxc : 0.42 + 0.184 * (1.0 - exp(-(mxc - 0.42) / 0.184));
  outc *= capc / max(mxc, 1e-4);
  float dn2 = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
  gl_FragColor = vec4(outc + (dn2 - 0.5) / 255.0, 1.0);
}`;

/* where the light field sits behind the plate (CSS px): covers the canvas, crest toward the right */
const coverRight = (W, H) => { const s = Math.max(W * 0.9, H * 1.25); return [W - s * 0.98, (H - s) * 0.45, s]; };

const PLACES = [
  { // M15 place 1: the REFUSE verdict card. Smooth light as it arrives, breaks into holes at the centre, melts away.
    id: "card", sel: ".verdict-reveal.v-refuse", cls: "mo-perf--card", origin: [0.78, 0.05], flash: true, lensR: 110,
    resolve: (p) => 1 - smooth(0.05, 0.32, p) + smooth(0.66, 0.92, p),
  },
  { // M16 place 2: the /proof header band; perforated at rest, the dots melt into smooth light as it scrolls away.
    id: "proof", sel: "header.proof-hero", cls: "mo-perf--proof", origin: [0.85, 0.55], lensR: 140,
    resolve: (p) => smooth(0.64, 0.95, p),
  },
  { // M17 place 3: the footer wordband; the light breaks into holes as the page bottom arrives.
    id: "footer", sel: "footer.footer", cls: "mo-perf--footer", origin: [0.62, 1.0], lensR: 140,
    // a wide, low strip: a smaller field square, its bright diagonal crossing the strip right of the wordband text
    place: (W, H) => { const s = Math.max(W * 0.62, H * 2); return [W * 0.3, H * 0.5 - s * 0.42, s]; },
    resolve: (p) => 1 - smooth(0.12, 0.5, p),
  },
];

let G = null;

export function init() {
  loadCSS("backdrop.css");
  if (reduced() || lowPower()) return;
  // calm (app pages): only the REFUSE evidence card keeps its perforation
  const found = PLACES.filter((pl) => !calm() || pl.id === "card").map((pl) => ({ pl, host: document.querySelector(pl.sel) })).filter((x) => x.host);
  if (!found.length || !webglOK()) return;
  found.forEach(({ pl, host }) => observe(host, (v) => { if (v && !host.__moPerf) { host.__moPerf = true; mount(pl, host); } }, "50% 0px 50% 0px"));
}

/* ------------------------------------------------------------------ shared WebGL program */
function shared() {
  if (G) return G;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1;
  const gl = canvas.getContext("webgl", { alpha: false, antialias: false, depth: false, stencil: false, powerPreference: "high-performance" });
  if (!gl) return (G = { failed: true });
  const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(o)); return o; };
  const prog = gl.createProgram();
  try {
    gl.attachShader(prog, sh(gl.VERTEX_SHADER, VERT)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FRAG));
    gl.bindAttribLocation(prog, 0, "p"); gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  } catch (e) { console.warn("perforation: shader failed", e.message || e); return (G = { failed: true }); }
  gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const U = {};
  ["u_res", "u_dpr", "u_time", "u_pitch", "u_resolve", "u_breath", "u_wave", "u_lensR", "u_gain", "u_reveal", "u_chroma", "u_vr", "u_vs",
    "u_lens", "u_origin", "u_fpos", "u_flash", "u_field", "u_phase", "u_tri", "u_ntri"].forEach((n) => { U[n] = gl.getUniformLocation(prog, n); });
  gl.uniform1i(U.u_field, 0);
  gl.uniform1f(U.u_ntri, 0);
  G = { canvas, gl, U, w: 1, h: 1, ready: false, lost: false, failed: false };
  G.loaded = new Promise((res) => {
    const img = new Image();
    img.onload = () => {
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
      gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, img);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      G.ready = true; res(true);
    };
    img.onerror = () => res(false);
    img.src = STATIC_URL + "img/pearl-field-own.png";
  });
  canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); G.lost = true; document.querySelectorAll(".mo-perf.on").forEach((c) => c.classList.remove("on")); });
  return G;
}

function render(s) {
  const { gl, U } = G;
  const w = s.pw, h = s.ph;
  if (w < 2 || h < 2 || G.lost) return;
  if (w > G.w || h > G.h) { G.w = Math.max(G.w, w); G.h = Math.max(G.h, h); G.canvas.width = G.w; G.canvas.height = G.h; }
  gl.viewport(0, 0, w, h);
  gl.uniform2f(U.u_res, w, h);
  gl.uniform1f(U.u_dpr, w / s.W);
  gl.uniform1f(U.u_time, s.t);
  gl.uniform1f(U.u_phase, s.phase);
  gl.uniform1f(U.u_pitch, s.pitch);
  gl.uniform1f(U.u_resolve, s.resolve);
  gl.uniform1f(U.u_breath, 1);
  gl.uniform1f(U.u_wave, s.wave);
  gl.uniform1f(U.u_gain, 1);
  gl.uniform1f(U.u_reveal, s.reveal);
  gl.uniform1f(U.u_chroma, 4.2);
  gl.uniform1f(U.u_vr, 0); gl.uniform1f(U.u_vs, 0);
  gl.uniform2f(U.u_lens, s.lens[0], s.lens[1]);
  gl.uniform1f(U.u_lensR, s.lensR * s.lensOn);
  gl.uniform2f(U.u_origin, s.origin[0], s.origin[1]);
  gl.uniform4f(U.u_flash, s.flash[0], s.flash[1], s.flash[2], s.flash[3]);
  gl.uniform3f(U.u_fpos, s.fpos[0], s.fpos[1], s.fpos[2]);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  s.ctx.drawImage(G.canvas, 0, G.h - h, w, h, 0, 0, w, h);
}

/* ------------------------------------------------------------------ one place */
async function mount(pl, host) {
  const g = shared();
  if (g.failed) return;
  if (!(await g.loaded)) return;
  if (getComputedStyle(host).position === "static") host.classList.add("mo-pos");
  // hosts that are not stacking contexts: lift their static children (position: relative, no offsets) above the overlay
  if (pl.id !== "card") [...host.children].forEach((c) => { if (getComputedStyle(c).position === "static") c.classList.add("mo-lift"); });
  const cv = layer("canvas", "mo-perf " + pl.cls);
  host.prepend(cv);
  const ctx = cv.getContext("2d", { alpha: false });
  const s = { pl, cv, ctx, W: 1, H: 1, pw: 0, ph: 0, t: 0, phase: 0, pitch: innerWidth < 900 ? 6 : 7,
    resolve: 1, reveal: 0, wave: -1, waveT0: -1, nextWave: 1.6, flash: [pl.origin[0], 0.3, 0.32, 0], flashT0: -1,
    lens: [-9999, -9999], lensT: [-9999, -9999], lensOn: 0, lensOnT: 0, lensR: pl.lensR || 140, origin: pl.origin,
    fpos: [0, 0, 1], vis: false, revealT0: -1 };

  const size = () => {
    if (pl.id === "footer") {
      const band = host.querySelector(".wordband");
      if (band) {
        const hb = host.getBoundingClientRect(), bb = band.getBoundingClientRect();
        cv.style.setProperty("--mo-perf-h", Math.round(hb.bottom - bb.top + 24) + "px");
      }
    }
    s.W = Math.max(1, cv.offsetWidth); s.H = Math.max(1, cv.offsetHeight);
    let dpr = Math.min(window.devicePixelRatio || 1, 1.25);
    if (s.W * s.H * dpr * dpr > 2.2e6) dpr = Math.max(1, Math.sqrt(2.2e6 / (s.W * s.H)));
    s.pw = Math.round(s.W * dpr); s.ph = Math.round(s.H * dpr);
    if (cv.width !== s.pw || cv.height !== s.ph) { cv.width = s.pw; cv.height = s.ph; }
    s.fpos = (pl.place || coverRight)(s.W, s.H);
    if (!s.vis) render(s);
  };
  size();
  new ResizeObserver(size).observe(host);
  observe(cv, (v) => {
    s.vis = v;
    if (v && s.revealT0 < 0) { s.revealT0 = s.t; if (pl.flash) s.flashT0 = s.t + 1.0; }
    if (v) wake();                       // the shared loop may be idle (no scroll, no pointer) when the layer enters
  });
  host.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse" || !desktop()) return;
    const r = cv.getBoundingClientRect();
    s.lensT = [e.clientX - r.left, e.clientY - r.top];
    if (s.lens[0] < -999) s.lens = s.lensT.slice();
    s.lensOnT = 1;
  });
  host.addEventListener("pointerleave", () => { s.lensOnT = 0; });

  addTick({
    active: () => s.vis && !G.lost && !document.hidden,
    tick(dt) {
      s.t += dt;
      s.phase += clamp(scroll.v / 2600, -1, 1) * 0.004;          // fast scrolling ripples the light (M3)
      // reveal: holes grow from nothing in a radial wave from the origin (900 ms)
      if (s.revealT0 >= 0) s.reveal = Math.min(1, (s.t - s.revealT0) / 1.4);
      // scroll-scrubbed resolve, eased so it never jumps
      const target = clamp(pl.resolve(viewProgress(host)));
      s.resolve += (target - s.resolve) * Math.min(1, dt * 5);
      // light wave every 9 s, 2.4 s ease-in-out
      if (s.waveT0 < 0 && s.t >= s.nextWave) s.waveT0 = s.t;
      if (s.waveT0 >= 0) {
        const k = (s.t - s.waveT0) / 2.4;
        s.wave = -0.15 + 1.3 * easeInOut(Math.min(1, k));
        if (k >= 1) { s.waveT0 = -1; s.wave = -1; s.nextWave = s.t + 9; }
      }
      // decorative cluster highlight on the REFUSE card, once (1.2 s)
      if (s.flashT0 >= 0 && s.t >= s.flashT0) {
        const k = (s.t - s.flashT0) / 1.8;
        s.flash[3] = Math.sin(Math.PI * Math.min(1, k));
        if (k >= 1) { s.flashT0 = -1; s.flash[3] = 0; }
      }
      s.lens[0] += (s.lensT[0] - s.lens[0]) * 0.18; s.lens[1] += (s.lensT[1] - s.lens[1]) * 0.18;
      s.lensOn += (s.lensOnT - s.lensOn) * 0.08;
      render(s);
      if (!cv.classList.contains("on")) cv.classList.add("on");
      return true;
    },
  });
  bench.push({ name: "perf:" + pl.id, run() { s.t += 1 / 60; render(s); G.gl.readPixels(0, 0, 1, 1, G.gl.RGBA, G.gl.UNSIGNED_BYTE, new Uint8Array(4)); } });
}
