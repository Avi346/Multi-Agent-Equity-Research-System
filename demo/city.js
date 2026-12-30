// the paper behind the page: a pile for each company, a block for each filing, a line for each page
const PAGE = 0.0085;
const SHEET = { wide: 2.1, deep: 2.97 };
// how far the blocks of an open pile stand apart
const GAP = 0.13;
const LINES = 64;
const LENS = 32;
const DATA_LIFT = 0.95;

const city = { isOn: false, isMoving: false, last: 0, piles: [], blocks: new Map(), sheets: [], colors: {}, kind: null,
               used: new Map(), places: {}, readers: { now: { spread: 0 }, goal: { spread: 0 } } };
// names that are too long for the front of a pile
const PILE_NAMES = {
  "UltraTech Cement": "UltraTech", "JK Lakshmi Cement": "JK Lakshmi", "Nuvoco Vistas": "Nuvoco", "Mahindra & Mahindra": "Mahindra",
  "Tata Motors Passenger Vehicles": "Tata Motors PV", "Jupiter Life Line Hospitals": "Jupiter", "Max Healthcare": "Max",
  "Fortis Healthcare": "Fortis", "Rainbow Children's Medicare": "Rainbow", "Global Health (Medanta)": "Medanta",
};

// a number between -0.5 and 0.5 that is always the same for the same block, so the piles never change
function scatter(i) {
  const n = Math.sin(i * 127.1 + 3) * 43758.5453;
  return n - Math.floor(n) - 0.5;
}

function isTall() {
  return window.innerWidth < window.innerHeight;
}

/* building the piles */

function edgePicture() {
  const canvas = document.createElement("canvas");
  canvas.width = 128;
  canvas.height = LINES * 8;
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#ffffff";
  pen.fillRect(0, 0, canvas.width, canvas.height);
  for (let i = 0; i < LINES; i++) {
    pen.fillStyle = `rgb(0 0 0 / ${0.26 + 0.4 * scatter(i)})`;
    pen.fillRect(0, i * 8, canvas.width, 2);
  }
  const picture = new THREE.CanvasTexture(canvas);
  picture.wrapT = THREE.RepeatWrapping;
  picture.anisotropy = 8;
  return picture;
}

// a page with a heading, some text and a table, too small to read
function printedPicture() {
  const canvas = document.createElement("canvas");
  canvas.width = 512;
  canvas.height = 724;
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#ffffff";
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.fillStyle = "rgb(0 0 0 / 0.55)";
  pen.fillRect(56, 60, 230, 20);
  pen.fillStyle = "rgb(0 0 0 / 0.26)";
  for (let i = 0; i < 9; i++) pen.fillRect(56, 118 + i * 20, 372 + 56 * scatter(i), 7);
  for (let i = 0; i < 13; i++) {
    pen.fillRect(56, 338 + i * 25, 150 + 80 * scatter(i + 20), 8);
    for (let k = 0; k < 3; k++) pen.fillRect(290 + k * 62, 338 + i * 25, 40, 8);
  }
  const picture = new THREE.CanvasTexture(canvas);
  picture.anisotropy = 8;
  return picture;
}

// each side shows one line for each page; the top and bottom are plain
function drawLines(shape, pages) {
  const spots = shape.attributes.uv;
  for (let i = 0; i < spots.count; i++) {
    const isFlat = i >= 8 && i < 16;
    if (isFlat) spots.setXY(i, 0.5, 5 / (LINES * 8));
    else spots.setY(i, spots.getY(i) * pages / LINES);
  }
}

function addBlock(pile, file, number) {
  const thick = file.pages * PAGE;
  const shape = new THREE.BoxGeometry(SHEET.wide, thick, SHEET.deep);
  drawLines(shape, file.pages);
  const mesh = new THREE.Mesh(shape, new THREE.MeshLambertMaterial({ map: city.edges }));
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  const seed = pile.number * 20 + number;
  mesh.position.set(scatter(seed) * 0.16, 0, scatter(seed + 0.5) * 0.16);
  mesh.rotation.y = scatter(seed + 0.25) * 0.14;
  const block = { pile, file, number, mesh, thick, base: pile.height, wait: 0, now: { drop: 0, r: 1, g: 1, b: 1 }, goal: {} };
  if (!isStill()) {
    block.now.drop = 16;
    block.wait = 0.15 + pile.number * 0.035 + number * 0.06;
  }
  block.goal = { ...block.now, drop: 0 };
  pile.height += thick;
  pile.group.add(mesh);
  pile.blocks.push(block);
  city.blocks.set(file.url, block);
}

