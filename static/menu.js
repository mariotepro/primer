// Opens the menu of pages by swiping to the right, and closes it by swiping to the left. The button works without this file.

const MIN_SWIPE_PX = 60;
let start = null;

document.addEventListener("touchstart", (event) => {
  // Two fingers are a zoom, the bar of days has its own swipe, and a question has to be answered first.
  const isSwipe = event.touches.length === 1 && !event.target.closest(".days, dialog");
  start = isSwipe ? event.touches[0] : null;
}, { passive: true });

document.addEventListener("touchend", (event) => {
  if (!start) return;
  const end = event.changedTouches[0];
  const across = end.clientX - start.clientX;
  const down = end.clientY - start.clientY;
  start = null;
  // A diagonal movement is usually someone scrolling the page.
  if (Math.abs(across) < MIN_SWIPE_PX || Math.abs(across) < 2 * Math.abs(down)) return;
  document.querySelector("#pages")?.togglePopover(across > 0);
});
