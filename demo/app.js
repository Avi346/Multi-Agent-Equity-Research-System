const ICONS = {
  confirmed: "M3 8.5l3.2 3.2L13 4.8",
  code: "M3 8.5l3.2 3.2L13 4.8",
  unconfirmed: "M3.5 8h9",
  rejected: "M4 4l8 8M12 4l-8 8",
  fold: "M4 6l4 4 4-4",
  send: "M8 13.5V3M3.5 7.5L8 3l4.5 4.5",
  down: "M8 2.5V13M3.5 8.5L8 13l4.5-4.5",
  back: "M13 8H3M7.5 3.5L3 8l4.5 4.5",
};
const DID_ICONS = { right: "confirmed", partly: "unconfirmed", missed: "rejected" };
const OUTCOMES = [["confirmed", "confirmed"], ["unconfirmed", "not confirmed"], ["rejected", "rejected"]];

// the two tests count an answer as right in different ways
const RIGHT_MEANS = {
  sales: "An answer for a company counts as right if it names the main reason and splits the change between the two reasons well enough, or if it says that a figure is missing from the filings and the checker has confirmed that.",
  mixed: "An answer counts as right only if every main fact is there and no number is wrong.",
};

const SITE = document.title;

let current = null;
let wanted = null;
// the part, the exact place and the link where the reader left the page
let left = null;
// where the question was on the page when it was clicked
let askedFrom = null;
let queue = Promise.resolve();
let shownSheet = null;

const byId = (id) => document.getElementById(id);
// "Jan–Mar", "one-time" and "page 10" never break across two lines
const unbroken = (text) => text.replace(/–|one-(?=time)/gi, "$&\u2060").replace(/page (?=\d)/g, "page\u00a0");
const isStill = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function scrollStyle() {
  if (isStill()) return "auto";
  return "smooth";
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = unbroken(text);
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

function textButton(className, text, action) {
  const button = el("button", className, text);
  button.type = "button";
  button.addEventListener("click", () => action(button));
  return button;
}

// read out by a screen reader, seen by nobody
function tell(text) {
  byId("news").textContent = unbroken(text);
}

// extra detail stays behind a "?" and opens on hover, tap or Enter; all of them share one box
const tip = el("div", "tip");
tip.popover = "auto";

function addHelp(button, text) {
  button.setAttribute("aria-label", "Help");
  const show = () => {
    tip.textContent = unbroken(text);
    if (!tip.matches(":popover-open")) tip.showPopover();
    const mark = button.getBoundingClientRect();
    let top = mark.bottom + 8;
    if (top + tip.offsetHeight + 8 > window.innerHeight) top = mark.top - tip.offsetHeight - 8;
    tip.style.left = Math.max(8, Math.min(mark.left, window.innerWidth - tip.offsetWidth - 8)) + "px";
    tip.style.top = Math.max(8, Math.min(top, window.innerHeight - tip.offsetHeight - 8)) + "px";
  };
  button.addEventListener("click", () => {
    show();
    tell(text);
  });
  button.addEventListener("pointerenter", (event) => { if (event.pointerType === "mouse") show(); });
  button.addEventListener("pointerleave", (event) => { if (event.pointerType === "mouse") tip.hidePopover(); });
}

// the "?" stays on the same line as the word before it
function withHelp(node, text) {
  const button = el("button", "help", "?");
  button.type = "button";
  const end = node.lastChild;
  if (end.nodeType === Node.TEXT_NODE) {
    const at = end.data.lastIndexOf(" ") + 1;
    const word = el("span", "keep", end.data.slice(at));
    end.data = end.data.slice(0, at);
    word.append(button);
    node.append(word);
  } else if (end.className === "keep") end.append(button);
  else node.append(button);
  addHelp(button, text);
  return node;
}

// "a {dal_np2|₹205 crore} loss" becomes text with a button for the number
function fill(node, text, story) {
  for (const part of text.split(/(\{\w+\|[^}]+\}[.,]?|one-time)/i)) {
    const token = part.match(/^\{(\w+)\|([^}]+)\}([.,]?)$/);
    if (token) {
      // the full stop or comma after a number never starts a new line
      const keep = el("span", "keep");
      keep.append(numberButton(story, token[1], token[2]), token[3]);
      node.append(keep);
    } else if (/^one-time$/i.test(part)) {
      // the narrowest tables undo this one, so it is a style and not a joined word
      const keep = el("span", "keep");
      keep.append(part);
      node.append(keep);
    } else if (part) node.append(part);
  }
  return node;
}

