"use strict";
const report = JSON.parse(document.getElementById("data").textContent);
const byId = (id) => document.getElementById(id);
const tree = byId("tree");
const content = byId("content");
const viewer = byId("viewer");
const listings = new Set(report.listings);
const live = Boolean(report.token);
const statuses = new Map(report.urls);
let selected = null;
let current = null;
let needle = "";
let view = "all";
let mode = "pretty";
let filter = "all";
let size = 15;
let request = 0;
let downloads = {};
let analysis = {};
let job = null;

const SECTIONS = [
  ["users", "Possible users", ["Author", "Artist", "XPAuthor", "LastModifiedBy"]],
  ["software", "Software", ["Creator", "Producer", "Software"]],
  ["comments", "Comments", ["comment", "Comment", "Description", "ImageDescription", "UserComment", "XPComment", "XPSubject", "XPKeywords", "Subject", "Keywords"]],
  ["coordinates", "Files with GPS coordinates", ["Location"]],
];

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function readable(text) {
  try {
    return decodeURI(text).replace(/[\p{Cc}\p{Cf}]/gu, (character) => encodeURIComponent(character));
  } catch (error) {
    return text;
  }
}

function newNode(name) {
  return { name, children: new Map(), pages: [], index: null, total: 0 };
}

function buildModel(urls) {
  const root = newNode("");
  urls.forEach((url) => {
    const parsed = new URL(url);
    let node = root;
    [parsed.origin, ...parsed.pathname.split("/").filter(Boolean)].forEach((segment) => {
      if (!node.children.has(segment)) node.children.set(segment, newNode(segment));
      node = node.children.get(segment);
      node.total += 1;
    });
    const page = { url, status: statuses.get(url), query: parsed.search };
    if (parsed.pathname.endsWith("/") && !parsed.search) node.index = page;
    else node.pages.push(page);
  });
  return root;
}

function pill(status) {
  const known = /^\d+$/.test(status) ? " s" + status[0] : status === "error" ? " serror" : "";
  return element("span", "pill" + known, /^\d+$|^error$/.test(status) ? status : "—");
}

function createItem(label, page, node, level) {
  const item = element("div", node ? "item folder" : "item");
  const row = element("div", "row");
  row.setAttribute("role", "treeitem");
  row.style.setProperty("--level", level);
  row.append(element("span", "arrow", node ? "▸" : ""));
  if (page) {
    row.append(pill(page.status));
    row.title = page.url + " (" + page.status + ")";
  }
  row.append(element("span", "name", readable(label)));
  if (page && listings.has(page.url)) {
    row.classList.add("listing");
    row.append(element("span", "badge", "DIRECTORY LISTING"));
  }
  if (node) {
    row.append(element("span", "count", String(node.total)));
    row.setAttribute("aria-expanded", "false");
  }
  item.append(row);
  item.page = page;
  item.model = node;
  item.level = level;
  if (live && !node && page && report.kinds[page.url] && (filter === "images" || filter === "pdfs")) {
    const button = element("button", "action");
    row.insertBefore(button, row.querySelector(".name"));
    refreshAction(button);
  }
  return item;
}

function toItem(node, level) {
  const pages = node.index ? [node.index, ...node.pages] : node.pages;
  if (!node.children.size && pages.length === 1) {
    const page = pages[0];
    return createItem(node.name + (page === node.index ? "/" : page.query), page, null, level);
  }
  return createItem(node.name + "/", node.index, node, level);
}

function childItems(node, level) {
  const pages = node.pages.map((page) => createItem(page.query || node.name, page, null, level));
  const folders = [...node.children.values()].sort((a, b) =>
    (b.children.size > 0) - (a.children.size > 0) || readable(a.name).localeCompare(readable(b.name)));
  return pages.concat(folders.map((folder) => toItem(folder, level)));
}

function setExpanded(item, open) {
  if (!item.model) return;
  let kids = item.children[1];
  if (!kids) {
    if (!open) return;
    kids = element("div", "kids");
    kids.setAttribute("role", "group");
    kids.append(...childItems(item.model, item.level + 1));
    item.append(kids);
  }
  kids.hidden = !open;
  item.querySelector(".arrow").textContent = open ? "▾" : "▸";
  item.firstChild.setAttribute("aria-expanded", String(open));
}

