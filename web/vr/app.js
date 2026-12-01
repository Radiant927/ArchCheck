import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { IFCLoader } from './vendor/web-ifc-three/IFCLoader.js';
import * as WebIFC from 'web-ifc';

const params = new URLSearchParams(location.search);
const modelHash = (params.get('model') || '').trim();
const embedMode = params.get('embed') === '1';
const lang = (params.get('lang') || 'zh') === 'en' ? 'en' : 'zh';
const L = {
  zh: {
    all_floors: '全部楼层', floor: '楼层', bird: '鸟瞰', fps: '第一人称',
    entry: '入口', reset: '复位视角', hint_btn: '操作提示', back: '返回平台',
    floor_title: '选择楼层（1–9 快速切换，0 全部）',
    hint_html: '<b>鸟瞰</b>：左键旋转 · 右键平移 · 滚轮缩放<br/>'
      + '<b>第一人称</b>：点击画面锁定鼠标（嵌入页面可直接拖动看四周）→ <b>WASD</b> 移动 · '
      + '<b>Shift</b> 加速 · <b>双击</b>瞬移到目标点 · <b>1–9</b> 切换楼层 · <b>0</b> 全部楼层 · '
      + '<b>Esc</b> 释放鼠标<br/>'
      + '<b>VR</b>：支持 WebXR 的设备点右上角 <b>ENTER VR</b>；手柄射线 + 扳机瞬移，摇杆左右 30° 快转。',
    loading: '加载 VR 资产…', parsing: '解析 IFC（web-ifc）…', parse_pct: '解析 IFC… {pct}%',
    loading_glb: '加载 GLB…', status_ready: '准备中…',
    checking_vr: '🥽 检测 VR…', no_webxr: '🥽 浏览器不支持 WebXR', no_headset: '🥽 未检测到头显',
    enter_vr: '🥽 进入 VR', vr_fail: '🥽 VR 检测失败', enter_vr_failed: '进入 VR 失败：{err}',
    status_loaded: '已加载 {model} · {storeys} 个楼层 · {elements} 个构件 · {renderer}',
    ifc_fallback: 'IFC 直读失败，已回退 GLB',
    orbit_status: '鸟瞰模式 · 左键旋转 / 右键平移 / 滚轮缩放',
    fps_status: '第一人称 · {floor} · 点击画面锁定鼠标，WASD 移动，Shift 加速，双击瞬移',
    fps_status_floor: '第一人称 · {floor} · 拖动看四周 / WASD 移动',
    entrance: '已回到入口', reset_done: '视角已复位', teleported: '已瞬移到目标位置',
    vr_status: 'VR 中 · 手柄扳机瞬移 · 摇杆左右 30° 快转', vr_exit: '已退出 VR',
    badge_bird: '鸟瞰 · {floor}', badge_fps: '第一人称 · {floor}', badge_vr: 'VR · {floor}',
    no_model: '缺少 model 参数。请从平台“进入 VR 原型”入口打开，或使用 /vr/?model=<ifc哈希>。',
    no_assets: '找不到模型资产（HTTP {status}）。请先运行 scripts/build_vr_assets.py。',
    load_fail: '加载失败：{err}', no_webxr_title: '可用桌面第一人称模式演示；Chrome/Edge 支持 WebXR。',
    no_headset_title: '当前设备不支持沉浸式 VR；桌面第一人称可正常演示。',
  },
  en: {
    all_floors: 'All floors', floor: 'Floor', bird: "Bird's-eye", fps: 'First Person',
    entry: 'Entrance', reset: 'Reset View', hint_btn: 'Controls', back: 'Back to Platform',
    floor_title: 'Select floor (1–9 to switch, 0 for all)',
    hint_html: "<b>Bird's-eye</b>: left drag to rotate · right drag to pan · wheel to zoom<br/>"
      + '<b>First Person</b>: click to lock the mouse (drag to look in embedded mode) → <b>WASD</b> to move · '
      + '<b>Shift</b> to sprint · <b>double-click</b> to teleport · <b>1–9</b> switch floors · <b>0</b> all floors · '
      + '<b>Esc</b> releases the mouse<br/>'
      + '<b>VR</b>: on WebXR devices use <b>ENTER VR</b> at top right; controller ray + trigger to teleport, stick turns 30°.',
    loading: 'Loading VR assets…', parsing: 'Parsing IFC (web-ifc)…', parse_pct: 'Parsing IFC… {pct}%',
    loading_glb: 'Loading GLB…', status_ready: 'Preparing…',
    checking_vr: '🥽 Checking VR…', no_webxr: '🥽 WebXR not supported', no_headset: '🥽 No headset detected',
    enter_vr: '🥽 Enter VR', vr_fail: '🥽 VR check failed', enter_vr_failed: 'Failed to enter VR: {err}',
    status_loaded: 'Loaded {model} · {storeys} floor(s) · {elements} elements · {renderer}',
    ifc_fallback: 'IFC direct load failed — fell back to GLB',
    orbit_status: "Bird's-eye · left drag rotate / right drag pan / wheel zoom",
    fps_status: 'First Person · {floor} · click to lock mouse, WASD to move, Shift to sprint, double-click to teleport',
    fps_status_floor: 'First Person · {floor} · drag to look / WASD to move',
    entrance: 'Returned to entrance', reset_done: 'View reset', teleported: 'Teleported',
    vr_status: 'In VR · trigger to teleport · stick snaps 30°', vr_exit: 'Exited VR',
    badge_bird: "Bird's-eye · {floor}", badge_fps: 'First Person · {floor}', badge_vr: 'VR · {floor}',
    no_model: 'Missing model parameter. Open from the platform "Indoor Walkthrough" tab, or use /vr/?model=<ifc hash>.',
    no_assets: 'Model assets not found (HTTP {status}). Run scripts/build_vr_assets.py first.',
    load_fail: 'Load failed: {err}', no_webxr_title: 'Desktop first-person mode is available; Chrome/Edge supports WebXR.',
    no_headset_title: 'This device does not support immersive VR; desktop first-person works.',
  },
}[lang];

