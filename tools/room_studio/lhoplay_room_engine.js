import * as THREE from 'https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.js';
import { OrbitControls } from 'https://cdn.jsdelivr.net/npm/three@0.170.0/examples/jsm/controls/OrbitControls.js';
import { ROOM_RECIPES, LOCKED_CAMERA_ANGLES, LIGHTING_MODES } from './recipes.js';

/**
 * Create a smooth 4-band soft cel-shading gradient map (cozy LHOPLAY look,
 * avoiding harsh black shadows while keeping clean illustrated color steps).
 */
function createSoftToonGradientMap() {
  const data = new Uint8Array([
    138, 138, 138, 255,
    182, 182, 182, 255,
    224, 224, 224, 255,
    255, 255, 255, 255,
  ]);
  const tex = new THREE.DataTexture(data, 4, 1, THREE.RGBAFormat);
  tex.minFilter = THREE.LinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.needsUpdate = true;
  return tex;
}

/**
 * Create a subtle warm tiled floor texture procedurally on an offscreen canvas.
 */
function createCozyTileTexture(baseHex, accentHex) {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 256;
  const ctx = c.getContext('2d');
  ctx.fillStyle = baseHex;
  ctx.fillRect(0, 0, 256, 256);
  ctx.fillStyle = accentHex;
  ctx.fillRect(0, 0, 128, 128);
  ctx.fillRect(128, 128, 128, 128);
  ctx.strokeStyle = 'rgba(72, 50, 36, 0.14)';
  ctx.lineWidth = 4;
  ctx.strokeRect(2, 2, 124, 124);
  ctx.strokeRect(130, 130, 124, 124);
  const tex = new THREE.CanvasTexture(c);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(5, 4);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

/**
 * Create a rounded-edge box geometry (soft beveled corners like 2D LHOPLAY furniture).
 */
function createRoundedBoxGeometry(w, h, d, r = 0.06) {
  const radius = Math.min(r, w * 0.25, h * 0.25, d * 0.25);
  const shape = new THREE.Shape();
  const x = -w / 2;
  const y = -h / 2;
  shape.moveTo(x + radius, y);
  shape.lineTo(x + w - radius, y);
  shape.quadraticCurveTo(x + w, y, x + w, y + radius);
  shape.lineTo(x + w, y + h - radius);
  shape.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
  shape.lineTo(x + radius, y + h);
  shape.quadraticCurveTo(x, y + h, x, y + h - radius);
  shape.lineTo(x, y + radius);
  shape.quadraticCurveTo(x, y, x + radius, y);

  const extrudeSettings = {
    depth: Math.max(0.01, d - radius * 2),
    bevelEnabled: true,
    bevelSegments: 3,
    steps: 1,
    bevelSize: radius,
    bevelThickness: radius,
  };
  const geo = new THREE.ExtrudeGeometry(shape, extrudeSettings);
  geo.center();
  return geo;
}

export class LhoplayRoomStudio {
  constructor(container) {
    this.container = container;
    this.gradientMap = createSoftToonGradientMap();
    this.currentRoomId = 'uni_foodshop';
    this.currentAngle = 'wide';
    this.currentLighting = 'day';
    this.previewFgOnly = false;

    this.scene = new THREE.Scene();
    this.bgGroup = new THREE.Group();
    this.fgGroup = new THREE.Group();
    this.scene.add(this.bgGroup);
    this.scene.add(this.fgGroup);

    this.windowPanes = [];
    this.lampBulbs = [];
    this.lampLights = [];

    this.camera = new THREE.PerspectiveCamera(36, 16 / 9, 0.1, 80);
    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: true,
      preserveDrawingBuffer: true,
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.06;
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.container.appendChild(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.maxPolarAngle = Math.PI * 0.52;
    this.controls.minDistance = 2.0;
    this.controls.maxDistance = 14.0;

    // Soft LHOPLAY lighting rig
    this.hemiLight = new THREE.HemisphereLight('#fff8ec', '#d8bea2', 1.15);
    this.scene.add(this.hemiLight);

    this.keyLight = new THREE.DirectionalLight('#fff1d6', 1.05);
    this.keyLight.castShadow = true;
    this.keyLight.shadow.mapSize.set(2048, 2048);
    this.keyLight.shadow.bias = -0.0008;
    this.keyLight.shadow.radius = 4;
    this.keyLight.shadow.camera.near = 0.5;
    this.keyLight.shadow.camera.far = 25;
    const d = 8;
    this.keyLight.shadow.camera.left = -d;
    this.keyLight.shadow.camera.right = d;
    this.keyLight.shadow.camera.top = d;
    this.keyLight.shadow.camera.bottom = -d;
    this.scene.add(this.keyLight);

    this.fillLight = new THREE.DirectionalLight('#e8f1ff', 0.42);
    this.fillLight.position.set(-5, 3.5, 4);
    this.scene.add(this.fillLight);

    this.handleResize();
    window.addEventListener('resize', () => this.handleResize());
    this.loadRoom(this.currentRoomId);
    this._animate();
  }

  handleResize() {
    const w = Math.max(320, this.container.clientWidth || 1280);
    const h = Math.max(180, this.container.clientHeight || 720);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
  }

  _makeToonMat(colorHex, opts = {}) {
    return new THREE.MeshToonMaterial({
      color: new THREE.Color(colorHex),
      gradientMap: this.gradientMap,
      ...opts,
    });
  }

  _addMeshWithOutline(geo, mat, parent, outlineColor, outlineScale = 1.022, castShadow = true, receiveShadow = true, enableOutline = true) {
    const mesh = new THREE.Mesh(geo, mat);
    mesh.castShadow = castShadow;
    mesh.receiveShadow = receiveShadow;
    parent.add(mesh);

    if (enableOutline) {
      const outlineMat = new THREE.MeshBasicMaterial({
        color: new THREE.Color(outlineColor),
        side: THREE.BackSide,
      });
      const outlineMesh = new THREE.Mesh(geo, outlineMat);
      outlineMesh.scale.setScalar(outlineScale);
      mesh.add(outlineMesh);
    }
    return mesh;
  }

  _clearGroup(group) {
    while (group.children.length) {
      const child = group.children[0];
      group.remove(child);
    }
  }

  loadRoom(roomId) {
    const recipe = ROOM_RECIPES[roomId];
    if (!recipe) throw new Error(`Unknown roomId: ${roomId}`);
    this.currentRoomId = roomId;
    this._clearGroup(this.bgGroup);
    this._clearGroup(this.fgGroup);
    this.windowPanes = [];
    this.lampBulbs = [];
    this.lampLights = [];

    const outline = recipe.outlineColor || '#3e2b22';
    for (const item of recipe.items) {
      const targetGroup = item.fg ? this.fgGroup : this.bgGroup;
      this._buildItem(item, targetGroup, outline);
    }

    this.setLighting(this.currentLighting);
    this.setCameraAngle(this.currentAngle);
  }

  _buildItem(item, parent, outline) {
    const g = new THREE.Group();
    if (item.pos) g.position.set(...item.pos);
    if (item.rotY) g.rotation.y = item.rotY;
    parent.add(g);

    if (item.type === 'floor') {
      const tex = createCozyTileTexture(item.color, item.tileColor || item.color);
      const geo = new THREE.BoxGeometry(...item.size);
      const mat = new THREE.MeshToonMaterial({ map: tex, gradientMap: this.gradientMap });
      this._addMeshWithOutline(geo, mat, g, outline, 1.0, false, true, false);
    } else if (item.type === 'wall' || item.type === 'wainscot') {
      const geo = new THREE.BoxGeometry(...item.size);
      const mat = this._makeToonMat(item.color);
      this._addMeshWithOutline(geo, mat, g, outline, 1.0, false, true, false);
    } else if (item.type === 'roundedBox') {
      const [w, h, d] = item.size;
      const geo = createRoundedBoxGeometry(w, h, d, item.radius || 0.06);
      const mat = this._makeToonMat(item.color);
      this._addMeshWithOutline(geo, mat, g, outline, 1.018, true, true, item.outline !== false);
    } else if (item.type === 'window') {
      const [w, h, d] = item.size;
      const paneMat = new THREE.MeshBasicMaterial({ color: '#dff2ff' });
      const pane = new THREE.Mesh(new THREE.BoxGeometry(w - 0.16, h - 0.16, d * 0.4), paneMat);
      g.add(pane);
      this.windowPanes.push(paneMat);
      const frameMat = this._makeToonMat(item.frameColor || '#9b6f4a');
      const bars = [
        [[w, 0.12, d], [0, h / 2, 0]],
        [[w, 0.12, d], [0, -h / 2, 0]],
        [[0.12, h, d], [-w / 2, 0, 0]],
        [[0.12, h, d], [w / 2, 0, 0]],
        [[0.07, h, d * 0.8], [0, 0, 0]],
        [[w, 0.07, d * 0.8], [0, 0, 0]],
      ];
      for (const [sz, p] of bars) {
        const m = this._addMeshWithOutline(new THREE.BoxGeometry(...sz), frameMat, g, outline, 1.02, false, false, true);
        m.position.set(...p);
      }
    } else if (item.type === 'awning') {
      const stripes = 6;
      const sw = item.width / stripes;
      for (let i = 0; i < stripes; i++) {
        const col = i % 2 === 0 ? item.colorA : item.colorB;
        const geo = createRoundedBoxGeometry(sw * 0.98, 0.12, 0.92, 0.03);
        const m = this._addMeshWithOutline(geo, this._makeToonMat(col), g, outline, 1.02, true, false, true);
        m.position.set(-item.width / 2 + sw * (i + 0.5), 0, 0.35);
        m.rotation.x = 0.38;
      }
    } else if (item.type === 'menuStripes') {
      const colors = item.colors || ['#f29e8e', '#f7c97e'];
      const sw = item.width / colors.length;
      colors.forEach((col, i) => {
        const m = new THREE.Mesh(
          createRoundedBoxGeometry(sw * 0.84, 0.56, 0.03, 0.03),
          this._makeToonMat(col),
        );
        m.position.set(-item.width / 2 + sw * (i + 0.5), 0, 0);
        g.add(m);
      });
    } else if (item.type === 'jar') {
      const body = this._addMeshWithOutline(new THREE.CylinderGeometry(0.14, 0.15, 0.34, 18), this._makeToonMat(item.color), g, outline, 1.05);
      body.position.y = 0;
      const cap = this._addMeshWithOutline(new THREE.CylinderGeometry(0.11, 0.11, 0.07, 16), this._makeToonMat(item.capColor || '#fff6ea'), g, outline, 1.05);
      cap.position.y = 0.2;
    } else if (item.type === 'pendantLamp') {
      const cord = new THREE.Mesh(new THREE.CylinderGeometry(0.015, 0.015, 1.2, 8), this._makeToonMat('#3e2b22'));
      cord.position.y = 0.6;
      g.add(cord);
      const shade = this._addMeshWithOutline(new THREE.ConeGeometry(0.32, 0.26, 20), this._makeToonMat(item.color), g, outline, 1.04, false, false, true);
      shade.position.y = 0;
      const bulbMat = new THREE.MeshBasicMaterial({ color: '#fff5cc' });
      const bulb = new THREE.Mesh(new THREE.SphereGeometry(0.1, 14, 12), bulbMat);
      bulb.position.y = -0.1;
      g.add(bulb);
      this.lampBulbs.push(bulbMat);
      const pt = new THREE.PointLight('#ffd89b', 0.4, 7.5);
      pt.position.set(0, -0.25, 0);
      g.add(pt);
      this.lampLights.push(pt);
    } else if (item.type === 'plant') {
      const pot = this._addMeshWithOutline(new THREE.CylinderGeometry(0.26, 0.2, 0.44, 16), this._makeToonMat(item.potColor), g, outline, 1.04);
      pot.position.y = 0.22;
      for (let i = 0; i < 5; i++) {
        const leaf = this._addMeshWithOutline(new THREE.SphereGeometry(0.22, 14, 12), this._makeToonMat(item.leafColor), g, outline, 1.04);
        const ang = (i / 5) * Math.PI * 2;
        leaf.position.set(Math.cos(ang) * 0.14, 0.56 + (i % 2) * 0.16, Math.sin(ang) * 0.14);
        leaf.scale.set(0.95, 1.25, 0.95);
      }
    } else if (item.type === 'blender') {
      const base = this._addMeshWithOutline(new THREE.CylinderGeometry(0.17, 0.2, 0.24, 18), this._makeToonMat(item.baseColor), g, outline, 1.05);
      base.position.y = 0.12;
      const jug = this._addMeshWithOutline(new THREE.CylinderGeometry(0.16, 0.12, 0.42, 18), this._makeToonMat(item.drinkColor), g, outline, 1.05);
      jug.position.y = 0.44;
      const lid = this._addMeshWithOutline(new THREE.CylinderGeometry(0.17, 0.17, 0.06, 18), this._makeToonMat('#4c3a32'), g, outline, 1.05);
      lid.position.y = 0.67;
    } else if (item.type === 'cup') {
      const cup = this._addMeshWithOutline(new THREE.CylinderGeometry(0.1, 0.075, 0.26, 16), this._makeToonMat(item.drinkColor), g, outline, 1.06);
      cup.position.y = 0.13;
      const dome = this._addMeshWithOutline(new THREE.SphereGeometry(0.1, 14, 10, 0, Math.PI * 2, 0, Math.PI / 2), this._makeToonMat('#fffaf2'), g, outline, 1.05);
      dome.position.y = 0.25;
      const straw = this._addMeshWithOutline(new THREE.CylinderGeometry(0.014, 0.014, 0.24, 8), this._makeToonMat(item.strawColor), g, outline, 1.08);
      straw.position.set(0.02, 0.36, 0);
      straw.rotation.z = -0.18;
    } else if (item.type === 'serviceBell') {
      const base = this._addMeshWithOutline(new THREE.CylinderGeometry(0.12, 0.13, 0.04, 16), this._makeToonMat('#4c3a32'), g, outline, 1.06);
      base.position.y = 0.02;
      const dome = this._addMeshWithOutline(new THREE.SphereGeometry(0.1, 16, 10, 0, Math.PI * 2, 0, Math.PI / 2), this._makeToonMat(item.color), g, outline, 1.06);
      dome.position.y = 0.04;
    } else if (item.type === 'laptop') {
      const base = this._addMeshWithOutline(createRoundedBoxGeometry(0.68, 0.04, 0.46, 0.015), this._makeToonMat(item.bodyColor), g, outline, 1.03);
      base.position.y = 0.02;
      const lid = this._addMeshWithOutline(createRoundedBoxGeometry(0.68, 0.44, 0.03, 0.015), this._makeToonMat(item.bodyColor), g, outline, 1.03);
      lid.position.set(0, 0.24, -0.22);
      lid.rotation.x = -0.18;
      const screen = new THREE.Mesh(new THREE.PlaneGeometry(0.6, 0.36), new THREE.MeshBasicMaterial({ color: item.screenColor }));
      screen.position.set(0, 0.24, -0.198);
      screen.rotation.x = -0.18;
      g.add(screen);
    } else if (item.type === 'deskLamp') {
      const base = this._addMeshWithOutline(new THREE.CylinderGeometry(0.14, 0.16, 0.05, 16), this._makeToonMat('#4f3f39'), g, outline, 1.05);
      base.position.y = 0.025;
      const stem = this._addMeshWithOutline(new THREE.CylinderGeometry(0.022, 0.022, 0.56, 10), this._makeToonMat('#4f3f39'), g, outline, 1.06);
      stem.position.set(0, 0.3, -0.04);
      stem.rotation.x = 0.16;
      const shade = this._addMeshWithOutline(new THREE.ConeGeometry(0.22, 0.22, 18), this._makeToonMat(item.shadeColor), g, outline, 1.05);
      shade.position.set(0, 0.56, 0.05);
      shade.rotation.z = 0.32;
      const pt = new THREE.PointLight('#ffd79a', 0.6, 5.5);
      pt.position.set(-0.08, 0.46, 0.12);
      g.add(pt);
      this.lampLights.push(pt);
    } else if (item.type === 'bookRow') {
      const colors = ['#e58c7a', '#8ea8c3', '#f2c57c', '#8eb897', '#c79ecf', '#e3a587'];
      const count = 8;
      const bw = item.width / count;
      for (let i = 0; i < count; i++) {
        const bh = 0.34 + (i % 3) * 0.06;
        const m = this._addMeshWithOutline(
          createRoundedBoxGeometry(bw * 0.86, bh, 0.26, 0.02),
          this._makeToonMat(colors[i % colors.length]),
          g,
          outline,
          1.03,
        );
        m.position.set(-item.width / 2 + bw * (i + 0.5), bh / 2 - 0.18, 0);
      }
    }
  }

  setCameraAngle(angleId) {
    const recipe = ROOM_RECIPES[this.currentRoomId];
    const camSpec = recipe.cameras[angleId];
    if (!camSpec) throw new Error(`Unknown camera angle: ${angleId}`);
    this.currentAngle = angleId;
    this.camera.fov = camSpec.fov || 36;
    this.camera.position.set(...camSpec.pos);
    this.controls.target.set(...camSpec.target);
    this.camera.lookAt(...camSpec.target);
    this.camera.updateProjectionMatrix();
    this.camera.updateMatrixWorld(true);
    this.controls.update();
  }

  setLighting(mode) {
    const recipe = ROOM_RECIPES[this.currentRoomId];
    const lig = recipe.lighting[mode];
    if (!lig) throw new Error(`Unknown lighting mode: ${mode}`);
    this.currentLighting = mode;

    this.scene.background = this.previewFgOnly ? null : new THREE.Color(lig.bgColor);
    this.hemiLight.color.set(lig.hemiSky);
    this.hemiLight.groundColor.set(lig.hemiGround);
    this.hemiLight.intensity = lig.hemiIntensity;
    this.keyLight.color.set(lig.keyColor);
    this.keyLight.intensity = lig.keyIntensity;
    this.keyLight.position.set(...lig.keyPos);
    this.fillLight.color.set(lig.fillColor);
    this.fillLight.intensity = lig.fillIntensity;

    for (const wp of this.windowPanes) wp.color.set(lig.windowColor);
    for (const pt of this.lampLights) pt.intensity = lig.lampGlow;
  }

  setPreviewFgOnly(flag) {
    this.previewFgOnly = Boolean(flag);
    this.bgGroup.visible = !this.previewFgOnly;
    const lig = ROOM_RECIPES[this.currentRoomId].lighting[this.currentLighting];
    this.scene.background = this.previewFgOnly ? null : new THREE.Color(lig.bgColor);
  }

  /**
   * Render an exact 1920x1080 PNG pair (`full` + `fg_mask`) using the EXACT same camera matrix.
   */
  exportAngleDataUrls(angleId = this.currentAngle, width = 1920, height = 1080) {
    this.setCameraAngle(angleId);
    const prevW = this.renderer.domElement.width;
    const prevH = this.renderer.domElement.height;
    const prevPr = this.renderer.getPixelRatio();
    const prevBgVis = this.bgGroup.visible;
    const prevBgCol = this.scene.background;

    this.renderer.setPixelRatio(1);
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.camera.updateMatrixWorld(true);

    // 1) Full room PNG
    const lig = ROOM_RECIPES[this.currentRoomId].lighting[this.currentLighting];
    this.bgGroup.visible = true;
    this.fgGroup.visible = true;
    this.scene.background = new THREE.Color(lig.bgColor);
    this.renderer.setClearColor(0x000000, 1);
    this.renderer.render(this.scene, this.camera);
    const fullPng = this.renderer.domElement.toDataURL('image/png');

    // 2) Paired _fg_mask.png (transparent background, ONLY foreground occluders, exact same camera matrix)
    this.bgGroup.visible = false;
    this.fgGroup.visible = true;
    this.scene.background = null;
    this.renderer.setClearColor(0x000000, 0);
    this.renderer.clear(true, true, true);
    this.renderer.render(this.scene, this.camera);
    const fgMaskPng = this.renderer.domElement.toDataURL('image/png');

    // Restore interactive viewport
    this.bgGroup.visible = prevBgVis;
    this.scene.background = prevBgCol;
    this.renderer.setPixelRatio(prevPr);
    this.renderer.setSize(prevW / prevPr, prevH / prevPr, false);
    this.handleResize();

    return {
      roomId: this.currentRoomId,
      angleId,
      lighting: this.currentLighting,
      width,
      height,
      fullFilename: `${this.currentRoomId}_${angleId}.png`,
      fgMaskFilename: `${this.currentRoomId}_${angleId}_fg_mask.png`,
      fullPng,
      fgMaskPng,
    };
  }

  _animate() {
    requestAnimationFrame(() => this._animate());
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }
}

export { ROOM_RECIPES, LOCKED_CAMERA_ANGLES, LIGHTING_MODES };