function expandAll(item) {
  if (!item.model) return;
  setExpanded(item, true);
  [...item.children[1].children].forEach(expandAll);
}

function isOpen(item) {
  return item.firstChild.getAttribute("aria-expanded") === "true";
}

function parentItem(item) {
  return item.parentElement === tree ? null : item.parentElement.parentElement;
}

function nextItem(item) {
  if (isOpen(item) && item.children[1].firstChild) return item.children[1].firstChild;
  for (let node = item; node; node = parentItem(node)) {
    if (node.nextElementSibling) return node.nextElementSibling;
  }
  return null;
}

function previousItem(item) {
  let node = item.previousElementSibling;
  if (!node) return parentItem(item);
  while (isOpen(node) && node.children[1].lastChild) node = node.children[1].lastChild;
  return node;
}

function select(item) {
  if (!item) return;
  if (selected) selected.firstChild.classList.remove("selected");
  selected = item;
  item.firstChild.classList.add("selected");
  item.firstChild.scrollIntoView({ block: "nearest" });
  showResponse(item.page);
}

async function inflate(data) {
  const bytes = Uint8Array.from(atob(data), (character) => character.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).text();
}

function headLines(head) {
  return head.split("\n").map((line, index) => {
    const separator = line.indexOf(":");
    if (index === 0 || separator < 0) return [["status-line", line]];
    return [["header-name", line.slice(0, separator + 1)], ["", line.slice(separator + 1)]];
  });
}

function tokenize(source) {
  const pattern = /<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<\?[\s\S]*?\?>|<\/?[A-Za-z!][^\s/>]*(?:"[^"]*"|'[^']*'|[^'">])*>/g;
  const tokens = [];
  let position = 0;
  for (const match of source.matchAll(pattern)) {
    if (match.index > position) tokens.push({ text: source.slice(position, match.index) });
    tokens.push({ text: match[0], markup: true });
    position = match.index + match[0].length;
  }
  if (position < source.length) tokens.push({ text: source.slice(position) });
  return tokens;
}

function indent(tokens, html) {
  const voids = /^<(area|base|br|col|embed|hr|img|input|link|meta|source|track|wbr)\b/i;
  const verbatim = /^<(script|style|pre|textarea)\b/i;
  const output = [];
  let depth = 0;
  let raw = null;
  tokens.forEach((token) => {
    if (raw) {
      output.push(token);
      if (token.markup && token.text.toLowerCase().startsWith("</" + raw)) {
        raw = null;
        depth = Math.max(0, depth - 1);
      }
      return;
    }
    const text = token.text.trim();
    if (!text) return;
    const closing = token.markup && text.startsWith("</");
    if (closing) depth = Math.max(0, depth - 1);
    output.push({ text: (output.length ? "\n" : "") + "  ".repeat(Math.min(depth, 20)) });
    output.push({ text, markup: token.markup });
    if (!token.markup || closing) return;
    const opened = html && verbatim.exec(text);
    if (opened) raw = opened[1].toLowerCase();
    const standalone = text.startsWith("<!") || text.startsWith("<?") || text.endsWith("/>") || (html && voids.test(text));
    if (!standalone) depth += 1;
  });
  return output;
}