function numberButton(story, name, text) {
  // a preview only shows its numbers
  if (story.isPreview) {
    const number = el("span", "num", text);
    number.dataset.name = name;
    return number;
  }
  const button = textButton("num is-" + story.evidence[name].status, text, () => {
    if (story.isInStage && !isDrawer()) showInStage(story, name);
    else pick(story, name, button);
  });
  button.dataset.evidence = story.id + "/" + name;
  button.setAttribute("aria-pressed", "false");
  return button;
}

/* the figure in an answer */

function headCell(scope) {
  const cell = el("th");
  cell.scope = scope;
  return cell;
}

function tableOf(story) {
  const node = el("table");
  const head = el("tr");
  head.append(el("td"));
  for (const text of story.table.head.slice(1)) head.append(fill(headCell("col"), text, story));
  const top = el("thead");
  top.append(head);
  const body = el("tbody");
  for (const row of story.table.rows) {
    const line = el("tr");
    line.append(fill(headCell("row"), row[0], story));
    for (const text of row.slice(1)) line.append(fill(el("td"), text, story));
    if (row[0].length <= 11) line.firstChild.className = "keep";
    body.append(line);
  }
  node.append(top, body);
  return node;
}

function figureOf(story) {
  const node = el("figure");
  const caption = el("figcaption");
  const title = el("span", "", story.caption);
  caption.append(title);
  withHelp(title, story.caption_why);
  caption.append(textButton("link", "Copy for Excel", (button) => copyForExcel(story, button)));
  node.append(caption, tableOf(story));
  return node;
}

async function copyForExcel(story, button) {
  const text = story.excel.map((row) => row.join("\t")).join("\n");
  let isCopied = true;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const box = el("textarea", "hidden");
    box.value = text;
    document.body.append(box);
    box.select();
    isCopied = document.execCommand("copy");
    box.remove();
    button.focus();
  }
  button.textContent = "Copied with sources";
  if (!isCopied) button.textContent = "Copying is blocked here";
  setTimeout(() => { button.textContent = "Copy for Excel"; }, 2500);
}

/* the source of a number */

function markPressed(name) {
  for (const button of document.querySelectorAll(".num")) {
    button.setAttribute("aria-pressed", button.dataset.evidence === name);
  }
}

function pick(story, name, button) {
  showEvidence(story.evidence[name], story);
  markPressed(story.id + "/" + name);
  if (!button) return;
  openDesk(button);
  tellSource(story.evidence[name]);
}

// the sheet opens beside the number, so its title is read out
function tellSource(item) {
  let where = "";
  if (item.kind !== "sum") where = sourceOf(item).document + ". ";
  tell(`${item.label}. ${where}${item.check}.`);
}

// what the number is, then where it comes from
function heading(title, lines) {
  const node = el("div", "source");
  node.append(el("h2", "", title));
  for (const line of lines) node.append(el("p", "", line));
  return node;
}

// a new number or question scrolls away from an open tip
function closeTip() {
  if (tip.matches(":popover-open")) tip.hidePopover();
}

function sheetTable(sheet, item) {
  const table = el("table");
  const head = el("tr");
  for (const text of sheet.head) {
    // "June 30, 2026" may only break before the year
    const box = headCell("col");
    box.textContent = text.replace(/ (\d+,)/, "\u00a0$1");
    if (text.length <= 10) box.className = "keep";
    head.append(box);
  }
  const top = el("thead");
  top.append(head);
  const body = el("tbody");
  sheet.rows.forEach((row, r) => {
    const line = el("tr");
    if (r === item.row) line.className = "is-row";
    row.forEach((text, c) => {
      let box = el("td");
      if (c === 0) box = headCell("row");
      if (r === item.row && c === item.col + 1) box.append(el("mark", "", text));
      else box.textContent = text;
      line.append(box);
    });
    body.append(line);
  });
  table.append(top, body);
  return table;
}

