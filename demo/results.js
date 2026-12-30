// Results: every sheet of paper is one answer, or one figure that went through the checks

// how the sheets of each test look, the right ones first
const SALES_LOOKS = { "right": ["right", "Right"], "no answer": ["none", "No answer"], "wrong number": ["wrong", "Wrong number"] };
const MIXED_LOOKS = { "right": ["right", "Right"], "incomplete": ["none", "Incomplete"], "wrong number": ["wrong", "Wrong number"] };

function paperSheet(look, name, action) {
  const button = textButton("leaf is-" + look, "", action);
  button.setAttribute("aria-label", name);
  return button;
}

function pickLeaves(box, leaves) {
  for (const old of box.querySelectorAll(".leaf.is-picked")) old.classList.remove("is-picked");
  for (const leaf of leaves) leaf.classList.add("is-picked");
}

// one stop for the Tab key, and the arrow keys go from sheet to sheet
function walkWithArrows(box) {
  const leaves = [...box.children];
  const stopAt = (stop) => {
    for (const leaf of leaves) leaf.tabIndex = -1;
    stop.tabIndex = 0;
  };
  stopAt(leaves[0]);
  leaves.forEach((leaf, i) => leaf.style.setProperty("--n", i));
  box.addEventListener("focusin", (event) => stopAt(event.target));
  box.addEventListener("keydown", (event) => {
    const row = getComputedStyle(box).gridTemplateColumns.split(" ").length;
    const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -row, ArrowDown: row };
    const next = leaves[leaves.indexOf(event.target) + steps[event.key]];
    if (!next) return;
    event.preventDefault();
    next.focus();
  });
}

function keyOf(look, text) {
  const item = el("li");
  item.append(el("i", "leaf is-" + look), text);
  return item;
}

/* who did better: two tests with sixty answers from each system */

function didInSales(system) {
  return `It found ${system.found} of the ${system.needed} facts it needed, and the checker confirmed ${system.confirmed}. `
    + `It made about ${system.calls} AI calls for each question.`;
}

function didInMixed(system) {
  return `Its answers gave ${system.facts} of the ${system.needed} facts that were asked for. `
    + `It made about ${system.calls} AI calls for each question.`;
}

function showSources(pages) {
  const list = el("ul", "file-list");
  for (const page of pages) {
    const item = el("li");
    item.append(pageLink(page.document, page.url), el("span", "soft", page.company));
    list.append(item);
  }
  showInDesk("Where the right answer comes from", "Each link opens the filing on that page.", list);
  // the question and its answer stay readable above it
  byId("desk").classList.add("is-low");
}

// the question takes the place of the text above the sheets, so nothing on the page moves
function tellAnswer(test, number) {
  const leaves = test.boards.querySelectorAll(`[data-answer="${number}"]`);
  if (leaves[0].classList.contains("is-picked")) {
    clearAnswer(test);
    return;
  }
  const row = test.scores.answers[number];
  closeDesk();
  pickLeaves(test.boards, leaves);
  const close = textButton("link", "Close", () => {
    clearAnswer(test);
    leaves[0].focus({ preventScroll: true });
  });
  test.told.replaceChildren(el("strong", "", row.question), unbroken(` ${test.before}${row.reason} `));
  if (row.pages.length) test.told.append(textButton("link", "See the filings", () => showSources(row.pages)), " ");
  test.told.append(close);
  test.told.parentElement.classList.add("is-told");
  const texts = test.boards.querySelectorAll(".did");
  row.systems.forEach((system, i) => { texts[i].textContent = unbroken(system.text); });
}

function clearAnswer(test) {
  closeDesk();
  pickLeaves(test.boards, []);
  test.told.replaceChildren();
  test.told.parentElement.classList.remove("is-told");
  const texts = test.boards.querySelectorAll(".did");
  test.scores.systems.forEach((system, i) => { texts[i].textContent = test.didInAll(system); });
}

function boardOf(test, system, i) {
  const board = el("div", "board");
  const count = el("p", "count");
  count.append(el("strong", "", String(system.right)), ` of ${system.answers} right`);
  const title = el("h3", "", system.name);
  const sheets = el("div", "sheets");
  sheets.setAttribute("role", "group");
  sheets.setAttribute("aria-label", "Answers: " + system.name);
  for (const outcome in test.looks) {
    const [look, name] = test.looks[outcome];
    test.scores.answers.forEach((row, number) => {
      if (row.systems[i].outcome !== outcome) return;
      const leaf = paperSheet(look, `${name}: ${row.question}`, () => tellAnswer(test, number));
      leaf.dataset.answer = number;
      sheets.append(leaf);
    });
  }
  walkWithArrows(sheets);
  board.append(title, count, sheets, el("p", "did", test.didInAll(system)));
  return board;
}

// "before" stands before the right answer to a question
function buildBoards(name, scores, looks, didInAll, before) {
  const test = { scores, looks, didInAll, before, boards: byId(name + "-boards"), told: byId(name + "-told") };
  for (const outcome in looks) byId(name + "-key").append(keyOf(...looks[outcome]));
  scores.systems.forEach((system, i) => test.boards.append(boardOf(test, system, i)));
}

