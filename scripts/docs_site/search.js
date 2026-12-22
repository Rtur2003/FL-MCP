"use strict";

// An entry is [title, where it stands, address, kind, text]. Every word asked for has to start a
// word of the entry; a match in the title counts most, and what a reader looks up most often
// (a tool, a call, a page) comes before a section that only mentions it.
const KIND_SCORE = { tool: 5, page: 4, guide: 4, call: 3, parameter: 2, section: 0 };

function searchWords(text) {
  const bare = text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
  return bare.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
}

function findEntries(entries, query, limit) {
  const asked = searchWords(query);
  if (!asked.length) return [];
  const found = [];
  entries.forEach((entry, order) => {
    const title = searchWords(entry[0]);
    const place = searchWords(entry[1]);
    const text = searchWords(entry[4]);
    let score = KIND_SCORE[entry[3]] || 0;
    for (const word of asked) {
      const starts = (other) => other.startsWith(word);
      if (title.includes(word)) score += 12;
      else if (title.some(starts)) score += 8;
      else if (place.some(starts)) score += 3;
      else if (text.some(starts)) score += 1;
      else return;
    }
    if (title.length === asked.length && title.every((word, i) => word === asked[i])) score += 10;
    found.push({ entry, score, order });
  });
  found.sort((a, b) => b.score - a.score || a.order - b.order);
  return found.slice(0, limit).map((one) => one.entry);
}
