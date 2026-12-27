// The notices over the bar. They stay until they are closed or something else is done, as each person reads at their own pace.

const toasts = document.querySelector("#toasts");

// The other files tell with this event what the user has to know, or that the last notice is old if it has no text.
document.addEventListener("notice", ({ detail }) => {
  toasts.replaceChildren();
  if (!detail) return;
  const toast = document.querySelector("#toast").content.cloneNode(true);
  toast.querySelector("p").textContent = detail;
  toasts.append(toast);
});

toasts.addEventListener("click", (event) => {
  if (event.target.closest(".close")) toasts.replaceChildren();
});
