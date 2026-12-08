'use strict';
// The original application scripts remain source artifacts and are not executed.
document.addEventListener('DOMContentLoaded', () => {
  const banner = document.createElement('div');
  banner.className = 'notice warning';
  banner.setAttribute('role', 'status');
  banner.textContent = 'Historical AstroFlow interface. Use Process and Results to inspect the layout. Edit recipes with scripts/inspect_recipe.py; image processing and library controls are disabled in this view.';
  document.querySelector('main').prepend(banner);
  document.querySelectorAll('button, input, select, textarea').forEach(el => { el.disabled = true; });
  document.querySelectorAll('[data-view]').forEach(el => {
    el.disabled = false;
    el.addEventListener('click', () => {
      document.querySelectorAll('[id$="-view"]').forEach(view => { view.hidden = view.id !== el.dataset.view + '-view'; });
      document.querySelectorAll('[data-view]').forEach(item => item.classList.toggle('selected', item === el));
    });
  });
  document.documentElement.dataset.offlineReady = 'true';
  document.documentElement.dataset.activeHistoricalScripts = String(document.querySelectorAll('script[src]:not([src="offline.js"])').length);
});
