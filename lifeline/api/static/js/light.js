/* LightBackground: WebGL port of design/shaders/pearl-wave.glsl (Pearl light, design/3.pen).
   The light is a 256 x 256 mesh of colours measured from our own hero image (design/images/hero-iridescent-16x9.png,
   its right-hand square -> static/img/pearl-field-own.png; design/tools/web_images.py), read back with a cubic
   B-spline and bent like cloth over one 24 s loop. Every motion term is zero at loop phase 0.
   - poster: the canvas's CSS background is the same hero image (static/img/hero-poster.webp), placed exactly where the
     shader puts the measured square (CSS vars --poster-*). It shows while the field loads, under
     prefers-reduced-motion and without WebGL; the shader starts at phase 0 (= the poster) and fades in over it;
   - renders at reduced resolution (about 0.6 CSS px, at most ~0.5 MP) and lets the browser upscale: the field is
     smooth, so this keeps 60 fps on a laptop;
   - pauses when the tab is hidden or the canvas is off screen;
   - prefers-reduced-motion: the shader fades out (or never draws) and the still poster stays;
   - no WebGL (or a lost context): the parent gets .no-webgl and the poster stays.
   - a +/-0.5/255 interleaved-gradient dither on the output keeps the dark ground from banding;
   Usage: <canvas class="light" data-light></canvas> inside a positioned container. Grain is a CSS overlay. */
