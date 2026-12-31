// The one-time token is after "#": move it into the form, then remove it from the address bar and history.
const token = window.location.hash.slice(1);
document.querySelector('[name="token"]').value = token;
history.replaceState(null, '', window.location.pathname);
document.querySelector('[data-missing]').hidden = Boolean(token);
document.querySelector('form').hidden = !token;
