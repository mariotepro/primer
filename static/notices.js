// Turns the notices of this device on and off, from the profile, and keeps them working in every page.

const { content: key, dataset } = document.querySelector('meta[name="notices"]');
const section = document.querySelector("#notices");
const remembered = `notices:${dataset.account}`;
const isSupported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
let { endpoint } = dataset;

/** Send something about this device to Prímer. */
async function send(address, fields = {}) {
  const body = new FormData();
  body.set("csrf_token", document.querySelector('[name="csrf_token"]').value);
  Object.entries(fields).forEach(([name, value]) => body.set(name, value));
  // A redirection means that the session is over, so it has not been done.
  const answer = await fetch(address, { method: "POST", body, redirect: "manual" });
  if (!answer.ok) throw new Error(`Answer ${answer.status}`);
}

/** Return the key with which a subscription was made, written like that of the page. */
function keyOf(subscription) {
  const bytes = new Uint8Array(subscription.options.applicationServerKey);
  return btoa(String.fromCodePoint(...bytes)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

/** Return the subscription of this browser, made now if there is none or it is for an old key. */
async function subscribe() {
  await navigator.serviceWorker.register("/recibir-avisos", { scope: "/" });
  const { pushManager } = await navigator.serviceWorker.ready;
  const existing = await pushManager.getSubscription();
  if (existing && keyOf(existing) === key) return existing;
  await existing?.unsubscribe();
  return pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
}

/** Tell Prímer where to send the notices, unless it already knows. */
async function save(isFirst) {
  const subscription = await subscribe();
  if (!isFirst && subscription.endpoint === endpoint) return;
  const { keys } = subscription.toJSON();
  const fields = { endpoint: subscription.endpoint, p256dh: keys.p256dh, auth: keys.auth };
  await send("/dispositivo", isFirst ? { ...fields, first: "1" } : fields);
  endpoint = subscription.endpoint;
}

/** Return in which situation this device is. */
function state() {
  const isApple = /iPhone|iPad/.test(navigator.userAgent) || (/Mac/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  if (!isSupported) return isApple && !navigator.standalone ? "iphone" : "unsupported";
  if (Notification.permission === "denied") return "blocked";
  return endpoint && Notification.permission === "granted" ? "on" : "off";
}

/** Show in the profile what can be done, and what has gone wrong, if anything. */
function show(problem = "") {
  if (!section) return;
  section.hidden = false;
  section.querySelectorAll("[data-state]").forEach((part) => {
    part.hidden = part.dataset.state !== state();
  });
  const notice = section.querySelector(".notice");
  notice.textContent = problem;
  notice.hidden = !problem;
}

/** Do what a button asks and show how it ends. */
async function press(button, action, problem) {
  button.disabled = true;
  try {
    await action();
    show();
  } catch (error) {
    console.debug("Could not change the notices", error);
    show(problem);
  } finally {
    button.disabled = false;
  }
}

async function turnOn() {
  // The iPhone only asks if it is the first thing that the button does.
  if ((await Notification.requestPermission()) !== "granted") return;
  await save(true);
  localStorage.setItem(remembered, "1");
}

async function turnOff() {
  await send("/dispositivo/quitar");
  // The browser stays subscribed, because another account may be using it.
  localStorage.removeItem(remembered);
  endpoint = "";
}

section?.querySelector("#turn-on").addEventListener("click", (event) =>
  press(event.target, turnOn, "No hemos podido activar los avisos. Comprueba tu internet y prueba otra vez."));
section?.querySelector("#turn-off").addEventListener("click", (event) =>
  press(event.target, turnOff, "No hemos podido desactivar los avisos. Comprueba tu internet y prueba otra vez."));

// Signing in again, or a change in the browser, would stop the notices of who had them on.
if (isSupported && Notification.permission === "granted" && localStorage.getItem(remembered)) {
  try {
    await save(false);
  } catch (error) {
    // The next page tries again.
    console.debug("Could not check the notices", error);
  }
}
show();
