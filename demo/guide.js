// the first page: scrolling moves the camera through the piles of paper, from one part of the page to the next
// a part without a title is reached by scrolling or by a button, not from the menu
const CHAPTERS = [["", ""], ["why", "Problem"], ["data", "Filings"], ["systems", "Three systems"], ["how", ""], ["ask", ""], ["results", "Results"], ["mixed", ""], ["checks", ""], ["limits", ""]];
const TAB_NAMES = { "": "", why: "Problem", data: "Filings", systems: "Three systems", how: "Step by step", ask: "Questions", results: "Results", mixed: "Mixed questions", checks: "The checks", limits: "What to improve" };
const KINDS = [
  ["results", "Quarterly results", "These show what a company sold, spent and earned in one quarter."],
  ["presentation", "Presentations", "These are the slides a company shows to its investors."],
  ["transcript", "Earnings calls", "This is the written record of a call in which managers answer questions from analysts."],
  ["annual_report", "Annual reports", "This is the company’s report on the whole year, with accounts checked by an auditor."],
];
const STEPS = [
  ["Plan", "One AI, the planner, splits the question into small jobs for each company. In short, these are the jobs for TVS Motor, which makes scooters and motorbikes.", planPicture],
  ["Read", "Each company gets its own AI, called a reader. The one for TVS Motor looks through the filings until it finds the number, then copies the line and notes the page.", readPicture],
  ["Check", "A different AI model, the checker, looks for the same number by itself. It isn’t told what the reader found, so it can’t just agree.", checkPicture],
  ["Calculate", "Code works out how much the number changed in a year. The AI never does the maths itself, because it can get sums wrong.", sumPicture],
  ["Answer", "Only numbers that passed the checks go into the answer. You can click on one to see where it comes from.", answerPicture],
];
let shownChapter = null;
let shownStep = -1;

function chapterNode(name) {
  if (name === "") return byId("at-start");
  return byId("at-" + name);
}

function isChapter(name) {
  for (const [id] of CHAPTERS) if (id === name) return true;
  return false;
}

function press(button) {
  for (const other of button.parentElement.children) other.setAttribute("aria-pressed", other === button);
}

// a sheet of paper flies from its place in the pile to its place on the page
function flyIn(sheet, spot) {
  if (isStill() || !spot) return;
  const box = sheet.getBoundingClientRect();
  const x = spot.x - box.left - box.width / 2;
  const y = spot.y - box.top - box.height / 2;
  sheet.animate([
    { transform: `perspective(1200px) translate(${x}px, ${y}px) rotateX(70deg) scale(0.25)`, opacity: 0.2 },
    { transform: "perspective(1200px) translate(0, 0) rotateX(0deg) scale(1)", opacity: 1 },
  ], { duration: 650, easing: "cubic-bezier(0.2, 0.75, 0.2, 1)" });
}

function spotOf(item) {
  if (!city.isOn || item.kind === "sum") return null;
  const [url, page] = sourceOf(item).url.split("#page=");
  return pageOnScreen(url, Number(page));
}

/* Why: the piles stand above the questions they answer */

function pagesOf(company) {
  let pages = 0;
  for (const file of company.files) pages += file.pages;
  return pages;
}

function companyOf(url) {
  for (const shelf of DEMO.library.shelves) {
    for (const company of shelf.companies) {
      if (company.files.some((file) => file.url === url)) return company;
    }
  }
  return null;
}

function buildWhy() {
  const story = storyNamed(DEMO.why.story);
  const company = companyOf(sourceOf(story.evidence[DEMO.why.read]).url.split("#")[0]);
  byId("why-title").textContent = `Looking for one number in ${pagesOf(company)} pages`;
  const page = sourceOf(story.evidence[DEMO.why.read]).url.split("#page=")[1];
  byId("why-text").textContent = `${story.name}, a cement company, published this pile in about a year. You can find its share of green power in a small chart on page ${page} of one presentation.`;
  for (const link of document.querySelectorAll(".use")) lightOnHover(link, storyNamed(link.hash.slice(1)));
}