function markupParts(text) {
  if (text.startsWith("<!--")) return [["comment", text]];
  if (text.startsWith("<![")) return [["value", text]];
  const name = /^<[\/?]?[^\s\/>]*/.exec(text)[0];
  const parts = [["tag", name]];
  const attributes = /(\s+|[\/?]?>)|([^\s=\/>"']+)|(=\s*)("[^"]*"|'[^']*'|[^\s>]*)|([\s\S])/g;
  for (const match of text.slice(name.length).matchAll(attributes)) {
    if (match[1]) parts.push([match[1].includes(">") ? "tag" : "", match[1]]);
    else if (match[2]) parts.push(["attribute", match[2]]);
    else if (match[3]) parts.push(["", match[3]], ["value", match[4]]);
    else parts.push(["", match[5]]);
  }
  return parts;
}

function bodyLines(body, type) {
  let parts = [["", body]];
  if (mode === "pretty" && type.includes("json")) {
    try {
      parts = [["", JSON.stringify(JSON.parse(body), null, 2)]];
    } catch (error) {
      parts = [["", body]];
    }
  } else if (mode === "pretty" && /html|xml/.test(type)) {
    parts = indent(tokenize(body), type.includes("html"))
      .flatMap((token) => (token.markup ? markupParts(token.text) : [["", token.text]]));
  }
  const lines = [[]];
  parts.forEach(([className, text]) => {
    text.split(/\r?\n/).forEach((piece, index) => {
      if (index) lines.push([]);
      if (piece) lines[lines.length - 1].push([className, piece]);
    });
  });
  return lines;
}

function findRanges(text) {
  const ranges = [];
  for (const value of new Set([needle, needle.replaceAll("&", "&amp;")])) {
    for (let at = value ? text.indexOf(value) : -1; at >= 0; at = text.indexOf(value, at + value.length)) {
      ranges.push([at, at + value.length]);
    }
  }
  return ranges.sort((a, b) => a[0] - b[0]);
}

function fillLine(line, parts) {
  const ranges = needle ? findRanges(parts.map(([, text]) => text).join("")) : [];
  let offset = 0;
  parts.forEach(([className, text]) => {
    const holder = className ? element("span", className) : line;
    let position = 0;
    ranges.forEach(([start, end]) => {
      const from = Math.max(start - offset, position);
      const to = Math.min(end - offset, text.length);
      if (from >= to) return;
      holder.append(text.slice(position, from), element("mark", "", text.slice(from, to)));
      position = to;
    });
    holder.append(text.slice(position));
    if (className) line.append(holder);
    offset += text.length;
  });
}

function renderLines(lines) {
  const fragment = document.createDocumentFragment();
  lines.forEach((parts, index) => {
    const line = element("div", "line");
    line.dataset.number = index + 1;
    fillLine(line, parts);
    fragment.append(line);
  });
  return fragment;
}

function api(path, url, options) {
  const query = new URLSearchParams({ token: report.token, url: url || "" });
  return fetch("/api/" + path + "?" + query, options).then(async (response) => {
    const value = await response.json();
    if (!response.ok) throw new Error(value.error);
    return value;
  });
}

function refreshAction(button) {
  const item = button.closest(".item");
  const saved = Boolean(downloads[item.page.url]);
  button.textContent = saved ? "✕ Delete" : "↓ Download";
  button.dataset.action = saved ? "delete" : "download";
}

function updateActions(page) {
  const saved = page ? downloads[page.url] : null;
  byId("extract").disabled = !live;
  byId("download").disabled = !live || Boolean(saved);
  byId("remove").disabled = !saved;
  byId("message").textContent = !live
    ? "To download files and read metadata, run: urlfckr --view <this report>"
    : saved ? "Saved to " + saved.path : "";
}

function mapLink(coordinates) {
  const link = element("a", "", coordinates + " — open in Google Maps ↗");
  link.href = "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(coordinates);
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function isCoordinates(value) {
  return /^-?\d+\.\d+,-?\d+\.\d+$/.test(value);
}

function showTable(values) {
  byId("metadata").replaceChildren(...Object.entries(values).map(([name, value]) => {
    const row = element("tr");
    const cell = element("td");
    cell.append(name === "Location" && isCoordinates(value) ? mapLink(value) : value);
    row.append(element("th", "", name), cell);
    return row;
  }));
  byId("metadata").hidden = false;
}

function showMedia(page) {
  const kind = page ? report.kinds[page.url] : undefined;
  byId("media").hidden = !kind;
  byId("metadata").hidden = true;
  byId("metadata").replaceChildren();
  byId("preview").hidden = true;
  byId("preview").removeAttribute("src");
  if (!kind) return;
  updateActions(page);
  if (analysis[page.url]) showTable(analysis[page.url]);
  if (kind === "image") {
    byId("preview").hidden = false;
    byId("preview").src = live ? "/api/preview?" + new URLSearchParams({ token: report.token, url: page.url }) : page.url;
  }
}

async function showMetadata() {
  const page = current;
  if (!page) return;
  byId("message").textContent = "Reading metadata…";
  try {
    const values = await api("metadata", page.url);
    analysis[page.url] = values;
    if (current !== page) return;
    updateActions(page);
    showTable(values);
    updateAnalysisBar();
  } catch (error) {
    byId("message").textContent = error.message;
  }
}

async function changeDownload(action, url) {
  byId("message").textContent = action === "download" ? "Downloading…" : "Deleting…";
  try {
    downloads = await api(action, url, { method: "POST" });
    tree.querySelectorAll(".action").forEach(refreshAction);
    updateActions(current);
  } catch (error) {
    byId("media").hidden = false;
    byId("message").textContent = error.message;
  }
}

function showSources(page) {
  const sources = (page && report.sources[page.url]) || [];
  byId("found").hidden = !sources.length;
  byId("found").replaceChildren(...sources.map(([source, origin, literal]) => {
    const button = element("button", "source");
    const where = origin === "parent" ? "Parent folder of " : "Found in ";
    button.append(where, element("b", "", readable(source)));
    if (origin !== "parent") button.append(" · " + origin + " · " + literal);
    button.addEventListener("click", () => {
      needle = origin === "parent" ? "" : literal;
      if (needle) {
        view = "all";
        document.querySelectorAll("[data-view]").forEach((other) => other.setAttribute("aria-selected", String(other.dataset.view === view)));
      }
      showResponse({ url: source, status: statuses.get(source) }, needle);
    });
    return button;
  }));
}

function setTools(visible) {
  document.querySelectorAll(".tools").forEach((group) => {
    group.hidden = !visible;
  });
}

async function showResponse(page, highlight = "") {
  const ticket = ++request;
  needle = highlight;
  current = page;
  const response = page ? report.responses[page.url] : undefined;
  byId("findings").hidden = true;
  byId("panel-title").textContent = "Response";
  byId("open").hidden = false;
  setTools(Boolean(response && (response.head || response.body)));
  byId("open").disabled = !page;
  byId("address").textContent = page ? readable(page.url) : "Select a URL in the site map.";
  byId("address").title = page ? page.url : "";
  byId("meta").textContent = "";
  content.replaceChildren();
  viewer.scrollTop = 0;
  showSources(page);
  showMedia(page);
  if (!page) return;
  if (!response) {
    if (!report.kinds[page.url]) content.append(renderLines([[["note", "No saved response (status: " + page.status + ")."]]]));
    return;
  }
  const type = (/^content-type:(.*)$/im.exec(response.head) || ["", ""])[1].trim().toLowerCase();
  let body = "";
  if (response.body) {
    try {
      body = await inflate(response.body);
    } catch (error) {
      body = "This browser could not decompress the body.";
    }
  }
  if (ticket !== request) return;
  byId("meta").textContent = [type, body && body.length.toLocaleString("en") + " chars"].filter(Boolean).join(" · ");
  let lines = view !== "body" && response.head ? headLines(response.head) : [];
  if (view !== "head" && body) lines = lines.concat(lines.length ? [[]] : [], bodyLines(body, type));
  if (response.note) lines = lines.concat([[]], [[["note", response.note]]]);
  content.replaceChildren(renderLines(lines));
  if (!needle) return;
  const mark = content.querySelector("mark");
  if (mark) mark.scrollIntoView({ block: "center" });
  else byId("meta").textContent = "The value does not appear literally in this view.";
}

function matches(name) {
  if (name === "listings") return report.listings;
  const kind = name === "images" ? "image" : "pdf";
  return report.urls.map(([url]) => url).filter((url) => report.kinds[url] === kind);
}

function drawTree() {
  selected = null;
  if (filter === "listings") {
    tree.replaceChildren(...matches(filter).map((url) => createItem(url, { url, status: statuses.get(url) }, null, 0)));
  } else {
    const urls = filter === "all" ? report.urls.map(([url]) => url) : matches(filter);
    tree.replaceChildren(...[...buildModel(urls).children.values()].map((node) => toItem(node, 0)));
    if (filter !== "all") [...tree.children].forEach(expandAll);
    else if (tree.childElementCount === 1) setExpanded(tree.firstElementChild, true);
  }
  byId("expand").disabled = byId("collapse").disabled = filter === "listings";
  tree.scrollTop = 0;
}

function updateAnalysisBar() {
  const relevant = live && (filter === "images" || filter === "pdfs");
  byId("analysis").hidden = !relevant;
  if (!relevant) return;
  const urls = matches(filter);
  const done = urls.filter((url) => analysis[url]).length;
  const running = Boolean(job);
  byId("analyze").disabled = running || done === urls.length;
  byId("analyze").textContent = done && done < urls.length ? "Resume analysis" : "Analyze all";
  byId("pause").disabled = byId("stop").disabled = !running;
  byId("pause").textContent = job && job.paused ? "Continue" : "Pause";
  byId("progress").max = urls.length || 1;
  byId("progress").value = done;
  const failed = job && job.failed ? " · " + job.failed + " failed" : "";
  byId("progress-text").textContent = done + "/" + urls.length + failed;
}

async function analyze() {
  const urls = matches(filter).filter((url) => !analysis[url]);
  const running = { paused: false, stopped: false, failed: 0 };
  job = running;
  updateAnalysisBar();
  for (const url of urls) {
    while (running.paused && !running.stopped) await new Promise((resolve) => setTimeout(resolve, 200));
    if (running.stopped) break;
    try {
      analysis[url] = await api("metadata", url);
    } catch (error) {
      running.failed += 1;
    }
    updateAnalysisBar();
    if (!byId("findings").hidden) renderFindings();
  }
  job = null;
  updateAnalysisBar();
  if (running.failed) byId("progress-text").textContent += " · " + running.failed + " failed";
}

function saveList(name, lines) {
  const link = element("a");
  link.href = URL.createObjectURL(new Blob([lines.join("\n") + "\n"], { type: "text/plain" }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

let findingsKind = null;
let findingsCategory = "all";
let findingsScope = "all";
const collapsedSections = new Set();

function sectionsFor(kind) {
  const urls = matches(kind).filter((url) => analysis[url]);
  return SECTIONS.map(([id, title, keys]) => ({
    id,
    title,
    found: urls.flatMap((url) => keys.filter((key) => analysis[url][key]).map((key) => [url, analysis[url][key]])),
  })).filter((section) => section.found.length);
}

function uniqueRows(found) {
  const map = new Map();
  found.forEach(([url, value]) => {
    if (!map.has(value)) map.set(value, []);
    map.get(value).push(url);
  });
  return [...map.entries()];
}

function renderFindingRow(id, value) {
  const detail = id === "coordinates" && isCoordinates(value) ? mapLink(value) : value;
  return detail;
}

function renderSection(section) {
  const box = element("div", "finding-section");
  const heading = element("h3");
  const collapsed = collapsedSections.has(section.id);
  const rows = findingsScope === "unique" ? uniqueRows(section.found) : section.found;
  const toggle = element("button", "section-toggle");
  toggle.append(element("span", "arrow", collapsed ? "▸" : "▾"), title(section.title, rows.length));
  toggle.addEventListener("click", () => {
    if (collapsed) collapsedSections.delete(section.id);
    else collapsedSections.add(section.id);
    renderFindings();
  });
  heading.append(toggle);
  if (findingsScope === "unique") {
    const save = element("button", "", "Save .txt");
    save.addEventListener("click", () => {
      const checked = [...box.querySelectorAll("input:checked")].map((input) => input.value);
      saveList(findingsKind + "_" + section.id + ".txt", checked);
    });
    heading.append(save);
  }
  box.append(heading);
  if (collapsed) return box;
  if (findingsScope === "unique") {
    const list = element("div", "finding-list");
    rows.forEach(([value, urls]) => {
      const row = element("label", "finding-row");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = true;
      input.value = value;
      row.append(input, renderFindingRow(section.id, value), element("span", "count", String(urls.length)));
      list.append(row);
    });
    box.append(list);
  } else {
    const table = element("table");
    rows.forEach(([url, value]) => {
      const row = element("tr");
      const cell = element("td");
      const file = element("button", "file", readable(url));
      file.addEventListener("click", () => showResponse({ url, status: statuses.get(url) }));
      cell.append(file);
      const detail = element("td");
      detail.append(renderFindingRow(section.id, value));
      row.append(detail, cell);
      table.append(row);
    });
    box.append(table);
  }
  return box;
}

function title(text, count) {
  return document.createTextNode(text + " (" + count + ")");
}

function renderFindings() {
  const sections = sectionsFor(findingsKind);
  const total = matches(findingsKind).filter((url) => analysis[url]).length;
  byId("address").textContent = "Findings in " + total + " analyzed " + (findingsKind === "images" ? "images" : "PDF files");
  const panel = byId("findings");
  panel.replaceChildren();
  panel.hidden = false;

  const categories = element("span", "group");
  const allButton = element("button", "", "All");
  allButton.setAttribute("aria-selected", String(findingsCategory === "all"));
  allButton.addEventListener("click", () => {
    findingsCategory = "all";
    renderFindings();
  });
  categories.append(allButton);
  sections.forEach((section) => {
    const button = element("button", "", section.title + " (" + section.found.length + ")");
    button.setAttribute("aria-selected", String(findingsCategory === section.id));
    button.addEventListener("click", () => {
      findingsCategory = section.id;
      renderFindings();
    });
    categories.append(button);
  });

  const scopes = element("span", "group");
  [["all", "All entries"], ["unique", "Unique"]].forEach(([id, label]) => {
    const button = element("button", "", label);
    button.setAttribute("aria-selected", String(findingsScope === id));
    button.addEventListener("click", () => {
      findingsScope = id;
      renderFindings();
    });
    scopes.append(button);
  });

  const toolbar = element("div", "finding-toolbar");
  toolbar.append(categories, scopes);
  panel.append(toolbar);
  sections
    .filter((section) => findingsCategory === "all" || findingsCategory === section.id)
    .forEach((section) => panel.append(renderSection(section)));
}

function showFindings() {
  findingsKind = filter;
  findingsCategory = "all";
  findingsScope = "all";
  collapsedSections.clear();
  request += 1;
  current = null;
  setTools(false);
  byId("panel-title").textContent = "Findings";
  byId("media").hidden = byId("found").hidden = true;
  byId("open").hidden = true;
  byId("meta").textContent = "";
  content.replaceChildren();
  renderFindings();
}

function openSite() {
  if (current) window.open(current.url, "_blank", "noopener,noreferrer");
}

function setSize(value) {
  size = Math.min(32, Math.max(10, value));
  document.documentElement.style.setProperty("--size", size + "px");
  try {
    localStorage.setItem("urlfckr-size", size);
  } catch (error) {
    return;
  }
}

function itemFrom(target) {
  const row = target.closest(".row");
  return row ? row.parentElement : null;
}

function toggleGroup(attribute, apply) {
  const buttons = document.querySelectorAll("[data-" + attribute + "]");
  buttons.forEach((button) => {
    button.addEventListener("click", () => {
      buttons.forEach((other) => other.setAttribute("aria-selected", String(other === button)));
      apply(button.dataset[attribute]);
    });
  });
}

tree.addEventListener("click", (event) => {
  const item = itemFrom(event.target);
  if (!item) return;
  const action = event.target.dataset.action;
  if (action) {
    select(item);
    changeDownload(action, item.page.url);
    return;
  }
  if (item.model) setExpanded(item, !isOpen(item));
  select(item);
  tree.focus({ preventScroll: true });
});

tree.addEventListener("dblclick", (event) => {
  const item = itemFrom(event.target);
  if (item && item.page && !event.target.dataset.action) openSite();
});

tree.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const item = selected || tree.firstElementChild;
  if (!item) return;
  const actions = {
    ArrowDown: () => select(selected ? nextItem(item) : item),
    ArrowUp: () => select(previousItem(item)),
    ArrowRight: () => {
      if (item.model && !isOpen(item)) setExpanded(item, true);
      else if (item.model) select(item.children[1].firstChild);
    },
    ArrowLeft: () => {
      if (isOpen(item)) setExpanded(item, false);
      else select(parentItem(item));
    },
    Enter: () => (item.model ? setExpanded(item, !isOpen(item)) : openSite()),
    Home: () => select(tree.firstElementChild),
  };
  if (!actions[event.key]) return;
  event.preventDefault();
  actions[event.key]();
});

document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === "+" || event.key === "=") setSize(size + 1);
  else if (event.key === "-") setSize(size - 1);
  else if (event.key === "0") setSize(15);
});

[["all", "All"], ["images", "Images"], ["pdfs", "PDFs"], ["listings", "Listings"]].forEach(([name, label]) => {
  const button = element("button", "", name === "all" ? label : label + " " + matches(name).length);
  button.dataset.filter = name;
  button.setAttribute("aria-selected", String(name === filter));
  byId("filters").append(button);
});
toggleGroup("filter", (name) => {
  filter = name;
  showResponse(null);
  drawTree();
  updateAnalysisBar();
});
toggleGroup("view", (name) => {
  view = name;
  if (current) showResponse(current, needle);
});
toggleGroup("mode", (name) => {
  mode = name;
  if (current) showResponse(current, needle);
});

byId("extract").addEventListener("click", showMetadata);
byId("download").addEventListener("click", () => changeDownload("download", current.url));
byId("remove").addEventListener("click", () => changeDownload("delete", current.url));
byId("preview").addEventListener("error", () => {
  byId("preview").hidden = true;
  if (byId("preview").hasAttribute("src")) byId("message").textContent = "The image could not be loaded.";
});
byId("analyze").addEventListener("click", analyze);
byId("pause").addEventListener("click", () => {
  job.paused = !job.paused;
  updateAnalysisBar();
});
byId("stop").addEventListener("click", () => {
  job.stopped = true;
});
byId("report-findings").addEventListener("click", showFindings);
byId("open").addEventListener("click", openSite);
byId("smaller").addEventListener("click", () => setSize(size - 1));
byId("bigger").addEventListener("click", () => setSize(size + 1));
byId("reset").addEventListener("click", () => setSize(15));
byId("expand").addEventListener("click", () => [...tree.children].forEach(expandAll));
byId("collapse").addEventListener("click", () => {
  [...tree.children].forEach((item) => {
    item.querySelectorAll(".folder").forEach((folder) => setExpanded(folder, false));
    setExpanded(item, false);
  });
  select(tree.firstElementChild);
});

byId("splitter").addEventListener("pointerdown", (event) => {
  const splitter = event.currentTarget;
  splitter.setPointerCapture(event.pointerId);
  const move = (moved) => {
    const width = Math.min(window.innerWidth - 300, Math.max(220, moved.clientX - 12));
    byId("left").style.flexBasis = width + "px";
  };
  splitter.addEventListener("pointermove", move);
  splitter.addEventListener("pointerup", () => splitter.removeEventListener("pointermove", move), { once: true });
});

byId("title").textContent = readable(report.title);
const groups = { "URLs": () => true, "2xx": (s) => s[0] === "2", "3xx": (s) => s[0] === "3", "4xx": (s) => s[0] === "4", "5xx": (s) => s[0] === "5" };
Object.entries(groups).forEach(([label, test]) => {
  const count = report.urls.filter(([, status]) => label === "URLs" || (/^\d+$/.test(status) && test(status))).length;
  if (count) byId("chips").append(element("span", "chip" + (label === "URLs" ? "" : " s" + label[0]), count + " " + label));
});

try {
  setSize(Number(localStorage.getItem("urlfckr-size")) || size);
} catch (error) {
  setSize(size);
}

setTools(false);
drawTree();
if (live) {
  Promise.all([api("files"), api("analysis")]).then(([files, results]) => {
    downloads = files;
    analysis = results;
    tree.querySelectorAll(".action").forEach(refreshAction);
    updateAnalysisBar();
    if (current) showMedia(current);
  }).catch((error) => {
    byId("meta").textContent = error.message;
  });
}
