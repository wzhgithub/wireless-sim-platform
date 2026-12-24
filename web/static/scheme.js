// The scheme the page is drawn in, set before the first paint.
//
// The console's design system names its values twice, for the light scheme and for the dark one,
// and the dark ones hold wherever the page's root carries the class "dark". The page's own script
// sets that class from what the person chose (the console remembers the choice under
// "wsim.color-scheme") or from the system's setting. It runs only once the page has been loaded,
// which is after the browser has painted a first time: a person whose system asks for the dark
// scheme would see the page flash light first. This file runs from the page's head, before that
// first paint, and makes the same choice; the page's script then keeps it current. It makes the
// same choice by the same rule, written out here a second time because it must not wait for the
// page's script to load.
(function () {
  try {
    var choice = window.localStorage.getItem("wsim.color-scheme");
    // As the page's own theme reads the choice: "dark" is dark, "light" is light, and anything
    // else — nothing chosen, the system's, or a value the console does not know — follows the system.
    var dark = choice === "dark" || (choice !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    var root = document.documentElement;
    root.classList.toggle("dark", dark);
    root.style.colorScheme = dark ? "dark" : "light";
  } catch (error) {
    // The machine does not let the console read its setting: the page is drawn in the light
    // scheme until its own script decides.
  }
})();