function markIn(node, text, item) {
  node.append(text.slice(0, item.at), el("mark", "", item.mark), text.slice(item.at + item.mark.length));
  return node;
}

// a row of a table or chart as the first AI copied it, with the names around it where it copied those too
function cellRows(item) {
  const node = el("div", "cells");
  if (item.rows.length > 1) node.classList.add("is-table");
  item.rows.forEach((row, r) => {
    const line = el("p");
    row.forEach((text, c) => {
      if (r === item.row && c === item.col) line.append(markIn(el("span"), text, item));
      else if (text === "") line.append(el("span", "blank", "blank"));
      else line.append(el("span", "", text));
    });
    node.append(line);
  });
  return node;
}

function statusLine(item) {
  const status = el("p", "status");
  status.append(icon(item.status), withHelp(el("span", "", item.check), item.why));
  return status;
}

function sumBlock(item, story) {
  const block = el("div", "sum");
  let label = item.label;
  if (item.unit === "₹ crore") label += ", ₹ crore";
  block.append(heading(label, [item.company]), el("p", "sum-result", item.result));
  for (const line of item.lines) {
    if (line.before) block.append(el("p", "sum-word", line.before));
    const row = el("div", "sum-line");
    row.append(fill(el("span", "sum-value"), line.value, story), fill(el("span"), unbroken(line.text), story));
    block.append(row);
  }
  const under = el("div", "under");
  under.append(statusLine(item));
  block.append(under);
  return block;
}

function sourceOf(item) {
  if (item.kind === "row") return DEMO.sheets[item.sheet].source;
  return item.source;
}

function paperOf(item) {
  const paper = el("div", "paper");
  if (item.kind === "row") paper.append(sheetTable(DEMO.sheets[item.sheet], item));
  else if (item.kind === "cells") paper.append(cellRows(item));
  else paper.append(markIn(el("p", "quote"), item.text, item));
  return paper;
}

function underOf(item) {
  const link = el("a", "", "Open the filing");
  link.href = sourceOf(item).url;
  link.target = "_blank";
  link.rel = "noopener";
  const under = el("div", "under");
  under.append(statusLine(item), link);
  return under;
}

function fillSheet(box, item, story, isSame) {
  if (item.kind === "sum") {
    box.replaceChildren(sumBlock(item, story));
    return;
  }
  const source = sourceOf(item);
  const paper = paperOf(item);
  if (isSame) paper.classList.add("is-same");
  let company = source.company;
  if (item.covers) company += ", " + item.covers.toLowerCase();
  box.replaceChildren(heading(item.label, [company, source.document]), paper);
  if (item.note) box.append(el("p", "note", item.note));
  box.append(underOf(item));
  const hidden = box.querySelector("mark").getBoundingClientRect().right - paper.getBoundingClientRect().right;
  if (hidden > 0) paper.scrollLeft = hidden + 24;
}

function showEvidence(item, story) {
  closeTip();
  // the same page stays put and only the highlight moves; a new page flies out of its pile
  const isSame = item.kind === "row" && item.sheet === shownSheet;
  fillSheet(byId("evidence"), item, story, isSame);
  shownSheet = null;
  if (item.kind === "row") shownSheet = item.sheet;
  if (!isSame && !isDrawer()) flyIn(byId("desk"), spotOf(item));
}

// on small screens the desk is a drawer over the bottom of the page
function isDrawer() {
  return getComputedStyle(byId("desk")).position === "fixed";
}

function openDesk(button) {
  const desk = byId("desk");
  desk.classList.add("is-open");
  desk.scrollTop = 0;
  if (!isDrawer() || desk.contains(button)) return;
  // without this room the last lines of an answer could not scroll clear of the drawer
  const thread = byId("thread");
  thread.style.paddingBottom = desk.offsetHeight + "px";
  const hidden = button.getBoundingClientRect().bottom - (window.innerHeight - desk.offsetHeight) + 24;
  if (hidden > 0) thread.scrollBy({ top: hidden, behavior: scrollStyle() });
}