function T(key, vars = {}) {
  let s = L[key] || key;
  for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(String(v));
  return s;
}

const $ = (id) => document.getElementById(id);
const loading = $('loading');
const loadingText = $('loading-text');
const statusEl = $('status');
const badge = $('mode-badge');
const floorSelect = $('floor-select');
const hintEl = $('hint');

let manifest = null;
let storeyObjects = new Map();   // storey id -> Object3D
let activeStoreyId = 'all';
let mode = 'orbit';              // orbit | fps | xr
let modelMode = 'glb';           // ifc | glb
let ifcModel = null;
let floorY = 0;
let entryPoint = new THREE.Vector3(0, 1.6, 0);
const clipTop = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x10141d);
scene.fog = new THREE.Fog(0x10141d, 120, 600);

const camera = new THREE.PerspectiveCamera(58, innerWidth / innerHeight, 0.05, 4000);
camera.rotation.order = 'YXZ';

const rig = new THREE.Group();
scene.add(rig);
rig.add(camera);

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.setSize(innerWidth, innerHeight);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
renderer.xr.enabled = true;
renderer.xr.setReferenceSpaceType('local-floor');
renderer.localClippingEnabled = true;
$('scene').appendChild(renderer.domElement);

scene.add(new THREE.HemisphereLight(0xdfe9ff, 0x2a2f3a, 2.1));
const sun = new THREE.DirectionalLight(0xffffff, 1.8);
sun.position.set(60, 110, 40);
scene.add(sun);
const fill = new THREE.DirectionalLight(0xbcd4ff, 0.7);
fill.position.set(-50, 60, -40);
scene.add(fill);

// 楼层底板参考面：模型本身可能没有整层楼板，鸟瞰时给一个半透明基底
const ground = new THREE.Mesh(
  new THREE.PlaneGeometry(1, 1),
  new THREE.MeshBasicMaterial({
    color: 0x202a3a, transparent: true, opacity: 0.78,
    side: THREE.DoubleSide, depthWrite: false,
  })
);
ground.rotation.x = -Math.PI / 2;
ground.renderOrder = -2;
scene.add(ground);
const grid = new THREE.GridHelper(1, 20, 0x334155, 0x222d3d);
grid.material.transparent = true;
grid.material.opacity = 0.5;
scene.add(grid);

const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.08;

const clock = new THREE.Clock();
const keys = new Set();
let yaw = 0;
let pitch = 0;
let savedDesktop = null;