function buildSales() {
  const { systems } = DEMO.scores;
  buildBoards("results", DEMO.scores, SALES_LOOKS, didInSales, "");
  addHelp(byId("results-help"), "The questions ask whether sales changed because a company sold more or less, or because it took in more or less money for each unit. "
    + "An answer is right if it names the main reason and its split between the two is at most 10 points off. "
    + "If a figure is missing from the filings, the system has to say so, and the checker has to confirm that. "
    + `${systems[0].right_with_wrong_figure} of the team’s ${systems[0].right} right answers still used a figure that isn’t the one in my answer key. `
    + "The AI calls include those of the checker. These are the results of the final version. I had improved it after earlier tests with other questions about the same companies.");
  const [agent, rag] = DEMO.scores.leads;
  addHelp(byId("luck-help"), `The team’s share of right answers is ${agent.points} points above that of one agent and ${rag.points} points above that of RAG. `
    + `I worked out how much these leads could change with other questions and companies. The first could lie anywhere from ${agent.low} to ${agent.high} points and the second from ${rag.low} to ${rag.high}.`);
}

// both tests together, the systems in the order of the page
function inBoth(name) {
  return DEMO.scores.systems.map((system, i) => system[name] + DEMO.scores.mixed.systems[i][name]);
}

function buildMixed() {
  const { mixed } = DEMO.scores;
  const [team, agent, rag] = inBoth("right");
  const wrong = inBoth("wrong");
  const total = DEMO.scores.answers.length + mixed.answers.length;
  buildBoards("mixed", mixed, MIXED_LOOKS, didInMixed, "Right answer: ");
  byId("mixed-total").textContent = `Over both tests, the team got ${team} of ${total} answers right, one agent ${agent} and RAG ${rag}.`;
  const byNobody = mixed.answers.filter((row) => row.systems.every((system) => system.outcome !== "right")).length;
  addHelp(byId("mixed-help"), "An answer is right if it gives every main fact and no wrong number. "
    + "An AI graded the answers with an answer key, and it wasn’t told which system had written them. "
    + `On ${byNobody} of the ${mixed.answers.length} questions, none of the three systems was right. `
    + `Over both tests, ${wrong[0]} of the team’s answers were marked “Wrong number”, ${wrong[1]} of one agent’s and ${wrong[2]} of RAG’s. The team’s lead over one agent comes only from the sales test.`);
}

/* what the checks caught: two trays of figures, and the story of the one that is picked */

function tellFigure(fact, leaf, chip) {
  pickLeaves(byId("trays"), [leaf]);
  for (const other of byId("mistakes").querySelectorAll("button")) other.setAttribute("aria-pressed", other === chip);
  // the other sheets step back while one kind of mistake is shown
  byId("trays").classList.toggle("is-sorted", chip !== undefined);
  for (const other of byId("trays").querySelectorAll(".leaf")) other.classList.toggle("is-same", chip !== undefined && other.dataset.kind === chip.textContent);
  const story = byId("told-figure");
  story.replaceChildren(el("strong", "", fact.title + "."), " ");
  if (fact.text) story.append(unbroken(fact.text));
  else story.append(fact.before + " ", el("s", "", fact.wrote), unbroken(`${fact.after} ${fact.said}`));
}

function trayOf(title, leaves, keys) {
  const tray = el("div", "tray");
  const sheets = el("div", "sheets");
  sheets.setAttribute("role", "group");
  sheets.setAttribute("aria-label", title);
  sheets.append(...leaves);
  walkWithArrows(sheets);
  const list = el("ul", "key");
  list.append(...keys);
  tray.append(el("h3", "", title), list, sheets);
  return tray;
}

function buildTrays() {
  const { mistakes, correct, planted, untouched, systems } = DEMO.scores;
  const out = [];
  const kept = [];
  let byCode = 0;
  for (const group of planted) {
    const own = [];
    let shown = -1;
    const chip = textButton("chip", group.label, () => {
      shown = (shown + 1) % own.length;
      own[shown].click();
    });
    for (const fact of group.facts) {
      if (fact.by === "code") byCode += 1;
      const leaf = paperSheet("wrong", "Wrong: " + fact.title, () => {
        shown = own.indexOf(leaf);
        tellFigure(fact, leaf, chip);
      });
      leaf.dataset.kind = group.label;
      own.push(leaf);
    }
    out.push(...own);
    byId("mistakes").append(chip);
  }
  for (const fact of untouched) {
    const leaf = paperSheet("right", "Correct: " + fact.title, () => tellFigure(fact, leaf));
    if (fact.is_kept) kept.push(leaf);
    else out.push(leaf);
  }
  byId("trays").append(
    trayOf("Thrown out", out, [keyOf("wrong", `${mistakes.total} with a mistake`), keyOf("right", `${correct.total - correct.good} correct ones`)]),
    trayOf("Let through", kept, [keyOf("right", `${correct.good} correct figures`)]));
  addHelp(byId("checks-help"), "The figures are sales, profit and one-off items. "
    + `Code caught ${byCode} of the mistakes, and the checker, a second AI, caught the other ${mistakes.total - byCode}. `
    + "I used the same figures while I was building the checks. In my sales test the checks did less well: "
    + `${systems[0].used_wrong} of the ${systems[0].used} figures that the team used weren’t the ones in my answer key.`);
}

function buildResults() {
  buildSales();
  buildMixed();
  buildTrays();
}
