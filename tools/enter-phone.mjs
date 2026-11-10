// Ввод номера телефона на экране «Sign in to Telegram» + нажатие NEXT.
// Использование: node enter-phone.mjs 77001234567 [--next]
// Номер — только цифры (с кодом страны). Страну выбирают отдельно, здесь не трогаем.
//
// Особенность Telegram Web K: поля — не <input>, а <div class="input-field-input"
// contenteditable="true">, поэтому ввод идёт через Input.insertText после фокуса.
const phone = (process.argv[2] || '').replace(/\D/g, '');
if (!phone) {
  console.error('укажите номер: node tools/enter-phone.mjs 77001234567');
  process.exit(1);
}

const port = '9333';
const list = await fetch(`http://127.0.0.1:${port}/json/list`).then((r) => r.json());
const page = list.find((t) => t.type === 'page' && String(t.url).includes('web.telegram.org'));
if (!page) {
  console.error('нет вкладки web.telegram.org');
  process.exit(2);
}
const ws = new WebSocket(page.webSocketDebuggerUrl);
let id = 0;
const pend = new Map();
const call = (m, p = {}) =>
  new Promise((res, rej) => {
    const i = ++id;
    pend.set(i, { res, rej });
    ws.send(JSON.stringify({ id: i, method: m, params: p }));
  });
ws.addEventListener('message', (e) => {
  const m = JSON.parse(e.data);
  const s = pend.get(m.id);
  if (!s) return;
  pend.delete(m.id);
  m.error ? s.rej(new Error(JSON.stringify(m.error))) : s.res(m.result);
});
await new Promise((r) => ws.addEventListener('open', r, { once: true }));

// Поле номера — второй contenteditable (первый — страна).
const focus = `(() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const fields = [...document.querySelectorAll('div.input-field-input[contenteditable="true"]')].filter(vis);
  if (fields.length === 0) return { ok: false, why: 'нет полей ввода' };
  const target = fields[fields.length - 1];
  target.focus();
  const range = document.createRange();
  range.selectNodeContents(target);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
  return { ok: true, fields: fields.length, before: target.textContent };
})()`;
const focused = await call('Runtime.evaluate', { expression: focus, returnByValue: true });
console.log('поле:', JSON.stringify(focused.result.value));
if (!focused.result.value?.ok) {
  ws.close();
  process.exit(3);
}

// Настоящий ввод: keydown/keypress/input порождает сам браузер.
await call('Input.insertText', { text: phone });
await new Promise((r) => setTimeout(r, 400));

const check = await call('Runtime.evaluate', {
  expression: `(() => {
    const fields = [...document.querySelectorAll('div.input-field-input[contenteditable="true"]')];
    return fields.map((f) => (f.textContent || '').trim());
  })()`,
  returnByValue: true,
});
console.log('введено:', JSON.stringify(check.result.value));

const shot = await call('Page.captureScreenshot', { format: 'png' });
const { writeFileSync } = await import('node:fs');
writeFileSync('/tmp/phone-typed.png', Buffer.from(shot.data, 'base64'));
console.log('снимок: /tmp/phone-typed.png');

if (process.argv.includes('--next')) {
  const pressed = await call('Runtime.evaluate', {
    expression: `(() => {
      const btn = [...document.querySelectorAll('button')].find((b) => /NEXT/i.test(b.textContent || ''));
      if (!btn) return 'нет кнопки NEXT';
      btn.click();
      return 'NEXT нажата';
    })()`,
    returnByValue: true,
  });
  console.log(pressed.result.value);
}
ws.close();
process.exit(0);