function status(msg) { statusEl.textContent = msg; }
function setBadge(msg) { badge.textContent = msg; }
function notifyParent(type, payload = {}) {
  try {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type, ...payload }, '*');
    }
  } catch (e) {}
}
if (embedMode) $('back-link').style.display = 'none';

function applyStaticI18n() {
  const set = (id, text) => { const el = $(id); if (el) el.textContent = text; };
  set('floor-label', L.floor);
  set('btn-bird', `🐦 ${L.bird}`);
  set('btn-fp', `🚶 ${L.fps}`);
  set('btn-entry', `🏠 ${L.entry}`);
  set('btn-reset', `↺ ${L.reset}`);
  set('btn-hint', `❓ ${L.hint_btn}`);
  set('back-link', L.back);
  set('loading-text', L.loading);
  set('status', L.status_ready);
  set('mode-badge', L.bird);
  hintEl.innerHTML = L.hint_html;
  floorSelect.title = L.floor_title;
}
applyStaticI18n();

function storeyBox(storey) {
  const b = storey.bbox;
  return new THREE.Box3(
    new THREE.Vector3(b[0], b[1], b[2]),
    new THREE.Vector3(b[3], b[4], b[5])
  );
}

function visibleStoreys() {
  if (activeStoreyId === 'all') return manifest.storeys;
  return manifest.storeys.filter((s) => s.id === activeStoreyId);
}

function visibleBox() {
  const box = new THREE.Box3();
  for (const s of visibleStoreys()) box.union(storeyBox(s));
  return box;
}

function frameBox(box, topDown = false) {
  if (box.isEmpty()) return;
  const size = box.getSize(new THREE.Vector3());
  const center = box.getCenter(new THREE.Vector3());
  const maxDim = Math.max(size.x, size.z, size.y, 2);
  const dist = maxDim * (topDown ? 1.15 : 0.95);
  camera.position.set(
    center.x + maxDim * (topDown ? 0.08 : 0.55),
    center.y + dist,
    center.z + maxDim * (topDown ? 0.22 : 0.85)
  );
  camera.near = Math.max(0.03, maxDim / 2000);
  camera.far = Math.max(600, maxDim * 60);
  camera.updateProjectionMatrix();
  controls.target.copy(center);
  controls.update();
}

function pickRoomForStorey(storeyId) {
  const storey = manifest.storeys.find((s) => s.id === storeyId);
  const storeyName = storey ? storey.name : storeyId;
  const candidates = (manifest.rooms || []).filter((r) => {
    if (!r.bbox || r.bbox.length !== 6) return false;
    return storeyId === 'all' || r.storey === storeyName;
  });
  if (!candidates.length) return null;
  let best = candidates[0];
  let bestArea = -1;
  for (const r of candidates) {
    const b = r.bbox;
    const area = Math.max(0, b[3] - b[0]) * Math.max(0, b[5] - b[2]);
    if (area > bestArea) { bestArea = area; best = r; }
  }
  return best;
}

function computeEntry(storeyId) {
  const targetId = storeyId === 'all' ? manifest.storeys[0]?.id : storeyId;
  const storey = manifest.storeys.find((s) => s.id === targetId) || manifest.storeys[0];
  if (!storey) return new THREE.Vector3(0, 1.6, 0);
  const box = storeyBox(storey);
  floorY = box.min.y;
  const room = pickRoomForStorey(activeStoreyId === 'all' ? storey.name : activeStoreyId);
  if (room) {
    const b = room.bbox;
    return new THREE.Vector3((b[0] + b[3]) / 2, floorY + 1.6, (b[2] + b[5]) / 2);
  }
  const center = box.getCenter(new THREE.Vector3());
  return new THREE.Vector3(center.x, floorY + 1.6, center.z);
}

function applyClipping() {
  if (!ifcModel) return;
  // 只切掉当前楼层以上的部分；保留当前层及以下，避免双层裁剪误切
  const planes = activeStoreyId === 'all' ? [] : [clipTop];
  if (activeStoreyId !== 'all') {
    const b = visibleBox();
    clipTop.constant = b.max.y + 0.02;
  }
  ifcModel.traverse((o) => {
    if (!o.isMesh) return;
    const mats = Array.isArray(o.material) ? o.material : [o.material];
    for (const m of mats) {
      if (!m) continue;
      m.clippingPlanes = planes;
      m.clipShadows = true;
      m.needsUpdate = true;
    }
  });
}

