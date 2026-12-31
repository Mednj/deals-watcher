// Runs before the first paint, so the page never flashes in the other theme.
(() => {
  let saved = null;
  try { saved = localStorage.getItem('dw-theme'); } catch { /* storage can be blocked */ }
  document.documentElement.dataset.theme = saved || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
})();