/* Data: a label on every pile */

function showInDesk(title, text, list) {
  shownSheet = null;
  byId("evidence").replaceChildren(heading(title, [text]), list);
  byId("desk").classList.add("is-open");
  byId("desk").scrollTop = 0;
}

function showCompany(company) {
  const list = el("ul", "file-list");
  for (const file of company.files) {
    const item = el("li");
    item.append(pageLink(file.name, file.url), el("span", "soft", `${file.pages} pages`));
    list.append(item);
  }
  showInDesk(company.name, `${company.files.length} filings, ${pagesOf(company)} pages`, list);
  const pile = city.piles.find((item) => item.company === company);
  if (pile) {
    light([pile]);
    flyIn(byId("desk"), onScreen(pile, pile.height, 0));
  }
}

function buildLabels() {
  for (const shelf of DEMO.library.shelves) {
    byId("labels").append(el("span", "sector", shelf.name));
    for (const company of shelf.companies) {
      const button = textButton("label", company.name, () => showCompany(company));
      button.addEventListener("pointerenter", () => lightCompany(company));
      byId("labels").append(button);
    }
  }
}

function chooseLabels() {
  document.body.classList.toggle("is-plain", !city.isOn);
  document.body.classList.toggle("is-flat", !city.isOn || !isPinned());
}

function lightCompany(company) {
  if (byId("desk").classList.contains("is-open")) return;
  light(city.piles.filter((pile) => pile.company === company));
}

// centred on its place in the scene, but never over the edge of the screen
function moveLabel(node, spot) {
  const half = node.offsetWidth / 2 + 6;
  const x = Math.max(half, Math.min(spot.x, window.innerWidth - half));
  node.style.transform = `translate(${x.toFixed(1)}px, ${spot.y.toFixed(1)}px) translate(-50%, -50%)`;
}

function placeLabels() {
  if (!byId("labels").classList.contains("is-on")) return;
  const labels = byId("labels").querySelectorAll(".label");
  city.piles.forEach((pile, i) => {
    moveLabel(labels[i], onScreen(pile, pile.height + pile.now.open * pile.blocks.length * GAP, 0));
    labels[i].classList.toggle("is-lit", pile.isLit === true);
  });
  byId("labels").querySelectorAll(".sector").forEach((name, i) => {
    if (!city.sectorSpots) return;
    const spot = spotOnScreen(city.sectorSpots[i]);
    // names of rows stand under each other, in line with the heading
    if (city.isInRows) spot.x = byId("library-size").offsetLeft + name.offsetWidth / 2;
    moveLabel(name, spot);
  });
}

function showKind(kind, text, button) {
  const isOn = button.getAttribute("aria-pressed") === "true";
  press(button);
  city.kind = kind;
  byId("kind-text").textContent = text;
  if (isOn) {
    button.setAttribute("aria-pressed", "false");
    city.kind = null;
    byId("kind-text").textContent = "";
  }
  paint();
}

function buildData() {
  const library = DEMO.library;
  byId("library-size").textContent =
    `A filing is a document that a listed company has to make public. These ${library.filings} come from ${library.companies} companies and have ${library.pages.toLocaleString("en-IN")} pages in all.`;
  for (const [kind, title, text] of KINDS) {
    const button = textButton("chip kind", "", () => showKind(kind, text, button));
    button.append(el("i", "swatch is-" + kind), el("strong", "", String(library.kinds[kind])), " " + title.toLowerCase());
    button.setAttribute("aria-pressed", "false");
    byId("kinds").append(button);
  }
  buildLabels();
}

/* How it works: one fact on its way through a saved run */

function howStory() {
  return storyNamed(DEMO.how.story);
}

function planPicture() {
  const list = el("ol", "tasks");
  for (const task of DEMO.how.tasks) list.append(el("li", "sheet", task));
  return [el("p", "question", howStory().question), list];
}

function sheetWith(...parts) {
  const sheet = el("div", "sheet");
  sheet.append(...parts);
  return sheet;
}

