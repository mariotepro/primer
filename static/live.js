// Keeps the page up to date without reloading it: it sends the buttons of the classes, and asks often whether
// something has changed. Without this file, the buttons load the page again and the changes are seen then.

const CHECK_EVERY_MS = 2000;
const MESSAGE_LASTS_MS = 10_000;
let isChecking = false;

// For the pages that ask or explain something, which would otherwise take the place of this one.
const dialog = document.createElement("dialog");
document.body.append(dialog);

/** Return the parts of the page that change. */
function liveParts() {
  return [...document.querySelectorAll("[data-live]")];
}

/** Return the document of an answer. */
async function readPage(answer) {
  return new DOMParser().parseFromString(await answer.text(), "text/html");
}

/** Replace the live parts of the page with those of a new one. */
function replaceParts(parts, page) {
  const newParts = page.querySelectorAll("[data-live]");
  if (newParts.length !== parts.length) {
    location.reload();
    return;
  }
  parts.forEach((part, position) => {
    const { scrollLeft } = part;
    part.replaceWith(newParts[position]);
    newParts[position].scrollLeft = scrollLeft;
  });
  document.dispatchEvent(new Event("refreshed"));
}

/** Download the page again and show what has changed. */
async function refresh() {
  const parts = liveParts();
  const answer = await fetch(location.href);
  // An error or the sign-in page must not take the place of a page that works. The next check will ask again.
  if (!answer.ok || answer.redirected) return;
  const page = await readPage(answer);
  // Another day or filter has been chosen meanwhile, so this answer is old. The next check will ask again.
  if (parts.every((part) => part.isConnected)) replaceParts(parts, page);
}

/** Show a message over the page for a while, wherever the user is looking. */
function notify(text) {
  document.querySelector(".toast")?.remove();
  const toast = document.createElement("p");
  toast.className = "notice toast";
  toast.role = "alert";
  toast.textContent = text;
  document.body.append(toast);
  setTimeout(() => toast.remove(), MESSAGE_LASTS_MS);
}

/** Show the answer to a button: a question or an error over the page, or the classes as they are now. */
async function show(answer, parts) {
  const page = await readPage(answer);
  const question = page.querySelector("[data-dialog]");
  if (question) {
    dialog.replaceChildren(question);
    if (!dialog.open) dialog.showModal();
    // Otherwise the browser chooses the first button, and an accidental Enter would cancel the class.
    dialog.querySelector("a.secondary")?.focus();
    return;
  }
  dialog.close();
  const messages = [...page.querySelectorAll(".notice")].map((notice) => notice.textContent);
  if (messages.length) notify(messages.join(" "));
  // If the page has changed meanwhile, the answer may be of another day.
  if (parts.every((part) => part.isConnected)) replaceParts(parts, page);
  else await refresh();
}

/** Do what a button asks without moving the page. Until the answer comes, its place shows that it is loading. */
async function ask(place, address, options) {
  // A second tap must not send it again.
  if (place.ariaBusy) return;
  const parts = liveParts();
  place.ariaBusy = "true";
  try {
    await show(await fetch(address, options), parts);
  } catch (error) {
    console.debug("Could not send the button", error);
    notify("No hay conexión con Prímer. Comprueba tu internet y prueba otra vez.");
  } finally {
    place.ariaBusy = null;
  }
}

/** Refresh the page if the classes of the user, or the schedule, are no longer the ones it shows. */
async function check() {
  if (isChecking || document.hidden) return;
  isChecking = true;
  try {
    const { state, stateAddress } = document.querySelector("[data-state]").dataset;
    // A redirection means that the session is over. It is not followed, so that the reload can show why.
    const answer = await fetch(stateAddress, { redirect: "manual" });
    if (answer.type === "opaqueredirect") location.reload();
    else if (answer.ok && (await answer.text()) !== state) await refresh();
  } catch (error) {
    // Usually the connection was lost for a moment. The next check tries again.
    console.debug("Could not check for changes", error);
  } finally {
    isChecking = false;
  }
}

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.closest("[data-live]") && !dialog.contains(form)) return;
  event.preventDefault();
  await ask(form, form.action, { method: "POST", body: new FormData(form, event.submitter) });
});

document.addEventListener("click", async (event) => {
  const link = event.target.closest("[data-live] a.cancel, [data-live] a.remove");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  await ask(link.parentElement, link.href);
});

// The button to go back and a tap outside close the question.
dialog.addEventListener("click", (event) => {
  if (event.target !== dialog && !event.target.closest("a.secondary")) return;
  event.preventDefault();
  dialog.close();
});

setInterval(check, CHECK_EVERY_MS);
// When coming back to the page, do not wait.
document.addEventListener("visibilitychange", check);