// the top block of a pile shows its first page
function addCover(block) {
  const cover = new THREE.Mesh(new THREE.PlaneGeometry(SHEET.wide, SHEET.deep), new THREE.MeshLambertMaterial({ map: city.printed }));
  cover.material.color = block.mesh.material.color;
  cover.receiveShadow = true;
  cover.rotation.x = -Math.PI / 2;
  cover.position.y = block.thick / 2 + 0.004;
  block.mesh.add(cover);
}

// one word on each line, as large as the paper allows; white, so that a colour can be laid over it
function namePicture(name, wide, high) {
  const canvas = document.createElement("canvas");
  canvas.width = 720;
  canvas.height = Math.round(canvas.width * high / wide);
  const pen = canvas.getContext("2d");
  let words = name.split(" ");
  if (PILE_NAMES[name]) words = PILE_NAMES[name].split(" ");
  const setSize = (size) => {
    pen.font = `700 ${size}px "Anek Latin"`;
    pen.fontStretch = "expanded";
    pen.letterSpacing = `${-0.045 * size}px`;
  };
  setSize(100);
  let size = Math.min(250, (canvas.height - 70) / words.length / 0.9);
  for (const word of words) size = Math.min(size, 100 * 620 / pen.measureText(word).width);
  setSize(size);
  pen.fillStyle = "#ffffff";
  words.forEach((word, i) => pen.fillText(word, 46, 40 + size * (0.78 + i * 0.9)));
  const picture = new THREE.CanvasTexture(canvas);
  picture.anisotropy = 8;
  return picture;
}

// the name stands on the lowest filing, the annual report, because it is the thickest
function addNames() {
  if (!city.isOn) return;
  for (const pile of city.piles) {
    const block = pile.blocks[0];
    const picture = namePicture(pile.company.name, SHEET.wide, block.thick);
    const front = new THREE.Mesh(new THREE.PlaneGeometry(SHEET.wide, block.thick), new THREE.MeshBasicMaterial({ map: picture, transparent: true }));
    front.position.z = SHEET.deep / 2 + 0.006;
    block.mesh.add(front);
    block.front = front;
  }
  paint();
}

function showNames(isOn) {
  for (const pile of city.piles) {
    if (pile.blocks[0].front) pile.blocks[0].front.visible = isOn;
  }
}

function addPiles() {
  DEMO.library.shelves.forEach((shelf, sector) => {
    shelf.companies.forEach((company, place) => {
      const pile = { company, sector, place, number: city.piles.length, blocks: [], height: 0, group: new THREE.Group(),
                     now: { sink: 0, open: 0, x: 0, z: 0 }, goal: { sink: 0, open: 0, x: 0, z: 0 } };
      company.files.forEach((file, i) => addBlock(pile, file, i));
      addCover(pile.blocks[pile.blocks.length - 1]);
      city.piles.push(pile);
      city.scene.add(pile.group);
    });
  });
}

/* where the piles stand; every part of the page has its own arrangement */

// seen from above: sectors side by side, one behind the other, or in columns; each with a place on the floor for its name
const GRIDS = [
  { place: (pile) => ({ x: (pile.sector - 1) * 15.4 + (pile.place % 3 - 1) * 4.6, z: (Math.floor(pile.place / 3) - 0.5) * 7.6 }),
    name: (sector) => new THREE.Vector3((sector - 1) * 15.4, 0, 6.3) },
  { place: (pile) => ({ x: (pile.place - 2.5) * 4.6, z: (pile.sector - 1) * 7 }),
    name: (sector) => new THREE.Vector3(-15.5, 0, (sector - 1) * 7) },
  { place: (pile) => ({ x: (pile.sector - 1) * 6.6, z: (pile.place - 2.5) * 6 }),
    name: (sector) => new THREE.Vector3((sector - 1) * 6.6, 0, 17.6) },
];

function inRow(piles, space, z) {
  return piles.map((pile, i) => ({ pile, x: (i - (piles.length - 1) / 2) * space, z }));
}