function readPicture() {
  const item = howStory().evidence[DEMO.how.read];
  const source = sourceOf(item);
  const sheet = sheetWith(heading(item.label, [source.company, source.document]), paperOf(item));
  const printed = sheet.querySelector("mark").textContent;
  const common = item.value.toLocaleString("en-US");
  if (printed !== common) sheet.append(el("p", "note", `${printed} is the Indian way of writing ${common}.`));
  return [sheet];
}

function pageLink(text, url) {
  const link = el("a", "", text);
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener";
  return link;
}

function checkPicture() {
  const asked = el("dl", "asked");
  for (const [name, value] of DEMO.how.asked) asked.append(el("dt", "", name), el("dd", "", value));
  const list = el("ul", "finds");
  for (const find of DEMO.how.found) {
    const item = el("li");
    const by = el("div");
    by.append(el("strong", "", find.name), pageLink(find.document, find.url));
    item.append(by, el("span", "find", find.value));
    list.append(item);
  }
  list.querySelector(".find").classList.add("is-followed");
  const status = el("p", "status");
  status.append(icon("confirmed"), withHelp(el("span", "", "Both found the same number"), DEMO.how.match));
  return [sheetWith(el("p", "sheet-label", "This is all the checker is told"), asked, list, status)];
}

function sumPicture() {
  const story = howStory();
  return [sheetWith(sumBlock(story.evidence[DEMO.how.sum], { ...story, isPreview: true }))];
}

// one row of the real answer, and what stands behind the number that is clicked
function answerPicture() {
  const story = howStory();
  const part = { ...story, isInStage: true, table: { head: story.table.head, rows: [DEMO.how.row] } };
  const row = el("figure");
  row.append(el("figcaption", "", story.caption), tableOf(part));
  const links = el("p", "links");
  links.append(questionLink(story, "", "See the full answer"));
  const parts = [row, links];
  // on small screens a source is a sheet from the bottom edge, as in the chat
  if (!isDrawer()) {
    const sheet = el("div", "sheet");
    fillSheet(sheet, story.evidence[DEMO.how.sum], part, false);
    parts.push(sheet);
  }
  return parts;
}

function showInStage(story, name) {
  const sheet = byId("stage").querySelector(".sheet");
  fillSheet(sheet, story.evidence[name], story, false);
  markPressed(story.id + "/" + name);
  flyIn(sheet, spotOf(story.evidence[name]));
  tellSource(story.evidence[name]);
}

// the fact being followed moves from its place in one step to its place in the next
function carryFact(from, to) {
  if (isStill() || !from || !to) return;
  const box = to.getBoundingClientRect();
  to.animate([
    { transform: `translate(${from.left - box.left}px, ${from.top - box.top}px)` },
    { transform: "translate(0, 0)" },
  ], { duration: 700, easing: "cubic-bezier(0.3, 0.7, 0.2, 1)" });
}

function factIn(stage) {
  return stage.querySelector("mark, .is-followed, [aria-pressed='true']");
}

function showStep(number) {
  if (number === shownStep) return;
  const stage = byId("stage");
  let from = null;
  if (factIn(stage)) from = factIn(stage).getBoundingClientRect();
  shownStep = number;
  byId("next").hidden = number === STEPS.length - 1;
  if (!byId("next").hidden) byId("next").textContent = "Next: " + STEPS[number + 1][0];
  const buttons = byId("steps").querySelectorAll("button");
  buttons.forEach((button, i) => {
    if (i === number) button.setAttribute("aria-current", "step");
    else button.removeAttribute("aria-current");
  });
  stage.classList.toggle("is-answer", STEPS[number][0] === "Answer");
  stage.replaceChildren(...STEPS[number][2]());
  if (STEPS[number][0] === "Answer" && !isDrawer()) markPressed(`${howStory().id}/${DEMO.how.sum}`);
  for (const node of stage.querySelectorAll(`[data-name="${DEMO.how.read}"]`)) node.classList.add("is-followed");
  if (STEPS[number][0] === "Read") flyIn(stage.firstChild, spotOf(howStory().evidence[DEMO.how.read]));
  else carryFact(from, factIn(stage));
}

