/* M10 / M11 / M13 live 3D pearl objects on the existing pages (port of design/prototype/js/pearl3d.js, three.js r187
   self-hosted in static/vendor/three, MIT).
   Each object takes over the visual of an existing decorative image, in the same box, with the same opacity and edge
   fade, and the image fades out once the first 3D frame is drawn (it stays in the DOM as the fallback):
   - /protect  halo behind the quoted token's ShieldRing (fig-halo): tilted satin ring, precesses slowly, a highlight
               orbits it, tilts toward the cursor, pulses once when a new quote lands;
   - /book     ribbon behind the section head (fig-ribbon): satin S-ribbon that slowly twists;
   - footer    rope band (fig-rope, every page): three-strand rope that turns as if paying out, sways, and a light runs
               along it with scroll;
   - /policy   the countdown ring (ACTIVE / DELAY): a pearl ring under the SVG track, tinted per verdict.
   One WebGL context for all of them: a shared offscreen three.js renderer draws each visible view into the bottom-left
   corner of its buffer and the view copies that into its own 2D canvas. Views render only while on screen; three.js is
   imported only when a view first comes within 60% of a viewport. Not on mobile / coarse pointers, low-power devices,
   without WebGL, or under reduced motion: the images stay. */
import { reduced, lowPower, desktop, webglOK, addTick, observe, pointer, scroll, clamp,
  STATIC_URL, layer, bench, viewProgress, loadCSS, wake } from "./fx-core.js";

let THREE = null, CORE = null, corePromise = null;
const CREST = "vec3(0.604, 0.604, 0.573)";
const TINT = { ACTIVE: ["#c4bfb5", "#857678"], DELAY: ["#b9ab86", "#8a7a5c"], REFUSE: ["#8890A6", "#66708A"],
  PAYOUT: ["#a39582", "#605D54"], CLAIMED: ["#a39582", "#605D54"], NO_EVENT: ["#9aab9f", "#6B7E74"] };

export function init() {
  loadCSS("backdrop.css");
  if (reduced() || lowPower() || !desktop()) return;
  const targets = [];
  document.querySelectorAll(".shield-ring.has-halo > img.fig-halo").forEach((img) => targets.push({ kind: "halo", img, host: img.parentElement }));
  document.querySelectorAll(".has-ribbon > img.fig-ribbon").forEach((img) => targets.push({ kind: "ribbon", img, host: img.parentElement }));
  document.querySelectorAll(".fig-band.rope > img.fig").forEach((img) => targets.push({ kind: "rope", img, host: img.parentElement }));
  document.querySelectorAll(".clock.cring").forEach((el) => targets.push({ kind: "vring", img: null, host: el,
    verdict: (el.closest("[data-verdict]") || {}).dataset?.verdict || "ACTIVE" }));
  if (!targets.length || !webglOK()) return;
  targets.forEach((t) => observe(t.host, (v) => { if (v && !t.started) { t.started = true; start(t); } }, "60% 0px 60% 0px"));
}

/* ------------------------------------------------------------------ shared renderer */
function core() {
  if (!corePromise) corePromise = (async () => {
    THREE = await import(STATIC_URL + "vendor/three/three.module.js");
    const canvas = document.createElement("canvas");
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, premultipliedAlpha: true, powerPreference: "high-performance" });
    renderer.setPixelRatio(1);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.NeutralToneMapping || THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.25;
    renderer.setClearColor(0x000000, 0);
    renderer.autoClear = false;
    renderer.setScissorTest(true);
    canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); CORE.lost = true; document.querySelectorAll(".mo3d-on").forEach((h) => h.classList.remove("mo3d-on")); });
    const env = await buildEnv(renderer);
    CORE = { renderer, canvas, env, w: 1, h: 1, lost: false, fibre: null };
    return CORE;
  })();
  return corePromise;
}

function draw(v) {
  const { renderer } = CORE;
  const w = v.pw, h = v.ph;
  if (w < 2 || h < 2 || CORE.lost) return;
  if (w > CORE.w || h > CORE.h) {
    CORE.w = Math.max(CORE.w, w); CORE.h = Math.max(CORE.h, h);
    renderer.setSize(CORE.w, CORE.h, false);
  }
  renderer.setViewport(0, 0, w, h);
  renderer.setScissor(0, 0, w, h);
  renderer.clear();
  renderer.render(v.scene, v.camera);
  v.ctx.clearRect(0, 0, w, h);
  v.ctx.drawImage(CORE.canvas, 0, CORE.h - h, w, h, 0, 0, w, h);
}