function addPlaces(name, spots) {
  city.places[name] = new Map();
  for (const { pile, x, z } of spots) city.places[name].set(pile, { x, z });
}

function everyPile(place) {
  return city.piles.map((pile) => ({ pile, ...place(pile) }));
}

// a pile that a part does not use stays where it was on the first screen, under the floor
function placeOf(pile, name) {
  const places = city.places[splitName(name).id];
  if (places.has(pile)) return places.get(pile);
  return city.places.start.get(pile);
}

function placePiles() {
  // four rows of five, every second one moved aside, so that few names stand behind another pile
  addPlaces("start", everyPile((pile) => {
    const row = Math.floor(pile.number / 5);
    return { x: (pile.number % 5 - 2) * 3.5 + row % 2 * 1.5, z: (row - 1.5) * 5.2 };
  }));
  addPlaces("limits", inRow(city.piles, 2.9, 0));
  // one line of them all would be tiny on a phone
  if (isTall()) addPlaces("limits", everyPile((pile) => ({ x: (pile.place - 2.5) * 2.9, z: (pile.sector - 1) * 5.4 })));
  // the results have their own drawer and towers, so every pile sinks into the floor
  addPlaces("results", []);
  addPlaces("systems", inRow(pilesOf(storyNamed(DEMO.how.story)), 3.5, 0));
  const asked = new Set();
  for (const story of DEMO.stories) {
    const piles = pilesOf(story);
    addPlaces(story.id, inRow(piles, 3.7, 0));
    for (const pile of piles) asked.add(pile);
  }
  const first = pilesOf(DEMO.stories[0]);
  const others = [...asked].filter((pile) => !first.includes(pile));
  addPlaces("ask", [...inRow(first, 3.4, -2.6), ...inRow(others, 3.4, 2.6)]);
  placeInColumns();
  placeOnGrid();
}

function readColors() {
  const styles = getComputedStyle(document.documentElement);
  for (const name of ["ground", "results", "presentation", "transcript", "annual_report", "faded", "lit", "name", "name-lit", "clue", "confirmed", "unconfirmed", "rejected"]) {
    city.colors[name] = new THREE.Color(styles.getPropertyValue("--city-" + name).trim());
  }
  city.scene.fog.color = city.colors.ground;
  city.sky.intensity = Number(styles.getPropertyValue("--city-sky"));
  city.sun.intensity = Number(styles.getPropertyValue("--city-sun"));
  city.floor.material.opacity = Number(styles.getPropertyValue("--city-shadow"));
}

function setColor(item, color) {
  item.goal.r = color.r;
  item.goal.g = color.g;
  item.goal.b = color.b;
}

function paint() {
  for (const block of city.blocks.values()) {
    let name = block.file.kind;
    if (city.kind && city.kind !== block.file.kind) name = "faded";
    if (city.kind === block.file.kind || block.pile.isLit) name = "lit";
    setColor(block, city.colors[name]);
    if (!block.front) continue;
    block.front.material.color = city.colors.name;
    if (name === "lit") block.front.material.color = city.colors["name-lit"];
  }
  wake();
}

// a pile that is pointed at turns green and opens up
function light(piles) {
  if (!city.isOn) return;
  let isNew = false;
  for (const pile of city.piles) {
    const isLit = piles.includes(pile);
    if (isLit !== (pile.isLit === true)) isNew = true;
    pile.isLit = isLit;
  }
  if (!isNew) return;
  paint();
  if (city.look) lookAt(...city.look);
}

