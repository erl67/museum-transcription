"use strict";

const results = document.querySelector("#results");
const message = document.querySelector("#message");
const params = new URLSearchParams(location.search);
let catalogueRequest;
let zerosScanNotesRequest;

function readZerosScanNotes() {
  return zerosScanNotesRequest ??= readJson("./zeros-scan-notes.json")
    .then(data => data?.version === 1 ? data : null)
    .catch(() => null);
}

function loadCatalogue() {
  return catalogueRequest ??= readCatalogue(data => data?.version === 1 && Array.isArray(data.locations))
    .catch(error => {
      catalogueRequest = undefined;
      throw error;
    });
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function link(text, href, className) {
  const node = element("a", text, className);
  node.href = href;
  return node;
}

function query(values) {
  return "?" + new URLSearchParams(values);
}

function speciesUrl(place) {
  return query({ view: "species", family: place.family, species: place.species });
}

function recordUrl(place, key) {
  return query({ [isNumber(key) ? "e" : "card"]: key, family: place.family, species: place.species });
}

async function openRandomSlip(event) {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const { locations } = await loadCatalogue();
    const total = locations.reduce((count, place) => count + place.keys.length, 0);
    let index = Math.floor(Math.random() * total);
    for (const place of locations) {
      if (index < place.keys.length) {
        location.assign(recordUrl(place, place.keys[index]));
        return;
      }
      index -= place.keys.length;
    }
    message.textContent = "No egg slips are available in the catalogue.";
  } catch {
    message.textContent = "A random egg slip could not be opened. Please try again.";
  } finally {
    button.disabled = false;
  }
}

function isNumber(key) {
  return /^E[0-9]+$/.test(key);
}

function normalizedSpecies(value) {
  return value.trim().toLowerCase().split(/[\s_]+/).slice(0, 2).join(" ").replace(/\.+$/, "");
}

async function readJson(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("File unavailable");
  return response.json();
}

function dataUrl(digest) {
  return "./data/" + digest.slice(0, 2) + "/" + digest + ".json";
}

function addList(parent, entries, className) {
  const list = element("ul", undefined, className);
  for (const [name, url] of entries) {
    const item = element("li");
    item.append(link(name, url));
    list.append(item);
  }
  parent.append(list);
}

function showFamilies(places, selectedFamily) {
  const families = new Map();
  for (const place of places) {
    if (!families.has(place.family)) families.set(place.family, []);
    families.get(place.family).push([place.species, speciesUrl(place)]);
  }
  if (selectedFamily) {
    const family = [...families.keys()].find(name => name.toLowerCase() === selectedFamily.toLowerCase());
    if (!family) {
      message.textContent = "No family found for “" + selectedFamily + "”.";
      return;
    }
    document.title = family + " | Egg Slip Records";
    results.append(element("h2", family));
    addList(results, families.get(family), "record-list");
    return;
  }
  document.title = "Browse by Family | Egg Slip Records";
  results.append(element("h2", "Browse by family"));
  for (const [family, species] of families) {
    const group = element("details", undefined, "folder");
    const summary = element("summary", family);
    summary.append(element("span", species.length + " species", "folder-count"));
    group.append(summary);
    addList(group, species, "species-list");
    results.append(group);
  }
}

function showSpecies(places, name, family) {
  const matching = places.filter(place => normalizedSpecies(place.species) === normalizedSpecies(name)
    && (!family || place.family.toLowerCase() === family.toLowerCase()));
  if (!matching.length) {
    message.textContent = "No records found for “" + name + "”. Try a complete scientific name or browse by family.";
    return;
  }
  document.title = matching[0].species + " | Egg Slip Records";
  results.append(element("h2", matching[0].species));
  for (const place of matching) {
    results.append(element("h3", place.family));
    addList(results, place.keys.map(key => [key, recordUrl(place, key)]), "record-list");
  }
}

function formatTranscription(text) {
  const pre = element("pre");
  const headings = [...text.matchAll(/^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?(?:SECTION[ \t]*:[ \t]*(?:\*\*)?)?(ANNOTATIONS|BACK[ \t]+OF[ \t]+SLIP(?:[ \t]+\d+)?|TRANSCRIPTION[ \t]+NOTES)[ \t]*(?:\*\*)?[ \t]*(?::(?:\*\*)?|(?=\r?$))/gim)];
  pre.append(text.slice(0, headings[0]?.index ?? text.length));
  for (const [index, heading] of headings.entries()) {
    const body = text.slice(heading.index + heading[0].length, headings[index + 1]?.index);
    const isBack = /^BACK/i.test(heading[1]);
    const empty = body.split(/\r?\n/).every(line => {
      const value = line.trim().replace(/^\[|[.\]]+$/g, "").trim();
      return /^(?:[-–—]*|none|n\/a|blank|no annotations|no transcription notes)$/i.test(value);
    });
    if (!isBack && empty) continue;

    if (isBack || /^TRANSCRIPTION/i.test(heading[1])) {
      if (pre.textContent.trim() && !/\n[ \t]*\r?\n[ \t]*$/.test(pre.textContent)) pre.append("\n");
      pre.append(element("strong", heading[0], "transcription-heading"), body);
    } else {
      pre.append(heading[0], body);
    }
  }
  return pre;
}