function closeDesk() {
  byId("desk").classList.remove("is-open", "is-low");
  byId("thread").style.paddingBottom = "";
  if (isHome()) light([]);
  if (isDrawer()) markPressed(null);
}

/* one question and its answer */

function wait(turn, ms) {
  if (turn.isSkipped) return Promise.resolve();
  return new Promise((resolve) => {
    turn.wake = resolve;
    setTimeout(resolve, ms);
  });
}

function skip(turn) {
  turn.isSkipped = true;
  turn.node.classList.add("is-instant");
  if (turn.wake) turn.wake();
}

function addStep(turn, text, detail) {
  const node = el("li", "step is-busy");
  const label = el("span", "step-text", text);
  if (detail) label.append(" ", el("span", "soft", detail));
  const squares = el("span", "squares");
  squares.setAttribute("aria-hidden", "true");
  node.append(el("span", "step-icon"), label, squares);
  turn.steps.append(node);
  return { node, label, squares, pages: [] };
}

function endStep(step, text) {
  step.node.classList.remove("is-busy");
  step.node.querySelector(".step-icon").replaceChildren(icon("confirmed"));
  if (text) step.label.textContent = text;
}

// each fact is a small square here and a page pulled out of the pile
function addSquare(step, place) {
  step.squares.append(el("i"));
  step.pages.push(pullPage(...place));
}

function showPage(turn, name) {
  if (name && !turn.isSkipped && !isDrawer()) pick(turn.story, name, null);
}

// researchers on different companies work side by side
async function readTogether(turn, rows) {
  const steps = rows.map((row) => addStep(turn, row.label, row.detail));
  const most = Math.max(...rows.map((row) => row.findings.length));
  for (let k = 0; k < most; k++) {
    for (let i = 0; i < rows.length; i++) {
      if (k >= rows[i].findings.length) continue;
      if (k === 0) showPage(turn, rows[i].show);
      addSquare(steps[i], rows[i].places[k]);
      if (k === 0) await wait(turn, 420);
      else await wait(turn, 90);
      if (k === rows[i].findings.length - 1) endStep(steps[i]);
    }
  }
  return steps;
}

// one researcher opens its filings one after another
async function readInOrder(turn, rows) {
  const steps = [];
  for (const row of rows) {
    const step = addStep(turn, row.label, row.detail);
    steps.push(step);
    showPage(turn, row.show);
    await wait(turn, 600);
    for (let k = 0; k < row.findings.length; k++) {
      addSquare(step, row.places[k]);
      await wait(turn, 110);
    }
    endStep(step);
  }
  return steps;
}

async function checkFindings(turn, rows, steps) {
  const step = addStep(turn, "Another AI, the checker, looks each one up again");
  await wait(turn, 500);
  const counts = { confirmed: 0, unconfirmed: 0, rejected: 0 };
  for (let i = 0; i < rows.length; i++) {
    for (let k = 0; k < rows[i].findings.length; k++) {
      const outcome = rows[i].findings[k];
      steps[i].squares.children[k].className = "is-" + outcome;
      markPage(steps[i].pages[k], outcome);
      counts[outcome] += 1;
      await wait(turn, 90);
    }
  }
  const parts = [];
  for (const [name, words] of OUTCOMES) if (counts[name]) parts.push(`${counts[name]} ${words}`);
  endStep(step, parts.join(", "));
}

async function play(turn) {
  const work = turn.story.work;
  byId("desk").classList.add("is-reading");
  await wait(turn, 350);
  const plan = addStep(turn, work.plan);
  await wait(turn, 650);
  endStep(plan);
  let read = readInOrder;
  if (work.is_team) read = readTogether;
  const steps = await read(turn, work.rows);
  await checkFindings(turn, work.rows, steps);
  if (work.is_calculated) {
    const sum = addStep(turn, "Code does the maths");
    await wait(turn, 550);
    endStep(sum);
  }
  await wait(turn, 250);
  byId("desk").classList.remove("is-reading");
  showAnswer(turn);
}

