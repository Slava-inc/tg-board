/**
 * Смоук-проверка TMA в живом Chromium через CDP.
 *
 * Зачем: без сборщика и тестов JS единственный способ убедиться, что экраны
 * действительно рисуются, а не «синтаксис верный» — открыть приложение и
 * посмотреть на консоль и на разметку.
 *
 *   node tools/smoke-app.mjs [url]
 *
 * Выход: 0 — ошибок нет; 2 — есть ошибки консоли или разметка не собралась.
 */
import { WebSocket } from 'ws';
import { writeFileSync, existsSync } from 'node:fs';
import { spawn } from 'node:child_process';

const TARGET = process.argv[2] || 'http://127.0.0.1:8090/';
const CDP_HTTP = process.env.CDP_HTTP || 'http://127.0.0.1:9333';

/** Бинарник Playwright-Chromium на этой машине. */
function findChrome() {
  const candidates = [
    '/root/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome',
    '/root/.cache/ms-playwright/chromium-1217/chrome-linux64/chrome',
  ];
  return candidates.find((p) => existsSync(p)) || null;
}

async function cdpAlive() {
  try {
    const res = await fetch(`${CDP_HTTP}/json/version`);
    return res.ok;
  } catch { return false; }
}

/**
 * Смоук сам поднимает браузер, если он не запущен: иначе каждый прогон зависел
 * бы от состояния стенда, а после падения Chromium проверка врала бы «не удалось».
 */
let chromeProc = null;
async function ensureChrome() {
  if (await cdpAlive()) return;
  const binary = findChrome();
  if (!binary) throw new Error('Chromium не найден: укажите CDP_HTTP на живой браузер');
  chromeProc = spawn(binary, [
    '--headless', '--no-sandbox', '--disable-gpu',
    `--remote-debugging-port=${new URL(CDP_HTTP).port}`,
    '--user-data-dir=/tmp/chr-smoke', 'about:blank',
  ], { stdio: 'ignore', detached: true });
  for (let i = 0; i < 40; i++) {
    if (await cdpAlive()) return;
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error('Chromium не отвечает на CDP');
}

await ensureChrome();

const cdp = async (path, method = 'GET') => {
  const res = await fetch(`${CDP_HTTP}${path}`, { method });
  const text = await res.text();
  try { return JSON.parse(text); } catch {
    throw new Error(`CDP ${path} → ${text.slice(0, 120)}`);
  }
};

// В свежих сборках Chromium `/json/new` принимает только PUT — на GET вернётся
// текст с объяснением, а не JSON. Прежний прогон оставляет свои таргеты
// (`about:blank` остаётся навсегда), поэтому сначала закрываем их: иначе лента
// грузится в нескольких вкладках, и каждая тянет картинки своего стенда.
for (const target of await cdp('/json/list')) {
  // `/json/close` отвечает текстом `Target is closing`, если вкладка уже
  // закрывается, — это не ошибка, поэтому тело ответа здесь не разбираем.
  if (target.type === 'page') {
    await fetch(`${CDP_HTTP}/json/close/${target.id}`).catch(() => {});
  }
}
const { webSocketDebuggerUrl } = await cdp(`/json/new?${encodeURI(TARGET)}`, 'PUT');
const ownSocketUrl = webSocketDebuggerUrl;
const ws = new WebSocket(webSocketDebuggerUrl);

let nextId = 1;
const pending = new Map();
const errors = [];
const logs = [];

function send(method, params = {}) {
  const id = nextId++;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve) => pending.set(id, resolve));
}

ws.on('message', (raw) => {
  const msg = JSON.parse(raw.toString());
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg.result);
    pending.delete(msg.id);
    return;
  }
  if (msg.method === 'Runtime.exceptionThrown') {
    const d = msg.params.exceptionDetails;
    errors.push(d.exception?.description || d.text);
  }
  if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
    errors.push(msg.params.args.map((a) => a.value ?? a.description).join(' '));
  }
  if (msg.method === 'Log.entryAdded' && msg.params.entry.level === 'error') {
    logs.push(`${msg.params.entry.text} ${msg.params.entry.url || ''}`.trim());
  }
});