function buildCity(canvas) {
  try {
    city.renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
  } catch {
    return;
  }
  city.isOn = true;
  city.renderer.shadowMap.enabled = true;
  city.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  city.renderer.shadowMap.autoUpdate = false;
  city.hasOldShadows = true;
  // whatever sinks below the floor is out of sight
  city.renderer.clippingPlanes = [new THREE.Plane(new THREE.Vector3(0, 1, 0), 0.001)];
  city.scene = new THREE.Scene();
  city.scene.fog = new THREE.Fog("#ffffff", 26, 62);
  city.camera = new THREE.PerspectiveCamera(LENS, 1, 1, 160);
  city.sky = new THREE.HemisphereLight("#ffffff", "#d3e2db", 1);
  city.sun = new THREE.DirectionalLight("#ffffff", 1);
  city.sun.position.set(-9, 17, 13);
  city.sun.castShadow = true;
  city.sun.shadow.mapSize.set(2048, 2048);
  city.sun.shadow.radius = 5;
  city.sun.shadow.normalBias = 0.03;
  Object.assign(city.sun.shadow.camera, { left: -27, right: 27, top: 22, bottom: -22, near: 1, far: 70 });
  // in one piece, a floor this large gets jagged shadows on very large screens
  city.floor = new THREE.Mesh(new THREE.PlaneGeometry(160, 160, 32, 32), new THREE.ShadowMaterial({ color: "#00251b" }));
  city.floor.rotation.x = -Math.PI / 2;
  city.floor.receiveShadow = true;
  city.scene.add(city.sky, city.sun, city.floor);
  city.edges = edgePicture();
  city.printed = printedPicture();
  addPiles();
  readColors();
  addClues();
  for (const block of city.blocks.values()) {
    setColor(block, city.colors[block.file.kind]);
    Object.assign(block.now, { r: block.goal.r, g: block.goal.g, b: block.goal.b });
  }
  city.view = { now: null, goal: null };
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { readColors(); paint(); });
}

function fitCity() {
  if (!city.isOn) return;
  city.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5));
  city.renderer.setSize(window.innerWidth, window.innerHeight, false);
  city.camera.aspect = window.innerWidth / window.innerHeight;
  placePiles();
  if (city.look) lookAt(...city.look);
}

/* the camera: a point it looks at, how far away it stands, and where on the screen that point goes */

const HIDDEN = { x: 0, y: 2, z: 0, away: 60, turn: 0.5, lift: 0.2, right: 0, down: 0.95 };

function aim(camera, view) {
  const { x, y, z, away, turn, lift } = view;
  const flat = Math.cos(lift) * away;
  camera.position.set(x + Math.sin(turn) * flat, y + Math.sin(lift) * away, z + Math.cos(turn) * flat);
  camera.lookAt(x, y, z);
  camera.updateMatrixWorld();
}

function cornersOf(pile, name) {
  const { x, z } = placeOf(pile, name);
  const top = pile.height + roomIn(pile, name) * pile.blocks.length * GAP;
  const corners = [];
  for (const y of [0, top]) {
    for (const side of [-0.5, 0.5]) {
      for (const end of [-0.5, 0.5]) corners.push(new THREE.Vector3(x + side * SHEET.wide, y, z + end * SHEET.deep));
    }
  }
  return corners;
}

// the closest view that keeps all these points inside a box on the screen
function frame(points, box, turn, lift) {
  const wide = window.innerWidth;
  const high = window.innerHeight;
  const { x, y, z } = new THREE.Box3().setFromPoints(points).getCenter(new THREE.Vector3());
  const view = { x, y, z, away: 40, turn, lift, right: 0, down: 0 };
  const eye = new THREE.PerspectiveCamera(LENS, wide / high, 1, 500);
  for (let i = 0; i < 8; i++) {
    aim(eye, view);
    const seen = new THREE.Box2();
    for (const point of points) {
      const spot = point.clone().project(eye);
      seen.expandByPoint(new THREE.Vector2((spot.x + 1) / 2, (1 - spot.y) / 2));
    }
    view.right = (box.left + box.right) / 2 / wide - (seen.min.x + seen.max.x) / 2;
    view.down = (box.top + box.bottom) / 2 / high - (seen.min.y + seen.max.y) / 2;
    if (box.isOnEdge) view.down = box.bottom / high - seen.max.y;
    const size = Math.max((seen.max.x - seen.min.x) * wide / (box.right - box.left), (seen.max.y - seen.min.y) * high / (box.bottom - box.top));
    if (i < 7) view.away *= size;
  }
  return view;
}

function framePiles(name, box, turn, lift, others = []) {
  const points = [...others];
  for (const pile of city.places[name].keys()) points.push(...cornersOf(pile, name));
  return frame(points, box, turn, lift);
}

function rightOf(node) {
  return node.offsetLeft + node.offsetWidth;
}

function bottomOf(node) {
  return node.offsetTop + node.offsetHeight;
}