// on a low screen the steps are not pinned, so they change with a click and not with the scroll
function isPinned(chapter = "at-how") {
  return getComputedStyle(byId(chapter).querySelector(".pin")).position === "sticky";
}

function goToStep(number) {
  if (!isPinned()) {
    showStep(number);
    return;
  }
  const top = byId("at-how").offsetTop + number * STEP_LENGTH * byId("home").clientHeight;
  byId("home").scrollTo({ top, behavior: scrollStyle() });
}

function buildSteps() {
  byId("next").addEventListener("click", () => goToStep(shownStep + 1));
  byId("at-how").dataset.view = howStory().id + " steps";
  STEPS.forEach(([title, text], number) => {
    const button = textButton("step-button", "", () => goToStep(number));
    button.append(el("strong", "", title), el("span", "", text));
    const item = el("li");
    item.append(button);
    byId("steps").append(item);
  });
  showStep(0);
}

/* what the test showed is still weak */

function lesson(title, text) {
  const item = el("li");
  item.append(el("h3", "", title), el("p", "", text));
  return item;
}

function buildLimits() {
  const [team, agent, rag] = DEMO.scores.systems;
  const [mixedTeam, mixedAgent] = DEMO.scores.mixed.systems;
  byId("lessons").append(
    lesson("The checks throw out too much",
      `In the sales test the team missed ${team.answers - team.right} answers. For ${team.missed_with_all_found} of them it had found every fact it needed, but the checker didn’t confirm them all. Often it didn’t find the figure, and sometimes it found a different one. I would tell it more exactly what to look for.`),
    lesson("Missing figures get overlooked",
      `Sometimes a company doesn’t publish a figure, and a system should notice that it’s missing. The team managed this in only ${team.gaps_right} of ${team.gaps} cases, RAG in ${rag.gaps_right} and one agent in ${agent.gaps_right || "none"}, so I would work on this next.`),
    lesson("Simple questions don’t need a team",
      `In the mixed test, one agent got ${mixedAgent.simple_right} of the ${mixedAgent.simple} simple questions right and the team only ${mixedTeam.simple_right}, although the team called the AI about ${mixedTeam.calls} times for a question and one agent ${mixedAgent.calls} times. I would give simple questions to one agent.`));
}

/* scrolling */

function showChapter(name) {
  shownChapter = name;
  document.body.classList.toggle("is-top", name === "");
  if (name !== null) nameTab(TAB_NAMES[name]);
  let item = name;
  if (name === "how" || name === "ask") item = "systems";
  if (name === "mixed" || name === "checks" || name === "limits") item = "results";
  // the sheets are dealt when they first come into view
  if (name !== null) chapterNode(name).classList.add("is-seen");
  for (const link of document.querySelectorAll("#menu a[href^='#']")) {
    if (link.hash.slice(1) === item && isHome()) link.setAttribute("aria-current", "true");
    else link.removeAttribute("aria-current");
  }
}

// the camera rests while a part fills the screen and travels while the next one comes in
function followCamera() {
  const home = byId("home");
  const stops = home.querySelectorAll("[data-view]");
  let i = 0;
  while (i < stops.length - 1 && stops[i + 1].offsetTop <= home.scrollTop + 1) i += 1;
  const end = stops[i].offsetTop + stops[i].offsetHeight - home.clientHeight;
  const next = stops[Math.min(i + 1, stops.length - 1)];
  let share = 0;
  if (home.scrollTop > end && next !== stops[i]) share = (home.scrollTop - end) / (next.offsetTop - end);
  share = share * share * (3 - 2 * share);
  lookAt(stops[i].dataset.view, next.dataset.view, share);
  const isData = (stops[i].id === "at-data" && share < 0.2) || (next.id === "at-data" && share > 0.9);
  byId("labels").classList.toggle("is-on", isData);
  // the labels carry the names here
  showNames(!isData);
  const isSystems = (stops[i].id === "at-systems" && share < 0.15) || (next.id === "at-systems" && share > 0.9);
  byId("readers").classList.toggle("is-on", city.isOn && isSystems && isPinned("at-systems"));
}

