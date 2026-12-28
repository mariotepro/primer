// Makes each page of the bar remember its day and how far down the user was. Without this file, they open from the start.

const RESTORE = "tab-to-restore";
const current = document.querySelector(".tabs [aria-current]");

/** Return what is remembered of a page of the bar. */
function saved(path) {
  return JSON.parse(sessionStorage.getItem(`tab:${path}`)) ?? { search: "", top: 0 };
}

document.querySelector(".tabs").addEventListener("click", (event) => {
  const tab = event.target.closest("a");
  if (!tab || event.ctrlKey || event.metaKey || event.shiftKey) return;
  if (tab === current) {
    event.preventDefault();
    const isStill = matchMedia("(prefers-reduced-motion: reduce)").matches;
    scrollTo({ top: 0, behavior: isStill ? "instant" : "smooth" });
    return;
  }
  tab.search = saved(tab.pathname).search;
  sessionStorage.setItem(RESTORE, tab.pathname);
});

if (current) {
  if (sessionStorage.getItem(RESTORE) === location.pathname) scrollTo(0, saved(location.pathname).top);
  addEventListener("pagehide", () => {
    sessionStorage.setItem(`tab:${location.pathname}`, JSON.stringify({ search: location.search, top: scrollY }));
  });
}
// Opening the page in any other way starts at the top.
sessionStorage.removeItem(RESTORE);