// the first screen: all the piles, right of the text or under it
function startView() {
  const wide = window.innerWidth;
  const high = window.innerHeight;
  if (isDrawer()) {
    const top = bottomOf(byId("first-question")) + 24;
    if (high - top < 130) return HIDDEN;
    return framePiles("start", { left: -0.2 * wide, right: 1.2 * wide, top, bottom: high + 0.1 * (high - top) }, -0.6, 0.4);
  }
  const left = rightOf(byId("first-question")) + 0.02 * wide;
  return framePiles("start", { left, right: 1.16 * wide, top: 0.1 * high, bottom: 1.14 * high }, 0.42, 0.3);
}

// the last part: all the piles in one line along the lower edge
function limitsView() {
  const wide = window.innerWidth;
  const high = window.innerHeight;
  const top = bottomOf(byId("limits-text")) + 24;
  if (high - top < 110) return HIDDEN;
  let lift = 0.25;
  if (isTall()) lift = 0.5;
  return framePiles("limits", { left: 0, right: wide, top, bottom: high, isOnEdge: true }, 0, lift);
}

// Why: every column of text has its piles standing above it, all at one scale
function placeInColumns() {
  const spots = [];
  const wide = window.innerWidth;
  const columns = [...document.querySelectorAll(".use")];
  const box = { top: bottomOf(byId("why-text")) + 16, bottom: columns[0].firstElementChild.offsetTop - 18 };
  city.why = null;
  addPlaces("why", []);
  if (box.bottom - box.top < 110) return;
  const groups = columns.map((node) => ({ node, piles: pilesOf(storyNamed(node.hash.slice(1))) }));
  // on a small screen the text is in rows, so all the piles share one line above it
  if (isDrawer()) {
    const all = [];
    for (const { piles } of groups) all.push(...piles);
    groups.splice(0, groups.length, { node: byId("why-text").parentElement, piles: all });
  }
  // how many pixels one step in the scene may take
  let scale = Infinity;
  for (const { node, piles } of groups) {
    scale = Math.min(scale, node.offsetWidth / ((piles.length - 1) * 2.9 + SHEET.wide + 1.6));
    for (const pile of piles) scale = Math.min(scale, (box.bottom - box.top) / (pile.height + pile.blocks.length * GAP + 1.6));
  }
  for (const { node, piles } of groups) {
    const middle = (node.offsetLeft + node.offsetWidth / 2 - wide / 2) / scale;
    for (const spot of inRow(piles, 2.9, 0)) spots.push({ ...spot, x: spot.x + middle });
  }
  addPlaces("why", spots);
  city.why = { ...box, scale };
}

function whyView() {
  if (!city.why) return HIDDEN;
  const { top, bottom, scale } = city.why;
  const high = window.innerHeight;
  const away = high / 2 / Math.tan(LENS * Math.PI / 360) / scale;
  const view = framePiles("why", { left: 0, right: window.innerWidth, top, bottom }, 0, 0.3);
  return { ...view, x: 0, away: Math.max(away, view.away), right: 0 };
}

function dataBox() {
  return { left: byId("library-size").offsetLeft, right: window.innerWidth - byId("library-size").offsetLeft,
           top: bottomOf(byId("library-size")) + 16, bottom: byId("kind-text").offsetTop - 8 };
}

function planGrid(grid, stretch) {
  const names = [0, 1, 2].map(grid.name);
  for (const name of names) name.x *= stretch;
  const spots = everyPile(grid.place);
  for (const spot of spots) spot.x *= stretch;
  addPlaces("data", spots);
  return { grid, stretch, names, view: framePiles("data", dataBox(), 0, DATA_LIFT, names) };
}

// the arrangement that lets the piles stand largest on this screen
function placeOnGrid() {
  let best = null;
  if (document.body.classList.contains("is-flat")) {
    addPlaces("data", everyPile(GRIDS[0].place));
    return;
  }
  for (const grid of GRIDS) {
    const plan = planGrid(grid, 1);
    if (!best || plan.view.away < best.view.away) best = plan;
  }
  // where the height sets the size, the piles can stand wider apart at no cost
  let widest = best;
  for (const stretch of [1.1, 1.2, 1.3, 1.4, 1.5]) {
    const plan = planGrid(best.grid, stretch);
    if (plan.view.away < best.view.away * 1.05) widest = plan;
  }
  planGrid(widest.grid, widest.stretch);
  city.dataView = widest.view;
  city.sectorSpots = widest.names;
  city.isInRows = widest.grid === GRIDS[1];
}