function loadImage(src) { return new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = src; }); }

/* Equirect environment painted from our own light field (static/img/pearl-field-own.png), as in the prototype. */
async function buildEnv(renderer) {
  const img = await loadImage(STATIC_URL + "img/pearl-field-own.png");
  const c = document.createElement("canvas"); c.width = 1024; c.height = 512;
  const x = c.getContext("2d");
  const dome = x.createLinearGradient(0, 0, 0, 512);
  dome.addColorStop(0, "#6a675f"); dome.addColorStop(0.35, "#3c3a37"); dome.addColorStop(0.6, "#1d1d20"); dome.addColorStop(1, "#0c0c0e");
  x.fillStyle = dome; x.fillRect(0, 0, 1024, 512);
  x.globalAlpha = 0.9; x.drawImage(img, 256, 30, 512, 400);
  x.save(); x.translate(256, 0); x.scale(-1, 1); x.drawImage(img, -10, 60, 300, 340); x.restore();
  x.save(); x.translate(1024, 0); x.scale(-1, 1); x.drawImage(img, -10, 60, 300, 340); x.restore();
  x.globalAlpha = 1;
  const blob = (cx, cy, r, col, a) => { const g = x.createRadialGradient(cx, cy, 0, cx, cy, r); g.addColorStop(0, col.replace("A", a)); g.addColorStop(1, col.replace("A", 0)); x.fillStyle = g; x.fillRect(0, 0, 1024, 512); };
  blob(560, 70, 300, "rgba(214,210,200,A)", 1.0);
  blob(300, 210, 220, "rgba(176,136,140,A)", 0.8);
  blob(800, 260, 230, "rgba(128,142,186,A)", 0.8);
  blob(540, 400, 260, "rgba(110,150,128,A)", 0.6);
  blob(60, 150, 200, "rgba(140,120,100,A)", 0.6);
  blob(1000, 150, 200, "rgba(140,120,100,A)", 0.5);
  const tex = new THREE.CanvasTexture(c);
  tex.mapping = THREE.EquirectangularReflectionMapping;
  tex.colorSpace = THREE.SRGBColorSpace;
  const pm = new THREE.PMREMGenerator(renderer);
  const env = pm.fromEquirectangular(tex).texture;
  tex.dispose(); pm.dispose();
  return env;
}

/* Output clamp (MOTION.md M10): partial desaturation toward luma, hue-preserving soft knee, crest never above #9A9A92. */
function clampShader(mat, desat = 0.25) {
  mat.onBeforeCompile = (sh) => {
    sh.fragmentShader = sh.fragmentShader.replace("#include <dithering_fragment>", `#include <dithering_fragment>
      float lmK = dot(gl_FragColor.rgb, vec3(0.2126, 0.7152, 0.0722));
      gl_FragColor.rgb = mix(gl_FragColor.rgb, vec3(lmK), ${desat.toFixed(2)});
      float mxK = max(max(gl_FragColor.r, gl_FragColor.g), gl_FragColor.b);
      float knK = 0.44;
      float capK = mxK < knK ? mxK : knK + 0.164 * (1.0 - exp(-(mxK - knK) / 0.164));
      gl_FragColor.rgb *= capK / max(mxK, 1e-4);
      gl_FragColor.rgb = min(gl_FragColor.rgb, ${CREST});`);
  };
  return mat;
}

function pearlMaterial(o = {}) {
  const m = clampShader(new THREE.MeshPhysicalMaterial({
    color: new THREE.Color(o.color || "#c4bfb5"), metalness: o.metalness ?? 0.05, roughness: o.roughness ?? 0.3,
    clearcoat: o.clearcoat ?? 0.4, clearcoatRoughness: 0.22,
    iridescence: o.iridescence ?? 0.6, iridescenceIOR: 1.3,
    sheen: o.sheen ?? 0.6, sheenColor: new THREE.Color(o.sheenColor || "#857678"), sheenRoughness: 0.45,
    envMap: CORE.env, envMapIntensity: o.envMapIntensity ?? 1.15, side: o.side ?? THREE.FrontSide,
    bumpMap: o.bumpMap || null, bumpScale: o.bumpScale ?? 0,
  }), o.desat ?? 0.15);
  if ("iridescenceThicknessMinimum" in m) { m.iridescenceThicknessMinimum = 180; m.iridescenceThicknessMaximum = 420; } else m.iridescenceThicknessRange = [180, 420];
  return m;
}