(function () {
  "use strict";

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
uniform vec3 u_ground;
const float PI = 3.14159265;
const float N = 256.0;
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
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
void main() {
  vec2 fc = gl_FragCoord.xy;
  float H = u_resolution.y;
  float asp = u_resolution.x / H;
  float tau = 2.0 * PI * (u_phase + u_time * u_speed / u_period);
  vec2 q = (fc / H - vec2(u_fx * asp, u_fy)) / u_fs;
  q.x = mix(q.x, 1.0 - q.x, step(0.5, u_flip));
  float qx0 = q.x;
  vec2 qs = q;
  vec2 c0 = vec2(0.62, 0.52);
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
  col = vec3(l) + (col - vec3(l)) * k;
  vec2 out2 = max(max(-qs, qs - 1.0), 0.0);
  float fo = 1.0 - smoothstep(0.0, 0.22, length(out2));
  float lf = u_leftFade > 0.0 ? smoothstep(-u_leftFade, 0.08, qx0) : 1.0;
  float ga = clamp(u_gain * fo * lf, 0.0, 1.4);
  col = u_ground + (col - u_ground) * ga;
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
  const reduced = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };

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

  /* Put the poster (CSS background of the canvas) where the shader draws the measured square, in CSS px. */
  function placePoster(canvas, opts) {
    const r = canvas.getBoundingClientRect();
    const cw = Math.max(1, r.width), ch = Math.max(1, r.height);
    const p = Object.assign(placement(cw, ch), opts.place ? opts.place(cw, ch) : {});
    const s = p.u_fs * ch;                       // square side
    const left = p.u_fx * cw + s - s * POSTER_ASPECT; // image left edge: the square is its right-hand part
    const top = ch - s - p.u_fy * ch;            // u_fy is the square bottom, measured from the bottom
    canvas.style.setProperty("--poster-w", (s * POSTER_ASPECT).toFixed(1) + "px");
    canvas.style.setProperty("--poster-h", s.toFixed(1) + "px");
    canvas.style.setProperty("--poster-x", left.toFixed(1) + "px");
    canvas.style.setProperty("--poster-y", top.toFixed(1) + "px");
    return { cw, ch, p };
  }

  function mount(canvas, opts) {
    opts = Object.assign({}, DEFAULTS, opts || {});
    placePoster(canvas, opts);
    if (window.ResizeObserver) new ResizeObserver(() => placePoster(canvas, opts)).observe(canvas);
    else window.addEventListener("resize", () => placePoster(canvas, opts));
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
    ["u_resolution", "u_time", "u_field", "u_ground", "u_fx", "u_fy", "u_fs", "u_fade"].concat(Object.keys(DEFAULTS))
      .forEach((n) => { U[n] = gl.getUniformLocation(prog, n); });
    Object.keys(DEFAULTS).forEach((n) => gl.uniform1f(U[n], opts[n]));
    const ground = (opts.ground || [15, 15, 17]).map((x) => x / 255);
    gl.uniform3f(U.u_ground, ground[0], ground[1], ground[2]);
    gl.uniform1i(U.u_field, 0);

    /* fade: alpha of the shader over the poster, eased from `from` to `to` starting at `at`. */
    const st = { ready: false, running: false, visible: true, raf: 0, t0: performance.now(), w: 0, h: 0, lost: false,
      fade: { from: 0, to: 0, at: 0 }, alpha: 0 };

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
      st.t0 = performance.now();  // motion starts at phase 0, which is the poster
      resize();
      schedule();
    };
    img.onerror = () => fallback(canvas);
    img.src = opts.field || FIELD_URL;

    function resize() {
      const r = canvas.getBoundingClientRect();
      const cw = Math.max(1, r.width), ch = Math.max(1, r.height);
      let k = SCALE * Math.min(window.devicePixelRatio || 1, 1.5);
      if (cw * ch * k * k > MAX_PIXELS) k = Math.sqrt(MAX_PIXELS / (cw * ch));
      const w = Math.max(1, Math.round(cw * k)), h = Math.max(1, Math.round(ch * k));
      if (w !== st.w || h !== st.h) {
        st.w = canvas.width = w; st.h = canvas.height = h;
        gl.viewport(0, 0, w, h);
      }
      const p = placePoster(canvas, opts).p;
      gl.uniform2f(U.u_resolution, w, h);
      gl.uniform1f(U.u_fx, p.u_fx); gl.uniform1f(U.u_fy, p.u_fy); gl.uniform1f(U.u_fs, p.u_fs);
      if (st.ready && !st.running && !st.lost) draw(performance.now());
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

    function draw(now) {
      const a = fadeAt(now).a;
      st.alpha = a;
      gl.uniform1f(U.u_time, (now - st.t0) / 1000);
      gl.uniform1f(U.u_speed, opts.u_speed);
      gl.uniform1f(U.u_fade, a);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      canvas.classList.toggle("lit", a > 0.999);
    }

    function frame(now) {
      st.raf = 0;
      if (!st.running) return;
      draw(now);
      // keep going while the light is on; under reduced motion stop as soon as the fade-out is done
      if (reduced.matches && fadeAt(now).done) { st.running = false; return; }
      st.raf = requestAnimationFrame(frame);
    }

    function schedule() {
      const now = performance.now();
      const live = st.ready && !st.lost;
      if (live) {
        if (reduced.matches) fadeTo(0, now);
        else if (st.fade.to !== 1) { if (st.alpha < 0.001) st.t0 = now; fadeTo(1, now); } // from the poster: restart at phase 0
      }
      const fading = live && !fadeAt(now).done;
      const want = live && st.visible && !document.hidden && (!reduced.matches || fading);
      if (want && !st.running) { st.running = true; st.raf = requestAnimationFrame(frame); }
      else if (!want && st.running) { st.running = false; if (st.raf) cancelAnimationFrame(st.raf); st.raf = 0; }
    }

    if (window.ResizeObserver) new ResizeObserver(() => { if (st.ready) resize(); }).observe(canvas);
    else window.addEventListener("resize", () => st.ready && resize());
    if (!reduced.addEventListener && reduced.addListener) reduced.addListener(schedule);
    if (window.IntersectionObserver) new IntersectionObserver((es) => { st.visible = es[es.length - 1].isIntersecting; schedule(); }).observe(canvas);
    document.addEventListener("visibilitychange", schedule);
    if (reduced.addEventListener) reduced.addEventListener("change", schedule);
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); st.lost = true; schedule(); fallback(canvas); });
    return st;
  }

  function init() { document.querySelectorAll("canvas[data-light]").forEach((c) => { if (c.dataset.light !== "on") { mount(c); c.dataset.light = c.dataset.light === "fallback" ? "fallback" : "on"; } }); }
  window.LifelineLight = { mount, init };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