function dataView() {
  if (document.body.classList.contains("is-flat")) return HIDDEN;
  return city.dataView;
}

// the piles the five questions read, under the heading beside them
function askView() {
  const box = { left: byId("ask-text").offsetLeft, right: rightOf(byId("ask-text")), top: bottomOf(byId("ask-text")) + 24, bottom: window.innerHeight - 24 };
  if (isDrawer()) Object.assign(box, { left: 24, right: window.innerWidth - 24, top: bottomOf(byId("questions")) + 32 });
  if (box.bottom - box.top < 130) return HIDDEN;
  return framePiles("ask", box, -0.45, 0.42);
}

// close enough to see all the piles of one story
function storyView(piles) {
  let height = 0;
  for (const pile of piles) height = Math.max(height, pile.height + pile.blocks.length * GAP);
  const across = (piles.length - 1) * 3.7 + SHEET.wide;
  const size = Math.max(height * 1.15, across * 0.8, 5);
  const view = { x: 0, y: height * 0.45, z: 0, away: size * 2.5, turn: -0.55, lift: 0.3, right: 0.24, down: 0.04 };
  if (piles.length > 1) Object.assign(view, { away: size * 2.8, right: 0.29 });
  if (isTall()) Object.assign(view, { away: size * 3.6, right: 0, down: 0.22 });
  return view;
}

// How it works: the pile stands between the steps and the sheet
function stepsView(piles) {
  const view = storyView(piles);
  if (!isPinned()) return HIDDEN;
  if (isDrawer()) return { ...view, away: view.away * 1.17, down: 0.31 };
  const points = [];
  for (const pile of piles) points.push(...cornersOf(pile, DEMO.how.story + " steps"));
  const high = window.innerHeight;
  const box = { left: rightOf(byId("steps")) + 16, right: byId("stage").offsetLeft - 24, top: 0.14 * high, bottom: 0.95 * high };
  return frame(points, box, view.turn, view.lift);
}

// Three systems: the piles from the front, with room above and below them for whoever reads
function systemsView() {
  if (!isPinned("at-systems")) return HIDDEN;
  const wide = window.innerWidth;
  const high = window.innerHeight;
  const box = { left: rightOf(byId("ways")) + 0.07 * wide, right: 0.965 * wide, top: 0.25 * high, bottom: 0.78 * high };
  if (isDrawer()) Object.assign(box, { left: 0.05 * wide, right: 0.95 * wide, top: bottomOf(byId("ways")) + 0.13 * high, bottom: 0.86 * high });
  return framePiles("systems", box, 0, 0.16);
}

function pilesOf(story) {
  if (!city.isOn) return [];
  if (city.used.has(story.id)) return city.used.get(story.id);
  const piles = new Set();
  for (const item of Object.values(story.evidence)) {
    if (item.kind !== "sum") piles.add(city.blocks.get(sourceOf(item).url.split("#")[0]).pile);
  }
  // a company that was read but gave no figure has its pile too
  for (const row of story.work.rows) {
    for (const [url] of row.places) piles.add(city.blocks.get(url).pile);
  }
  city.used.set(story.id, city.piles.filter((pile) => piles.has(pile)));
  return city.used.get(story.id);
}

function storyNamed(name) {
  return DEMO.stories.find((story) => story.id === name);
}

// "tvs steps" is the pile of the TVS question, standing beside the steps of How it works
function splitName(name) {
  const [id, side] = name.split(" ");
  return { id, story: storyNamed(id), side };
}

function viewOf(name) {
  if (name === "start") return startView();
  if (name === "why") return whyView();
  if (name === "limits") return limitsView();
  if (name === "systems") return systemsView();
  if (name === "data") return dataView();
  if (name === "ask" || name === "results") return askView();
  const { story, side } = splitName(name);
  if (side === "steps") return stepsView(pilesOf(story));
  return storyView(pilesOf(story));
}

// a part shows the piles it has a place for, and the rest sink into the floor
function sinkOf(pile, name) {
  if (city.places[splitName(name).id].has(pile)) return 0;
  return 1;
}

// how far the filings of a pile can come apart in this view
function roomIn(pile, name) {
  const { id, story } = splitName(name);
  if ((story || id === "why" || id === "systems") && city.places[id].has(pile)) return 1;
  return 0;
}

