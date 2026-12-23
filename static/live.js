// Keeps the page up to date without reloading it, by asking often whether something has changed.
// Without this file, the changes are seen when the page is loaded again.

const CHECK_EVERY_MS = 2000;
let isChecking = false;

/** Replace the live parts of the page with new ones. */
async function refresh() {
  const parts = [...document.querySelectorAll("[data-live]")];
  const answer = await fetch(location.href);
  // An error or the sign-in page must not take the place of a page that works. The next check will ask again.
  if (!answer.ok || answer.redirected) return;
  const page = new DOMParser().parseFromString(await answer.text(), "text/html");
  const newParts = page.querySelectorAll("[data-live]");
  // Another day or filter has been chosen meanwhile, so this answer is old. The next check will ask again.
  if (parts.some((part) => !part.isConnected)) return;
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

setInterval(check, CHECK_EVERY_MS);
// When coming back to the page, do not wait.
document.addEventListener("visibilitychange", check);
