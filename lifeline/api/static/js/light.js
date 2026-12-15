/* LightBackground: WebGL port of design/shaders/pearl-wave.glsl (Pearl light, design/3.pen).
   The light is a 256 x 256 mesh of colours measured from our own hero image (design/images/hero-iridescent-16x9.png,
   its right-hand square -> static/img/pearl-field-own.png; design/tools/web_images.py), read back with a cubic
   B-spline and bent like cloth over one 24 s loop. Every motion term is zero at loop phase 0.

   Random flow (director: static/motion/lightflow.js, loaded from here when the page has not loaded it already):
   on top of the cloth, the light FLOWS along a direction that changes at random (right -> left, top -> bottom-right,
   the diagonals, a slow swirl ...), each held 5-10 s and blended into the next over 2-3 s, new on every visit:
   - the field is displaced by a silk-like ripple travelling along the direction;
   - a soft highlight sweeps across the canvas along it, lifting mid-tones toward the crest, never above it;
   - thin-film bands (dusty rose, sage, teal, lavender; tokens.css) travel along it over the ribbon's flanks only.
   A hue-keeping limiter holds every pixel at or below the field's own crest (max channel 0.60, a muted silver): the
   light is never white, the ground is never lifted, every still frame keeps the palette and composition.
   The same file renders the scene (focus point, scale, intensity, band hue mix), the verdict pulse and the entry
   bloom that lightflow.js drives (API: window.LifelineLight, documented in lightflow.js).
   Intensity: "full" on the landing (cloth at full speed, strong flow), "calm" on app pages (slower and subtler).

   - poster: the canvas's CSS background is the same hero image (static/img/hero-poster.webp), placed exactly where the
     shader puts the measured square (CSS vars --poster-*). It shows while the field loads, under
     prefers-reduced-motion and without WebGL; the shader starts at phase 0 with flow amplitude 0 (= the poster),
     fades in over it, then the flow eases in over 3 s;
   - renders at reduced resolution (about 0.6 CSS px, at most ~0.5 MP) and lets the browser upscale: the field is
     smooth, so this keeps 60 fps on a laptop (about 1 ms of GPU per frame);
   - pauses when the tab is hidden or the canvas is off screen;
   - prefers-reduced-motion (or data-motion="off"): the shader fades out (or never draws) and the still poster stays;
     a scene change only moves the poster;
   - no WebGL (or a lost context): the parent gets .no-webgl and the poster stays.
   - a +/-0.5/255 interleaved-gradient dither on the output keeps the dark ground from banding;
   Usage: <canvas class="light" data-light></canvas> inside a positioned container. Grain is a CSS overlay. */