function openOf(pile, name) {
  // RAG gets a few pages of a pile that stays shut
  if (name === "systems" && shownWay === 0) return 0;
  return roomIn(pile, name);
}

// a yellow page sticks out of its pile; in How it works the reader AI takes it out
function clueOf(clue, name) {
  if (clue.view !== name) return 0;
  if (name === "why") return 1.5;
  // only RAG gets single pages, picked by the search
  if (name === "systems") {
    if (shownWay === 0) return 0.8;
    return 0;
  }
  if (shownStep < 1) return 1.05;
  return 0;
}

const between = (a, b, share) => a + (b - a) * share;

// share 0 is the first view, share 1 the second, and anything else is on the way from one to the other
function lookAt(from, to, share) {
  if (!city.isOn) return;
  city.look = [from, to, share];
  const first = viewOf(from);
  const second = viewOf(to);
  const goal = {};
  for (const key in first) goal[key] = between(first[key], second[key], share);
  city.view.goal = goal;
  if (!city.view.now) city.view.now = { ...goal };
  for (const pile of city.piles) {
    pile.goal.sink = between(sinkOf(pile, from), sinkOf(pile, to), share);
    pile.goal.open = between(openOf(pile, from), openOf(pile, to), share);
    if (pile.isLit) pile.goal.open = 1;
    const start = placeOf(pile, from);
    const end = placeOf(pile, to);
    pile.goal.x = between(start.x, end.x, share);
    pile.goal.z = between(start.z, end.z, share);
    if (!city.isPlaced) Object.assign(pile.now, { x: pile.goal.x, z: pile.goal.z });
  }
  city.isPlaced = true;
  for (const clue of city.clues) clue.goal.out = between(clueOf(clue, from), clueOf(clue, to), share);
  wake();
}

/* single pages, pulled out of the pile where they were read */

function addPage(url, page, color) {
  const block = city.blocks.get(url);
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(SHEET.wide, 0.025, SHEET.deep), new THREE.MeshLambertMaterial({ map: city.printed }));
  mesh.castShadow = true;
  block.pile.group.add(mesh);
  return { block, page, mesh, side: 1, number: 0, now: { out: 0, r: color.r, g: color.g, b: color.b }, goal: { out: 0, r: color.r, g: color.g, b: color.b } };
}

function addClues() {
  city.clues = [];
  for (const [view, { story, read }] of [["why", DEMO.why], [DEMO.how.story + " steps", DEMO.how]]) {
    const [url, page] = sourceOf(storyNamed(story).evidence[read]).url.split("#page=");
    const clue = addPage(url, Number(page), city.colors.clue);
    clue.view = view;
    city.clues.push(clue);
  }
  for (const row of storyNamed(DEMO.how.story).work.rows) {
    for (const [url, page] of row.places.slice(0, 3)) {
      const clue = addPage(url, page, city.colors.clue);
      clue.view = "systems";
      city.clues.push(clue);
    }
  }
}

function pullPage(url, page, status) {
  if (!city.isOn) return null;
  const sheet = addPage(url, page, city.colors.results);
  sheet.goal.out = 1;
  sheet.side = city.sheets.length % 3;
  sheet.number = city.sheets.length;
  city.sheets.push(sheet);
  if (status) markPage(sheet, status);
  wake();
  return sheet;
}

function markPage(sheet, status) {
  if (!sheet) return;
  setColor(sheet, city.colors[status]);
  wake();
}

function putPagesBack() {
  for (const { block, mesh } of city.sheets) {
    block.pile.group.remove(mesh);
    mesh.geometry.dispose();
    mesh.material.dispose();
  }
  city.sheets = [];
  city.hasOldShadows = true;
  if (city.isOn) wake();
}

/* drawing, only while something moves */

// everything that moves keeps where it is and where it is going; each frame closes part of the gap
function move(item, share) {
  let isMoving = false;
  for (const key in item.goal) {
    const gap = item.goal[key] - item.now[key];
    if (Math.abs(gap) < 0.003) item.now[key] = item.goal[key];
    else {
      item.now[key] += gap * share;
      isMoving = true;
    }
  }
  return isMoving;
}