function addLights(scene) {
  const warm = new THREE.DirectionalLight(new THREE.Color("#b5ab9a"), 1.1); warm.position.set(4, 5, 4); scene.add(warm);
  const cool = new THREE.DirectionalLight(new THREE.Color("#7d87a6"), 0.9); cool.position.set(-5, -2, -3); scene.add(cool);
  const sage = new THREE.DirectionalLight(new THREE.Color("#6b7e74"), 0.5); sage.position.set(-2, -5, 3); scene.add(sage);
}

function fibreTexture() {
  const c = document.createElement("canvas"); c.width = 256; c.height = 64;
  const x = c.getContext("2d");
  x.fillStyle = "#808080"; x.fillRect(0, 0, 256, 64);
  for (let i = -64; i < 256 + 64; i += 5) {
    x.strokeStyle = `rgba(${i % 15 === 0 ? "40,40,40" : "200,200,200"},0.9)`; x.lineWidth = 1.6;
    x.beginPath(); x.moveTo(i, 0); x.lineTo(i + 40, 64); x.stroke();
  }
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  return t;
}

/* ------------------------------------------------------------------ view lifecycle */
async function start(t) {
  try { await core(); } catch (e) { console.warn("objects3d: three.js unavailable", e); return; }
  if (CORE.lost) return;
  if (getComputedStyle(t.host).position === "static") t.host.classList.add("mo-pos");
  const cv = layer("canvas", "mo3d mo3d-" + t.kind);
  if (t.kind === "vring") t.host.prepend(cv); else t.img.after(cv);
  const ctx = cv.getContext("2d", { alpha: true });
  const v = { kind: t.kind, t, cv, ctx, pw: 0, ph: 0, cssW: 0, cssH: 0, vis: false, time: 0, drawn: false };
  const build = { halo: buildHalo, ribbon: buildRibbon, rope: buildRope, vring: buildVRing }[t.kind];
  Object.assign(v, build(v));
  const size = () => {
    if (t.kind === "rope" && t.img.offsetWidth) {       // the rope image is a flex item: follow its box
      cv.style.left = t.img.offsetLeft + "px"; cv.style.width = t.img.offsetWidth + "px";
    }
    const r = cv.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    v.cssW = cv.offsetWidth || r.width; v.cssH = cv.offsetHeight || r.height;
    v.pw = Math.max(1, Math.round(v.cssW * dpr)); v.ph = Math.max(1, Math.round(v.cssH * dpr));
    if (cv.width !== v.pw || cv.height !== v.ph) { cv.width = v.pw; cv.height = v.ph; }
    v.resize && v.resize(v.cssW, v.cssH);
    if (v.drawn && !v.vis) draw(v);
  };
  size();
  new ResizeObserver(size).observe(t.kind === "rope" ? t.host : cv);
  if (t.img) t.img.addEventListener("load", size);
  observe(cv, (vis) => { v.vis = vis; if (vis) wake(); });   // the shared loop may be idle when the view enters
  // the halo lives in a panel that is display:none until a quote lands: its canvas has no box until then
  observe(cv, (vis) => { if (vis) size(); }, "0px");
  addTick({
    active: () => v.vis && !CORE.lost && !document.hidden,
    tick(dt) {
      if (v.pw < 2) { size(); if (v.pw < 2) return true; }
      v.time += dt;
      v.update(dt, v.time);
      draw(v);
      if (!v.drawn) { v.drawn = true; cv.classList.add("ready"); t.host.classList.add("mo3d-on"); }
      return true;
    },
  });
  bench.push({ name: "3d:" + t.kind, run() { if (v.pw < 2) return; v.update(1 / 60, v.time += 1 / 60); draw(v); const gl = CORE.renderer.getContext(); gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4)); } });
}

/* pointer relative to an element, -1..1, eased */
function tiltFor(el, st, k = 0.06) {
  let tx = 0, ty = 0;
  if (pointer.has) {
    const r = el.getBoundingClientRect();
    tx = clamp((pointer.x - (r.left + r.width / 2)) / (innerWidth * 0.5), -1, 1);
    ty = clamp((pointer.y - (r.top + r.height / 2)) / (innerHeight * 0.5), -1, 1);
  }
  st.tx = (st.tx || 0) + (tx - (st.tx || 0)) * k;
  st.ty = (st.ty || 0) + (ty - (st.ty || 0)) * k;
}