function applyStoreyVisibility() {
  if (modelMode === 'ifc') {
    applyClipping();
  } else {
    for (const [id, obj] of storeyObjects) {
      obj.visible = activeStoreyId === 'all' || id === activeStoreyId;
    }
  }
  const box = visibleBox();
  const storey = visibleStoreys()[0];
  if (storey) floorY = storeyBox(storey).min.y;
  if (!box.isEmpty()) {
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    ground.scale.set(Math.max(size.x * 1.1, 2), Math.max(size.z * 1.1, 2), 1);
    ground.position.set(center.x, floorY - 0.03, center.z);
    grid.scale.set(Math.max(size.x * 1.1, 2), 1, Math.max(size.z * 1.1, 2));
    grid.position.set(center.x, floorY - 0.02, center.z);
  }
}

function setActiveStorey(id, refit = true) {
  activeStoreyId = id;
  applyStoreyVisibility();
  entryPoint.copy(computeEntry(id));
  if (mode === 'orbit' && refit) {
    frameBox(visibleBox(), true);
    setBadge(T('badge_bird', { floor: storeyLabel(id) }));
  }
  if (mode === 'fps') {
    camera.position.copy(entryPoint);
    lookTowardStoreyCenter();
    setBadge(T('badge_fps', { floor: storeyLabel(id) }));
    status(T('fps_status_floor', { floor: storeyLabel(id) }));
  }
  if (mode === 'xr' && renderer.xr.isPresenting) {
    rig.position.set(entryPoint.x, floorY, entryPoint.z);
    rig.rotation.y = 0;
    setBadge(T('badge_vr', { floor: storeyLabel(id) }));
  }
}

function storeyLabel(id) {
  if (id === 'all') return L.all_floors;
  const s = manifest.storeys.find((x) => x.id === id);
  return s ? s.name : id;
}

function lookFromDirection(dir) {
  yaw = Math.atan2(-dir.x, -dir.z);
  pitch = Math.asin(THREE.MathUtils.clamp(dir.y, -1, 1));
  camera.rotation.set(pitch, yaw, 0, 'YXZ');
}

function lookTowardStoreyCenter() {
  const storeys = visibleStoreys();
  if (!storeys.length) {
    lookFromDirection(new THREE.Vector3(0, 0, -1));
    return;
  }
  const box = new THREE.Box3();
  for (const s of storeys) box.union(storeyBox(s));
  const c = box.getCenter(new THREE.Vector3());
  const d = new THREE.Vector3(c.x - camera.position.x, 0, c.z - camera.position.z);
  if (d.lengthSq() > 0.25) lookFromDirection(d.normalize());
  else lookFromDirection(new THREE.Vector3(0, 0, -1));
}

function enterOrbit() {
  mode = 'orbit';
  controls.enabled = true;
  syncModeButtons();
  setBadge(T('badge_bird', { floor: storeyLabel(activeStoreyId) }));
  frameBox(visibleBox(), true);
  if (document.pointerLockElement) document.exitPointerLock();
  status(L.orbit_status);
}

function enterFPS() {
  mode = 'fps';
  controls.enabled = false;
  syncModeButtons();
  setBadge(T('badge_fps', { floor: storeyLabel(activeStoreyId) }));
  entryPoint.copy(computeEntry(activeStoreyId));
  camera.position.copy(entryPoint);
  lookTowardStoreyCenter();
  status(T('fps_status', { floor: storeyLabel(activeStoreyId) }));
}

function syncModeButtons() {
  const bird = $('btn-bird'), fp = $('btn-fp');
  if (bird) bird.classList.toggle('active', mode === 'orbit');
  if (fp) fp.classList.toggle('active', mode === 'fps');
}

function toggleHint() {
  hintEl.style.display = hintEl.style.display === 'none' ? 'block' : 'none';
}

