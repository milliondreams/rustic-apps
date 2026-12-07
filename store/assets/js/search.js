// Filters the app cards on /apps/ by search text and category, and keeps
// both in the address (?q=…&category=…) so a search can be shared, and Back
// returns to it. Replaces rustic-store-kit's assets/js/search.js (82ad4d4).
// It reads only data attributes and textContent, so nothing from a package
// is ever parsed as HTML.
//
// When nothing matches, the grid ([data-cards]) is hidden and the
// empty-state panel ([data-empty]) shows in its place. The results header
// ([data-results]) is then only hidden visually, so its role="status" count
// still announces "No apps match." Every [data-clear] button resets both
// the search and the category.
(function () {
  "use strict";

  var cards = Array.prototype.slice.call(document.querySelectorAll("[data-app]"));
  var search = document.querySelector("[data-search]");
  var chips = Array.prototype.slice.call(document.querySelectorAll("[data-category]")).filter(function (el) {
    return el.tagName === "BUTTON";
  });
  var count = document.querySelector("[data-count]");
  var clears = Array.prototype.slice.call(document.querySelectorAll("[data-clear]"));
  var grid = document.querySelector("[data-cards]");
  var empty = document.querySelector("[data-empty]");
  var results = document.querySelector("[data-results]");
  if (!search || cards.length === 0) return;

  var params = new URLSearchParams(window.location.search);
  var category = params.get("category") || "";
  if (!chips.some(function (chip) { return chip.getAttribute("data-category") === category; })) category = "";
  search.value = params.get("q") || "";

  function remember() {
    var next = new URLSearchParams(window.location.search);
    var q = search.value.trim();
    if (q) next.set("q", q); else next.delete("q");
    if (category) next.set("category", category); else next.delete("category");
    var query = next.toString();
    window.history.replaceState(null, "", window.location.pathname + (query ? "?" + query : "") + window.location.hash);
  }

  function apply() {
    var words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    cards.forEach(function (card) {
      var text = card.getAttribute("data-text") || "";
      var matches = (!category || card.getAttribute("data-category") === category) &&
        words.every(function (word) { return text.indexOf(word) !== -1; });
      card.hidden = !matches;
      if (matches) shown++;
    });
    chips.forEach(function (chip) {
      chip.setAttribute("aria-pressed", String(chip.getAttribute("data-category") === category));
    });
    var filtered = words.length > 0 || category !== "";
    var none = shown === 0;
    if (count) {
      if (none) count.textContent = "No apps match.";
      else count.textContent = shown + (shown === 1 ? " app" : " apps") + (filtered ? " match" + (shown === 1 ? "es" : "") : "");
    }
    if (grid) grid.hidden = none;
    if (empty) empty.hidden = !none;
    if (results) results.classList.toggle("is-empty", none);
    clears.forEach(function (button) {
      // The empty panel's button shows with its panel.
      if (!empty || !empty.contains(button)) button.hidden = !filtered || none;
    });
  }

  search.addEventListener("input", function () { apply(); remember(); });
  chips.forEach(function (chip) {
    chip.addEventListener("click", function () {
      category = chip.getAttribute("data-category") || "";
      apply();
      remember();
    });
  });
  clears.forEach(function (button) {
    button.addEventListener("click", function () {
      search.value = "";
      category = "";
      apply();
      remember();
      search.focus();
    });
  });
  apply();
})();