/* ------------------------------------------------------------------ /protect halo (fig-halo) */
function buildHalo(v) {
  const scene = new THREE.Scene(); addLights(scene);
  const camera = new THREE.PerspectiveCamera(28, 1, 0.1, 50);
  camera.position.set(0, 0, 6.1);
  const mat = pearlMaterial({ color: "#cfcac0", roughness: 0.2, iridescence: 1.0, sheen: 0.55, clearcoat: 1.0, envMapIntensity: 1.7, desat: 0.05 });
  const ring = new THREE.Mesh(new THREE.TorusGeometry(1, 0.085, 48, 192), mat);
  const tilt = new THREE.Group(); tilt.add(ring); scene.add(tilt);
  const orbit = new THREE.PointLight(new THREE.Color("#d6d2c8"), 0, 3.2, 1.6);
  scene.add(orbit);
  const st = { pulse: -1 };
  // pulse once each time a new quote is shown (the symbol or the quote id changes)
  const watch = document.getElementById("q-id") || document.getElementById("q-sym");
  if (watch) new MutationObserver(() => { st.pulse = 0; }).observe(watch, { childList: true, characterData: true, subtree: true });
  return {
    scene, camera,
    resize(w, h) { camera.aspect = w / Math.max(1, h); camera.updateProjectionMatrix(); },
    update(dt, t) {
      tiltFor(v.cv, st);
      // fig-halo is seen from above at about 52 deg: keep that, precess slowly so the light slides round the satin
      tilt.rotation.set(-0.82 + 0.07 * Math.sin(t * 0.45) - 0.18 * st.ty, 0.16 * Math.sin(t * 0.31) + 0.22 * st.tx, 0.05 * Math.sin(t * 0.23));
      ring.rotation.z = t * 0.08;
      const a = t * (2 * Math.PI / 9);
      orbit.position.set(Math.cos(a) * 1.25, Math.sin(a) * 0.62 + 0.15, 0.9);
      orbit.intensity = 2.2;
      let s = 1, gain = 0;
      if (st.pulse >= 0) {
        st.pulse += dt / 1.1;
        const k = Math.min(1, st.pulse);
        gain = Math.sin(Math.PI * k) * (1 - k * 0.3);
        s = 1 + 0.08 * gain;
        if (k >= 1) st.pulse = -1;
      }
      ring.scale.setScalar(s);
      mat.envMapIntensity = 1.7 + 1.1 * gain;
      orbit.intensity = 2.2 + 6 * gain;
    },
  };
}