// ---------- 加载 ----------
async function load() {
  if (!modelHash) {
    throw new Error(L.no_model);
  }
  const base = `/vr-assets/${encodeURIComponent(modelHash)}/`;
  const res = await fetch(base + 'manifest.json', { cache: 'no-store' });
  if (!res.ok) throw new Error(T('no_assets', { status: res.status }));
  manifest = await res.json();
  document.title = `ArchCheck VR · ${manifest.model}`;
  $('model-name').textContent = `${manifest.model} · ${lang === 'en' ? 'Loading…' : '加载中…'}`;

  // 1) 优先直接解析 IFC（web-ifc），材质/几何与原 viewer 同源
  if (manifest.ifc_file) {
    try {
      loadingText.textContent = L.parsing;
      const ifcLoader = new IFCLoader();
      ifcLoader.ifcManager.setWasmPath(new URL('./vendor/web-ifc/', location.href).href);
      ifcLoader.ifcManager.parser.setupOptionalCategories({
        [WebIFC.IFCSPACE]: false,
        [WebIFC.IFCOPENINGELEMENT]: false,
      });
      ifcLoader.ifcManager.setOnProgress(({ loaded, total }) => {
        if (total) {
          const pct = Math.min(100, Math.round((loaded / total) * 100));
          loadingText.textContent = T('parse_pct', { pct });
        }
      });
      const ifcUrl = new URL(base + manifest.ifc_file, location.href).href;
      const model = await ifcLoader.loadAsync(ifcUrl);
      // web-ifc 已输出 Y-up（z = -IFC y），与 manifest/GLB 坐标一致，无需再旋转
      model.traverse((o) => {
        if (!o.isMesh) return;
        const mats = Array.isArray(o.material) ? o.material : [o.material];
        for (const m of mats) {
          if (!m) continue;
          m.side = THREE.DoubleSide;
          m.needsUpdate = true;
        }
      });
      scene.add(model);
      ifcModel = model;
      modelMode = 'ifc';
    } catch (err) {
      console.warn('[vr] IFC 直读失败，回退 GLB:', err);
      ifcModel = null;
      modelMode = 'glb';
      status(L.ifc_fallback);
    }
  }

  // 2) 回退：按楼层 GLB
  if (modelMode !== 'ifc') {
    loadingText.textContent = L.loading_glb;
    const glbLoader = new GLTFLoader();
    for (const s of manifest.storeys) {
      const gltf = await glbLoader.loadAsync(base + s.glb);
      const obj = gltf.scene;
      obj.userData.storeyId = s.id;
      obj.traverse((o) => {
        if (!o.isMesh) return;
        const mats = Array.isArray(o.material) ? o.material : [o.material];
        for (const m of mats) {
          if (!m) continue;
          if (o.geometry?.attributes?.color) m.vertexColors = true;
          m.side = THREE.DoubleSide;
          m.roughness = 0.92;
          m.metalness = 0.02;
          m.needsUpdate = true;
        }
      });
      storeyObjects.set(s.id, obj);
      scene.add(obj);
    }
  }

  const selectable = manifest.storeys.filter((s) => s.name !== '未分层');
  const ifcSingle = modelMode === 'ifc' && selectable.length === 1;
  const defaultAll = selectable.length <= 2 && !ifcSingle;
  let defaultId = selectable[0]?.id || 'all';
  if (!defaultAll) {
    const ground = [...selectable]
      .sort((a, b) => a.elevation - b.elevation)
      .find((s) => s.elevation >= -0.01);
    defaultId = (ground || selectable[0]).id;
  }
  floorSelect.innerHTML = `<option value="all">${L.all_floors}</option>` +
    selectable.map((s) => `<option value="${s.id}">${s.name}</option>`).join('');
  activeStoreyId = defaultAll ? 'all' : defaultId;
  floorSelect.value = activeStoreyId;
  applyStoreyVisibility();
  entryPoint.copy(computeEntry(activeStoreyId));
  enterOrbit();

  const rendererLabel = modelMode === 'ifc'
    ? (lang === 'en' ? 'IFC direct' : 'IFC 直读') : 'GLB';
  $('model-name').textContent =
    `${manifest.model} · ${rendererLabel} · ${manifest.counts.elements}`
    + (lang === 'en' ? ' elements' : ' 构件');
  loading.style.display = 'none';
  status(T('status_loaded', {
    model: manifest.model,
    storeys: manifest.storeys.length,
    elements: manifest.counts.elements,
    renderer: rendererLabel,
  }));
  notifyParent('vrReady', {
    model: manifest.model,
    storeys: manifest.storeys.length,
    elements: manifest.counts.elements,
    renderer: modelMode,
  });

  // 调试/自动化测试用只读信息
  window.__vr = {
    info() {
      let modelBox = null;
      if (ifcModel) {
        ifcModel.updateMatrixWorld(true);
        const b = new THREE.Box3().setFromObject(ifcModel);
        modelBox = [b.min.toArray(), b.max.toArray()];
      }
      return {
        mode,
        modelMode,
        ifc: !!ifcModel,
        modelBox,
        activeStoreyId,
        camera: camera.position.toArray(),
        rotation: [camera.rotation.x, camera.rotation.y, camera.rotation.z],
        triangles: renderer.info.render.triangles,
        calls: renderer.info.render.calls,
        storeys: manifest.storeys.length,
      };
    },
  };
}

