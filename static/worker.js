// Shows the notices, also when Prímer is closed. The browser runs it when one arrives.

self.addEventListener("push", (event) => {
  const { title, body, page } = event.data.json();
  // The same notice again takes the place of the first one.
  const options = { body, tag: `${title} ${body}`, icon: "/static/logo.png", lang: "es", data: page };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow(event.notification.data));
});