(function () {
  "use strict";

  /* ---------------------------------------------------------------- API stub until lightflow.js is in */
  if (!window.LifelineLight) {
    const q = [];
    const stub = { _q: q };
    ["setScene", "pulse", "setIntensity", "next"].forEach((m) => { stub[m] = function () { q.push([m, [].slice.call(arguments)]); return stub; }; });
    ["expand", "arrive"].forEach((m) => { stub[m] = function () { const a = [].slice.call(arguments); return new Promise((res) => q.push([m, a, res])); }; });
    stub.state = () => ({ level: null, scene: "default", direction: null, label: "loading", webgl: false, canvases: 0 });
    window.LifelineLight = stub;
  }

  const ME = document.currentScript && document.currentScript.src;
  function whenFlow(cb) {
    if (window.LifelineLightFlow) { cb(); return; }
    const tag = document.querySelector('script[src*="motion/lightflow.js"]');
    if (tag) {
      // a deferred tag after this one: it has run by DOMContentLoaded
      const go = () => { if (window.LifelineLightFlow) cb(); else tag.addEventListener("load", () => window.LifelineLightFlow && cb(), { once: true }); };
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", go, { once: true }); else go();
      return;
    }
    const s = document.createElement("script");
    s.src = new URL("../motion/lightflow.js", ME || new URL("/static/js/light.js", location.href).href).href;
    s.onload = () => window.LifelineLightFlow && cb();
    s.onerror = () => console.warn("Lifeline light: motion/lightflow.js not loaded, the still poster stays.");
    (document.head || document.documentElement).appendChild(s);
  }

  const VERT = "attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }";
  const FRAG = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 u_resolution;
uniform float u_time;
uniform sampler2D u_field;
uniform float u_fx, u_fy, u_fs, u_flip, u_gain, u_leftFade, u_chroma, u_edge, u_fringe;
uniform float u_bend, u_warp, u_rot, u_slide, u_period, u_speed, u_phase, u_fade;
uniform vec4 u_fA, u_fB;      // flow layers: direction (x, y; GL y up), ripple phase, sweep position 0..1
uniform float u_fw, u_famp, u_fsw, u_cap, u_film, u_bloom;
uniform vec4 u_hue;           // thin-film band weights: rose, sage, teal, lavender
uniform vec4 u_pulse;         // centre (canvas-height units, centred), ring radius, envelope
uniform vec3 u_pcol;          // pulse colour (verdict core, tokens.css)
uniform vec3 u_ground;
const float PI = 3.14159265;
const float N = 256.0;
const vec3 C_ROSE = vec3(0.522, 0.463, 0.471);
const vec3 C_SAGE = vec3(0.420, 0.494, 0.455);
const vec3 C_TEAL = vec3(0.302, 0.361, 0.349);
const vec3 C_LAV = vec3(0.400, 0.439, 0.541);
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
float maxc(vec3 c) { return max(c.r, max(c.g, c.b)); }
vec2 rot(vec2 v, float a) { float c = cos(a); float s = sin(a); return vec2(c * v.x - s * v.y, s * v.x + c * v.y); }
vec4 bw(float v) {
  vec4 n = vec4(1.0, 2.0, 3.0, 4.0) - v;
  vec4 s = n * n * n;
  float x = s.x;
  float y = s.y - 4.0 * s.x;
  float z = s.z - 4.0 * s.y + 6.0 * s.x;
  float w = 6.0 - x - y - z;
  return vec4(x, y, z, w) * (1.0 / 6.0);
}
vec3 tap(vec2 uv) { return texture2D(u_field, clamp(uv, vec2(0.5 / N), vec2(1.0 - 0.5 / N))).rgb; }
vec3 mesh(vec2 uv) {
  vec2 p = uv * N - 0.5;
  vec2 f = fract(p);
  p -= f;
  vec4 xc = bw(f.x);
  vec4 yc = bw(f.y);
  vec4 c = p.xxyy + vec2(-0.5, 1.5).xyxy;
  vec4 s = vec4(xc.xz + xc.yw, yc.xz + yc.yw);
  vec4 o = (c + vec4(xc.yw, yc.yw) / s) / N;
  vec3 s0 = tap(o.xz);
  vec3 s1 = tap(o.yz);
  vec3 s2 = tap(o.xw);
  vec3 s3 = tap(o.yw);
  float sx = s.x / (s.x + s.y);
  float sy = s.z / (s.z + s.w);
  return mix(mix(s3, s2, sx), mix(s1, s0, sx), sy);
}
float z1(float tau, float a) { return sin(tau + a) - sin(a); }
/* One flow layer at screen point p (canvas-height units, centred): xy = displacement, z = sweep weight.
   A ripple travels along d and folds the bands sideways like silk; the highlight is a soft, slightly curved band
   crossing the canvas along d as f.w goes 0 -> 1 (off screen at both ends). */
vec3 flow(vec2 p, vec4 f, float asp) {
  vec2 d = f.xy;
  vec2 n = vec2(-d.y, d.x);
  float a = dot(p, d);
  float b = dot(p, n);
  float w1 = sin(a * 4.6 - f.z + 0.7 * sin(b * 2.1 + 0.35 * f.z));
  float w2 = sin(a * 7.9 - 1.45 * f.z + b * 1.6 + 1.9);
  vec2 disp = d * (0.013 * w1 + 0.005 * w2) + n * (0.018 * w1 - 0.006 * w2);
  float R = 0.5 * (abs(d.x) * asp + abs(d.y));
  float pos = mix(-R - 0.5, R + 0.5, f.w);
  float s = 1.0 - smoothstep(0.0, 0.42, abs(a + 0.07 * sin(b * 2.3 + 0.5) - pos));
  return vec3(disp, s * s * (3.0 - 2.0 * s));
}
/* Thin-film bands travelling along d: the chroma (luma-free) of a rose -> sage -> teal -> lavender cycle. */
vec3 film(vec2 p, vec4 f, float l) {
  vec2 d = f.xy;
  vec2 n = vec2(-d.y, d.x);
  float ph = dot(p, d) * 6.5 - f.z * 2.4 + l * 5.0 + 0.9 * sin(dot(p, n) * 2.6 + f.z * 0.5);
  vec4 w = max(cos(ph - vec4(0.0, 1.5708, 3.1416, 4.7124)), 0.0);
  w = w * w * u_hue;
  vec3 c = (w.x * C_ROSE + w.y * C_SAGE + w.z * C_TEAL + w.w * C_LAV) / max(w.x + w.y + w.z + w.w, 1e-3);
  return c - vec3(luma(c));
}
void main() {
  vec2 fc = gl_FragCoord.xy;
  float H = u_resolution.y;
  float asp = u_resolution.x / H;
  float tau = 2.0 * PI * (u_phase + u_time * u_speed / u_period);
  vec2 q = (fc / H - vec2(u_fx * asp, u_fy)) / u_fs;
  q.x = mix(q.x, 1.0 - q.x, step(0.5, u_flip));
  vec2 c0 = vec2(0.62, 0.52);
  q = c0 + (q - c0) / (1.0 + 1.5 * u_bloom);   // bloom: the crest grows toward the viewer
  float qx0 = q.x;
  vec2 qs = q;
  q = rot(q - c0, radians(u_rot) * z1(tau, 0.4)) + c0;
  float wl = smoothstep(-0.1, 1.1, q.x);
  q += u_bend * vec2(
    0.55 * z1(tau, 1.3) * (1.0 - wl) + 0.35 * z1(2.0 * tau, 0.2) * sin(PI * q.y),
    0.80 * z1(tau, 2.1) * sin(PI * clamp(q.x, 0.0, 1.0)) + 0.30 * z1(2.0 * tau, 2.9) * (q.x - 0.5));
  q += u_warp * vec2(
    sin(q.y * 3.1 + tau + 0.3) - sin(q.y * 3.1 + 0.3) + 0.5 * (sin(q.y * 5.3 - q.x * 2.0 + 2.0 * tau + 1.1) - sin(q.y * 5.3 - q.x * 2.0 + 1.1)),
    sin(q.x * 2.7 - tau + 1.7) - sin(q.x * 2.7 + 1.7) + 0.5 * (sin(q.x * 4.9 + q.y * 1.7 - 2.0 * tau + 0.5) - sin(q.x * 4.9 + q.y * 1.7 + 0.5)));
  vec2 dir = normalize(vec2(1.0, 0.72));
  float along = dot(q - c0, dir);
  q += dir * u_slide * 0.03 * (sin(2.0 * tau - along * 9.0) - sin(-along * 9.0));
  // random-direction flow: two layers cross-blended by u_fw; all zero while u_famp is 0
  vec2 sp = fc / H - vec2(0.5 * asp, 0.5);
  vec3 fl = mix(flow(sp, u_fA, asp), flow(sp, u_fB, asp), u_fw);
  vec2 fd = fl.xy * u_famp / u_fs;
  fd.x *= 1.0 - 2.0 * step(0.5, u_flip);
  q += fd;
  float sw = fl.z * u_famp * u_fsw;
  vec2 wn = vec2(smoothstep(0.0, 0.1, qs.x) * (1.0 - smoothstep(0.84, 1.0, qs.x)),
                 smoothstep(0.0, 0.1, qs.y) * (1.0 - smoothstep(0.9, 1.0, qs.y)));
  q = qs + (q - qs) * wn;
  vec3 col = mesh(q);
  float l = luma(col);
  float e = 1.5 / N;
  float g = length(vec2(luma(mesh(q + vec2(e, 0.0))) - luma(mesh(q - vec2(e, 0.0))),
                        luma(mesh(q + vec2(0.0, e))) - luma(mesh(q - vec2(0.0, e)))));
  float band = smoothstep(0.004, 0.02, g);
  float frz = smoothstep(0.82, 0.9, q.x) * smoothstep(0.05, 0.25, q.y) * (1.0 - smoothstep(0.78, 0.9, q.y));
  float k = u_chroma * mix(1.0, u_edge, band) * mix(1.0, u_fringe, frz);
  vec3 base = vec3(l) + (col - vec3(l)) * k;
  float mb = maxc(base);
  float lim = max(u_cap, mb);   // nothing below goes above the field's own crest
  // highlight sweep: more iridescence under the band and mid-tones lifted toward the crest level
  vec3 lit = max(vec3(l) + (col - vec3(l)) * k * (1.0 + 0.2 * sw), 0.0);
  lit *= mix(1.0, max(u_cap / max(maxc(lit), 1e-3), 1.0), sw * 0.5 * smoothstep(0.06, 0.3, mb));
  float rise = maxc(lit) - mb;
  float t = rise > 1e-4 ? clamp((lim - mb) / rise, 0.0, 1.0) : 1.0;
  col = base + (lit - base) * t;
  // thin-film bands on the ribbon's flanks (not on the crest, not on the ground)
  float fm = smoothstep(0.05, 0.2, l) * (1.0 - smoothstep(0.4, 0.6, l)) * (0.65 + 0.35 * band);
  vec3 fc3 = mix(film(sp, u_fA, l), film(sp, u_fB, l), u_fw);
  col += fc3 * (u_film * fm * 0.8 * clamp(l / 0.4, 0.0, 1.0));
  // chroma guard: the flow never saturates beyond the field's own iridescence (dusty, never neon)
  float cb = max(length(base - vec3(luma(base))), 0.07) * 1.12;
  float lc = luma(col);
  float cc = length(col - vec3(lc));
  col = vec3(lc) + (col - vec3(lc)) * min(1.0, cb / max(cc, 1e-4));
  vec2 out2 = max(max(-qs, qs - 1.0), 0.0);
  float fo = mix(1.0 - smoothstep(0.0, 0.22, length(out2)), 1.0 - smoothstep(0.0, 0.9, length(out2)), u_bloom);
  float lf = u_leftFade > 0.0 ? smoothstep(-u_leftFade, 0.08, qx0) : 1.0;
  lf = mix(lf, 1.0, u_bloom);
  float ga = clamp(u_gain * fo * lf, 0.0, 1.4);
  col = u_ground + (col - u_ground) * ga;
  // bloom: the light fills the canvas, pearl mid-tones rising from the ground toward the crest
  vec3 pearl = mix(vec3(0.20, 0.19, 0.20), vec3(0.57, 0.555, 0.53), smoothstep(-0.1, 0.55, l + 0.3 * u_bloom));
  col = mix(col, max(col, pearl), 0.85 * u_bloom);
  // verdict pulse: a ring of the verdict colour leaving the focus point, with a short glow
  if (u_pulse.w > 0.001) {
    float dp = length(sp - u_pulse.xy);
    float rr = (dp - u_pulse.z) / (0.2 + 0.15 * u_pulse.z);
    float rg = dp / (0.16 + 0.3 * u_pulse.z);
    float ring = 0.75 * exp(-rr * rr) + 0.6 * exp(-rg * rg);
    vec3 tgt = u_pcol * (0.18 + 1.1 * smoothstep(0.0, 0.5, l));
    col = mix(col, max(col, tgt), clamp(u_pulse.w * ring * 0.7, 0.0, 0.8));
  }
  col *= min(1.0, max(lim, maxc(u_ground)) / max(maxc(col), 1e-3));   // hue-keeping crest limiter: never white
  float dn = fract(52.9829189 * fract(dot(fc, vec2(0.06711056, 0.00583715))));
  col += (dn - 0.5) / 255.0;
  gl_FragColor = vec4(col, u_fade);
}`;

  const DEFAULTS = { u_flip: 0, u_gain: 1, u_leftFade: 0.5, u_chroma: 1, u_edge: 1, u_fringe: 1, u_bend: 0.04, u_warp: 0.022,
    u_rot: 4, u_slide: 0.5, u_period: 24, u_speed: 1, u_phase: 0 };
  const FIELD_URL = "/static/img/pearl-field-own.png";
  const POSTER_ASPECT = 16 / 9; // static/img/hero-poster.*: the measured square is its right-hand H x H
  const FADE_MS = 900;
  const SCALE = 0.6;            // CSS px -> render px
  const MAX_PIXELS = 520000;    // cap on the backing store
  const CAP = 0.6;              // the field's own crest (153/255): nothing is lifted above it
  const FLOW_IN = 3;            // s: the flow eases in from 0 (= the poster) after the shader fades in
  const CX = 0.62, CY = 0.52;   // the crest in square coordinates (GL y up)
  const ease = (x) => x * x * x * (x * (x * 6 - 15) + 10);

  function fallback(canvas) {
    const host = canvas.parentElement;
    if (host) host.classList.add("no-webgl");
    canvas.dataset.light = "fallback";
  }

  function compile(gl, type, src) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) { const log = gl.getShaderInfoLog(s); gl.deleteShader(s); throw new Error(log || "shader compile failed"); }
    return s;
  }

  /* Where the measured square sits: right-aligned, as big as the panel is tall (the trial hero), never smaller than
     55% of the width, and cropped mostly from the bottom when it is taller than the panel. */
  function placement(w, h) {
    const narrow = w < 860;
    let s = narrow ? Math.max(h, w * 1.15) : Math.max(h, w * 0.55);
    const fx = (w - s) / w;
    const fy = narrow ? (h - s) / h * 0.55 : (h - s) / h * 0.7;
    return { u_fx: fx, u_fy: fy, u_fs: s / h };
  }

  /* The page's placement, then the scene: scaled by `scale` about the crest and, with a focus, moved so the crest sits
     at focus (fractions of the canvas, y from the top). */
  function scenePlace(cw, ch, opts, focus, scale) {
    const p = Object.assign(placement(cw, ch), opts.place ? opts.place(cw, ch) : {});
    const X = p.u_fx * cw + CX * p.u_fs * ch, Y = p.u_fy * ch + CY * p.u_fs * ch;   // crest, px from left / bottom
    const tx = focus ? focus.x * cw : X, ty = focus ? (1 - focus.y) * ch : Y;
    let fs = p.u_fs * (scale || 1);
    // a moved crest must not uncover the square's right, top or bottom edge (the field ends there): grow it instead
    if (focus) fs = Math.max(fs, (cw - tx) / ((1 - CX) * ch), (ch - ty) / ((1 - CY) * ch), ty / (CY * ch));
    return { u_fx: (tx - CX * fs * ch) / cw, u_fy: (ty - CY * fs * ch) / ch, u_fs: fs };
  }

  /* Put the poster (CSS background of the canvas) where the shader draws the measured square, in CSS px. */
  function placePoster(canvas, p, cw, ch) {
    const s = p.u_fs * ch;                       // square side
    const left = p.u_fx * cw + s - s * POSTER_ASPECT; // image left edge: the square is its right-hand part
    const top = ch - s - p.u_fy * ch;            // u_fy is the square bottom, measured from the bottom
    canvas.style.setProperty("--poster-w", (s * POSTER_ASPECT).toFixed(1) + "px");
    canvas.style.setProperty("--poster-h", s.toFixed(1) + "px");
    canvas.style.setProperty("--poster-x", left.toFixed(1) + "px");
    canvas.style.setProperty("--poster-y", top.toFixed(1) + "px");
  }

  function mount(canvas, opts) {
    opts = Object.assign({}, DEFAULTS, opts || {});
    const LLF = window.LifelineLightFlow;
    const size = { cw: 1, ch: 1 };
    function measure() {
      const r = canvas.getBoundingClientRect();
      size.cw = Math.max(1, r.width); size.ch = Math.max(1, r.height);
    }
    function targetPlace() {
      const sc = LLF.frame(performance.now()).scene;
      return scenePlace(size.cw, size.ch, opts, sc.to.focus, sc.to.scale);
    }
    function poster() { measure(); placePoster(canvas, targetPlace(), size.cw, size.ch); }
    poster();
    if (window.ResizeObserver) new ResizeObserver(poster).observe(canvas);
    else window.addEventListener("resize", poster);

    const st = { ready: false, running: false, visible: true, raf: 0, w: 0, h: 0, lost: false, webgl: false,
      fade: { from: 0, to: 0, at: 0 }, alpha: 0, amp: 0, ampIn: 0, clock: 0, last: 0, posterDirty: false };
    const reg = { canvas, webgl: false, wake: () => schedule(), levelChanged: () => schedule(),
      sceneChanged: () => { st.posterDirty = true; if (!st.running) poster(); schedule(); },
      crestClient() {
        const r = canvas.getBoundingClientRect();
        if (r.bottom < 0 || r.top > innerHeight || r.width < 2) return null;
        const sc = LLF.frame(performance.now()).scene;
        const q = scenePlace(r.width, r.height, opts, sc.to.focus, sc.to.scale);
        return { x: r.left + q.u_fx * r.width + CX * q.u_fs * r.height,
          y: r.bottom - (q.u_fy * r.height + CY * q.u_fs * r.height) };
      } };
    LLF.register(reg);

    let gl = null;
    try {
      gl = canvas.getContext("webgl", { alpha: true, antialias: false, depth: false, stencil: false, premultipliedAlpha: false, preserveDrawingBuffer: false, powerPreference: "low-power" })
        || canvas.getContext("experimental-webgl");
    } catch (e) { gl = null; }
    if (!gl) { fallback(canvas); return null; }

    let prog;
    try {
      prog = gl.createProgram();
      gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, VERT));
      gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, FRAG));
      gl.bindAttribLocation(prog, 0, "p");
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || "link failed");
    } catch (e) {
      if (window.console) console.warn("Lifeline light: WebGL shader unavailable, using the CSS fallback.", e.message || e);
      fallback(canvas);
      return null;
    }
    gl.useProgram(prog);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

    const U = {};
    ["u_resolution", "u_time", "u_field", "u_ground", "u_fx", "u_fy", "u_fs", "u_fade", "u_fA", "u_fB", "u_fw", "u_famp", "u_fsw",
      "u_cap", "u_film", "u_bloom", "u_hue", "u_pulse", "u_pcol"].concat(Object.keys(DEFAULTS))
      .forEach((n) => { U[n] = gl.getUniformLocation(prog, n); });
    Object.keys(DEFAULTS).forEach((n) => gl.uniform1f(U[n], opts[n]));
    const ground = (opts.ground || [15, 15, 17]).map((x) => x / 255);
    gl.uniform3f(U.u_ground, ground[0], ground[1], ground[2]);
    gl.uniform1i(U.u_field, 0);
    gl.uniform1f(U.u_cap, opts.cap || CAP);
    st.webgl = reg.webgl = true;

    const tex = gl.createTexture();
    const img = new Image();
    img.decoding = "async";
    img.onload = () => {
      if (st.lost) return;
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, img);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      st.ready = true;
      st.clock = 0;  // motion starts at phase 0, which is the poster
      resize();
      schedule();
    };
    img.onerror = () => fallback(canvas);
    img.src = opts.field || FIELD_URL;

    function resize() {
      measure();
      const cw = size.cw, ch = size.ch;
      let k = SCALE * Math.min(window.devicePixelRatio || 1, 1.5);
      if (cw * ch * k * k > MAX_PIXELS) k = Math.sqrt(MAX_PIXELS / (cw * ch));
      const w = Math.max(1, Math.round(cw * k)), h = Math.max(1, Math.round(ch * k));
      if (w !== st.w || h !== st.h) {
        st.w = canvas.width = w; st.h = canvas.height = h;
        gl.viewport(0, 0, w, h);
      }
      placePoster(canvas, targetPlace(), cw, ch);
      gl.uniform2f(U.u_resolution, w, h);
      if (st.ready && !st.running && !st.lost) draw(performance.now(), 0);
    }

    function fadeAt(now) {
      const f = st.fade;
      const k = Math.min(1, Math.max(0, (now - f.at) / FADE_MS));
      const e = k * k * (3 - 2 * k);
      return { a: f.from + (f.to - f.from) * e, done: k >= 1 };
    }

    function fadeTo(to, now) {
      if (st.fade.to === to) return;
      st.fade = { from: fadeAt(now).a, to, at: now };
    }

    let pulseRect = null;
    function draw(now, dt) {
      const a = fadeAt(now).a;
      st.alpha = a;
      const v = LLF.frame(now);
      const lv = v.level, sc = v.scene;
      // flow eases in from 0 after a (re)start, follows the page level; calm pages also move slower
      st.ampIn = Math.min(1, st.ampIn + dt / FLOW_IN);
      const target = lv * ease(st.ampIn) * (0.6 + 0.4 * Math.min(1.2, sc.intensity));
      st.amp += (target - st.amp) * Math.min(1, dt * 2.5);
      st.clock += dt * (0.5 + 0.5 * lv);
      const f = v.flow;
      gl.uniform4f(U.u_fA, f.A[0], f.A[1], f.A[2], f.A[3]);
      gl.uniform4f(U.u_fB, f.B[0], f.B[1], f.B[2], f.B[3]);
      gl.uniform1f(U.u_fw, f.w);
      gl.uniform1f(U.u_famp, st.amp * 1.15);
      gl.uniform1f(U.u_fsw, 0.75 + 0.35 * lv);
      gl.uniform1f(U.u_film, sc.film * st.amp * 1.1);
      gl.uniform4f(U.u_hue, sc.hue[0], sc.hue[1], sc.hue[2], sc.hue[3]);
      // scene: placement eased between the two resolved focus points; intensity drives the gain
      const pA = scenePlace(size.cw, size.ch, opts, sc.from.focus, sc.from.scale);
      const pB = scenePlace(size.cw, size.ch, opts, sc.to.focus, sc.to.scale);
      const ef = sc.e;
      const fs = pA.u_fs + (pB.u_fs - pA.u_fs) * ef;
      const sA = pA.u_fs, sB = pB.u_fs;
      // crest path is a straight line on screen: interpolate the crest point, then derive the square origin
      const xA = pA.u_fx * size.cw + CX * sA * size.ch, xB = pB.u_fx * size.cw + CX * sB * size.ch;
      const yA = pA.u_fy * size.ch + CY * sA * size.ch, yB = pB.u_fy * size.ch + CY * sB * size.ch;
      const X = xA + (xB - xA) * ef, Y = yA + (yB - yA) * ef;
      gl.uniform1f(U.u_fx, (X - CX * fs * size.ch) / size.cw);
      gl.uniform1f(U.u_fy, (Y - CY * fs * size.ch) / size.ch);
      gl.uniform1f(U.u_fs, fs);
      gl.uniform1f(U.u_gain, opts.u_gain * (0.55 + 0.45 * sc.intensity));
      if (st.posterDirty && ef >= 1) { st.posterDirty = false; placePoster(canvas, pB, size.cw, size.ch); }
      gl.uniform1f(U.u_bloom, v.bloom);
      if (v.pulse) {
        const asp = size.cw / size.ch;
        let px = X / size.ch - 0.5 * asp, py = Y / size.ch - 0.5;
        if (v.pulse.at) {
          if (!pulseRect || pulseRect.t !== now) { const r = canvas.getBoundingClientRect(); pulseRect = { t: now, r }; }
          const r = pulseRect.r;
          px = (v.pulse.at.x - r.left) / r.height - 0.5 * asp;
          py = (r.bottom - v.pulse.at.y) / r.height - 0.5;
        }
        gl.uniform4f(U.u_pulse, px, py, v.pulse.r, v.pulse.env);
        gl.uniform3f(U.u_pcol, v.pulse.col[0], v.pulse.col[1], v.pulse.col[2]);
      } else gl.uniform4f(U.u_pulse, 0, 0, 0, 0);
      gl.uniform1f(U.u_time, st.clock);
      gl.uniform1f(U.u_speed, opts.u_speed);
      gl.uniform1f(U.u_fade, a);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      canvas.classList.toggle("lit", a > 0.999);
    }

    function frame(now) {
      st.raf = 0;
      if (!st.running) return;
      const dt = st.last ? Math.min(0.25, (now - st.last) / 1000) : 0;
      st.last = now;
      draw(now, dt);
      // keep going while the light is on; when still, stop as soon as the fade-out is done
      if (LLF.level() === 0 && fadeAt(now).done) { st.running = false; return; }
      st.raf = requestAnimationFrame(frame);
    }

    function schedule() {
      const now = performance.now();
      const live = st.ready && !st.lost;
      const still = LLF.level() === 0;
      if (live) {
        if (still) fadeTo(0, now);
        else if (st.fade.to !== 1) { if (st.alpha < 0.001) { st.clock = 0; st.amp = 0; st.ampIn = 0; } fadeTo(1, now); } // from the poster: restart at phase 0
      }
      const fading = live && !fadeAt(now).done;
      const want = live && st.visible && !document.hidden && (!still || fading);
      if (want && !st.running) { st.running = true; st.last = 0; st.raf = requestAnimationFrame(frame); }
      else if (!want && st.running) { st.running = false; if (st.raf) cancelAnimationFrame(st.raf); st.raf = 0; }
      if (!st.running && st.posterDirty) { st.posterDirty = false; poster(); }
    }

    if (window.ResizeObserver) new ResizeObserver(() => { if (st.ready) resize(); }).observe(canvas);
    else window.addEventListener("resize", () => st.ready && resize());
    if (window.IntersectionObserver) new IntersectionObserver((es) => { st.visible = es[es.length - 1].isIntersecting; schedule(); }).observe(canvas);
    document.addEventListener("visibilitychange", schedule);
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); st.lost = true; reg.webgl = false; schedule(); fallback(canvas); });
    canvas._lifelineLight = st;
    return st;
  }

  function init() {
    whenFlow(() => {
      document.querySelectorAll("canvas[data-light]").forEach((c) => {
        if (c.dataset.light === "on" || c.dataset.light === "fallback") return;
        mount(c);
        c.dataset.light = c.dataset.light === "fallback" ? "fallback" : "on";
      });
    });
  }
  window.LifelineLight.mount = (canvas, opts) => (window.LifelineLightFlow ? mount(canvas, opts) : null);
  window.LifelineLight.init = init;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
