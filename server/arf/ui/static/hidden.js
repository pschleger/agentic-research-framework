// Hidden cases: whether the page shows them, the switch that says so, and
// the tag that marks one. The browser remembers the switch; nothing is
// written to the record. Where the browser refuses its storage (a private
// window), the switch holds for the page's lifetime.

import { el, tag } from "./dom.js";

const KEY = "arf-ui.show-hidden";

// The switch as set on this page; null until it is set here.
let held = null;

export function showHidden() {
  if (held !== null) return held;
  try {
    return localStorage.getItem(KEY) === "1";
  } catch {
    return false;
  }
}

export function setShowHidden(on) {
  held = Boolean(on);
  try {
    if (held) localStorage.setItem(KEY, "1");
    else localStorage.removeItem(KEY);
  } catch {
    // The page holds the switch without the browser's storage.
  }
}

// The switch: a checkbox with its label. `onChange` is called once the
// switch is set, to draw what it changes.
export function hiddenSwitch(onChange) {
  const box = el("input", { type: "checkbox", id: "show-hidden", checked: showHidden() });
  box.addEventListener("change", () => {
    setShowHidden(box.checked);
    onChange();
  });
  return el("div", { class: "check" }, box, el("label", { for: "show-hidden" }, "Show hidden cases"));
}

// The mark of a hidden case: a neutral tag, not a state's colour.
export function hiddenTag() {
  return tag("hidden", "Hidden");
}