/* ------------------------------------------------------------------ /book ribbon (fig-ribbon) */
function buildRibbon(v) {
  const scene = new THREE.Scene(); addLights(scene);
  const key = new THREE.DirectionalLight(new THREE.Color("#d8d2c6"), 2.2); key.position.set(0.4, 1.4, 1.6); scene.add(key);
  // spine traced from fig-ribbon.webp (1600 x 900 px): a flat band low left, a twist, a long face-on diagonal,
  // a second twist, and a flat band out to the upper right
  const P = [[60, 650], [280, 662], [470, 640], [600, 588], [720, 470], [850, 350], [980, 262], [1100, 224], [1260, 214], [1420, 242], [1570, 262]];
  const U = 900;                                   // units: 1 = image height
  const spine = new THREE.CatmullRomCurve3(P.map(([x, y]) => new THREE.Vector3((x - 800) / U, -(y - 450) / U, 0)), false, "centripetal");
  const NU = 180, NV = 8, HALF = 0.088;
  const geo = new THREE.PlaneGeometry(1, 1, NU, NV);
  const pos = geo.attributes.position;
  const pts = spine.getSpacedPoints(NU), tans = pts.map((_, i) => spine.getTangentAt(i / NU));
  // the ends dissolve into the ground, as in the image (alphaMap reads green, along uv.x)
  const ac = document.createElement("canvas"); ac.width = 256; ac.height = 4;
  const ax = ac.getContext("2d"), ag = ax.createLinearGradient(0, 0, 256, 0);
  ag.addColorStop(0, "#000"); ag.addColorStop(0.16, "#fff"); ag.addColorStop(0.84, "#fff"); ag.addColorStop(1, "#000");
  ax.fillStyle = ag; ax.fillRect(0, 0, 256, 4);
  const mat = pearlMaterial({ color: "#aaa398", metalness: 0.35, roughness: 0.3, iridescence: 0.45, sheen: 0.5, sheenColor: "#857678", clearcoat: 1.0,
    envMapIntensity: 1.6, side: THREE.DoubleSide, desat: 0.22 });
  mat.alphaMap = new THREE.CanvasTexture(ac); mat.transparent = true; mat.depthWrite = false;
  const mesh = new THREE.Mesh(geo, mat);
  scene.add(mesh);
  const camera = new THREE.OrthographicCamera(-0.889, 0.889, 0.5, -0.5, -5, 5);
  const nrm = new THREE.Vector3(), z = new THREE.Vector3(0, 0, 1), w = new THREE.Vector3();
  const st = {};
  function shape(t) {
    for (let i = 0; i <= NU; i++) {
      const u = i / NU, p = pts[i], tg = tans[i];
      nrm.set(-tg.y, tg.x, 0).normalize();
      // face-on at the ends and along the diagonal, edge-on at the two bends (u ~ 1/3 and 2/3); the twist slowly
      // breathes and travels along the length
      const g = 2 * u - 0.192 * Math.sin(2 * Math.PI * u);
      const th = Math.PI * g + 0.28 * Math.sin(t * 0.21 + u * 2.4) + 0.1 * Math.sin(t * 0.13 - u * 5.0);
      w.copy(nrm).multiplyScalar(Math.cos(th)).addScaledVector(z, Math.sin(th));
      const zz = 0.05 * Math.sin(t * 0.3 + u * 4);
      const narrow = 1 - 0.32 * Math.pow(Math.sin(Math.PI * u), 4);   // the diagonal reads narrower, as in the image
      for (let j = 0; j <= NV; j++) {
        const sv = ((j / NV) * 2 - 1) * HALF * narrow;
        pos.setXYZ(j * (NU + 1) + i, p.x + w.x * sv, p.y + w.y * sv, zz + w.z * sv);
      }
    }
    pos.needsUpdate = true;
    geo.computeVertexNormals();
  }
  shape(0);
  return {
    scene, camera,
    resize(w2, h2) { const a = w2 / Math.max(1, h2) / 2; camera.left = -a; camera.right = a; camera.updateProjectionMatrix(); },
    update(dt, t) {
      tiltFor(v.cv, st, 0.04);
      shape(t);
      mesh.rotation.set(-0.1 * st.ty + 0.04 * Math.sin(t * 0.4), 0.14 * st.tx + 0.06 * Math.sin(t * 0.27), 0);
      mesh.position.y = 0.012 * Math.sin((t * 2 * Math.PI) / 9);
    },
  };
}

/* ------------------------------------------------------------------ footer rope (fig-rope) */
function buildRope(v) {
  const scene = new THREE.Scene(); addLights(scene);
  // fig-rope.webp: the rope fills the strip's height, one strand crest every ~0.6 diameters (a lay of ~1.8 D)
  const D = 1, s = D / 4.0, R = s * 1.0, pitch = 1.8, L = 7.5;
  const turns = L / pitch;
  const fibre = fibreTexture(); fibre.repeat.set(turns * 3, 2);
  const mat = pearlMaterial({ color: "#958d80", roughness: 0.62, iridescence: 0.45, sheen: 1.0, sheenColor: "#6B7E74", clearcoat: 0.1, bumpMap: fibre, bumpScale: 3.0,
    envMapIntensity: 0.9, desat: 0.05 });
  const top = new THREE.DirectionalLight(new THREE.Color("#d6cfc2"), 1.6); top.position.set(-0.5, 3, 1.4); scene.add(top);
  const rope = new THREE.Group();
  for (let k = 0; k < 3; k++) {
    const ph = (k * Math.PI * 2) / 3;
    const curve = new THREE.Curve();
    curve.getPoint = (u, target = new THREE.Vector3()) => {
      const a = ph + Math.PI * 2 * turns * u;
      return target.set((u - 0.5) * L, Math.cos(a) * R, Math.sin(a) * R);
    };
    rope.add(new THREE.Mesh(new THREE.TubeGeometry(curve, Math.ceil(turns * 26), s, 12, false), mat));
  }
  const sway = new THREE.Group(); sway.add(rope); scene.add(sway);
  const run = new THREE.PointLight(new THREE.Color("#e2ddd2"), 3.5, 2.6, 1.5);
  scene.add(run);
  const camera = new THREE.PerspectiveCamera(18, 3.8, 0.1, 50);
  const st = { roll: 0 };
  return {
    scene, camera,
    resize(w, h) {
      camera.aspect = w / Math.max(1, h);
      camera.position.z = (1.06 * D / 2) / Math.tan(THREE.MathUtils.degToRad(9));   // the rope fills the strip, as the image
      camera.updateProjectionMatrix();
    },
    update(dt, t) {
      tiltFor(v.cv, st, 0.04);
      // the lay turns slowly, as if the rope were paying out; scrolling speeds it up for a moment
      st.roll += dt * (0.22 + 1.6 * scroll.vn * Math.sign(scroll.v || 1));
      rope.rotation.x = st.roll;
      sway.rotation.z = 0.025 * Math.sin(t * 0.5) + 0.02 * st.ty;
      sway.rotation.y = 0.05 * st.tx;
      sway.position.y = 0.02 * Math.sin((t * 2 * Math.PI) / 9);
      // a light runs along the rope with scroll (left -> right as the band crosses the viewport) plus a slow drift
      const p = viewProgress(v.t.host);
      const half = camera.aspect * 0.53;
      run.position.set(-half * 1.2 + p * half * 2.4 + 0.25 * Math.sin(t * 0.6), 0.35, 0.9);
    },
  };
}

