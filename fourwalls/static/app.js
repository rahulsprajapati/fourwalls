const rupees = p => document.body.classList.contains('veiled') ? '•••' : '₹' + (Math.abs(p) / 100).toLocaleString('en-IN', { minimumFractionDigits: p % 100 ? 2 : 0 });
document.querySelectorAll('form[data-auto]').forEach(f => {
  f.querySelectorAll('select').forEach(s => s.addEventListener('change', () => f.requestSubmit()));
  f.querySelectorAll('input[type=date]').forEach(d => d.addEventListener('input', () => { if (f.elements.m) f.elements.m.value = ''; }));
});
document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
document.querySelectorAll('[data-fill]').forEach(b => b.addEventListener('click', () => { b.form.folder.value = b.dataset.fill; }));
document.querySelectorAll('[data-new]').forEach(s => {
  const box = s.closest('fieldset').querySelector('.newowner'), show = () => { box.hidden = s.value !== 'new'; };
  s.addEventListener('change', show); show();
});
document.querySelectorAll('[data-kind]').forEach(s => {
  const box = s.closest('fieldset').querySelector('.ofbiz'), show = () => { box.hidden = s.value !== 'business'; };
  s.addEventListener('change', show); show();
});
document.querySelectorAll('[data-drop]').forEach(d => {
  const input = d.querySelector('input[type=file]');
  ['dragover', 'dragleave', 'drop'].forEach(n => d.addEventListener(n, e => { e.preventDefault(); d.classList.toggle('on', n === 'dragover'); }));
  d.addEventListener('drop', e => { if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; d.requestSubmit(); } });
});
document.querySelectorAll('[data-busy]').forEach(box => {
  const f = box.closest('form'), button = f.querySelector('button');
  f.addEventListener('submit', () => { const n = f.querySelector('input[type=file]').files.length; box.querySelector('p').textContent = n === 1 ? 'Reading your file' : `Adding ${n} files`; box.hidden = false; button.hidden = true; });
  addEventListener('pageshow', () => { box.hidden = true; button.hidden = false; });
});
const tip = document.getElementById('tip');
document.querySelectorAll('[data-tip]').forEach(g => {
  const show = () => { const r = g.getBoundingClientRect(); tip.textContent = g.dataset.tip; tip.hidden = false;
    tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, r.left + r.width / 2 - tip.offsetWidth / 2)) + 'px'; tip.style.top = Math.max(8, r.top - 34) + 'px'; };
  ['mouseenter', 'focus'].forEach(n => g.addEventListener(n, show));
  ['mouseleave', 'blur'].forEach(n => g.addEventListener(n, () => { tip.hidden = true; }));
});
document.querySelector('.side a[aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'center' });
document.querySelectorAll('form[data-map]').forEach(form => {
  const sheets = [...form.querySelectorAll('.sheet')], picks = [...form.querySelectorAll('[name=pick]')].filter(p => p.value), columns = new Set(['date', 'desc', 'ref', 'debit', 'credit', 'amount', 'drcr', 'balance']);
  const field = n => form.elements['box_' + n], chosen = () => picks.find(p => p.checked), read = n => field(n).value ? field(n).value.split(',').map(Number) : null;
  const save = (n, b) => { field(n).value = b ? [b[0], ...b.slice(1).map(v => Math.min(1, Math.max(0, v)).toFixed(4))].join(',') : ''; draw(); };
  const draw = () => {
    form.querySelectorAll('.box').forEach(b => b.remove());
    sheets.forEach(s => s.classList.toggle('marking', !!chosen()));
    picks.forEach(p => {
      const b = read(p.value), column = columns.has(p.value);
      form.querySelector(`[data-clear="${p.value}"]`).hidden = !b;
      if (b) sheets.filter(s => column || +s.dataset.page === b[0]).forEach(s => {
        const e = document.createElement('div');
        e.className = 'box' + (column ? ' column' : '') + (p.checked ? ' on' : '');
        e.append(Object.assign(document.createElement('span'), { textContent: p.dataset.label }));
        Object.assign(e.style, { left: b[1] * 100 + '%', width: (b[3] - b[1]) * 100 + '%', top: column ? 0 : b[2] * 100 + '%', height: column ? '100%' : (b[4] - b[2]) * 100 + '%' });
        s.append(e);
      });
    });
  };
  sheets.forEach(s => {
    const page = +s.dataset.page, at = e => { const r = s.getBoundingClientRect(); return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height]; };
    let from = null, before = null;
    s.addEventListener('pointerdown', e => { if (!chosen() || e.button) return; e.preventDefault(); s.focus({ preventScroll: true }); from = at(e); before = read(chosen().value); s.setPointerCapture(e.pointerId); });
    s.addEventListener('pointermove', e => { if (!from) return; const to = at(e); save(chosen().value, [page, Math.min(from[0], to[0]), Math.min(from[1], to[1]), Math.max(from[0], to[0]), Math.max(from[1], to[1])]); });
    s.addEventListener('pointerup', () => { if (!from) return; from = null; const b = read(chosen().value); if (!b || b[3] - b[1] < .01) save(chosen().value, before); });
    s.addEventListener('pointercancel', () => { if (from) { from = null; save(chosen().value, before); } });
    s.addEventListener('keydown', e => {
      const p = chosen(), move = { ArrowLeft: [-.005, 0], ArrowRight: [.005, 0], ArrowUp: [0, -.005], ArrowDown: [0, .005] }[e.key];
      if (!p || !(move || e.key === 'Enter')) return;
      e.preventDefault();
      const b = read(p.value);
      if (!b) return save(p.value, [page, .4, .1, .6, .14]);
      if (!move) return;
      if (!e.shiftKey) { b[1] += move[0]; b[2] += move[1]; }
      b[3] += move[0]; b[4] += move[1];
      if (b[3] - b[1] >= .01 && b[4] > b[2] && b[1] >= 0 && b[2] >= 0 && b[3] <= 1 && b[4] <= 1) save(p.value, b);
    });
  });
  form.querySelectorAll('[name=pick]').forEach(p => p.addEventListener('change', draw));
  form.querySelectorAll('[data-clear]').forEach(b => b.addEventListener('click', () => save(b.dataset.clear, null)));
  draw();
});
if (document.querySelector('[data-restart]')) {
  // A picture is the only thing the page may load to see whether Fourwalls is back
  const ask = () => { const i = new Image(); i.onload = () => location.replace('/settings?note=restarted'); i.onerror = () => setTimeout(ask, 500); i.src = '/static/logo.svg?' + Date.now(); };
  setTimeout(ask, 2500);
}
document.querySelectorAll('form[data-divide]').forEach(f => {
  const parts = [...f.querySelectorAll('[name^=to_]')], out = f.querySelector('[data-left]'), whole = f.elements.whole;
  if (!out) return;
  const show = () => {
    const left = +f.dataset.divide - parts.reduce((n, p) => n + Math.round((parseFloat(p.value.replace(/,/g, '')) || 0) * 100), 0), rs = rupees(left);
    out.textContent = parts.some(p => p.value) ? (left > 0 ? `${rs} left to divide` : left < 0 ? `${rs} too much` : 'All of it is divided') : '';
  };
  parts.forEach(p => p.addEventListener('input', () => { if (whole) whole.value = ''; show(); }));
  if (whole) whole.addEventListener('change', () => { if (whole.value) parts.forEach(p => { p.value = ''; }); show(); });
  show();
});
document.querySelectorAll('[data-same]').forEach(b => b.addEventListener('click', () => {
  const f = document.getElementById(b.dataset.same), parts = [...f.querySelectorAll('[data-last]')], box = f.closest('details');
  if (box) box.open = true;
  parts.forEach(p => { p.value = p.dataset.last; p.dispatchEvent(new Event('input')); });
  parts[0].focus();
}));
document.querySelectorAll('form[data-tax]').forEach(f => {
  const tax = f.elements.tax, out = f.querySelector('[data-left]');
  const show = () => {
    const rest = +f.dataset.tax - Math.round((parseFloat(tax.value.replace(/,/g, '')) || 0) * 100), rs = rupees(rest);
    out.textContent = !tax.value.trim() || !rest ? 'Paid by card? Enter only the tax here.' : rest > 0 ? `${rs} is counted as charges` : `${rs} more than the payment`;
  };
  tax.addEventListener('input', show);
  show();
});
document.querySelectorAll('[data-all]').forEach(all => {
  const f = document.getElementById(all.dataset.all), boxes = [...f.elements].filter(e => e.type === 'checkbox'), button = f.querySelector('button');
  const show = () => { const n = boxes.filter(b => b.checked).length; button.disabled = !n; button.textContent = n ? `Undo ${n} ticked ${n === 1 ? 'file' : 'files'}` : 'Undo ticked files'; all.checked = n === boxes.length; all.indeterminate = n > 0 && !all.checked; };
  all.addEventListener('change', () => { boxes.forEach(b => { b.checked = all.checked; }); show(); });
  boxes.forEach(b => b.addEventListener('change', show));
  show();
});
