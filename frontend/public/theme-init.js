// Loaded as an external file because the CSP (script-src 'self') blocks inline scripts.
// Runs before first paint so the resolved theme applies without a flash.
// A stored manual override wins; otherwise follow the OS color scheme.
(function () {
  var theme = null;
  try {
    var stored = window.localStorage.getItem('theme');
    if (stored === 'light' || stored === 'dark') theme = stored;
  } catch (e) {
    theme = null;
  }
  if (!theme) {
    try {
      theme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    } catch (e) {
      theme = 'dark';
    }
  }
  var root = document.documentElement;
  root.classList.toggle('dark', theme === 'dark');
  root.style.colorScheme = theme;
})();