// ---------- 桌面控制 ----------
renderer.domElement.addEventListener('click', () => {
  if (mode === 'fps' && !renderer.xr.isPresenting && !document.pointerLockElement) {
    renderer.domElement.requestPointerLock?.();
  }
});

document.addEventListener('mousemove', (e) => {
  if (mode !== 'fps' || document.pointerLockElement !== renderer.domElement) return;
  yaw -= e.movementX * 0.0022;
  pitch -= e.movementY * 0.0022;
  pitch = THREE.MathUtils.clamp(pitch, -Math.PI / 2 + 0.05, Math.PI / 2 - 0.05);
  camera.rotation.set(pitch, yaw, 0, 'YXZ');
});

// 嵌入 iframe 时浏览器可能拒绝 Pointer Lock：拖动画面看四周作为兜底
let dragging = false;
let dragX = 0;
let dragY = 0;
renderer.domElement.addEventListener('mousedown', (e) => {
  if (mode !== 'fps' || renderer.xr.isPresenting) return;
  if (document.pointerLockElement === renderer.domElement) return;
  dragging = true;
  dragX = e.clientX;
  dragY = e.clientY;
});
addEventListener('mouseup', () => { dragging = false; });
addEventListener('mousemove', (e) => {
  if (!dragging || mode !== 'fps' || renderer.xr.isPresenting) return;
  if (document.pointerLockElement === renderer.domElement) return;
  const dx = e.clientX - dragX;
  const dy = e.clientY - dragY;
  dragX = e.clientX;
  dragY = e.clientY;
  yaw -= dx * 0.0028;
  pitch -= dy * 0.0028;
  pitch = THREE.MathUtils.clamp(pitch, -Math.PI / 2 + 0.05, Math.PI / 2 - 0.05);
  camera.rotation.set(pitch, yaw, 0, 'YXZ');
});

// 平台 -> VR：楼层 / 模式切换（不重载 iframe）
window.addEventListener('message', (e) => {
  const d = e.data;
  if (!d || typeof d !== 'object') return;
  if (d.type === 'showFloor' && d.storeyId && manifest) {
    if ([...floorSelect.options].some((o) => o.value === d.storeyId)) {
      floorSelect.value = d.storeyId;
      setActiveStorey(d.storeyId, true);
    }
    return;
  }
  if (d.type === 'enterFPS') { enterFPS(); return; }
  if (d.type === 'showBird') { enterOrbit(); }
});

document.addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
  // 1–9 快速切换楼层，0 回到全部楼层
  if (/^Digit[0-9]$/.test(e.code)) {
    const idx = Number(e.code.slice(5));
    const opts = [...floorSelect.options].map((o) => o.value);
    if (idx === 0) {
      floorSelect.value = 'all';
      setActiveStorey('all', true);
    } else {
      const floors = opts.filter((v) => v !== 'all');
      if (floors[idx - 1]) {
        floorSelect.value = floors[idx - 1];
        setActiveStorey(floors[idx - 1], true);
      }
    }
    e.preventDefault();
    return;
  }
  if (e.code === 'PageUp' || e.code === 'PageDown') {
    const opts = [...floorSelect.options].map((o) => o.value);
    const i = Math.max(0, opts.indexOf(activeStoreyId));
    const next = opts[Math.max(0, Math.min(opts.length - 1,
      i + (e.code === 'PageDown' ? 1 : -1)))];
    floorSelect.value = next;
    setActiveStorey(next, true);
    e.preventDefault();
    return;
  }
  keys.add(e.code);
  if (['KeyW', 'KeyA', 'KeyS', 'KeyD', 'ShiftLeft', 'ShiftRight'].includes(e.code)) e.preventDefault();
});
document.addEventListener('keyup', (e) => keys.delete(e.code));

