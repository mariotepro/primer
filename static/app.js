// Makes the schedule faster: the days are downloaded in advance and shown without reloading the page.
// Everything also works without this file, with normal links and forms.

const FRESH_FOR_MS = 60000;
let pages = new Map();
let wantedDay = null;
let lastChange = Promise.resolve();

/** Return the page of a day, from memory if it is recent. */
function download(address) {
  const saved = pages.get(address);
  if (saved && Date.now() - saved.at < FRESH_FOR_MS) return saved.page;
  const page = fetch(address).then(readSchedule);
  pages.set(address, { at: Date.now(), page });
  return page;
}

/** Return the document of an answer, or fail if it is not the schedule, as with a closed session. */
async function readSchedule(answer) {
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  if (!page.querySelector("#classes")) throw new Error("The answer is not the schedule");
  return page;
}

/** Download the other days one by one, until one fails or the filter changes and they are no longer valid. */
async function downloadDays() {
  const current = pages;
  for (const link of document.querySelectorAll(".days a:not([aria-current])")) {
    if (pages !== current) return;
    await download(link.href);
  }
}

/** Used when a day could not be downloaded in advance. */
function ignoreFailure() {
  // Nothing to do: choosing that day loads its page as usual.
}

/** Show a day, keeping the bar of days and the filter as they were. */
async function showDay(address) {
  wantedDay = address;
  // The filter may still be changing what each day shows.
  await lastChange;
  const page = await download(address);
  if (wantedDay !== address) return;
  const main = document.importNode(page.querySelector("main"), true);
  const position = document.querySelector(".days").scrollLeft;
  const filterIsOpen = Boolean(document.querySelector(".filter")?.open);
  main.querySelector(".filter")?.toggleAttribute("open", filterIsOpen);
  // The new day starts from its first class, with the bar of days still in sight.
  const top = document.querySelector("header").getBoundingClientRect().bottom + scrollY;
  document.querySelector("main").replaceWith(main);
  scrollTo(0, Math.min(scrollY, top));
  // It was about a class of the other day, and undoing it would go back there.
  document.querySelector("#toasts").replaceChildren();
  document.querySelector(".days").scrollLeft = position;
  history.replaceState(null, "", address);
}

/** Apply the filter, replacing only the classes so that the filter stays open. */
async function applyFilter(form) {
  const page = await readSchedule(await fetch(form.action, { method: "POST", body: new FormData(form) }));
  for (const part of ["#classes", ".filter summary"]) {
    document.querySelector(part).replaceWith(page.querySelector(part));
  }
  pages = new Map();
  downloadDays().catch(ignoreFailure);
}

document.addEventListener("click", (event) => {
  const link = event.target.closest(".days a");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  showDay(link.href).catch(() => location.assign(link.href));
});

document.addEventListener("change", (event) => {
  const form = event.target.closest(".filter form");
  if (!form) return;
  // A day still on its way would bring back the old filter.
  wantedDay = null;
  // One at a time, so that the last choice is the one that stays. After an error, start again.
  lastChange = lastChange.then(() => applyFilter(form)).catch(() => location.reload());
});

// The days downloaded before a change are old.
document.addEventListener("refreshed", () => {
  pages = new Map();
  downloadDays().catch(ignoreFailure);
});

// Bring the chosen day into view, as the bar always starts at today.
const chosenDay = document.querySelector(".days [aria-current]");
chosenDay.parentElement.scrollLeft = chosenDay.offsetLeft - (chosenDay.parentElement.clientWidth - chosenDay.offsetWidth) / 2;
await downloadDays().catch(ignoreFailure);
