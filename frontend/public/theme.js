// A file of its own, loaded before the page is drawn: the security policy allows no inline script.
let theme = null;
try {
  theme = localStorage.getItem("theme");
} catch {
  // The browser may forbid storage. The theme then follows the device.
}
document.documentElement.dataset.theme = theme === "light" || theme === "dark" ? theme : "device";