const evaluate = async (expression) => {
  const res = await send('Runtime.evaluate', {
    expression, returnByValue: true, awaitPromise: true,
  });
  if (res.exceptionDetails) {
    throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text);
  }
  return res.result.value;
};

ws.on('open', async () => {
  try {
    await send('Runtime.enable');
    await send('Log.enable');
    await send('Page.enable');
    await send('Emulation.setDeviceMetricsOverride', {
      width: 390, height: 844, deviceScaleFactor: 2, mobile: true,
    });

    // Таргет открыт сразу на `TARGET` (`/json/new?<url>`), поэтому повторный
    // `Page.navigate` не нужен: он запускал вторую загрузку страницы и вторую
    // ленту поверх первой.
    // Ждём отрисовку ленты: карточки приходят сетевым запросом.
    await new Promise((r) => setTimeout(r, 3500));

    const report = await evaluate(`(() => ({
      title: document.title,
      screen: document.body.dataset.screen,
      cards: document.querySelectorAll('#feed .card[data-id]').length,
      skeletons: document.querySelectorAll('#feed .card--skeleton').length,
      emptyHidden: document.getElementById('feed-empty').hidden,
      errorHidden: document.getElementById('feed-error').hidden,
      errorText: document.getElementById('feed-error-text').textContent,
      categories: document.querySelectorAll('#cat-list-form .cat-parent').length,
      cities: document.querySelectorAll('#form-city option').length,
      firstCardTitle: document.querySelector('#feed .card__title')?.textContent || null,
      firstCardPrice: document.querySelector('#feed .card__price')?.textContent || null,
    }))()`);

    console.log(JSON.stringify(report, null, 2));

    // Открываем карточку первого объявления — проверяем E2.
    const detail = await evaluate(`(async () => {
      if (!document.querySelector('#feed .card[data-id]')) return { screen: 'none', hasPrice: false };
      document.querySelector('#feed .card[data-id]').click();
      await new Promise((r) => setTimeout(r, 1500));
      return {
        screen: document.body.dataset.screen,
        detailHidden: document.getElementById('screen-detail').hidden,
        title: document.getElementById('detail-topbar-title').textContent,
        hasPrice: Boolean(document.querySelector('.detail__price')),
        hasContact: Boolean(document.querySelector('[data-contact]')),
      };
    })()`);
    console.log('detail:', JSON.stringify(detail));

    const shot = await send('Page.captureScreenshot', { format: 'png' });
    writeFileSync('/tmp/app-detail.png', Buffer.from(shot.data, 'base64'));

    // Возврат к ленте и снимок ленты.
    await evaluate(`(async () => {
      document.getElementById('btn-detail-back').click();
      await new Promise((r) => setTimeout(r, 800));
    })()`);
    const feedScreen = await evaluate(`document.body.dataset.screen`);
    const feedShot = await send('Page.captureScreenshot', { format: 'png' });
    writeFileSync('/tmp/app-feed.png', Buffer.from(feedShot.data, 'base64'));

    // Форма: переход по табу и вкладка категорий.
    const form = await evaluate(`(async () => {
      document.querySelector('.tab[data-goto="form"]').click();
      await new Promise((r) => setTimeout(r, 600));
      return {
        screen: document.body.dataset.screen,
        step: document.querySelector('#form-steps .steps__dot.is-active')?.textContent === ''
          ? document.querySelectorAll('#form-steps .steps__dot').length : 0,
        activeStepDot: Array.from(document.querySelectorAll('#form-steps .steps__dot'))
          .findIndex((d) => d.classList.contains('is-active')),
        catParents: document.querySelectorAll('#cat-list-form .cat-parent').length,
        cityOptions: document.querySelectorAll('#form-city option').length,
      };
    })()`);
    console.log('form:', JSON.stringify(form));

    // Фильтры: шторка открывается и применяет город.
    const filters = await evaluate(`(async () => {
      document.querySelector('.tab[data-goto="feed"]').click();
      await new Promise((r) => setTimeout(r, 400));
      document.getElementById('btn-filters').click();
      await new Promise((r) => setTimeout(r, 300));
      const opened = !document.getElementById('sheet-filters').hidden;
      const catParents = document.querySelectorAll('#cat-list .cat-parent').length;
      const city = document.getElementById('city-select');
      city.value = city.options[1].value;
      document.getElementById('filters-form').requestSubmit();
      await new Promise((r) => setTimeout(r, 1200));
      // Проверяем, что фильтр реально ушёл в URL и вернул подмножество,
      // затем сбрасываем — иначе следующие шаги зависят от наличия объявлений в городе.
      const cityValue = city.value;
      const chipsApplied = document.querySelectorAll('#active-filters [data-remove]').length;
      const urlApplied = location.search;
      document.getElementById('btn-reset-filters').click();
      await new Promise((r) => setTimeout(r, 1200));
      return {
        opened, catParents, cityValue, chipsApplied, urlApplied,
        chips: document.querySelectorAll('#active-filters [data-remove]').length,
        url: location.search,
        cards: document.querySelectorAll('#feed .card[data-id]').length,
      };
    })()`);
    console.log('filters:', JSON.stringify(filters));

    // Чип «Сбросить» над лентой (E7-4) должен снимать все фильтры.
    const resetChip = await evaluate(`(async () => {
      history.replaceState(null, '', '/?city=tashkent');
      await loadFeed();
      state.filters = readFiltersFromUrl();
      renderActiveFilterChips();
      const before = document.querySelectorAll('#active-filters [data-remove]').length;
      document.querySelector('#active-filters [data-reset-all]').click();
      await new Promise((r) => setTimeout(r, 1200));
      return {
        before,
        chipsAfter: document.querySelectorAll('#active-filters [data-remove]').length,
        cards: document.querySelectorAll('#feed .card[data-id]').length,
      };
    })()`);
    console.log('reset-chip:', JSON.stringify(resetChip));

    // Подача: три шага и создание объявления (E4 → E5).
    const create = await evaluate(`(async () => {
      document.querySelector('.tab[data-goto="form"]').click();
      await new Promise((r) => setTimeout(r, 500));
      const form = document.getElementById('listing-form');
      form.elements.title.value = 'Смоук-тест: велосипед';

      // Фото обязательно (E4): подкладываем сгенерированный canvas как файл.
      const canvas = document.createElement('canvas');
      canvas.width = 800; canvas.height = 600;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#8fb0d0'; ctx.fillRect(0, 0, 800, 600);
      const blob = await new Promise((res) => canvas.toBlob(res, 'image/jpeg', 0.8));
      const file = new File([blob], 'smoke.jpg', { type: 'image/jpeg' });
      const dt = new DataTransfer();
      dt.items.add(file);
      const input = document.getElementById('photo-input');
      input.files = dt.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise((r) => setTimeout(r, 1500));

      document.querySelector('#cat-list-form .cat-child').click();
      form.elements.title.dispatchEvent(new Event('input', { bubbles: true }));
      form.requestSubmit();
      await new Promise((r) => setTimeout(r, 300));
      const step2 = !form.querySelector('[data-step="2"]').hidden;
      form.elements.price.value = '1500000';
      form.elements.description.value = 'Проверка подачи из смоук-теста, описание достаточно длинное.';
      form.requestSubmit();
      await new Promise((r) => setTimeout(r, 300));
      const step3 = !form.querySelector('[data-step="3"]').hidden;
      return {
        step2, step3,
        thumbs: document.querySelectorAll('#photo-thumbs [data-del-photo]').length,
        hasPhone: Boolean(form.elements.phone),
      };
    })()`);
    console.log('create-steps:', JSON.stringify(create));

    const submitted = await evaluate(`(async () => {
      const form = document.getElementById('listing-form');
      form.requestSubmit();
      await new Promise((r) => setTimeout(r, 2500));
      return {
        screen: document.body.dataset.screen,
        successHidden: document.getElementById('screen-success').hidden,
        error: document.getElementById('form-error')?.hidden === false
          ? document.getElementById('form-error').textContent : null,
      };
    })()`);
    console.log('submitted:', JSON.stringify(submitted));

    // «Мои» (E6) и «Профиль» (E8): экран переключается, контент отрисован.
    const tabs = await evaluate(`(async () => {
      document.querySelector('.tab[data-goto="mine"]').click();
      await new Promise((r) => setTimeout(r, 700));
      const mine = {
        screen: document.body.dataset.screen,
        hidden: document.getElementById('screen-mine').hidden,
        text: (document.getElementById('mine-list') || document.body).textContent.trim().length,
      };
      document.querySelector('.tab[data-goto="profile"]').click();
      await new Promise((r) => setTimeout(r, 700));
      const profile = {
        screen: document.body.dataset.screen,
        hidden: document.getElementById('screen-profile').hidden,
        text: (document.getElementById('profile-body') || document.body).textContent.trim().length,
      };
      return { mine, profile };
    })()`);
    console.log('tabs:', JSON.stringify(tabs));

    // E2-6: жалоба на чужое объявление уходит на сервер и не ломает экран.
    const reported = await evaluate(`(async () => {
      document.querySelector('.tab[data-goto="feed"]').click();
      await new Promise((r) => setTimeout(r, 600));
      history.replaceState(null, '', '/');
      await loadFeed();
      await new Promise((r) => setTimeout(r, 800));
      const card = document.querySelector('#feed .card[data-id]');
      card.click();
      await new Promise((r) => setTimeout(r, 1200));
      const btn = document.querySelector('[data-report]');
      if (!btn) return { hasButton: false };
      btn.click();
      await new Promise((r) => setTimeout(r, 1200));
      const toastText = document.getElementById('toast')?.textContent || '';
      return { hasButton: true, toastText, screen: document.body.dataset.screen };
    })()`);
    console.log('report:', JSON.stringify(reported));

    // E6-2/3/4: своё объявление — счётчики, правка, снятие и возврат.
    const mine = await evaluate(`(async () => {
      await openMine();
      await new Promise((r) => setTimeout(r, 800));
      const items = document.querySelectorAll('#mine-list .mine-item');
      const hasStats = document.querySelectorAll('#mine-list .mine-item__meta .badge').length;
      const edit = document.querySelector('#mine-list [data-mine-edit]');
      if (!edit) return { items: items.length, hasStats };
      edit.click();
      await new Promise((r) => setTimeout(r, 800));
      const form = document.getElementById('listing-form');
      const editingScreen = document.body.dataset.screen;
      const note = document.getElementById('form-note').hidden === false;
      const before = form.elements.title.value;
      form.elements.title.value = before + ' (правка)';
      form.elements.title.dispatchEvent(new Event('input', { bubbles: true }));
      form.requestSubmit();
      await new Promise((r) => setTimeout(r, 2200));
      const afterEdit = document.body.dataset.screen;
      // Снимаем то же объявление из «Моих» (E6-4) и возвращаем обратно.
      await openMine();
      await new Promise((r) => setTimeout(r, 800));
      window.confirm = () => true;
      // Снимать можно только активное (L5): правка вернула объявление в
      // проверку, поэтому сначала одобряем его как модератор (N4).
      const ownId = document.querySelector('#mine-list .mine-item[data-id]')?.dataset.id || '';
      await openQueue();
      await new Promise((r) => setTimeout(r, 1200));
      let own = Array.from(document.querySelectorAll('#queue-list .queue-item'))
        .find((el) => el.dataset.id === ownId);
      const more = document.getElementById('btn-queue-more');
      while (!own && more && !more.hidden) {
        more.click();
        await new Promise((r) => setTimeout(r, 1200));
        own = Array.from(document.querySelectorAll('#queue-list .queue-item'))
          .find((el) => el.dataset.id === ownId);
      }
      own?.querySelector('[data-approve]')?.click();
      await new Promise((r) => setTimeout(r, 1500));
      await openMine();
      await new Promise((r) => setTimeout(r, 800));
      const archive = document.querySelector('#mine-list [data-mine-archive]');
      const hadArchive = Boolean(archive);
      if (archive) {
        archive.click();
        await new Promise((r) => setTimeout(r, 1500));
      }
      const archived = document.querySelectorAll('#mine-list .badge--archived').length;
      const restore = document.querySelector('#mine-list [data-mine-restore]');
      const hadRestore = Boolean(restore);
      if (restore) {
        restore.click();
        await new Promise((r) => setTimeout(r, 1500));
      }
      return {
        items: items.length, hasStats, editingScreen, note, afterEdit,
        hadArchive, archived, hadRestore,
        restored: document.querySelectorAll('#mine-list .mine-item').length,
      };
    })()`);
    console.log('mine:', JSON.stringify(mine));

    // N4: очередь модерации открывается из профиля и показывает заявки.
    const queue = await evaluate(`(async () => {
      document.querySelector('.tab[data-goto="profile"]').click();
      await new Promise((r) => setTimeout(r, 500));
      const row = document.querySelector('[data-goto="queue"]');
      if (!row) return { hasRow: false };
      row.click();
      await new Promise((r) => setTimeout(r, 1500));
      return {
        hasRow: true,
        screen: document.body.dataset.screen,
        hidden: document.getElementById('screen-queue').hidden,
        items: document.querySelectorAll('#queue-list .queue-item').length,
        hasModerate: Boolean(document.querySelector('#queue-list [data-approve]')),
        hasReject: Boolean(document.querySelector('#queue-list [data-reject]')),
      };
    })()`);
    console.log('queue:', JSON.stringify(queue));

    // `blob:` — превью выбранного фото: их URL освобождаются после отправки,
    // и Chromium пишет ERR_FILE_NOT_FOUND. Это не ошибка приложения.
    const problems = [...errors, ...logs].filter((p) => !p.includes('blob:'));
    if (problems.length) {
      console.error('ОШИБКИ КОНСОЛИ:');
      problems.forEach((p) => console.error(' -', p));
      // Подсказка, а не диагноз: смоук ходит из headless-браузера без
      // `Telegram.WebApp`, поэтому `initData` он не отправляет. На стенде
      // (`dev-server.py`) это спасает флаг анонимной записи, а у боевого
      // `server/serve.py` такой флаг выключен намеренно — и тогда 401 на
      // `/media`, `/my/*` и `/moderation/*` ожидаем. Проверка клиента идёт
      // против стенда (`sh tools/stand-up.sh`), а не против `serve.py`.
      if (problems.some((p) => p.includes(' 401 '))) {
        console.error('Подсказка: 401 на запись — сервер без анонимной записи '
          + '(server/serve.py). Смоук запускается на стенде: sh tools/stand-up.sh');
      }
    }

    const ok = report.cards > 0 && report.errorHidden && !problems.length
      && detail.hasPrice && detail.screen === 'detail'
      && feedScreen === 'feed' && form.screen === 'form'
      && filters.opened && filters.cards > 0 && filters.chipsApplied > 0
      && filters.urlApplied.includes('city=')
      && resetChip.before > 0 && resetChip.chipsAfter === 0 && resetChip.cards > 0
      && create.step2 && create.step3 && create.thumbs > 0
      && submitted.screen === 'success' && !submitted.successHidden
      && tabs.mine.screen === 'mine' && !tabs.mine.hidden && tabs.mine.text > 0
      && tabs.profile.screen === 'profile' && !tabs.profile.hidden && tabs.profile.text > 0
      // E2-6: кнопка жалобы есть, запрос прошёл (тост — любой из ответов сервера).
      && reported.hasButton === true && reported.toastText.length > 0
      // E6-2..4: счётчики видны, правка открывает форму, снятие/возврат работают.
      && mine.items > 0 && mine.hasStats > 0 && mine.editingScreen === 'form'
      && mine.note === true && mine.afterEdit === 'mine'
      && mine.hadArchive === true && mine.archived > 0
      && mine.hadRestore === true && mine.restored > 0
      // N4: очередь открывается из профиля и содержит заявки с кнопками.
      && queue.hasRow === true && queue.screen === 'queue' && !queue.hidden
      && queue.items > 0 && queue.hasModerate && queue.hasReject;
    console.log(ok ? 'SMOKE OK' : 'SMOKE FAIL');
    // Таргет закрываем всегда: иначе за десяток прогонов в Chromium копятся
    // вкладки со своим SSE и своей лентой.
    const own = (await cdp('/json/list')).find((t) => t.webSocketDebuggerUrl === ownSocketUrl);
    if (own) await fetch(`${CDP_HTTP}/json/close/${own.id}`).catch(() => {});
    process.exit(ok ? 0 : 2);
  } catch (err) {
    console.error('ОШИБКА ПРОВЕРКИ:', err.message);
    process.exit(2);
  } finally {
    ws.close();
  }
});