function counted(number, word) {
  if (number === 1) return "1 " + word;
  return `${number} ${word}s`;
}

// how each kind of fact was confirmed
function confirmedWords({ numeric, quote, not_disclosed }) {
  const parts = [];
  if (numeric) parts.push(`${counted(numeric, "figure")} that the checker found too`);
  if (quote) parts.push(`${counted(quote, "quote")} that code found on the page`);
  if (not_disclosed) parts.push(`${counted(not_disclosed, "gap")} where the checker found no figure either`);
  if (!parts.length) return "The checker confirmed none of them, so none went into the answer.";
  return `The answer uses only what was confirmed: ${parts.join(", ")}.`;
}

function foldLine(turn) {
  const { confirmed, findings } = turn.story.work;
  const total = confirmed.numeric + confirmed.quote + confirmed.not_disclosed;
  const button = textButton("fold", `${total} of ${findings} facts were confirmed`, () => {
    const isOpen = turn.node.classList.toggle("is-folded") === false;
    button.setAttribute("aria-expanded", isOpen);
  });
  button.append(icon("fold"));
  button.setAttribute("aria-expanded", "false");
  const line = el("div", "fold-line");
  line.append(button);
  let who = "An AI reader";
  if (turn.story.answered_by) who = "One agent";
  return withHelp(line, who + " copied these from the filings. Another AI, the checker, then looked for each figure without being told what the first one had found. " + confirmedWords(confirmed));
}

// figures the second AI did not confirm stand apart from the answer, each with its page
function foundList(story) {
  const node = el("section", "found");
  node.append(withHelp(el("h3", "", "Found but not confirmed"), "The checker didn’t find these figures or found something else, so they were left out of the answer. Some of them were right, and the checker was wrong. Click on one to see its page."));
  const list = el("ul");
  for (const row of story.found) {
    const item = el("li");
    let result = el("span", "soft result", row.checker);
    result.prepend(icon(story.evidence[row.evidence].status));
    if (row.wrong) {
      result = withHelp(el("span", "soft result is-wrong", row.wrong.text), row.wrong.why);
      result.prepend(icon("rejected"));
    }
    item.append(el("span", "", row.label), numberButton(story, row.evidence, row.text), result);
    list.append(item);
  }
  node.append(list);
  return node;
}

// the same question in the saved runs of the team, one agent and RAG
function systemsList(story) {
  const node = el("section", "others");
  node.append(withHelp(el("h3", "", "How the three systems did"), "The team, one agent and RAG got this same question and the same filings. " + RIGHT_MEANS[story.test]));
  const list = el("ul");
  for (const row of story.systems) {
    const name = el("strong", "", row.name);
    name.prepend(icon(DID_ICONS[row.mark]));
    const item = el("li");
    item.append(name, el("span", "soft", row.text));
    list.append(item);
  }
  node.append(list);
  return node;
}

function noteAbove(mark, { text, why }) {
  const note = el("p", "wrong is-" + mark);
  note.append(icon(mark), withHelp(el("span", "", text), why));
  return note;
}

function showAnswer(turn) {
  const story = turn.story;
  const answer = el("div", "answer");
  let news = "";
  if (story.wrong) {
    answer.append(noteAbove(story.wrong.mark, story.wrong));
    news = story.wrong.text + ". ";
  }
  if (story.answered_by) {
    answer.append(noteAbove("confirmed", story.answered_by));
    news = story.answered_by.text + ". ";
  }
  const headline = fill(el("p", "headline"), story.answer, story);
  answer.append(headline);
  if (story.table) answer.append(figureOf(story));
  if (story.lines.length) {
    const lines = el("div", "lines");
    for (const line of story.lines) lines.append(withHelp(fill(el("p", "soft"), line.text, story), line.why));
    answer.append(lines);
  }
  if (story.found.length) answer.append(foundList(story));
  answer.append(systemsList(story));
  turn.node.querySelector(".work").prepend(foldLine(turn));
  turn.node.classList.add("is-folded");
  turn.node.append(answer);
  if (!isDrawer()) pick(story, story.first, null);
  tell(news + headline.textContent);
}

