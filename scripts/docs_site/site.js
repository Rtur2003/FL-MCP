"use strict";

document.documentElement.classList.add("js");

const field = document.getElementById("search");
const list = document.getElementById("results");
let chosen = -1;

function choose(index) {
  const options = list.querySelectorAll("a");
  if (!options.length) return;
  chosen = (index + options.length) % options.length;
  options.forEach((option, i) => option.setAttribute("aria-selected", String(i === chosen)));
  options[chosen].scrollIntoView({ block: "nearest" });
  field.setAttribute("aria-activedescendant", options[chosen].id);
}

function close() {
  list.hidden = true;
  chosen = -1;
  field.setAttribute("aria-expanded", "false");
  field.removeAttribute("aria-activedescendant");
}

function part(tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}

function show() {
  if (!field.value.trim()) return close();
  const entries = findEntries(globalThis.SEARCH_INDEX, field.value, 12);
  list.replaceChildren(
    ...entries.map(([title, place, address, , text], i) => {
      const option = document.createElement("a");
      option.id = `result-${i}`;
      option.href = address;
      option.tabIndex = -1;
      option.setAttribute("role", "option");
      option.append(part("b", title));
      if (place) option.append(part("span", place));
      if (text) option.append(part("small", text));
      return option;
    }),
  );
  if (!entries.length) list.append(part("p", "Nothing found. Try a tool name or a single word."));
  list.hidden = false;
  field.setAttribute("aria-expanded", "true");
  field.removeAttribute("aria-activedescendant");
  chosen = -1;
  choose(0);
}

field.addEventListener("input", show);
field.addEventListener("focus", show);
field.addEventListener("keydown", (event) => {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (list.hidden) show();
    else choose(chosen + (event.key === "ArrowDown" ? 1 : -1));
  } else if (event.key === "Enter") {
    const option = list.querySelectorAll("a")[chosen];
    if (option && !list.hidden) option.click();
  } else if (event.key === "Escape") {
    event.preventDefault();
    if (list.hidden) field.blur();
    else close();
  }
});
list.addEventListener("click", close);
document.addEventListener("pointerdown", (event) => {
  if (!event.target.closest(".search")) close();
});
field.addEventListener("blur", (event) => {
  if (!list.contains(event.relatedTarget)) close();
});

document.addEventListener("keydown", (event) => {
  const typing = event.target.closest("input, textarea, [contenteditable]");
  if (event.key === "/" && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
    event.preventDefault();
    field.focus();
    field.select();
  }
});

// The rack is one stop for Tab; the arrow keys move inside it, as on a step sequencer.
const rows = [...document.querySelectorAll(".rack li")].map((row) => [...row.querySelectorAll("a")]);
rows.flat().forEach((link, i) => (link.tabIndex = i ? -1 : 0));
document.querySelector(".rack")?.addEventListener("keydown", (event) => {
  const y = rows.findIndex((row) => row.includes(event.target));
  if (y < 0) return;
  const x = rows[y].indexOf(event.target);
  const row = { ArrowUp: rows[y - 1], ArrowDown: rows[y + 1] }[event.key] ?? rows[y];
  const at = { ArrowLeft: x - 1, ArrowRight: x + 1, Home: 0, End: row.length - 1 }[event.key] ?? x;
  const next = row[Math.min(at, row.length - 1)];
  if (!next || next === event.target) return;
  event.preventDefault();
  event.target.tabIndex = -1;
  next.tabIndex = 0;
  next.focus();
});

const hint = document.getElementById("hint");
const resting = hint.textContent;
for (const kind of ["pointerover", "focusin"]) {
  document.addEventListener(kind, (event) => {
    hint.textContent = event.target.closest("[data-hint]")?.dataset.hint ?? resting;
  });
}

for (const block of document.querySelectorAll("pre")) {
  const button = part("button", "Copy");
  const frame = document.createElement("div");
  frame.className = "copyable";
  block.replaceWith(frame);
  frame.append(block, button);
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(block.textContent.trimEnd());
      button.textContent = "Copied";
    } catch {
      getSelection().selectAllChildren(block);
      button.textContent = "Selected";
    }
    setTimeout(() => (button.textContent = "Copy"), 1500);
  });
}
