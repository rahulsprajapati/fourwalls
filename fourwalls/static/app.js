document.querySelectorAll('form[data-auto]').forEach(f => {
  f.querySelectorAll('select').forEach(s => s.addEventListener('change', () => f.requestSubmit()));
});
document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
document.querySelectorAll('[data-fill]').forEach(b => b.addEventListener('click', () => { b.form.folder.value = b.dataset.fill; }));
document.querySelectorAll('[data-new]').forEach(s => {
  const box = s.closest('fieldset').querySelector('.newowner'), show = () => { box.hidden = s.value !== 'new'; };
  s.addEventListener('change', show); show();
});
document.querySelectorAll('[data-drop]').forEach(d => {
  const input = d.querySelector('input[type=file]');
  ['dragover', 'dragleave', 'drop'].forEach(n => d.addEventListener(n, e => { e.preventDefault(); d.classList.toggle('on', n === 'dragover'); }));
  d.addEventListener('drop', e => { if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; d.requestSubmit(); } });
});
const tip = document.getElementById('tip');
document.querySelectorAll('[data-tip]').forEach(g => {
  const show = () => { const r = g.getBoundingClientRect(); tip.textContent = g.dataset.tip; tip.hidden = false;
    tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, r.left + r.width / 2 - tip.offsetWidth / 2)) + 'px'; tip.style.top = Math.max(8, r.top - 34) + 'px'; };
  ['mouseenter', 'focus'].forEach(n => g.addEventListener(n, show));
  ['mouseleave', 'blur'].forEach(n => g.addEventListener(n, () => { tip.hidden = true; }));
});
document.querySelector('.side a[aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'center' });