const raycaster = new THREE.Raycaster();
const ndc = new THREE.Vector2();

function raycastTargets() {
  if (modelMode === 'ifc') return ifcModel ? [ifcModel] : [];
  return [...storeyObjects.values()].filter((o) => o.visible);
}

function filterStoreyHits(hits) {
  if (modelMode !== 'ifc' || activeStoreyId === 'all') return hits;
  const b = visibleBox();
  return hits.filter((h) => h.point.y >= b.min.y - 0.1 && h.point.y <= b.max.y + 0.1);
}

function raycastVisible(clientX, clientY) {
  const rect = renderer.domElement.getBoundingClientRect();
  ndc.x = ((clientX - rect.left) / rect.width) * 2 - 1;
  ndc.y = -((clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(ndc, camera);
  return filterStoreyHits(raycaster.intersectObjects(raycastTargets(), true));
}

renderer.domElement.addEventListener('dblclick', (e) => {
  if (mode !== 'fps') return;
  const hits = raycastVisible(e.clientX, e.clientY);
  if (!hits.length) return;
  const p = hits[0].point;
  camera.position.set(p.x, floorY + 1.6, p.z);
  status(L.teleported);
});

function updateFPS(dt) {
  if (mode !== 'fps' || renderer.xr.isPresenting) return;
  const speed = (keys.has('ShiftLeft') || keys.has('ShiftRight')) ? 8.0 : 3.6;
  const forward = new THREE.Vector3(-Math.sin(yaw), 0, -Math.cos(yaw));
  const right = new THREE.Vector3(Math.cos(yaw), 0, -Math.sin(yaw));
  const move = new THREE.Vector3();
  if (keys.has('KeyW')) move.add(forward);
  if (keys.has('KeyS')) move.sub(forward);
  if (keys.has('KeyD')) move.add(right);
  if (keys.has('KeyA')) move.sub(right);
  if (move.lengthSq() > 0) {
    move.normalize().multiplyScalar(speed * Math.min(dt, 0.1));
    camera.position.add(move);
    camera.position.y = floorY + 1.6;
  }
  camera.rotation.set(pitch, yaw, 0, 'YXZ');
}

// ---------- WebXR ----------
const xrControllers = [];
let snapCooldown = 0;

for (let i = 0; i < 2; i++) {
  const controller = renderer.xr.getController(i);
  controller.userData.index = i;
  controller.addEventListener('selectstart', () => {
    const hits = xrRaycast(controller);
    if (hits.length) {
      rig.position.x = hits[0].point.x;
      rig.position.z = hits[0].point.z;
    } else {
      const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -floorY);
      const p = new THREE.Vector3();
      const ray = new THREE.Ray();
      ray.origin.setFromMatrixPosition(controller.matrixWorld);
      ray.direction.set(0, 0, -1).transformDirection(controller.matrixWorld);
      if (ray.intersectPlane(plane, p)) {
        rig.position.x = p.x;
        rig.position.z = p.z;
      }
    }
    rig.position.y = floorY;
    status(lang === 'en' ? 'VR teleport' : 'VR 瞬移');
  });
  const line = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(0, 0, -1),
    ]),
    new THREE.LineBasicMaterial({ color: 0x22d3ee })
  );
  line.scale.z = 8;
  controller.add(line);
  rig.add(controller);
  xrControllers.push(controller);
}

function xrRaycast(controller) {
  raycaster.ray.origin.setFromMatrixPosition(controller.matrixWorld);
  raycaster.ray.direction.set(0, 0, -1).transformDirection(controller.matrixWorld);
  return filterStoreyHits(raycaster.intersectObjects(raycastTargets(), true));
}

function updateXR(dt) {
  rig.position.y = floorY;
  snapCooldown = Math.max(0, snapCooldown - dt);
  for (const c of xrControllers) {
    const gp = c.gamepad;
    if (!gp) continue;
    const axis = gp.axes.length > 2 ? gp.axes[2] : gp.axes[0];
    if (snapCooldown <= 0 && Math.abs(axis) > 0.75) {
      rig.rotation.y += axis > 0 ? -Math.PI / 6 : Math.PI / 6;
      snapCooldown = 0.35;
    }
  }
}