// an arrow and a fade say that an answer goes on below the edge
function markMore() {
  const thread = byId("thread");
  const hasMore = thread.scrollHeight - thread.scrollTop - thread.clientHeight > 24;
  byId("more").hidden = !hasMore;
  thread.classList.toggle("has-more", hasMore);
}

const sizes = new ResizeObserver(markMore);

function addTurn(story) {
  const node = el("article", "turn");
  node.id = "turn-" + story.id;
  const question = el("h2", "question", story.question);
  question.tabIndex = -1;
  const work = el("div", "work");
  const folder = el("div", "folder");
  const steps = el("ol", "steps");
  folder.append(steps);
  work.append(folder);
  node.append(question, work);
  byId("thread").append(node);
  sizes.observe(node);
  const turn = { story, node, steps, isSkipped: false, wake: null };
  if (isStill()) skip(turn);
  return turn;
}

function showTurn(node, isFirst) {
  let behavior = scrollStyle();
  if (isFirst) behavior = "auto";
  node.querySelector(".question").focus({ preventScroll: true });
  node.scrollIntoView({ block: "start", behavior });
  if (isFirst) carryFact(askedFrom, node.querySelector(".question"));
  askedFrom = null;
}

/* moving around */

function nameTab(part) {
  document.title = SITE;
  if (part) document.title = `${part} – ${SITE}`;
}

function isHome() {
  return document.body.classList.contains("is-home");
}

function setHome(isOn) {
  document.body.classList.toggle("is-home", isOn);
  byId("home").inert = !isOn;
  byId("chat").inert = isOn;
}

function scrollToPlace(chapter, kept, behavior) {
  if (kept) byId("home").scrollTo({ top: kept.top, behavior });
  else scrollToChapter(chapter, behavior);
}

function showHome(chapter) {
  let behavior = "instant";
  if (isHome() && shownChapter !== null) behavior = scrollStyle();
  // the browser remembers the exact place for a page it goes back to; a link has none and opens the part from its beginning
  const kept = history.state;
  const isReturn = kept && left && !isHome();
  setHome(true);
  closeDesk();
  closeTip();
  putPagesBack();
  shownSheet = null;
  if (behavior === "instant") showChapter(chapter);
  scrollToPlace(chapter, kept, behavior);
  if (isReturn) left.link.focus({ preventScroll: true });
  else {
    // without this the arrow keys and Space scroll nothing until the first click
    const part = chapterNode(chapter);
    part.tabIndex = -1;
    part.focus({ preventScroll: true });
  }
  followScroll();
  // the page is taller until its own font has loaded
  if (behavior === "instant") document.fonts.ready.then(() => { if (wanted === chapter) scrollToPlace(chapter, kept, behavior); });
}

function goBack() {
  if (left) history.pushState({ top: left.top }, "", "#" + left.name);
  else history.pushState(null, "", "#");
  goTo(location.hash.slice(1));
}

function questionLink(story, className, text) {
  const link = el("a", className, text);
  link.href = "#" + story.id;
  return link;
}

// the camera flies to the piles this question reads, and the rest sink into the floor
function showPiles(story) {
  putPagesBack();
  showNames(true);
  light([]);
  lookAt(story.id, story.id, 0);
}

function showPages(story) {
  for (const row of story.work.rows) {
    row.places.forEach((place, k) => pullPage(...place, row.findings[k]));
  }
}

function showSkip(turn) {
  byId("dock").replaceChildren(textButton("chip", "Skip to the answer", () => skip(turn)));
}