function showReading(reading, formatSections = false) {
  const box = element("section", undefined, "transcript-sheet reading");
  if (reading.text) box.append(formatSections ? formatTranscription(reading.text) : element("pre", reading.text));
  else box.append(element("p", "No response text was saved."));
  box.append(element("hr", undefined, "reading-divider"));
  const metadata = element("footer", undefined, "reading-details");
  if (reading.date) {
    const label = reading.dateSource === "file modified" ? "File modified"
      : reading.status === "MISSING" ? "Report date" : "Transcribed on";
    metadata.append(element("p", label + ": " + reading.date.slice(0, 10)));
  }
  if (reading.status !== "MISSING" && reading.dateSource !== "visual review") {
    metadata.append(element("p", "Program version: " + (reading.program || "unrecorded") + " / " + (reading.prompt || "unrecorded")));
  }
  const statusText = {
    OK: "Structural checks passed.", REVIEW: "Needs review.", FAILED: "Transcription attempt failed.",
    PAUSED: "Transcription attempt paused.", MISSING: "Catalogue information only."
  };
  const details = reading.dateSource === "visual review"
    ? ["Visual review completed."]
    : [statusText[reading.status], reading.reused ? "Reused reading." : "", reading.review];
  if (["FAILED", "PAUSED"].includes(reading.status) && reading.text) details.push("Retained partial response.");
  metadata.append(element("p", details.filter(Boolean).join(" ")));
  box.append(metadata);
  return box;
}

function showScans(scans) {
  const gallery = element("section", undefined, "page-column egg-scans");
  gallery.append(element("h3", "Source scans", "column-label"));
  if (!scans.length) gallery.append(element("p", "No scans are available for this card."));
  for (const scan of scans) {
    // Catalogue paths have two directory segments before the family folder.
    const path = scan.path.split("/").slice(2).map(encodeURIComponent).join("/");
    const url = "../scans/eggs/" + path;
    const figure = element("figure");
    const open = link("", url);
    const label = scan.label || ({ 1: "Front", 2: "Back" })[scan.side] || (scan.side ? "Side " + scan.side : "Scan");
    const img = element("img");
    img.alt = label + " · " + scan.name;
    img.decoding = "async";
    img.addEventListener("error", () => {
      open.replaceChildren(document.createTextNode("Open original scan"));
      figure.append(element("p", "The scan could not be displayed."));
    }, { once: true });
    img.src = scan.revision ? url + "?v=" + scan.revision.slice(0, 16) : url;
    open.append(img);
    figure.append(open, element("figcaption", label + " · " + scan.name));
    gallery.append(figure);
  }
  return gallery;
}

function addHistory(current, card, digest, index) {
  const section = element("section", undefined, "history");
  section.id = "history-" + index;
  section.hidden = true;
  const toggle = link("Load old transcriptions of this card", "#" + section.id, "history-toggle");
  toggle.setAttribute("aria-controls", section.id);
  toggle.setAttribute("aria-expanded", "false");
  let readings;
  let loading = false;
  let retry = false;
  toggle.addEventListener("click", async event => {
    event.preventDefault();
    if (loading) return;
    section.hidden = retry ? false : !section.hidden;
    retry = false;
    toggle.setAttribute("aria-expanded", String(!section.hidden));
    toggle.textContent = section.hidden ? "Show old transcriptions of this card" : "Hide old transcriptions";
    if (section.hidden) return;
    if (!readings) {
      loading = true;
      section.replaceChildren(element("p", "Loading old transcriptions…"));
      try {
        readings = await readJson(dataUrl(digest));
        const heading = element("h3", "Old transcriptions");
        heading.tabIndex = -1;
        section.replaceChildren(heading, ...readings.map(reading => showReading(reading)));
      } catch {
        section.replaceChildren(element("p", "Old transcriptions could not be loaded. Use the link above to retry."));
        toggle.textContent = "Retry loading old transcriptions";
        retry = true;
        loading = false;
        return;
      }
      loading = false;
    }
    section.querySelector("h3").focus();
  });
  current.append(toggle);
  card.append(section);
}

function showCard(item, index, scanNoteOnly = false) {
  const card = element("article", undefined, "card");
  card.append(element("h3", item.id));
  if (item.replacedBy) {
    const notice = element("p", "This image is now filed with ");
    notice.append(link(item.replacedBy.label, recordUrl(item.replacedBy, item.replacedBy.key)), ".");
    card.append(notice);
    if (item.history) addHistory(card, card, item.history, index);
    return card;
  }
  for (const related of item.related || []) {
    const note = element("p", "Related record ");
    note.append(link(related.label, recordUrl(related, related.key)));
    card.append(note);
  }
  if (scanNoteOnly && !item.current) {
    card.append(showScans(item.scans));
    return card;
  }
  const columns = element("div", undefined, "page-columns");
  const current = element("section", undefined, "page-column");
  current.append(element("h3", "Current transcription", "column-label"));
  current.append(item.current ? showReading(item.current, true) : element("p", "No transcription is available for this card."));
  columns.append(showScans(item.scans), current);
  card.append(columns);
  if (item.history) addHistory(current, card, item.history, index);
  return card;
}

