/**
 * LHOPLAY Soft 2.5D Room Recipes (JSON-style declarative presets).
 * Each room defines:
 *   - palette: warm cozy LHOPLAY tones (cream walls, soft wood, muted ink outline)
 *   - cameras: 4 locked 16:9 camera matrices (`wide`, `ots_left`, `ots_right`, `45deg`)
 *   - lighting: 3 soft mood rigs (`day`, `warm_evening`, `night`)
 *   - builder: declarative furniture & foreground occluder (`fg: true`) layout
 */
export const ROOM_RECIPES = {
  uni_foodshop: {
    id: 'uni_foodshop',
    label: 'ร้านน้ำปั่นเจ๊นุช (uni_foodshop)',
    description: 'ร้านน้ำปั่นและอาหารตามสั่งหน้ามหาลัย โทนอบอุ่นละมุนสไตล์ LHOPLAY พร้อมเคาน์เตอร์หน้าและเครื่องปั่นเป็นเลเยอร์ _fg_mask',
    outlineColor: '#3e2b22',
    cameras: {
      wide: { pos: [0.0, 2.15, 6.1], target: [0.0, 1.45, 0.0], fov: 36 },
      ots_left: { pos: [-2.45, 2.0, 4.9], target: [0.65, 1.45, -0.35], fov: 34 },
      ots_right: { pos: [2.45, 2.0, 4.9], target: [-0.65, 1.45, -0.35], fov: 34 },
      '45deg': { pos: [3.65, 2.65, 5.2], target: [-0.15, 1.3, -0.2], fov: 35 },
    },
    lighting: {
      day: {
        bgColor: '#f6ead8',
        hemiSky: '#fff8ec',
        hemiGround: '#d8bea2',
        hemiIntensity: 1.18,
        keyColor: '#fff1d6',
        keyIntensity: 1.05,
        keyPos: [4.5, 7.0, 5.0],
        fillColor: '#e8f1ff',
        fillIntensity: 0.42,
        lampGlow: 0.25,
        windowColor: '#dff2ff',
      },
      warm_evening: {
        bgColor: '#e7c6a1',
        hemiSky: '#ffd9ad',
        hemiGround: '#9c7155',
        hemiIntensity: 1.02,
        keyColor: '#ffb770',
        keyIntensity: 1.18,
        keyPos: [-5.0, 5.2, 4.2],
        fillColor: '#ffd4b8',
        fillIntensity: 0.38,
        lampGlow: 0.85,
        windowColor: '#ffbe82',
      },
      night: {
        bgColor: '#2c3044',
        hemiSky: '#6b7aa1',
        hemiGround: '#3d3033',
        hemiIntensity: 0.72,
        keyColor: '#ffd59e',
        keyIntensity: 0.92,
        keyPos: [0.5, 4.8, 2.4],
        fillColor: '#7b92c7',
        fillIntensity: 0.46,
        lampGlow: 1.35,
        windowColor: '#233154',
      },
    },
    items: [
      // Architecture (Background Layer)
      { type: 'floor', pos: [0, 0, 0], size: [10.5, 0.14, 8.2], color: '#e9d8c0', tileColor: '#dfc9ac' },
      { type: 'wall', pos: [0, 2.6, -2.8], size: [10.5, 5.2, 0.22], color: '#f8efe1' },
      { type: 'wainscot', pos: [0, 0.95, -2.67], size: [10.4, 1.9, 0.08], color: '#d7b18a' },
      { type: 'wall', pos: [-5.1, 2.6, 0.8], size: [0.22, 5.2, 7.6], color: '#f2e5d3' },
      { type: 'wall', pos: [5.1, 2.6, 0.8], size: [0.22, 5.2, 7.6], color: '#efe1ce' },

      // Sunny side window with soft striped awning (Background Layer)
      { type: 'window', pos: [-4.95, 2.45, -0.3], rotY: Math.PI / 2, size: [2.4, 1.9, 0.14], frameColor: '#9b6f4a' },
      { type: 'awning', pos: [-4.35, 3.45, -0.3], rotY: Math.PI / 2, width: 2.6, colorA: '#e57b65', colorB: '#fff6ea' },

      // Back wall wooden menu board & shelves (Background Layer)
      { type: 'roundedBox', pos: [0.0, 3.05, -2.62], size: [3.6, 1.15, 0.12], radius: 0.08, color: '#6b4c3b' },
      { type: 'roundedBox', pos: [0.0, 3.05, -2.55], size: [3.35, 0.92, 0.05], radius: 0.05, color: '#fdf5e6', outline: false },
      { type: 'menuStripes', pos: [0.0, 3.05, -2.51], width: 3.1, colors: ['#f29e8e', '#f7c97e', '#9fd3a6', '#f2a9c4'] },

      // Back shelf + syrup/fruit jars
      { type: 'roundedBox', pos: [-2.45, 2.15, -2.42], size: [2.1, 0.12, 0.45], radius: 0.04, color: '#b9895e' },
      { type: 'roundedBox', pos: [2.45, 2.15, -2.42], size: [2.1, 0.12, 0.45], radius: 0.04, color: '#b9895e' },
      { type: 'jar', pos: [-3.05, 2.46, -2.4], color: '#f28482', capColor: '#fff6ea' },
      { type: 'jar', pos: [-2.45, 2.46, -2.4], color: '#f6bd60', capColor: '#fff6ea' },
      { type: 'jar', pos: [-1.85, 2.46, -2.4], color: '#84a59d', capColor: '#fff6ea' },
      { type: 'jar', pos: [1.95, 2.46, -2.4], color: '#f5cac3', capColor: '#fff6ea' },
      { type: 'jar', pos: [2.55, 2.46, -2.4], color: '#f2cc8f', capColor: '#fff6ea' },
      { type: 'jar', pos: [3.05, 2.46, -2.4], color: '#b5838d', capColor: '#fff6ea' },

      // Hanging cozy pendant lamps (Background Layer)
      { type: 'pendantLamp', pos: [-1.8, 3.85, -0.4], color: '#f4c27a' },
      { type: 'pendantLamp', pos: [0.0, 3.85, -0.4], color: '#f4c27a' },
      { type: 'pendantLamp', pos: [1.8, 3.85, -0.4], color: '#f4c27a' },

      // Potted plant corner accent
      { type: 'plant', pos: [4.1, 0.07, -2.0], potColor: '#c97b5d', leafColor: '#7ca982' },

      // FOREGROUND OCCLUDER LAYER (_fg_mask.png): Front smoothie counter & tabletop props
      { type: 'roundedBox', pos: [0.0, 0.54, 1.85], size: [5.4, 1.04, 0.92], radius: 0.09, color: '#c99362', fg: true },
      { type: 'roundedBox', pos: [0.0, 1.09, 1.85], size: [5.62, 0.14, 1.08], radius: 0.06, color: '#f5e6d0', fg: true },
      // Front counter decorative pastel panels
      { type: 'roundedBox', pos: [-1.65, 0.54, 2.31], size: [1.45, 0.72, 0.04], radius: 0.04, color: '#dfb184', fg: true },
      { type: 'roundedBox', pos: [0.0, 0.54, 2.31], size: [1.45, 0.72, 0.04], radius: 0.04, color: '#dfb184', fg: true },
      { type: 'roundedBox', pos: [1.65, 0.54, 2.31], size: [1.45, 0.72, 0.04], radius: 0.04, color: '#dfb184', fg: true },

      // Smoothie Blender on front counter (FG)
      { type: 'blender', pos: [-1.55, 1.16, 1.78], baseColor: '#e87a64', drinkColor: '#f7a8b8', fg: true },
      { type: 'blender', pos: [-0.95, 1.16, 1.82], baseColor: '#7eb29c', drinkColor: '#f9d479', fg: true },

      // Takeaway cups stack & straw holder & service bell (FG)
      { type: 'cup', pos: [1.25, 1.16, 1.84], drinkColor: '#f59ab0', strawColor: '#e55959', fg: true },
      { type: 'cup', pos: [1.58, 1.16, 1.78], drinkColor: '#ffd166', strawColor: '#529b7a', fg: true },
      { type: 'roundedBox', pos: [2.05, 1.32, 1.78], size: [0.34, 0.32, 0.24], radius: 0.04, color: '#fff8ec', fg: true },
      { type: 'serviceBell', pos: [0.42, 1.16, 1.98], color: '#f2c166', fg: true },
    ],
  },

  uni_dorm: {
    id: 'uni_dorm',
    label: 'ห้องหอพักปอนด์ (uni_dorm)',
    description: 'ห้องหอพักนักศึกษามหาลัย โทนละมุนแบบ LHOPLAY พร้อมโต๊ะอ่านหนังสือ โน้ตบุ๊ก และโคมไฟเป็นเลเยอร์ _fg_mask',
    outlineColor: '#3a2c28',
    cameras: {
      wide: { pos: [0.0, 2.1, 6.0], target: [0.0, 1.4, 0.0], fov: 36 },
      ots_left: { pos: [-2.35, 1.95, 4.8], target: [0.6, 1.4, -0.3], fov: 34 },
      ots_right: { pos: [2.35, 1.95, 4.8], target: [-0.6, 1.4, -0.3], fov: 34 },
      '45deg': { pos: [3.5, 2.6, 5.1], target: [-0.1, 1.25, -0.2], fov: 35 },
    },
    lighting: {
      day: {
        bgColor: '#f4ede2',
        hemiSky: '#fffaf0',
        hemiGround: '#d4c3b0',
        hemiIntensity: 1.15,
        keyColor: '#fff2db',
        keyIntensity: 1.0,
        keyPos: [-4.2, 6.5, 4.6],
        fillColor: '#e4efff',
        fillIntensity: 0.45,
        lampGlow: 0.2,
        windowColor: '#d9eeff',
      },
      warm_evening: {
        bgColor: '#e2c09d',
        hemiSky: '#ffd3a3',
        hemiGround: '#8f6954',
        hemiIntensity: 0.98,
        keyColor: '#ffae63',
        keyIntensity: 1.15,
        keyPos: [-4.8, 4.8, 4.0],
        fillColor: '#ffd2b5',
        fillIntensity: 0.36,
        lampGlow: 0.95,
        windowColor: '#ffb578',
      },
      night: {
        bgColor: '#23283d',
        hemiSky: '#586994',
        hemiGround: '#322933',
        hemiIntensity: 0.65,
        keyColor: '#ffd08f',
        keyIntensity: 0.88,
        keyPos: [1.4, 3.6, 2.2],
        fillColor: '#6f87bd',
        fillIntensity: 0.42,
        lampGlow: 1.5,
        windowColor: '#1b2646',
      },
    },
    items: [
      // Architecture (Background Layer)
      { type: 'floor', pos: [0, 0, 0], size: [10.0, 0.14, 8.0], color: '#dfc6a8', tileColor: '#d4b896' },
      { type: 'wall', pos: [0, 2.6, -2.8], size: [10.0, 5.2, 0.22], color: '#f6efe4' },
      { type: 'wall', pos: [-4.9, 2.6, 0.8], size: [0.22, 5.2, 7.6], color: '#efe5d6' },
      { type: 'wall', pos: [4.9, 2.6, 0.8], size: [0.22, 5.2, 7.6], color: '#ece1d1' },

      // Window with soft curtains
      { type: 'window', pos: [0.0, 2.55, -2.66], rotY: 0, size: [2.6, 1.95, 0.14], frameColor: '#a67b56' },
      { type: 'roundedBox', pos: [-1.45, 2.45, -2.54], size: [0.55, 2.3, 0.12], radius: 0.08, color: '#efe2ce' },
      { type: 'roundedBox', pos: [1.45, 2.45, -2.54], size: [0.55, 2.3, 0.12], radius: 0.08, color: '#efe2ce' },

      // Cozy Bed on left back
      { type: 'roundedBox', pos: [-3.1, 0.42, -1.55], size: [2.5, 0.56, 1.55], radius: 0.1, color: '#b5845c' },
      { type: 'roundedBox', pos: [-3.1, 0.78, -1.55], size: [2.36, 0.26, 1.42], radius: 0.1, color: '#fffaf2' },
      { type: 'roundedBox', pos: [-2.65, 0.84, -1.55], size: [1.45, 0.24, 1.44], radius: 0.1, color: '#8ea8c3' },
      { type: 'roundedBox', pos: [-3.95, 0.96, -1.55], size: [0.52, 0.18, 0.92], radius: 0.08, color: '#f6d6c2' },

      // Bookshelf on right back
      { type: 'roundedBox', pos: [3.2, 1.45, -2.35], size: [1.65, 2.75, 0.52], radius: 0.06, color: '#a87954' },
      { type: 'bookRow', pos: [3.2, 2.15, -2.28], width: 1.35 },
      { type: 'bookRow', pos: [3.2, 1.45, -2.28], width: 1.35 },
      { type: 'bookRow', pos: [3.2, 0.75, -2.28], width: 1.35 },

      // Wall corkboard
      { type: 'roundedBox', pos: [-3.0, 2.45, -2.65], size: [1.45, 0.95, 0.06], radius: 0.05, color: '#d4a373' },

      // FOREGROUND OCCLUDER LAYER (_fg_mask.png): Study desk, laptop, desk lamp, notebooks, mug
      { type: 'roundedBox', pos: [0.0, 0.96, 1.85], size: [4.8, 0.14, 1.05], radius: 0.05, color: '#c48f60', fg: true },
      { type: 'roundedBox', pos: [-2.15, 0.48, 1.85], size: [0.16, 0.96, 0.88], radius: 0.04, color: '#a5744c', fg: true },
      { type: 'roundedBox', pos: [2.15, 0.48, 1.85], size: [0.16, 0.96, 0.88], radius: 0.04, color: '#a5744c', fg: true },
      { type: 'laptop', pos: [-0.25, 1.03, 1.82], bodyColor: '#d9dfe8', screenColor: '#90c2e7', fg: true },
      { type: 'deskLamp', pos: [1.55, 1.03, 1.72], shadeColor: '#f4c27a', fg: true },
      { type: 'cup', pos: [-1.45, 1.03, 1.92], drinkColor: '#8d5b4c', strawColor: '#f6d6c2', fg: true },
      { type: 'roundedBox', pos: [0.85, 1.09, 1.86], size: [0.52, 0.12, 0.38], radius: 0.03, color: '#f2b880', fg: true },
    ],
  },
};

export const LOCKED_CAMERA_ANGLES = ['wide', 'ots_left', 'ots_right', '45deg'];
export const LIGHTING_MODES = ['day', 'warm_evening', 'night'];