function showNext() {
  const dock = byId("dock");
  // whoever pressed Skip goes on from the next question
  const hadFocus = dock.contains(document.activeElement);
  const left = DEMO.stories.filter((story) => !byId("turn-" + story.id));
  if (!left.length) {
    const again = el("a", "chip", "Start again");
    again.href = "#";
    // only this ends the chat, so the Back button never loses it
    again.addEventListener("click", () => {
      byId("thread").replaceChildren();
      dock.replaceChildren();
    });
    dock.replaceChildren(again);
    if (hadFocus) again.focus();
    return;
  }
  dock.replaceChildren(el("span", "soft", "Ask about"));
  // one row of them, the rest are on the Questions page
  for (const story of left.slice(0, 3)) {
    const link = questionLink(story, "chip", story.topic);
    link.setAttribute("aria-label", "Ask about " + story.topic);
    dock.append(link);
  }
  if (left.length > 3) {
    const all = el("a", "", "All questions");
    all.href = "#ask";
    dock.append(all);
  }
  if (hadFocus) dock.querySelector("a").focus();
}

async function open(id) {
  const story = DEMO.stories.find((item) => item.id === id);
  if (!story) {
    if (isChapter(id)) showHome(id);
    else showHome("");
    return;
  }
  const isFirst = !byId("thread").children.length;
  setHome(false);
  byId("back-text").textContent = "Go to the start";
  if (left) byId("back-text").textContent = "Go back";
  closeDesk();
  const old = byId("turn-" + id);
  shownSheet = null;
  showChapter(null);
  nameTab(story.topic[0].toUpperCase() + story.topic.slice(1));
  showPiles(story);
  if (old) {
    showPages(story);
    showTurn(old, false);
    if (!isDrawer()) pick(story, story.first, null);
    return;
  }
  current = addTurn(story);
  showSkip(current);
  showTurn(current.node, isFirst);
  await play(current);
  current = null;
  showNext();
}

// asking something else ends the replay on screen; only the last question asked is opened
function goTo(id) {
  if (id === wanted) return;
  if (isHome() && isChapter(wanted)) left = { name: wanted, top: byId("home").scrollTop, link: document.activeElement };
  wanted = id;
  if (current) skip(current);
  queue = queue.then(() => {
    if (id === wanted) return open(id);
  });
}

// the piles a question reads light up
function lightOnHover(link, story) {
  const show = () => light(pilesOf(story));
  link.addEventListener("pointerenter", show);
  link.addEventListener("focus", () => { if (link.matches(":focus-visible")) show(); });
  link.addEventListener("pointerleave", () => light([]));
  link.addEventListener("blur", () => light([]));
}

// a question that looks like a message ready to send
function bubble(story) {
  const link = questionLink(story, "bubble", "");
  const [before, after] = story.question.split(story.name);
  const text = el("span", "", before);
  text.append(el("strong", "", story.name), unbroken(after));
  const send = el("span", "send");
  send.append(icon("send"));
  link.append(text, send);
  link.addEventListener("click", () => { askedFrom = link.getBoundingClientRect(); });
  lightOnHover(link, story);
  return link;
}

function buildQuestions() {
  byId("first-question").append(bubble(DEMO.stories[0]));
  for (const story of DEMO.stories) {
    const item = el("li");
    item.append(bubble(story));
    byId("questions").append(item);
  }
}

function start() {
  document.body.append(tip);
  // a tip stands beside its "?", so it goes when the page moves
  document.addEventListener("scroll", closeTip, { capture: true, passive: true });
  buildQuestions();
  buildGuide();
  for (const button of document.querySelectorAll("[data-help]")) addHelp(button, button.dataset.help);
  byId("close").addEventListener("click", closeDesk);
  byId("back").prepend(icon("back"));
  byId("back").addEventListener("click", goBack);
  const thread = byId("thread");
  byId("more").append(icon("down"));
  byId("more").addEventListener("click", () => thread.scrollBy({ top: thread.clientHeight * 0.7, behavior: scrollStyle() }));
  thread.addEventListener("scroll", markMore, { passive: true });
  sizes.observe(thread);
  document.addEventListener("keydown", (event) => {
    // the first Escape only closes an open tip
    if (event.key === "Escape" && !document.querySelector(".tip:popover-open")) closeDesk();
  });
  window.addEventListener("hashchange", () => goTo(location.hash.slice(1)));
  goTo(location.hash.slice(1));
}

if (typeof DEMO === "undefined") {
  byId("first-question").textContent = "The saved answers didn’t load. Please refresh the page.";
  document.querySelector(".try").remove();
} else {
  start();
}