async function showRecord(places, raw, family, species) {
  const number = /^(?:E|CM)?([0-9]+)$/i.exec(raw);
  const key = number ? "E" + number[1] : raw;
  const candidates = places.filter(place => place.keys.includes(key));
  const matches = candidates.length === 1 && number ? candidates : candidates.filter(place =>
    (!family || place.family.toLowerCase() === family.toLowerCase())
    && (!species || normalizedSpecies(place.species) === normalizedSpecies(species)));
  if (!matches.length) {
    message.textContent = "No egg-slip record found for “" + key + "”.";
    return;
  }
  if (matches.length > 1) {
    results.append(element("h2", key));
    addList(results, matches.map(place => [place.family + " · " + place.species, recordUrl(place, key)]), "record-list");
    return;
  }
  const place = matches[0];
  const sequence = places.flatMap(location => location.keys.map(id => ({ location, id })));
  const position = sequence.findIndex(row => row.location === place && row.id === key);
  if (["previous", "next"].includes(params.get("direction"))) {
    const next = sequence[position + (params.get("direction") === "next" ? 1 : -1)];
    if (next) { location.replace(recordUrl(next.location, next.id) + "#record"); return; }
  }
  document.title = key + " Egg Slip Record";
  const recordSection = element("section");
  recordSection.id = "record";
  const heading = element("header", undefined, "record-heading");
  const locationLine = element("p");
  locationLine.append(link(place.family, query({ view: "families", family: place.family })), " / ",
    link(place.species, speciesUrl(place)));
  heading.append(locationLine, element("h2", key));
  const nav = element("nav", undefined, "record-sequence");
  nav.setAttribute("aria-label", "Browse records");
  for (const [label, row] of [["← Previous", sequence[position - 1]], ["Next →", sequence[position + 1]]]) {
    if (row) nav.append(link(label, recordUrl(row.location, row.id) + "#record", "button"));
    else {
      const button = element("button", label, "button disabled");
      button.disabled = true;
      nav.append(button);
    }
  }
  heading.append(nav);
  recordSection.append(heading);
  results.append(recordSection);
  const [records, scanNotes] = await Promise.all([
    readJson(dataUrl(place.data)),
    readZerosScanNotes()
  ]);
  const record = records[key];
  const note = scanNotes?.records?.[key];
  const coveredCards = new Set();
  if (note?.family === place.family && note?.species === place.species && typeof scanNotes.note === "string") {
    for (const card of record.cards) {
      const paths = note.cards?.[card.id];
      if (Array.isArray(paths) && paths.length === card.scans.length &&
          card.scans.length && card.scans.every(scan => paths.includes(scan.path))) {
        coveredCards.add(card);
      }
    }
    if (coveredCards.size) recordSection.append(element("p", scanNotes.note, "collection-note"));
  }
  record.cards.forEach((card, i) => recordSection.append(showCard(card, i + 1, coveredCards.has(card))));
  if (!record.cards.length && !record.catalogue.length) {
    recordSection.append(element("p", "This catalogue record has no published scans or transcription."));
  }
  if (record.catalogue.length) {
    recordSection.append(element("h3", "Catalogue information"));
    for (const row of record.catalogue) recordSection.append(showReading(row));
  }
  if (location.hash === "#record") recordSection.scrollIntoView();
}

async function openPage() {
  const view = params.get("view") || (!params.size ? "families" : null);
  const q = (params.get("q") || "").trim();
  const raw = q || (params.get("e") || params.get("card") || "").trim();
  if (view === "families" && !params.get("family")) {
    document.querySelector(".family-browse").hidden = true;
  }
  if (!view && !raw) return;
  const loading = setTimeout(() => { message.textContent = "Loading egg-slip catalogue…"; }, 300);
  try {
    const catalogue = await loadCatalogue();
    clearTimeout(loading);
    message.textContent = "";
    const family = params.get("family") || "";
    const species = params.get("species") || "";
    if (view === "families") showFamilies(catalogue.locations, family);
    else if (view === "species" || (q && !/^(?:E|CM)?[0-9]+$/i.test(q))) {
      showSpecies(catalogue.locations, q || species, q ? "" : family);
    } else await showRecord(catalogue.locations, raw, q ? "" : family, q ? "" : species);
  } catch {
    message.textContent = "The egg-slip data could not be loaded. Refresh this page to try again.";
  } finally {
    clearTimeout(loading);
  }
}

document.querySelector("#random-slip").addEventListener("click", openRandomSlip);
openPage();
