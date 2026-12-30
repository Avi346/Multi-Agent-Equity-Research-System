// Three systems: the same five piles stay where they are, and only who reads them changes
// the texts are filled in below; top is who picks the pages, reader is who reads them
const WAYS = [
  { name: "RAG", top: "Search", reader: "Reader", text: "A search picks the 8 best pages from each company’s filings for a quarter, and one AI reads only those. If the right page isn’t among them, it can’t go and look for it." },
  { name: "One agent", top: "", reader: "Agent", text: "One AI reads the filings of all five companies by itself. It decides what to open, and it stops when it thinks it has enough." },
  { name: "The team", top: "Planner", reader: "Reader", text: "One AI, the planner, gives each company its own reader, and they all read at the same time. If something is missing, it sends readers back, up to two times." },
];
// how far the page scrolls from one system or step to the next, in screens
const STEP_LENGTH = 0.6;
let shownWay = -1;

function pilesOfWays() {
  return pilesOf(storyNamed(DEMO.how.story));
}

function addLine(parent, className) {
  const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
  line.setAttribute("class", className);
  parent.append(line);
}

function buildSystems() {
  WAYS.forEach(({ name, text }, number) => {
    const button = textButton("step-button", "", () => goToWay(number));
    button.append(el("strong", "", name), el("span", "", text));
    const item = el("li");
    item.append(button);
    byId("ways").append(item);
  });
  const lines = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  byId("readers").append(lines);
  for (const pile of pilesOfWays()) {
    addLine(lines, "to-reader");
    addLine(lines, "to-top");
    byId("readers").append(el("span", "reader"));
  }
  byId("readers").append(el("span", "picker"));
  addHelp(byId("ways-help"), "When a number is copied, code makes sure that it really is on that page. Then the checker, a different AI model, looks for the same number without being told what was found. If the two don’t agree, one agent and the team may look once more, but RAG can’t. "
    + "To read filings and save figures, each system gets the same number of steps, 24 for each company. All three run on Gemini 3.5 Flash-Lite, a small AI model, and the checker on Nemotron 3.5 Lightning. RAG stands for retrieval-augmented generation.");
  showWay(0);
}

function showWay(number) {
  if (number === shownWay) return;
  shownWay = number;
  const { top, reader } = WAYS[number];
  byId("ways").querySelectorAll("button").forEach((button, i) => {
    if (i === number) button.setAttribute("aria-current", "step");
    else button.removeAttribute("aria-current");
  });
  for (const node of byId("readers").querySelectorAll(".reader")) node.textContent = reader;
  if (top) byId("readers").querySelector(".picker").textContent = top;
  byId("readers").classList.toggle("has-picker", top !== "");
  // one reader for all the piles, or one for each
  city.readers.goal.spread = 0;
  if (WAYS[number].name === "The team") city.readers.goal.spread = 1;
  if (city.look) lookAt(...city.look);
}

function goToWay(number) {
  if (!isPinned("at-systems")) {
    showWay(number);
    return;
  }
  const top = byId("at-systems").offsetTop + number * STEP_LENGTH * byId("home").clientHeight;
  byId("home").scrollTo({ top, behavior: scrollStyle() });
}

// straight up or down from the pile, then across, so that no line runs through another pile
function setLine(line, from, to) {
  const x = Math.round(from.x);
  const y = Math.round(to.y);
  line.setAttribute("points", `${x},${from.y} ${x},${y} ${to.x},${y}`);
}

// the readers stand below the piles and whoever picks the pages above them
function placeReaders() {
  const box = byId("readers");
  if (!box.classList.contains("is-on")) return;
  const piles = pilesOfWays();
  const feet = piles.map((pile) => onScreen(pile, 0, SHEET.deep / 2));
  const tops = piles.map((pile) => onScreen(pile, pile.height + pile.now.open * pile.blocks.length * GAP, 0));
  const room = 0.1 * window.innerHeight;
  const middle = (feet[0].x + feet[feet.length - 1].x) / 2;
  const picker = { x: middle, y: Math.min(...tops.map((spot) => spot.y)) - room };
  const readers = box.querySelectorAll(".reader");
  const toReader = box.querySelectorAll(".to-reader");
  const toTop = box.querySelectorAll(".to-top");
  piles.forEach((pile, i) => {
    const spot = { x: between(middle, feet[i].x, city.readers.now.spread), y: feet[i].y + room };
    moveLabel(readers[i], spot);
    setLine(toReader[i], { x: feet[i].x, y: feet[i].y + 6 }, spot);
    setLine(toTop[i], tops[i], picker);
  });
  moveLabel(box.querySelector(".picker"), picker);
}