/* ------------------------------------------------------------------ /policy countdown ring (M13, tinted per verdict) */
function buildVRing(v) {
  const scene = new THREE.Scene(); addLights(scene);
  const [col, sheen] = TINT[v.t.verdict] || TINT.ACTIVE;
  const mat = pearlMaterial({ color: col, sheenColor: sheen, roughness: 0.2, iridescence: 1.0, clearcoat: 0.9, envMapIntensity: 1.5, desat: 0.06 });
  // the SVG track: circle r = 92 in a 200 viewBox; the canvas is 116% of the clock box (inset -8%)
  const RR = (92 / 100) / 1.16;                     // ring radius as a fraction of the canvas half-size
  const ring = new THREE.Mesh(new THREE.TorusGeometry(1, 0.022, 32, 256), mat);
  const g = new THREE.Group(); g.add(ring); scene.add(g);
  const head = new THREE.PointLight(new THREE.Color("#d6d2c8"), 3, 1.2, 1.4);
  scene.add(head);
  const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 20);
  camera.position.set(0, 0, 5);
  const st = {};
  // The countdown's information is the bright arc (time left) against the dim track (time gone). The pearl ring must
  // not erase that difference: a conic mask, read from the SVG arc itself, keeps the 3D ring bright only under the
  // remaining arc and faint under the elapsed part (the arc starts at 12 o'clock and runs clockwise).
  const arc = v.t.host.querySelector(".arc, #clock-arc");
  let lastMask = "", nextMask = 0;
  const syncMask = (t) => {
    if (!arc || t < nextMask) return;
    nextMask = t + 0.5;
    const cs = getComputedStyle(arc);
    const C = parseFloat(cs.strokeDasharray) || 2 * Math.PI * (arc.r && arc.r.baseVal ? arc.r.baseVal.value : 92);
    const off = parseFloat(cs.strokeDashoffset) || 0;
    const deg = clamp(1 - off / C) * 360;
    const m = `conic-gradient(#000 0deg ${Math.max(0, deg - 3).toFixed(1)}deg, rgba(0,0,0,.2) ${Math.min(360, deg + 3).toFixed(1)}deg 360deg)`;
    if (m !== lastMask) { lastMask = m; v.cv.style.webkitMaskImage = m; v.cv.style.maskImage = m; }
  };
  return {
    scene, camera,
    resize(w, h) {
      const a = w / Math.max(1, h);
      camera.left = -a; camera.right = a; camera.top = 1; camera.bottom = -1; camera.updateProjectionMatrix();
      ring.scale.setScalar(RR);
    },
    update(dt, t) {
      syncMask(t);
      tiltFor(v.cv, st, 0.05);
      g.rotation.set(0.1 * Math.sin(t * 0.37) - 0.16 * st.ty, 0.1 * Math.sin(t * 0.29) + 0.16 * st.tx, 0);
      // the ring highlight travels once per 40 s (M26)
      const a = -t * (2 * Math.PI / 40) + Math.PI / 2;
      head.position.set(Math.cos(a) * RR, Math.sin(a) * RR, 0.35);
    },
  };
}
