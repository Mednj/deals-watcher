// Movement and small conveniences. Every page works without this file.
const root = document.documentElement;
const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const mouse = matchMedia('(hover: hover) and (pointer: fine)');

// ---------- Theme ----------
const nameTheme = () => document.querySelectorAll('[data-theme-toggle]').forEach(button => {
  const label = root.dataset.theme === 'light' ? 'Dark mode' : 'Light mode';
  const text = button.querySelector('span');
  if (text) text.textContent = label; else { button.ariaLabel = label; button.title = label; }
});
document.querySelectorAll('[data-theme-toggle]').forEach(button => button.addEventListener('click', () => {
  root.dataset.theme = root.dataset.theme === 'light' ? 'dark' : 'light';
  try { localStorage.setItem('dw-theme', root.dataset.theme); } catch { /* storage can be blocked */ }
  nameTheme();
}));
nameTheme();

// ---------- Menus grow from the button that opened them ----------
document.querySelectorAll('[data-menu]').forEach(button => {
  const panel = document.getElementById(button.getAttribute('aria-controls'));
  const isOpen = () => button.getAttribute('aria-expanded') === 'true';
  const set = (open, focus) => {
    if (open === isOpen()) return;
    button.setAttribute('aria-expanded', String(open));
    if (panel.classList.contains('menu')) panel.hidden = !open; else panel.classList.toggle('open', open);
    if (!open) { if (focus) button.focus(); return; }
    if (focus) panel.querySelector('a, button')?.focus();
    if (reduced.matches) return;
    const from = button.getBoundingClientRect(), box = panel.getBoundingClientRect();
    panel.style.transformOrigin = `${from.left + from.width / 2 - box.left}px ${from.top + from.height / 2 - box.top}px`;
    panel.animate([{ transform: 'scale(.3)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 180, easing: 'cubic-bezier(.2,.9,.25,1)' });
  };
  button.addEventListener('click', event => set(!isOpen(), event.detail === 0));
  document.addEventListener('click', event => { if (!button.contains(event.target) && !panel.contains(event.target)) set(false); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && isOpen()) set(false, true); });
});

// ---------- Messages ----------
function toast(message) {
  document.querySelector('.toast')?.remove();
  const box = document.createElement('div');
  box.className = 'toast'; box.role = 'status'; box.textContent = message;
  document.body.append(box);
  fade(box);
}
function fade(box) {
  setTimeout(() => { box.classList.add('leaving'); setTimeout(() => box.remove(), 220); }, 4000 + box.textContent.length * 45);
}
const shown = document.querySelector('.toast');
if (shown) fade(shown);
if (location.search.includes('message=')) {
  // The message was for this visit only: a reload should not repeat it.
  const url = new URL(location.href);
  url.searchParams.delete('message');
  history.replaceState(null, '', url);
}

// ---------- Hold to confirm ----------
document.querySelectorAll('[data-hold]').forEach(button => {
  let timer = null, pressed = false, confirmed = false;
  const stop = () => { clearTimeout(timer); timer = null; button.classList.remove('holding'); };
  button.addEventListener('pointerdown', event => {
    if (event.button) return;
    pressed = true; button.classList.add('holding');
    timer = setTimeout(() => { stop(); confirmed = true; button.click(); }, 900);
  });
  button.addEventListener('pointerup', () => { if (timer) { stop(); toast('Hold the button to delete.'); } });
  ['pointerleave', 'pointercancel'].forEach(type => button.addEventListener(type, stop));
  button.addEventListener('contextmenu', event => event.preventDefault());
  button.addEventListener('click', event => {
    if (confirmed) return;
    // A click without a press comes from the keyboard or a screen reader, which cannot hold.
    if (!pressed && confirm(button.dataset.hold)) return;
    pressed = false; event.preventDefault();
  });
});

// ---------- Forms: switches send themselves, buttons show that work is under way ----------
document.addEventListener('submit', event => {
  const button = event.submitter;
  if (!button || event.defaultPrevented) return;
  if (button.ariaBusy === 'true') { event.preventDefault(); return; }
  button.ariaBusy = 'true';
  if (button.matches('.switch')) button.setAttribute('aria-checked', String(button.getAttribute('aria-checked') !== 'true'));
  if (button.matches('.primary, .secondary')) setTimeout(() => button.classList.add('is-working'), 150);
});
// Coming back with the browser's Back button can restore a page frozen mid-submit.
addEventListener('pageshow', event => { if (event.persisted) document.querySelectorAll('[aria-busy="true"]').forEach(button => { button.ariaBusy = null; button.classList.remove('is-working'); }); });
document.querySelectorAll('[data-auto-submit]').forEach(form => form.addEventListener('change', event => {
  if (event.target.matches('select')) form.requestSubmit();
}));

// ---------- Light under the cursor, and a button that leans toward it ----------
let lit = null, frame = 0;
document.addEventListener('pointermove', event => {
  if (event.pointerType !== 'mouse' || !mouse.matches || reduced.matches) return;
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(() => {
    const card = document.elementFromPoint(event.clientX, event.clientY)?.closest('.deal, .watch, .panel, .step');
    if (lit && lit !== card) lit.classList.remove('lit');
    lit = card;
    if (card) {
      const box = card.getBoundingClientRect();
      card.style.setProperty('--sx', `${event.clientX - box.left}px`);
      card.style.setProperty('--sy', `${event.clientY - box.top}px`);
      card.classList.add('lit');
    }
    document.querySelectorAll('[data-magnet]').forEach(button => {
      const box = button.getBoundingClientRect();
      const leanX = parseFloat(button.style.getPropertyValue('--mx')) || 0, leanY = parseFloat(button.style.getPropertyValue('--my')) || 0;
      const dx = event.clientX - (box.left - leanX + box.width / 2), dy = event.clientY - (box.top - leanY + box.height / 2);
      const near = Math.abs(dx) < box.width / 2 + 32 && Math.abs(dy) < box.height / 2 + 32;
      button.classList.toggle('pulled', near);
      button.style.setProperty('--mx', near ? `${(dx * .12).toFixed(1)}px` : '0px');
      button.style.setProperty('--my', near ? `${(dy * .18).toFixed(1)}px` : '0px');
    });
  });
}, { passive: true });

// ---------- An open deals page notices running checks and new deals ----------
const live = document.querySelector('[data-live]');
if (live) {
  let checking = live.dataset.checking === 'true';
  const fresh = document.querySelector('[data-fresh]');
  const ask = async () => {
    if (document.hidden) return;
    try {
      const answer = await fetch(`/status?since=${live.dataset.live}`, { redirect: 'error' });
      if (!answer.ok) return;
      const now = await answer.json();
      if (now.new > 0) {
        fresh.hidden = false;
        fresh.querySelector('a').textContent = now.new === 1 ? 'Show 1 new deal' : `Show ${now.new} new deals`;
      }
      if (checking && !now.checking) {
        live.querySelector('.dot').className = 'dot';
        live.querySelector('[data-live-text]').textContent = now.new ? 'Check finished' : 'Check finished, nothing new';
      }
      checking = now.checking;
    } catch { /* offline or signed out: the next try will tell */ }
  };
  // Every 30 seconds, or every 10 while a check is running.
  const loop = () => setTimeout(async () => { await ask(); loop(); }, checking ? 10000 : 30000);
  loop();
}

// ---------- The one-time password link: its token is after "#" ----------
const reset = document.querySelector('[data-reset]');
if (reset) {
  const token = location.hash.slice(1);
  reset.querySelector('[name="token"]').value = token;
  history.replaceState(null, '', location.pathname);
  document.querySelector('[data-missing]').hidden = Boolean(token);
  reset.hidden = !token;
}

// ---------- Watch form ----------
document.querySelectorAll('[data-watch-form]').forEach(form => {
  const value = name => form.elements[name]?.value?.trim() || '';
  const checked = name => [...form.querySelectorAll(`[name="${name}"]:checked`)];
  const amount = name => Number.parseFloat(value(name).replace(',', '.'));
  const money = number => `€${number.toFixed(2)}`;
  const preview = document.querySelector('[data-telegram-ready]');
  const put = (selector, text) => { preview.querySelector(selector).textContent = text; };
  const badge = (text, kind) => { const box = preview.querySelector('[data-preview-status]'); box.textContent = text; box.className = `badge ${kind}`; };
  const refresh = () => {
    const game = checked('kind')[0]?.value === 'ps5-game';
    form.querySelectorAll('[data-game-only]').forEach(element => { element.hidden = !game; });
    form.querySelectorAll('[data-product-only]').forEach(element => { element.hidden = game; });
    form.querySelectorAll('[data-detailed-only]').forEach(element => { element.hidden = checked('qualification')[0]?.value !== 'strict'; });
    const name = value('name'), budget = amount('budget'), minimum = amount('min_price');
    const sites = checked('sources').filter(input => game || input.value !== 'easycash').map(input => input.dataset.name);
    const ready = name && budget > 0 && sites.length;
    put('[data-preview-title]', name || 'Your product');
    put('[data-preview-price]', budget > 0 ? money(budget * .85) : '€0.00');
    put('[data-preview-site]', sites[0] || 'Site');
    if (!ready) {
      put('[data-preview-summary]', !name ? 'Start with what you want to buy.' : !(budget > 0) ? 'Now add the most you would pay.' : 'Choose at least one site.');
      badge('Not ready yet', 'idle');
      return;
    }
    const range = minimum > 0 ? `between ${money(minimum)} and ${money(budget)}` : `at ${money(budget)} or less`;
    const last = sites.pop();
    put('[data-preview-summary]', `You get an alert when “${name}” appears ${range} on ${sites.length ? `${sites.join(', ')} or ${last}` : last}.`);
    if (!form.elements.active.checked) badge('Saved, but off', 'idle');
    else if (preview.dataset.telegramReady !== 'true') badge('Connect Telegram in Settings to get alerts', 'warning');
    else badge('Ready to watch', 'good');
  };
  form.querySelector('[data-add-exclusions]')?.addEventListener('click', () => {
    const input = form.elements.excluded;
    const words = input.value.split(',').map(word => word.trim()).filter(Boolean);
    ['batterie pour', 'chargeur pour', 'coque', 'housse', 'étui', 'boîte vide', 'pour pièces', 'HS'].forEach(word => {
      if (!words.some(existing => existing.toLowerCase() === word.toLowerCase())) words.push(word);
    });
    input.value = words.join(', ');
  });
  // A required field inside a closed section must not block saving silently.
  form.addEventListener('invalid', event => { const fold = event.target.closest('details'); if (fold) fold.open = true; }, true);
  form.addEventListener('input', refresh);
  form.addEventListener('change', refresh);
  refresh();
});

// ---------- Welcome page: the window turns toward the mouse, the card swings and flips ----------
const hero = document.querySelector('.hero');
if (hero) {
  const pane = hero.querySelector('.window'), card = hero.querySelector('.flip');
  let drag = null, moved = false, spring = 0;
  const at = { x: 0, y: 0, vx: 0, vy: 0 };
  const draw = () => { card.style.transform = `translate(${at.x.toFixed(1)}px, ${at.y.toFixed(1)}px) rotate(${(at.x * .06).toFixed(2)}deg)`; };
  hero.addEventListener('pointermove', event => {
    if (event.pointerType !== 'mouse' || reduced.matches || drag) return;
    const box = hero.getBoundingClientRect();
    pane.style.setProperty('--turn-y', `${(((event.clientX - box.left) / box.width - .5) * 7).toFixed(2)}deg`);
    pane.style.setProperty('--turn-x', `${(-((event.clientY - box.top) / box.height - .5) * 5).toFixed(2)}deg`);
  });
  hero.addEventListener('pointerleave', () => ['--turn-x', '--turn-y'].forEach(name => pane.style.removeProperty(name)));
  const settle = () => {
    if (reduced.matches) { at.x = at.y = at.vx = at.vy = 0; draw(); return; }
    at.vx = (at.vx - at.x * .09) * .86; at.vy = (at.vy - at.y * .09) * .86;
    at.x += at.vx; at.y += at.vy; draw();
    if (Math.abs(at.x) + Math.abs(at.y) + Math.abs(at.vx) + Math.abs(at.vy) > .2) spring = requestAnimationFrame(settle);
    else { at.x = at.y = at.vx = at.vy = 0; draw(); }
  };
  card.addEventListener('pointerdown', event => {
    cancelAnimationFrame(spring); moved = false;
    drag = { x: event.clientX - at.x, y: event.clientY - at.y };
    card.setPointerCapture(event.pointerId); card.classList.add('dragging');
  });
  card.addEventListener('pointermove', event => {
    if (!drag) return;
    const x = event.clientX - drag.x, y = event.clientY - drag.y;
    if (Math.hypot(x, y) > 6) moved = true;
    Object.assign(at, { vx: x - at.x, vy: y - at.y, x, y }); draw();
  });
  ['pointerup', 'pointercancel'].forEach(type => card.addEventListener(type, () => {
    if (!drag) return;
    drag = null; card.classList.remove('dragging'); settle();
  }));
  card.addEventListener('click', () => {
    if (moved) { moved = false; return; }
    const flipped = card.getAttribute('aria-pressed') !== 'true';
    card.setAttribute('aria-pressed', String(flipped));
    card.querySelector('.back').ariaHidden = String(!flipped);
  });
}

// ---------- A photo that is gone leaves the site's letters in its place ----------
document.addEventListener('error', event => { if (event.target.matches?.('.photo img')) event.target.remove(); }, true);
document.querySelectorAll('.photo img').forEach(image => { if (image.complete && image.currentSrc && !image.naturalWidth) image.remove(); });