function followScroll() {
  if (!isHome()) return;
  const home = byId("home");
  let name = "";
  for (const [id] of CHAPTERS) {
    if (chapterNode(id).offsetTop <= home.scrollTop + home.clientHeight * 0.45) name = id;
  }
  if (name !== shownChapter) {
    closeDesk();
    showChapter(name);
  }
  if (isPinned("at-systems")) {
    const way = Math.round((home.scrollTop - byId("at-systems").offsetTop) / home.clientHeight / STEP_LENGTH);
    showWay(Math.max(0, Math.min(way, WAYS.length - 1)));
  }
  if (isPinned()) {
    const step = Math.round((home.scrollTop - byId("at-how").offsetTop) / home.clientHeight / STEP_LENGTH);
    showStep(Math.max(0, Math.min(step, STEPS.length - 1)));
  }
  followCamera();
}

// the address follows the scroll, and the browser keeps the exact place with it for its Back button
let rest = null;

function keepPlace() {
  clearTimeout(rest);
  // a question that was just clicked is in the address already
  if (!isHome() || !isChapter(wanted) || location.hash.slice(1) !== wanted) return;
  const top = byId("home").scrollTop;
  if (wanted === shownChapter && history.state && history.state.top === top) return;
  wanted = shownChapter;
  history.replaceState({ top }, "", "#" + wanted);
}

function scrollToChapter(name, behavior) {
  byId("home").scrollTo({ top: chapterNode(name).offsetTop, behavior });
}

/* the piles answer to the mouse */

function isOverPaper(event) {
  if (!isHome() || event.target.closest("a, button, p, h1, h2, h3, .sheet, .stage")) return false;
  return shownChapter === "" || shownChapter === "data";
}

function followMouse(event) {
  if (event.pointerType !== "mouse" || byId("desk").classList.contains("is-open")) return;
  if (event.target.closest(".label, .bubble, .use")) return;
  let pile = null;
  if (isOverPaper(event)) pile = pileAt(event.clientX, event.clientY);
  byId("home").classList.toggle("is-over", pile !== null);
  if (pile) light([pile]);
  else light([]);
}

function clickPile(event) {
  if (!isOverPaper(event)) return;
  const pile = pileAt(event.clientX, event.clientY);
  if (pile) showCompany(pile.company);
  else closeDesk();
}

function fitPage() {
  chooseLabels();
  fitCity();
  followScroll();
}

function buildGuide() {
  buildCity(byId("city"));
  city.afterDraw = () => {
    placeLabels();
    placeReaders();
  };
  buildWhy();
  buildData();
  buildSystems();
  buildSteps();
  buildResults();
  buildLimits();
  for (const [name, title] of CHAPTERS) {
    chapterNode(name).hidden = false;
    if (title === "") continue;
    const link = el("a", "", title);
    link.href = "#" + name;
    const item = el("li");
    item.append(link);
    byId("menu").lastElementChild.before(item);
  }
  // a link to the part already in the address bar changes nothing there, so it is handled here
  for (const link of document.querySelectorAll("#menu a[href^='#'], .title, .links a[href^='#']")) {
    link.addEventListener("click", () => {
      byId("menu-box").hidePopover();
      if (isHome() && link.hash.slice(1) === wanted && isChapter(wanted)) scrollToChapter(wanted, scrollStyle());
    });
  }
  byId("home").addEventListener("scroll", () => {
    followScroll();
    clearTimeout(rest);
    rest = setTimeout(keepPlace, 200);
  }, { passive: true });
  byId("home").addEventListener("click", keepPlace, { capture: true });
  byId("home").addEventListener("pointermove", followMouse);
  byId("home").addEventListener("click", clickPile);
  window.addEventListener("resize", fitPage);
  fitPage();
  // the text changes size when its own font arrives, and the names on the piles are drawn with it
  document.fonts.ready.then(() => {
    addNames();
    fitPage();
  });
}