function placeBlock(block) {
  const { mesh, now, pile, number } = block;
  mesh.visible = block.wait <= 0;
  mesh.position.y = block.base + block.thick / 2 + number * GAP * pile.now.open + now.drop;
  mesh.material.color.setRGB(now.r, now.g, now.b);
}

function placePage(sheet) {
  const { block, mesh, now, side, number } = sheet;
  const slide = [0.95, 1.25, 0.75][side] * now.out;
  // pages read twice would lie in the same place, so each one sits a little higher than the last
  const height = block.mesh.position.y + block.thick / 2 - (sheet.page - 0.5) * PAGE + number * 0.012;
  mesh.visible = now.out > 0.01;
  mesh.position.set(-0.55 * slide * (side - 1), height, slide);
  mesh.rotation.y = 0.12 * (side - 1) * now.out;
  mesh.material.color.setRGB(now.r, now.g, now.b);
}

function placeCamera() {
  const { away, right, down } = city.view.now;
  aim(city.camera, city.view.now);
  city.scene.fog.near = away + 6;
  city.scene.fog.far = away * 2.1 + 10;
  const wide = window.innerWidth;
  const high = window.innerHeight;
  city.camera.setViewOffset(wide, high, -right * wide, -down * high, wide, high);
}

function draw(time) {
  const passed = Math.min((time - city.last) / 1000, 0.05);
  city.last = time;
  let share = 1 - Math.exp(-passed * 5.5);
  if (isStill()) share = 1;
  let isMoving = false;
  for (const pile of city.piles) {
    if (move(pile, share)) isMoving = true;
    pile.group.position.set(pile.now.x, -(pile.height + 2) * pile.now.sink, pile.now.z);
    pile.group.visible = pile.now.sink < 0.999;
    for (const block of pile.blocks) {
      if (block.wait > 0) {
        block.wait -= passed;
        isMoving = true;
      } else if (move(block, share)) isMoving = true;
      placeBlock(block);
    }
  }
  for (const sheet of [...city.clues, ...city.sheets]) {
    if (move(sheet, share)) isMoving = true;
    placePage(sheet);
  }
  // shadows are drawn again only when paper moved, not when the camera did, and once more when it has stopped
  city.renderer.shadowMap.needsUpdate = isMoving || city.hasOldShadows;
  city.hasOldShadows = isMoving;
  if (move(city.view, share)) isMoving = true;
  if (move(city.readers, share)) isMoving = true;
  placeCamera();
  // the parts with the results show no paper, so there is nothing to draw after it has gone
  const isEmpty = city.piles.every((pile) => !pile.group.visible);
  if (!isEmpty || !city.isEmpty) city.renderer.render(city.scene, city.camera);
  city.isEmpty = isEmpty;
  if (city.afterDraw) city.afterDraw();
  city.isMoving = isMoving;
  if (isMoving) requestAnimationFrame(draw);
}

function wake() {
  if (!city.isOn || city.isMoving || !city.view.goal) return;
  city.isMoving = true;
  city.last = performance.now();
  requestAnimationFrame(draw);
}

/* from a place in the scene to a place on the screen, and back */

function spotOnScreen(point) {
  const spot = point.clone().project(city.camera);
  return { x: (spot.x + 1) / 2 * window.innerWidth, y: (1 - spot.y) / 2 * window.innerHeight };
}

function onScreen(pile, height, front) {
  return spotOnScreen(new THREE.Vector3(0, height, front).add(pile.group.position));
}

function pageOnScreen(url, page) {
  const block = city.blocks.get(url);
  return onScreen(block.pile, block.mesh.position.y + block.thick / 2 - page * PAGE, SHEET.deep / 2);
}

function pileAt(x, y) {
  if (!city.isOn || !city.view.now) return null;
  const finger = new THREE.Vector2(x / window.innerWidth * 2 - 1, 1 - y / window.innerHeight * 2);
  const ray = new THREE.Raycaster();
  ray.setFromCamera(finger, city.camera);
  let nearest = null;
  for (const pile of city.piles) {
    if (pile.now.sink > 0.5) continue;
    const box = new THREE.Box3().setFromObject(pile.group);
    const hit = ray.ray.intersectBox(box, new THREE.Vector3());
    if (!hit) continue;
    const away = hit.distanceTo(city.camera.position);
    if (!nearest || away < nearest.away) nearest = { pile, away };
  }
  if (nearest) return nearest.pile;
  return null;
}