renderer.xr.addEventListener('sessionstart', () => {
  savedDesktop = {
    pos: camera.position.clone(),
    rot: camera.rotation.clone(),
    mode,
  };
  if (mode === 'orbit') controls.enabled = false;
  rig.position.set(entryPoint.x, floorY, entryPoint.z);
  rig.rotation.set(0, 0, 0);
  camera.position.set(0, 0, 0);
  camera.rotation.set(0, 0, 0);
  mode = 'xr';
  syncModeButtons();
  setBadge(T('badge_vr', { floor: storeyLabel(activeStoreyId) }));
  status(L.vr_status);
});

renderer.xr.addEventListener('sessionend', () => {
  mode = savedDesktop?.mode === 'fps' ? 'fps' : 'orbit';
  rig.position.set(0, 0, 0);
  rig.rotation.set(0, 0, 0);
  if (savedDesktop) {
    camera.position.copy(savedDesktop.pos);
    camera.rotation.copy(savedDesktop.rot);
  }
  if (mode === 'orbit') enterOrbit(); else enterFPS();
  status(L.vr_exit);
});

async function setupVRButton() {
  const slot = $('vr-slot');
  const btn = document.createElement('button');
  btn.className = 'btn';
  btn.textContent = L.checking_vr;
  btn.disabled = true;
  slot.appendChild(btn);
  if (!navigator.xr) {
    btn.textContent = L.no_webxr;
    btn.title = L.no_webxr_title;
    return;
  }
  try {
    const ok = await navigator.xr.isSessionSupported('immersive-vr');
    if (!ok) {
      btn.textContent = L.no_headset;
      btn.title = L.no_headset_title;
      return;
    }
    btn.textContent = L.enter_vr;
    btn.disabled = false;
    btn.onclick = async () => {
      try {
        const session = await navigator.xr.requestSession('immersive-vr', {
          optionalFeatures: ['local-floor', 'bounded-floor'],
        });
        await renderer.xr.setSession(session);
      } catch (err) {
        status(T('enter_vr_failed', { err: err.message }));
      }
    };
  } catch (err) {
    btn.textContent = L.vr_fail;
    btn.title = err.message;
  }
}

// ---------- UI ----------
floorSelect.addEventListener('change', () => setActiveStorey(floorSelect.value, true));
$('btn-bird').addEventListener('click', enterOrbit);
$('btn-fp').addEventListener('click', () => {
  floorSelect.value = activeStoreyId;
  enterFPS();
});
$('btn-entry').addEventListener('click', () => {
  entryPoint.copy(computeEntry(activeStoreyId));
  if (mode === 'fps') {
    camera.position.copy(entryPoint);
    status(L.entrance);
  } else {
    controls.target.copy(entryPoint);
    frameBox(new THREE.Box3().setFromCenterAndSize(entryPoint, new THREE.Vector3(6, 4, 6)), false);
  }
});
$('btn-reset').addEventListener('click', () => {
  if (mode === 'orbit') frameBox(visibleBox(), true);
  else {
    entryPoint.copy(computeEntry(activeStoreyId));
    camera.position.copy(entryPoint);
    status(L.reset_done);
  }
});
$('btn-hint').addEventListener('click', toggleHint);
$('back-link').addEventListener('click', (e) => {
  if (history.length > 1) { e.preventDefault(); history.back(); }
});

addEventListener('resize', () => {
  camera.aspect = innerWidth / innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(innerWidth, innerHeight);
});

// ---------- 主循环 ----------
renderer.setAnimationLoop(() => {
  const dt = clock.getDelta();
  if (!renderer.xr.isPresenting) {
    updateFPS(dt);
    controls.enabled = mode === 'orbit';
    if (controls.enabled) controls.update();
  } else {
    updateXR(dt);
  }
  renderer.render(scene, camera);
});

load().then(setupVRButton).catch((err) => {
  loading.classList.add('error');
  loading.querySelector('.spinner').style.display = 'none';
  loadingText.textContent = err.message;
  status(err.message);
});
