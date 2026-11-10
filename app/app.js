/* TMA-клиент доски объявлений.

   Правила, которые здесь соблюдаются (и почему):

   * всё, что можно проверить на сервере, проверяется на сервере — клиент только
     предотвращает заведомо провальные отправки (E4-S6);
   * «пусто» и «ошибка» — разные состояния с разными действиями (S1);
   * новые объявления из SSE не вставляются в список молча (E1-B4);
   * фильтры живут в URL, чтобы ссылку можно было переслать (E7-3).

   Экраны: feed (E1) → detail (E2) → form (E4) → success (E5) / mine (E6),
   profile (E8), фильтры — шторка (E7).
*/
'use strict';

const API = (() => {
  // Один и тот же origin, что отдал страницу: TMA не умеет ходить на чужой домен
  // без настройки, а на стенде `b6a` статика и API живут вместе.
  const base = location.origin;
  return {
    listings: (params) => `${base}/api/v1/listings${qs(params)}`,
    listing: (id) => `${base}/api/v1/listings/${encodeURIComponent(id)}`,
    categories: () => `${base}/api/v1/categories`,
    cities: () => `${base}/api/v1/cities`,
    events: (lastId) => `${base}/api/v1/events?lastEventId=${lastId || 0}`,
    // Действия из контракта `openapi.yaml`; клиент не строит пути вручную.
    contact: (id) => `${base}/api/v1/listings/${encodeURIComponent(id)}/contact`,
    views: (id) => `${base}/api/v1/listings/${encodeURIComponent(id)}/views`,
    restore: (id) => `${base}/api/v1/listings/${encodeURIComponent(id)}/restore`,
    mine: () => `${base}/api/v1/my/listings`,
    stats: (id) => `${base}/api/v1/stats/listings/${encodeURIComponent(id)}`,
    media: () => `${base}/api/v1/media`,
    reports: () => `${base}/api/v1/moderation/reports`,
    queue: (params) => `${base}/api/v1/moderation/queue${qs(params)}`,
    moderate: (id) => `${base}/api/v1/moderation/listings/${encodeURIComponent(id)}`,
  };
})();

function qs(params) {
  const usp = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) {
    if (v !== undefined && v !== null && v !== '') usp.set(k, v);
  }
  const s = usp.toString();
  return s ? `?${s}` : '';
}

/** Состояние приложения. Одно место, из которого читают все экраны. */
const state = {
  tg: window.Telegram?.WebApp || null,
  user: null,
  categories: [],
  cities: [],
  filters: {},          // {cat, city, min, max, condition, q} — E7-3
  items: [],
  nextCursor: null,
  hasMore: false,
  loading: false,
  error: null,
  seenEventId: 0,
  pendingNew: 0,        // сколько новых пришло по SSE, но не показано (E1-B4)
  screen: 'feed',
  scrollByScreen: {},
  queue: { items: [], nextCursor: null },   // N4: очередь модератора
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/** Экранирование: заголовки приходят от пользователей, `innerHTML` обязателен. */
function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, (ch) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

/** E1-B6: цена без значения — «Договорная». */
function formatPrice(item) {
  if (item.priceNegotiable || item.price === null || item.price === undefined) return 'Договорная';
  const n = Number(item.price);
  if (!Number.isFinite(n)) return 'Договорная';
  return `${n.toLocaleString('ru-RU')} ${item.currency === 'UZS' ? 'сум' : (item.currency || '')}`.trim();
}

/** «N мин назад» для ленты (E1-S2). */
function timeAgo(iso) {
  const then = Date.parse(iso);
  if (!Number.isFinite(then)) return '';
  const diff = Math.max(0, Date.now() - then);
  const min = Math.floor(diff / 60000);
  if (min < 1) return 'только что';
  if (min < 60) return `${min} мин назад`;
  const hours = Math.floor(min / 60);
  if (hours < 24) return `${hours} ч назад`;
  const days = Math.floor(hours / 24);
  if (days === 1) return 'вчера';
  if (days < 31) return `${days} дн назад`;
  return new Date(then).toLocaleDateString('ru-RU');
}

function formatDate(iso) {
  const t = Date.parse(iso);
  return Number.isFinite(t) ? new Date(t).toLocaleDateString('ru-RU') : '';
}

let toastTimer = null;
function toast(text, ms = 2600) {
  const el = $('#toast');
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, ms);
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, {
    headers: { Accept: 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!res.ok) {
    const problem = data && typeof data === 'object' ? data : {};
    const err = new Error(problem.detail || problem.title || `Ошибка ${res.status}`);
    err.status = res.status;
    err.code = problem.code;
    err.problem = problem;
    throw err;
  }
  return data;
}

// ── Лента (E1) ────────────────────────────────────────────────────────────

function filtersToParams(filters, cursor) {
  // Имена параметров — ровно как в `openapi.yaml` (`CategorySlug`, `PriceMin`…),
  // иначе сервер молча проигнорирует фильтр и вернёт всю ленту.
  return {
    category: filters.cat || '',
    city: filters.city || '',
    min: filters.min || '',
    max: filters.max || '',
    condition: filters.condition || '',
    q: filters.q || '',
    limit: 20,
    cursor: cursor || '',
  };
}

function renderSkeletons(count = 6) {
  const feed = $('#feed');
  feed.innerHTML = '';
  const tpl = $('#tpl-skeleton');
  for (let i = 0; i < count; i += 1) feed.append(tpl.content.cloneNode(true));
}

function cardMarkup(item) {
  const photo = item.cover?.url
    ? `<img class="card__photo" src="${esc(item.cover.url)}" alt="" loading="lazy">`
    : '<div class="card__photo card__photo--empty">Нет фото</div>';
  const where = [item.category?.name, item.city?.name].filter(Boolean).join(' · ');
  return `
    <button class="card" type="button" data-id="${esc(item.id)}">
      ${photo}
      <div class="card__body">
        <p class="card__title">${esc(item.title)}</p>
        <div class="card__price">${esc(formatPrice(item))}</div>
        <div class="card__meta">${esc(where)} · ${esc(timeAgo(item.createdAt))}</div>
      </div>
    </button>`;
}

function hasActiveFilters() {
  const f = state.filters;
  return Boolean(f.cat || f.city || f.min || f.max || f.condition || f.q);
}

function renderActiveFilterChips() {
  const box = $('#active-filters');
  const f = state.filters;
  const chips = [];
  if (f.q) chips.push(['q', `«${f.q}»`]);
  if (f.cat) {
    const c = state.categories.find((x) => x.slug === f.cat);
    chips.push(['cat', c ? c.name : f.cat]);
  }
  if (f.city) {
    const c = state.cities.find((x) => x.slug === f.city);
    chips.push(['city', c ? c.name : f.city]);
  }
  if (f.min) chips.push(['min', `от ${f.min}`]);
  if (f.max) chips.push(['max', `до ${f.max}`]);
  if (f.condition) chips.push(['condition', f.condition === 'new' ? 'Новое' : 'Б/у']);

  $('#filters-dot').hidden = chips.length === 0;
  if (!chips.length) { box.hidden = true; box.innerHTML = ''; return; }

  box.hidden = false;
  box.innerHTML = chips
    .map(([key, label]) => `<button class="chip" type="button" data-remove="${esc(key)}">${esc(label)} ✕</button>`)
    .join('') + '<button class="chip chip--action" type="button" data-reset-all>Сбросить</button>';
}

function showFeedError(message) {
  state.error = message;
  $('#feed-error').hidden = false;
  $('#feed-error-text').textContent = message;
}

function hideFeedError() {
  state.error = null;
  $('#feed-error').hidden = true;
}

function renderFeedEmpty() {
  const empty = $('#feed-empty');
  const filtered = hasActiveFilters();
  empty.hidden = false;
  // S1: «пусто» и «ничего не нашлось» — разные причины и разные действия (E1-S4).
  $('#empty-title').textContent = filtered ? 'Ничего не нашлось' : 'Объявлений пока нет';
  $('#empty-text').textContent = filtered
    ? 'Попробуйте изменить фильтры — возможно, подходящее объявление есть в другой категории.'
    : 'Станьте первым, кто разместит объявление.';
  const action = $('#empty-action');
  action.textContent = filtered ? 'Сбросить фильтры' : 'Разместить первым';
  action.dataset.action = filtered ? 'reset' : 'create';
}

async function loadFeed({ reset = true } = {}) {
  if (state.loading) return;
  state.loading = true;
  hideFeedError();
  $('#feed-empty').hidden = true;

  if (reset) {
    state.items = [];
    state.nextCursor = null;
    renderSkeletons();
  }

  try {
    const data = await apiFetch(API.listings(filtersToParams(state.filters, reset ? null : state.nextCursor)));
    const items = data.items || [];
    state.items = reset ? items : state.items.concat(items);
    state.nextCursor = data.nextCursor || null;
    state.hasMore = Boolean(data.hasMore);
    cacheFeed(state.items);

    const feed = $('#feed');
    feed.innerHTML = '';
    if (!state.items.length) {
      renderFeedEmpty();
    } else {
      feed.innerHTML = state.items.map(cardMarkup).join('');
    }
    $('#feed-more').hidden = !state.hasMore || !state.items.length;
  } catch (err) {
    // S4/S3: офлайн-кэш остаётся на экране, ошибка — с действием «Повторить».
    const cached = readCachedFeed();
    if (reset && cached.length) {
      state.items = cached;
      $('#feed').innerHTML = cached.map(cardMarkup).join('');
    }
    showFeedError(navigator.onLine
      ? (err.message || 'Не удалось загрузить объявления.')
      : 'Нет связи. Показаны сохранённые объявления.');
  } finally {
    state.loading = false;
    $('#feed-more').hidden = !state.hasMore || !state.items.length;
  }
}

// Кэш ленты для S4: только карточки, без персональных данных.
const FEED_CACHE_KEY = 'board.feed.v1';

function cacheFeed(items) {
  try {
    sessionStorage.setItem(FEED_CACHE_KEY, JSON.stringify(items.slice(0, 40)));
  } catch { /* приватный режим — кэш не критичен */ }
}

function readCachedFeed() {
  try {
    const raw = sessionStorage.getItem(FEED_CACHE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch { return []; }
}

// ── Карточка объявления (E2) ──────────────────────────────────────────────

async function openDetail(id, { push = true } = {}) {
  go('detail');
  const body = $('#detail-body');
  $('#detail-topbar-title').textContent = 'Объявление';
  // S2: скелетон вместо пустого экрана, пока грузится карточка.
  body.innerHTML = '<div class="detail"><div class="sk sk-line sk-line--w70"></div>'
    + '<div class="sk sk-line sk-line--w40"></div>'
    + '<div class="sk" style="height:220px;border-radius:12px;margin-top:12px"></div></div>';

  if (push) history.pushState({ screen: 'detail', id }, '', `/listing/${id}`);

  let item;
  try {
    item = await apiFetch(API.listing(id));
  } catch (err) {
    body.innerHTML = `<div class="banner banner--error">${esc(
      err.status === 404 ? 'Объявление не найдено — возможно, его сняли.' : (err.message || 'Не удалось открыть объявление.')
    )}<button type="button" class="linkbtn" data-retry="${esc(id)}">Повторить</button></div>`;
    return;
  }
  renderDetail(item);
  // E6-2: свой просмотр автором не накручивает статистику.
  if (!item.isMine) registerView(item.id);
}

function renderDetail(item) {
  const photos = (item.photos && item.photos.length)
    ? item.photos
    : (item.cover?.url ? [item.cover] : []);
  let index = 0;

  const gallery = photos.length
    ? `<div class="gallery">
         <img class="gallery__img" id="gallery-img" src="${esc(photos[0].url)}" alt="">
         ${photos.length > 1 ? `
           <button class="gallery__nav gallery__nav--prev" type="button" data-gal="-1" aria-label="Предыдущее фото"></button>
           <button class="gallery__nav gallery__nav--next" type="button" data-gal="1" aria-label="Следующее фото"></button>
           <div class="gallery__counter" id="gallery-counter">1/${photos.length}</div>` : ''}
       </div>`
    : '<div class="card__photo card__photo--empty">Нет фото</div>';

  const statusBadge = item.status && item.status !== 'active'
    ? `<span class="badge badge--${esc(item.status)}">${
        { pending: 'На проверке', rejected: 'Отклонено', archived: 'Снято с публикации' }[item.status] || esc(item.status)
      }</span>`
    : '';

  // E2-8: снятое объявление — баннер, связь недоступна.
  const archivedBanner = item.status === 'archived'
    ? '<div class="banner banner--error">Объявление снято с публикации. Связаться с продавцом нельзя.</div>'
    : '';

  const seller = item.seller || {};
  const initial = (seller.displayName || '?').trim().charAt(0).toUpperCase() || '?';
  // E6-3/E6-4: действия автора видны только ему — сервер всё равно проверит владельца.
  const isMine = Boolean(item.isMine);
  const archived = item.status === 'archived';

  const body = $('#detail-body');
  body.innerHTML = `
    ${archivedBanner}
    ${gallery}
    <div class="detail">
      <h2 class="detail__title">${esc(item.title)}</h2>
      <div class="detail__price">${esc(formatPrice(item))}</div>
      ${statusBadge}

      <div class="detail__attrs">
        <div class="detail__attr"><span>Категория</span><span>${esc(item.category?.name || '—')}</span></div>
        <div class="detail__attr"><span>Город</span><span>${esc(item.city?.name || '—')}</span></div>
        <div class="detail__attr"><span>Состояние</span><span>${item.condition === 'new' ? 'Новое' : 'Б/у'}</span></div>
        <div class="detail__attr"><span>Опубликовано</span><span>${esc(formatDate(item.createdAt))}</span></div>
        <!-- E6-2: счётчики видны только автору и приходят вместе с карточкой. -->
        ${isMine && item.stats ? `
        <div class="detail__attr"><span>Просмотры</span><span>${Number(item.stats.views || 0)}</span></div>
        <div class="detail__attr"><span>Контакты</span><span>${Number(item.stats.contacts || 0)}</span></div>` : ''}
      </div>

      ${item.description ? `<p class="detail__desc">${esc(item.description)}</p>` : ''}

      ${item.seller ? `
        <div class="detail__section">
          <div class="detail__seller">
            ${seller.avatarUrl
              ? `<img class="detail__avatar" src="${esc(seller.avatarUrl)}" alt="">`
              : `<div class="detail__avatar">${esc(initial)}</div>`}
            <div>
              <div>${esc(seller.displayName || 'Продавец')}</div>
              <div class="card__meta">на доске с ${esc(formatDate(seller.memberSince) || '—')}</div>
            </div>
          </div>
        </div>` : ''}

      <div class="detail__actions">
        ${archived
          ? '<button class="btn btn--ghost" type="button" disabled>Связь недоступна</button>'
          : `<button class="btn btn--primary" type="button" data-contact="${esc(item.id)}">Написать продавцу</button>`}
        ${isMine ? `
          <button class="btn btn--ghost" type="button" data-edit="${esc(item.id)}">Редактировать</button>
          ${archived
            ? `<button class="btn btn--ghost" type="button" data-restore="${esc(item.id)}">Вернуть в публикацию</button>`
            : `<button class="btn btn--ghost" type="button" data-archive="${esc(item.id)}">Снять с публикации</button>`}`
          : `<button class="btn btn--ghost" type="button" data-report="${esc(item.id)}">Пожаловаться</button>`}
      </div>
    </div>`;

  if (photos.length > 1) {
    const img = $('#gallery-img');
    const counter = $('#gallery-counter');
    $$('[data-gal]', body).forEach((btn) => {
      btn.addEventListener('click', () => {
        index = (index + Number(btn.dataset.gal) + photos.length) % photos.length;
        img.src = photos[index].url;
        counter.textContent = `${index + 1}/${photos.length}`;
      });
    });
  }

  state.detail = item;
}

// ── E3: связь с продавцом ─────────────────────────────────────────────────

/**
 * E3-1: контакт запрашивается у сервера, а не собирается в клиенте — так
 * телефон не попадает в DOM ни в одном режиме (сервер вернёт только `tgUrl`,
 * `E3-2` — вне Telegram контакт скрыт).
 */
async function contactSeller(id) {
  const tg = state.tg;
  if (!tg && !authHeaders().Authorization) {
    toast('Откройте объявление в Telegram, чтобы написать продавцу.');
    return;
  }
  try {
    const contact = await apiFetch(API.contact(id), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify({}),
    });
    const link = contact?.tgUrl;
    if (!link) throw new Error('Ссылка на чат не получена');
    if (tg && typeof tg.openTelegramLink === 'function') tg.openTelegramLink(link);
    else window.open(link, '_blank', 'noopener');
    // `phone` сервер не отдаёт (U2) — честно говорим, что номер покажет бот.
    if (contact.mode === 'phone' && !contact.phone) toast('Номер пришлёт бот в чате.');
  } catch (err) {
    if (err.status === 401) toast('Откройте объявление в Telegram, чтобы написать продавцу.');
    else toast(err.message || 'Не удалось получить контакт продавца.');
  }
}

/** E6-2 / D6: просмотр засчитывается один раз в час на устройство. */
const VIEWER_KEY_LS = 'board.viewer.v1';

function viewerKey() {
  try {
    let key = localStorage.getItem(VIEWER_KEY_LS);
    if (!key) {
      key = (crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`).slice(0, 36);
      localStorage.setItem(VIEWER_KEY_LS, key);
    }
    return key;
  } catch { return 'anon'; }
}

/** Beacon не ждём и не ловим ошибки: счётчик не влияет на карточку (D6). */
function registerView(id) {
  try {
    fetch(API.views(id), {
      method: 'POST',
      keepalive: true,
      headers: { 'X-Viewer-Key': viewerKey(), ...authHeaders() },
    }).catch(() => {});
  } catch { /* нет сети — не повод ломать экран */ }
}

function reportListing(id) {
  if (!id) { toast('Пожаловаться можно на конкретное объявление.'); return; }
  // E2-6: жалоба идёт на сервер; повтор от того же пользователя — 409.
  // `reason` — перечень схемы (`spam|fraud|forbidden|wrong_category|other`);
  // в карточке спрашивать нечего, поэтому «другое».
  apiFetch(API.reports(), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ listingId: id, reason: 'other' }),
  }).then(() => toast('Жалоба отправлена на проверку.'))
    .catch((err) => {
      if (err.status === 409) toast('Вы уже жаловались на это объявление.');
      else if (err.status === 401) toast('Пожаловаться можно из Telegram Mini App.');
      else toast(err.message || 'Не удалось отправить жалобу.');
    });
}

// ── Подача объявления (E4) ────────────────────────────────────────────────

const DRAFT_KEY = 'board.draft.v1';
const MAX_PHOTOS = 10;

const draft = {
  step: 1,
  categorySlug: '',
  photos: [],            // { id, url } — серверные id после загрузки
  submitting: false,
  editing: null,         // id объявления в режиме правки (E6-3)
  rejectionReason: '',
};

function newIdempotencyKey() {
  // E4-S3: повтор после сетевой ошибки не должен создавать дубль.
  if (window.crypto?.randomUUID) return window.crypto.randomUUID();
  return `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

let idempotencyKey = newIdempotencyKey();

function formValues() {
  const form = $('#listing-form');
  const data = new FormData(form);
  return {
    title: (data.get('title') || '').toString().trim(),
    citySlug: (data.get('citySlug') || '').toString(),
    price: (data.get('price') || '').toString().trim(),
    priceNegotiable: data.get('priceNegotiable') !== null,
    description: (data.get('description') || '').toString().trim(),
    condition: (data.get('condition') || 'used').toString(),
    contactMethod: (data.get('contactMethod') || 'telegram').toString(),
    phone: (data.get('phone') || '').toString().trim(),
  };
}

/** Валидация шага. Возвращает текст первой ошибки или пустую строку. */
function validateStep(step) {
  const v = formValues();
  if (step === 1) {
    if (v.title.length < 8) return 'Заголовок — минимум 8 символов.';
    if (v.title.length > 80) return 'Заголовок — не больше 80 символов.';
    // «не из одних цифр» — правило из E4, шаг 1.
    if (!/[^\d\s]/.test(v.title)) return 'Заголовок не может состоять только из цифр.';
    if (!draft.categorySlug) return 'Выберите категорию.';
    if (!v.citySlug) return 'Выберите город.';
    if (!draft.photos.length) return 'Добавьте хотя бы одно фото — кнопка «＋ Добавить фото» выше.';
    return '';
  }
  if (step === 2) {
    if (!v.priceNegotiable) {
      const price = Number(v.price);
      if (!v.price || !Number.isFinite(price) || price <= 0) return 'Укажите цену или отметьте «Договорная».';
      if (price > 1e9) return 'Цена слишком большая.';
    }
    if (v.description.length > 2000) return 'Описание — не больше 2000 символов.';
    return '';
  }
  if (v.contactMethod === 'phone') {
    const digits = v.phone.replace(/\D/g, '');
    if (digits.length < 9) return 'Телефон — не меньше 9 цифр.';
  }
  return '';
}

function showStep(step) {
  draft.step = step;
  // E6-3: правим уже заполненное объявление — дробить его на три шага незачем,
  // поэтому в режиме правки видны все поля сразу.
  $$('.form__step').forEach((fs) => {
    fs.hidden = !draft.editing && Number(fs.dataset.step) !== step;
  });
  $$('.steps__dot').forEach((dot, i) => dot.classList.toggle('is-active', i < step));
  $('#form-step').textContent = `${step}/3`;
  $('#btn-step-prev').hidden = step === 1;
  $('#btn-step-next').textContent = step === 3
    ? (draft.editing ? 'Сохранить' : 'Опубликовать')
    : 'Далее';
  $('#form-title').textContent = draft.editing ? 'Редактирование' : 'Новое объявление';
  // E4-S2: в правке не обещаем повторную публикацию — объявление уйдёт на проверку.
  const note = $('#form-note');
  if (note) {
    note.textContent = draft.editing
      ? (draft.rejectionReason
        ? `Причина отказа: ${draft.rejectionReason}. После сохранения объявление снова уйдёт на проверку.`
        : 'После сохранения изменений объявление снова попадёт на проверку.')
      : 'Перед публикацией проверим объявление — это занимает до нескольких минут.';
  }
  $('#form-error').hidden = true;
  if (step === 3) renderPreview();
  persistDraft();
}

function renderPreview() {
  const v = formValues();
  const cat = state.categories.find((c) => c.slug === draft.categorySlug);
  const city = state.cities.find((c) => c.slug === v.citySlug);
  $('#form-preview').innerHTML = `
    <div class="preview__row"><span>Заголовок</span><span>${esc(v.title || '—')}</span></div>
    <div class="preview__row"><span>Категория</span><span>${esc(cat?.name || '—')}</span></div>
    <div class="preview__row"><span>Город</span><span>${esc(city?.name || '—')}</span></div>
    <div class="preview__row"><span>Цена</span><span>${esc(
      v.priceNegotiable ? 'Договорная' : (v.price ? `${Number(v.price).toLocaleString('ru-RU')} сум` : '—')
    )}</span></div>
    <div class="preview__row"><span>Фото</span><span>${draft.photos.length}</span></div>`;
}

/** E4-S1: черновик переживает закрытие приложения. */
function persistDraft() {
  try {
    const v = formValues();
    localStorage.setItem(DRAFT_KEY, JSON.stringify({
      ...v, categorySlug: draft.categorySlug, step: draft.step,
      photos: draft.photos, savedAt: Date.now(),
    }));
  } catch { /* приватный режим */ }
}

function restoreDraft() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null'); } catch { saved = null; }
  if (!saved) return false;
  if (Date.now() - (saved.savedAt || 0) > 7 * 24 * 3600 * 1000) return false;

  const form = $('#listing-form');
  for (const name of ['title', 'price', 'description', 'condition', 'phone', 'citySlug']) {
    const el = form.elements[name];
    if (el && saved[name] !== undefined) el.value = saved[name];
  }
  if (saved.priceNegotiable) form.elements.priceNegotiable.checked = true;
  if (saved.contactMethod) {
    const radio = form.querySelector(`input[name="contactMethod"][value="${saved.contactMethod}"]`);
    if (radio) radio.checked = true;
  }
  draft.categorySlug = saved.categorySlug || '';
  draft.photos = Array.isArray(saved.photos) ? saved.photos : [];
  renderPhotoThumbs();
  syncCategorySelection();
  return true;
}

function clearDraft() {
  try { localStorage.removeItem(DRAFT_KEY); } catch { /* noop */ }
  draft.photos = [];
  draft.categorySlug = '';
  $('#listing-form').reset();
  renderPhotoThumbs();
  syncCategorySelection();
  idempotencyKey = newIdempotencyKey();
}

// ── Фото: сжатие на клиенте (E4-S4) ───────────────────────────────────────

const MAX_PHOTO_SIDE = 1600;

/** Уменьшает картинку до ≤1600 px по длинной стороне и отдаёт blob. */
function compressImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, MAX_PHOTO_SIDE / Math.max(img.width, img.height));
      const w = Math.round(img.width * scale);
      const h = Math.round(img.height * scale);
      const canvas = document.createElement('canvas');
      canvas.width = w;
      canvas.height = h;
      canvas.getContext('2d').drawImage(img, 0, 0, w, h);
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('Не удалось сжать фото'))),
        'image/jpeg', 0.85);
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('Файл не похож на изображение')); };
    img.src = url;
  });
}

function renderPhotoThumbs() {
  const box = $('#photo-thumbs');
  box.innerHTML = draft.photos.map((p, i) => `
    <div class="thumb${p.uploading ? ' thumb--loading' : ''}">
      <img src="${esc(p.url)}" alt="">
      <button class="thumb__del" type="button" data-del-photo="${i}" aria-label="Удалить фото">✕</button>
    </div>`).join('');
  $('#photo-hint').textContent = draft.photos.length
    ? `${draft.photos.length} из ${MAX_PHOTOS}`
    : `До ${MAX_PHOTOS} фото. Сжимаем на устройстве — быстро и без трафика.`;
  const full = draft.photos.length >= MAX_PHOTOS;
  $('#photo-input').disabled = full;
  // Подпись — визуальная кнопка, поэтому её состояние нужно отражать отдельно:
  // disabled у скрытого input сам по себе не виден.
  const pick = $('#photo-pick');
  if (pick) {
    pick.classList.toggle('photo-pick--disabled', full);
    pick.setAttribute('aria-disabled', String(full));
    // Меняем только текст: иконку `＋` перезапись стёрла бы.
    $('#photo-pick-text').textContent =
      full ? 'Лимит фото' : (draft.photos.length ? 'Добавить ещё' : 'Добавить фото');
  }
}

async function addPhotos(files) {
  const room = MAX_PHOTOS - draft.photos.length;
  const list = Array.from(files).slice(0, room);
  for (const file of list) {
    try {
      const blob = await compressImage(file);
      // E4-S4: фото уходит на сервер сразу — при публикации нужны серверные
      // `photoIds`, а локальный blob пережил бы перезагрузку приложения только
      // как «фото, которого нет».
      const localUrl = URL.createObjectURL(blob);
      const placeholder = { url: localUrl, local: true, uploading: true };
      draft.photos.push(placeholder);
      renderPhotoThumbs();
      try {
        const media = await apiFetch(API.media(), {
          method: 'POST',
          headers: { 'Content-Type': 'image/jpeg', ...authHeaders() },
          body: blob,
        });
        placeholder.id = media.mediaId;
        placeholder.url = media.url;
        placeholder.uploading = false;
      } catch (err) {
        // Неудачную загрузку убираем из списка: объявление с «битым» фото
        // сервер всё равно не примет, а место в лимите она бы заняла.
        draft.photos = draft.photos.filter((p) => p !== placeholder);
        throw err;
      }
    } catch (err) {
      toast(err.message || 'Не удалось добавить фото');
    }
  }
  renderPhotoThumbs();
  persistDraft();
}

// ── Отправка (E4-S3, E4-S5, E4-S6) ────────────────────────────────────────

function setSubmitting(flag) {
  draft.submitting = flag;
  const btn = $('#btn-step-next');
  btn.disabled = flag;
  btn.textContent = flag
    ? 'Публикуем…'
    : (draft.step === 3 ? 'Опубликовать' : 'Далее');
  // В TMA даём нативную обратную связь (E4-S6), но не блокируем кнопку навсегда.
  const tg = state.tg;
  if (tg?.MainButton) {
    if (flag) tg.MainButton.showProgress?.(true);
    else tg.MainButton.hideProgress?.();
  }
}

function showFormError(text) {
  const box = $('#form-error');
  box.hidden = !text;
  box.textContent = text || '';
}

async function submitListing() {
  if (draft.editing) { await submitEdit(); return; }
  const v = formValues();
  // E4-S4: фото грузятся заранее (`POST /media`) — при создании уходят их id.
  const photoIds = draft.photos.filter((p) => p.id && !p.uploading).map((p) => p.id);
  if (draft.photos.some((p) => p.uploading)) {
    showFormError('Фото ещё загружается — подождите немного.');
    return;
  }
  const payload = {
    title: v.title,
    categorySlug: draft.categorySlug,
    citySlug: v.citySlug,
    // `price` в контракте — число; при «Договорная» не отправляем вовсе.
    ...(v.priceNegotiable ? {} : { price: Number(v.price) }),
    priceNegotiable: v.priceNegotiable,
    description: v.description || undefined,
    condition: v.condition,
    contactMethod: v.contactMethod,
    ...(v.contactMethod === 'phone' ? { phone: v.phone } : {}),
    ...(photoIds.length ? { photoIds } : {}),
  };

  setSubmitting(true);
  showFormError('');
  try {
    const created = await apiFetch(API.listings(), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': idempotencyKey,
        ...authHeaders(),
      },
      body: JSON.stringify(payload),
    });
    clearDraft();
    showSuccess(created);
  } catch (err) {
    if (err.status === 409) {
      // E4-S5: лимит активных — с причиной и ссылкой в «Мои».
      showFormError(`${err.message || 'Достигнут лимит активных объявлений.'} Откройте «Мои», чтобы снять лишнее.`);
    } else if (err.status === 422 || err.status === 400) {
      showFormError(err.message || 'Проверьте заполнение полей.');
    } else {
      showFormError(err.message || 'Не удалось опубликовать. Черновик сохранён — попробуйте ещё раз.');
    }
    // E4-S3: черновик цел; ключ идемпотентности НЕ меняем, чтобы повтор не создал дубль.
    persistDraft();
  } finally {
    setSubmitting(false);
  }
}

function showSuccess(created) {
  go('success');
  $('#success-text').textContent =
    'Оно уже видно в ленте и на сайте — ссылку можно переслать. Проверка занимает до нескольких минут.';
  state.lastCreated = created;
}

// ── Категории и города ────────────────────────────────────────────────────

/** Двухуровневое дерево из плоского списка (`parentId`). */
function categoryTree() {
  const roots = state.categories.filter((c) => c.parentId === null || c.parentId === undefined);
  const byRoot = new Map(roots.map((r) => [r.id, []]));
  state.categories.forEach((c) => {
    if (c.parentId !== null && c.parentId !== undefined && byRoot.has(c.parentId)) {
      byRoot.get(c.parentId).push(c);
    }
  });
  return roots.map((r) => ({ ...r, children: byRoot.get(r.id) }));
}

/** Общая отрисовка дерева; `onPick(slug)` вызывается по тапу. */
function renderCategoryTree(container, selectedSlug, onPick) {
  const tree = categoryTree();
  container.innerHTML = tree.map((root) => `
    <div class="cat-group" data-root="${esc(root.slug)}">
      <button class="cat-parent${selectedSlug === root.slug ? ' is-active' : ''}"
              type="button" data-slug="${esc(root.slug)}">
        <span>${esc(root.name)}</span><span>▾</span>
      </button>
      <div class="cat-children">
        ${root.children.map((ch) => `
          <button class="cat-child${selectedSlug === ch.slug ? ' is-active' : ''}"
                  type="button" data-slug="${esc(ch.slug)}">${esc(ch.name)}</button>`).join('')}
      </div>
    </div>`).join('');

  container.querySelectorAll('[data-slug]').forEach((btn) => {
    btn.addEventListener('click', () => onPick(btn.dataset.slug));
  });
}

function syncCategorySelection() {
  const box = $('#cat-list-form');
  if (box) renderCategoryTree(box, draft.categorySlug, (slug) => {
    draft.categorySlug = slug;
    syncCategorySelection();
    persistDraft();
  });
}

function fillCitySelects() {
  const options = state.cities
    .map((c) => `<option value="${esc(c.slug)}">${esc(c.name)}</option>`).join('');
  $('#city-select').insertAdjacentHTML('beforeend', options);
  $('#form-city').innerHTML = options;
}

async function loadCatalog() {
  const [cats, cities] = await Promise.all([
    apiFetch(API.categories()).catch(() => ({ items: [] })),
    apiFetch(API.cities()).catch(() => ({ items: [] })),
  ]);
  state.categories = cats.items || [];
  state.cities = cities.items || [];
  fillCitySelects();
  syncCategorySelection();
}

// ── E6: мои объявления ────────────────────────────────────────────────────

// `initData` уходит только с запросами, требующими авторизации (`E6`), — в ленте
// без него API отвечает анонимно, и лишний заголовок там не нужен.
function authHeaders() {
  const initData = state.tg?.initData;
  return initData ? { Authorization: `Bearer ${initData}` } : {};
}

async function openMine() {
  go('mine');
  const list = $('#mine-list');
  list.innerHTML = '<div class="card card--skeleton"><div class="sk sk-line"></div></div>';
  try {
    const data = await apiFetch(API.mine(), { headers: authHeaders() });
    const items = data.items || [];
    $('#mine-empty').hidden = items.length > 0;
    list.innerHTML = items.map((item) => `
      <div class="card">
        <div class="mine-item" data-id="${esc(item.id)}">
          ${item.cover?.url
            ? `<img class="mine-item__photo" src="${esc(item.cover.url)}" alt="">`
            : '<div class="mine-item__photo"></div>'}
          <div class="mine-item__main">
            <p class="mine-item__title">${esc(item.title)}</p>
            <div class="mine-item__meta">
              <span class="badge badge--${esc(item.status)}">${esc(statusLabel(item.status))}</span>
              ${item.stats ? ` · ${Number(item.stats.views ?? 0)} просм. · ${Number(item.stats.contacts ?? 0)} конт.` : ''}
            </div>
            <!-- E6-1: причину отказа автор видит прямо в списке, а не узнаёт от поддержки. -->
            ${item.rejectionReason
              ? `<div class="mine-item__reason">Причина: ${esc(item.rejectionReason)}</div>` : ''}
          </div>
        </div>
        <div class="mine-item__actions">
          <button class="btn btn--ghost" type="button" data-mine-open="${esc(item.id)}">Открыть</button>
          ${item.status === 'archived'
            ? `<button class="btn btn--ghost" type="button" data-mine-restore="${esc(item.id)}">Вернуть</button>`
            : `<button class="btn btn--ghost" type="button" data-mine-edit="${esc(item.id)}">Изменить</button>
               ${item.status === 'pending' ? '' // L5: pending → archived запрещён
                 : `<button class="btn btn--ghost" type="button" data-mine-archive="${esc(item.id)}">Снять</button>`}`}
        </div>
      </div>`).join('');
  } catch (err) {
    // E6-5: в сайте без входа экран не показывается.
    $('#mine-empty').hidden = false;
    list.innerHTML = '';
    $('#mine-empty').querySelector('.empty__title').textContent =
      err.status === 401 || err.status === 404 ? 'Управлять объявлениями — в Telegram' : 'Не удалось загрузить';
  }
}

/** E6-4: снятие через `DELETE` — сервер идемпотентен, повтор не вредит. */
async function archiveListing(id) {
  if (!window.confirm('Снять объявление с публикации? Вернуть его можно будет в «Моих».')) return;
  try {
    await apiFetch(API.listing(id), { method: 'DELETE', headers: authHeaders() });
    toast('Объявление снято');
    return true;
  } catch (err) {
    toast(err.message || 'Не удалось снять объявление');
    return false;
  }
}

/** Возврат снятого — `POST /restore`: попадает на проверку (`L5`). */
async function restoreListing(id) {
  try {
    await apiFetch(API.restore(id), { method: 'POST', headers: authHeaders() });
    toast('Объявление отправлено на проверку');
    return true;
  } catch (err) {
    toast(err.message || 'Не удалось вернуть объявление');
    return false;
  }
}

function statusLabel(status) {
  return { active: 'Активно', pending: 'На проверке', rejected: 'Отклонено', archived: 'Снято' }[status] || status;
}

// ── N4: очередь проверки (только модератор) ───────────────────────────────

async function openQueue({ reset = true } = {}) {
  go('queue');
  const list = $('#queue-list');
  if (reset) state.queue = { items: [], nextCursor: null };
  if (!state.queue.items.length) {
    list.innerHTML = '<div class="card card--skeleton"><div class="sk sk-line"></div></div>';
  }
  try {
    const data = await apiFetch(API.queue({ cursor: reset ? '' : state.queue.nextCursor, limit: 20 }),
      { headers: authHeaders() });
    state.queue.items = reset ? (data.items || []) : state.queue.items.concat(data.items || []);
    state.queue.nextCursor = data.nextCursor || null;
    const items = state.queue.items;
    $('#queue-empty').hidden = items.length > 0;
    $('#btn-queue-more').hidden = !data.hasMore;
    list.innerHTML = items.map((item) => `
      <div class="card queue-item" data-id="${esc(item.id)}">
        <div class="queue-item__head">
          ${item.photos?.[0]?.url ? `<img class="queue-item__photo" src="${esc(item.photos[0].url)}" alt="">` : ''}
          <div>
            <p class="queue-item__title">${esc(item.title)}</p>
            <div class="card__meta">${esc(item.category?.name || '—')} · ${esc(item.city?.name || '—')} · ${esc(formatPrice(item))}</div>
            <div class="card__meta">${esc(item.author?.displayName || 'Автор')} · ${esc(timeAgo(item.createdAt))}</div>
          </div>
        </div>
        ${item.description ? `<p class="queue-item__desc">${esc(item.description)}</p>` : ''}
        <div class="card__meta">Связь: ${item.contactMethod === 'phone'
          ? (item.phoneDeclared ? 'телефон заявлен' : 'телефон не указан')
          : 'чат в Telegram'}</div>
        <div class="queue-item__actions">
          <button class="btn btn--primary" type="button" data-approve="${esc(item.id)}">Одобрить</button>
          <button class="btn btn--ghost" type="button" data-reject="${esc(item.id)}">Отклонить</button>
        </div>
      </div>`).join('');
  } catch (err) {
    list.innerHTML = '';
    $('#queue-empty').hidden = false;
    $('#queue-empty').querySelector('.empty__title').textContent =
      err.status === 403 ? 'Очередь видят только модераторы'
        : (err.status === 401 ? 'Очередь доступна в Telegram' : 'Не удалось загрузить очередь');
    $('#queue-empty').querySelector('.empty__text').textContent = err.message || '';
  }
}

async function moderate(id, action) {
  const body = { action };
  if (action === 'reject') {
    const reason = window.prompt('Причина отказа — её увидит автор:');
    if (reason === null) return;
    if (!reason.trim()) { toast('Причина обязательна'); return; }
    body.reason = reason.trim();
  }
  try {
    await apiFetch(API.moderate(id), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify(body),
    });
    // Решённая заявка уходит из очереди сразу, без перезагрузки списка.
    state.queue.items = state.queue.items.filter((it) => it.id !== id);
    const node = $(`.queue-item[data-id="${CSS.escape(id)}"]`);
    if (node) node.remove();
    $('#queue-empty').hidden = state.queue.items.length > 0;
    toast(action === 'approve' ? 'Одобрено — объявление в ленте' : 'Отклонено');
    if (action === 'approve') loadFeed();
  } catch (err) {
    toast(err.status === 409
      ? 'Заявку уже разобрали — обновите очередь'
      : (err.message || 'Не удалось принять решение'));
  }
}

// ── E8: профиль ───────────────────────────────────────────────────────────

function renderProfile() {
  const u = state.user || {};
  const name = [u.first_name, u.last_name].filter(Boolean).join(' ') || u.username || 'Гость';
  $('#profile-body').innerHTML = `
    <div class="profile__head">
      ${u.photo_url
        ? `<img class="profile__avatar" src="${esc(u.photo_url)}" alt="">`
        : `<div class="profile__avatar"></div>`}
      <div class="profile__name">${esc(name)}</div>
    </div>
    <div class="profile__row"><span>Мои объявления</span>
      <button type="button" data-goto="mine">Открыть</button></div>
    <!-- N4: пункт виден всем, но сервер ответит 403 тому, кто не модератор. -->
    <div class="profile__row"><span>Проверка объявлений</span>
      <button type="button" data-goto="queue">Очередь</button></div>
    <div class="profile__row"><span>Правила</span><button type="button" data-rules>Читать</button></div>
    <div class="profile__row"><span>Пожаловаться</span><button type="button" data-report-app>Написать</button></div>
    <div class="profile__row"><span>Версия клиента</span><span class="card__meta">1.0.0</span></div>`;
}

// ── Realtime (E1-B4, R-2, R-3) ────────────────────────────────────────────

let eventSource = null;

/** Новое объявление не вставляется молча: показываем пилюлю (E1-B4). */
function onNewEvents(events) {
  const fresh = events.filter((e) => e.type === 'listing.created' && e.id > state.seenEventId);
  if (!fresh.length) return;
  state.seenEventId = Math.max(state.seenEventId, ...fresh.map((e) => e.id));
  state.pendingNew += fresh.length;
  const pill = $('#new-pill');
  pill.textContent = state.pendingNew === 1
    ? '↑ 1 новое объявление'
    : `↑ ${state.pendingNew} новых объявлений`;
  pill.hidden = false;
}

function connectEvents() {
  if (!window.EventSource) return;
  try {
    eventSource = new EventSource(API.events(state.seenEventId));
    eventSource.onmessage = (msg) => {
      try { onNewEvents([JSON.parse(msg.data)]); } catch { /* чужой формат — пропускаем */ }
    };
    eventSource.onerror = () => {
      // R-3: без SSE лента не ломается — остаётся ручное обновление.
      if (eventSource && eventSource.readyState === EventSource.CLOSED) {
        eventSource.close();
        eventSource = null;
      }
    };
  } catch { /* SSE недоступен — деградируем без ошибки в UI */ }
}

function applyPendingNew() {
  state.pendingNew = 0;
  $('#new-pill').hidden = true;
  window.scrollTo({ top: 0, behavior: 'smooth' });
  loadFeed();
}

// ── Навигация ─────────────────────────────────────────────────────────────

const SCREEN_IDS = {
  feed: 'screen-feed',
  detail: 'screen-detail',
  form: 'screen-form',
  success: 'screen-success',
  mine: 'screen-mine',
  profile: 'screen-profile',
  queue: 'screen-queue',
};

function go(screen) {
  // E1-B5: позиция скролла не теряется при возврате из карточки.
  if (state.screen && state.screen !== screen) {
    state.scrollByScreen[state.screen] = window.scrollY;
  }
  state.screen = screen;
  // `data-screen` нужен CSS (скрытие таббара) и проверкам — держим в одном месте с `go`.
  document.body.dataset.screen = screen;
  Object.entries(SCREEN_IDS).forEach(([name, id]) => {
    const el = document.getElementById(id);
    if (el) el.hidden = name !== screen;
  });
  $$('.tab').forEach((tab) => tab.classList.toggle('is-active', tab.dataset.goto === screen));
  $('#tabbar').hidden = screen === 'detail';
  if (screen === 'profile') renderProfile();
  const restore = state.scrollByScreen[screen];
  if (typeof restore === 'number') window.scrollTo(0, restore);
  else window.scrollTo(0, 0);
}

function readFiltersFromUrl() {
  const p = new URLSearchParams(location.search);
  return {
    cat: p.get('category') || '',
    city: p.get('city') || '',
    min: p.get('min') || '',
    max: p.get('max') || '',
    condition: p.get('condition') || '',
    q: p.get('q') || '',
  };
}



/** E7-3: фильтры живут в URL — ссылку можно переслать и открыть на сайте. */
function writeFiltersToUrl() {
  const f = state.filters;
  const p = new URLSearchParams();
  Object.entries({ category: f.cat, city: f.city, min: f.min, max: f.max, condition: f.condition, q: f.q })
    .forEach(([k, v]) => { if (v) p.set(k, v); });
  const qsStr = p.toString();
  history.replaceState(history.state, '', `${location.pathname}${qsStr ? `?${qsStr}` : ''}`);
}

function openFilters() {
  const f = state.filters;
  const form = $('#filters-form');
  form.elements.q.value = f.q || '';
  form.elements.city.value = f.city || '';
  form.elements.min.value = f.min || '';
  form.elements.max.value = f.max || '';
  form.elements.condition.value = f.condition || '';
  const paint = () => renderCategoryTree($('#cat-list'), state.filters.cat, (slug) => {
    state.filters.cat = state.filters.cat === slug ? '' : slug;
    paint();
  });
  paint();
  $('#sheet-filters').hidden = false;
}

function closeFilters() {
  $('#sheet-filters').hidden = true;
}

function resetFilters() {
  state.filters = {};
  writeFiltersToUrl();
  renderActiveFilterChips();
  closeFilters();
  loadFeed();
}

// ── Проводка событий ──────────────────────────────────────────────────────

function bindUi() {
  // Делегирование: карточки перерисовываются, поэтому слушатель — на контейнере.
  $('#feed').addEventListener('click', (e) => {
    const card = e.target.closest('.card[data-id]');
    if (card) openDetail(card.dataset.id);
  });

  $('#btn-more').addEventListener('click', () => loadFeed({ reset: false }));
  $('#btn-feed-retry').addEventListener('click', () => loadFeed());
  $('#new-pill').addEventListener('click', applyPendingNew);

  $('#empty-action').addEventListener('click', (e) => {
    if (e.currentTarget.dataset.action === 'reset') resetFilters();
    else startCreate();
  });

  // Фильтры
  $('#btn-filters').addEventListener('click', openFilters);
  $$('[data-close]').forEach((el) => el.addEventListener('click', closeFilters));
  $('#btn-reset-filters').addEventListener('click', resetFilters);
  $('#filters-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    state.filters = {
      cat: state.filters.cat || '',
      city: form.elements.city.value,
      min: form.elements.min.value,
      max: form.elements.max.value,
      condition: form.elements.condition.value,
      q: form.elements.q.value.trim(),
    };
    writeFiltersToUrl();
    renderActiveFilterChips();
    closeFilters();
    loadFeed();
  });

  $('#active-filters').addEventListener('click', (e) => {
    // «Сбросить» — отдельный атрибут: раньше он жил в `data-remove="all"` и
    // обработчик пытался стереть фильтр `all`, вместо полного сброса.
    if (e.target.closest('[data-reset-all]')) { resetFilters(); return; }
    const btn = e.target.closest('[data-remove]');
    if (!btn) return;
    state.filters[btn.dataset.remove] = '';
    writeFiltersToUrl();
    renderActiveFilterChips();
    loadFeed();
  });

  // Карточка
  $('#btn-detail-back').addEventListener('click', () => history.back());
  $('#detail-body').addEventListener('click', async (e) => {
    const contact = e.target.closest('[data-contact]');
    if (contact) { contactSeller(contact.dataset.contact); return; }
    const report = e.target.closest('[data-report]');
    if (report) { reportListing(report.dataset.report); return; }
    const edit = e.target.closest('[data-edit]');
    if (edit) { startEdit(edit.dataset.edit); return; }
    const archive = e.target.closest('[data-archive]');
    if (archive) {
      // Снятое объявление — не повод оставаться на экране, который его показывает.
      if (await archiveListing(archive.dataset.archive)) go('mine');
      return;
    }
    const restore = e.target.closest('[data-restore]');
    if (restore) {
      if (await restoreListing(restore.dataset.restore)) openDetail(restore.dataset.restore, { push: false });
      return;
    }
    const retry = e.target.closest('[data-retry]');
    if (retry) openDetail(retry.dataset.retry, { push: false });
  });
}

function bindFormUi() {
  $('#listing-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (draft.submitting) return;
    // E6-3: в режиме правки шагов нет — форма отправляется одним запросом.
    if (draft.editing) { await submitEdit(); return; }
    const error = validateStep(draft.step);
    if (error) { showFormError(error); return; }
    if (draft.step < 3) { showStep(draft.step + 1); return; }
    await submitListing();
  });

  $('#btn-step-prev').addEventListener('click', () => {
    if (draft.step > 1) showStep(draft.step - 1);
  });

  $('#listing-form').addEventListener('input', () => persistDraft());
  $('#listing-form').addEventListener('change', (e) => {
    const form = $('#listing-form');
    if (e.target.name === 'contactMethod') {
      form.elements.phone.hidden = e.target.value !== 'phone';
    }
    if (e.target.name === 'priceNegotiable') {
      form.elements.price.disabled = e.target.checked;
    }
    persistDraft();
  });

  $('#photo-input').addEventListener('change', async (e) => {
    await addPhotos(e.target.files || []);
    e.target.value = '';
  });

  $('#photo-thumbs').addEventListener('click', (e) => {
    const del = e.target.closest('[data-del-photo]');
    if (!del) return;
    draft.photos.splice(Number(del.dataset.delPhoto), 1);
    renderPhotoThumbs();
    persistDraft();
  });

  $('#btn-form-back').addEventListener('click', () => {
    if (draft.step > 1) showStep(draft.step - 1);
    else go('feed');
  });

  // Успех (E5)
  $('#btn-success-open').addEventListener('click', () => {
    if (state.lastCreated?.id) openDetail(state.lastCreated.id);
    else go('feed');
  });
  $('#btn-success-again').addEventListener('click', startCreate);
  $('#btn-success-feed').addEventListener('click', () => { go('feed'); loadFeed(); });

  // Мои / профиль (E6, E8)
  $('#btn-mine-back').addEventListener('click', () => go('feed'));
  $('#btn-mine-create').addEventListener('click', startCreate);
  // E6-3, E6-4: действия над своим объявлением — из списка, без захода в карточку.
  $('#mine-list').addEventListener('click', async (e) => {
    const open = e.target.closest('[data-mine-open]');
    if (open) { openDetail(open.dataset.mineOpen); return; }
    const edit = e.target.closest('[data-mine-edit]');
    if (edit) { startEdit(edit.dataset.mineEdit); return; }
    const archive = e.target.closest('[data-mine-archive]');
    if (archive) {
      if (await archiveListing(archive.dataset.mineArchive)) await openMine();
      return;
    }
    const restore = e.target.closest('[data-mine-restore]');
    if (restore) {
      if (await restoreListing(restore.dataset.mineRestore)) await openMine();
      return;
    }
    // Тап по самой карточке (вне кнопок) — открыть объявление.
    const item = e.target.closest('.mine-item[data-id]');
    if (item) openDetail(item.dataset.id);
  });
  $('#btn-profile-back').addEventListener('click', () => go('feed'));
  $('#profile-body').addEventListener('click', (e) => {
    if (e.target.closest('[data-goto="mine"]')) openMine();
    if (e.target.closest('[data-goto="queue"]')) openQueue();
    if (e.target.closest('[data-rules]')) toast('Правила: уважайте собеседника, не размещайте запрещённое.');
    if (e.target.closest('[data-report-app]')) toast('Напишите нам в Telegram — ответим в течение дня.');
  });
  // N4: очередь проверки.
  $('#btn-queue-back').addEventListener('click', () => go('profile'));
  $('#queue-list').addEventListener('click', async (e) => {
    const approve = e.target.closest('[data-approve]');
    if (approve) { await moderate(approve.dataset.approve, 'approve'); return; }
    const reject = e.target.closest('[data-reject]');
    if (reject) { await moderate(reject.dataset.reject, 'reject'); return; }
  });
  $('#btn-queue-more').addEventListener('click', () => openQueue({ reset: false }));
}

function bindNavigationUi() {
  $$('.tab').forEach((tab) => tab.addEventListener('click', () => {
    const target = tab.dataset.goto;
    if (target === 'form') { startCreate(); return; }
    if (target === 'mine') { openMine(); return; }
    if (target === 'profile') { go('profile'); return; }
    go('feed');
  }));

  // S4: состояние сети.
  window.addEventListener('offline', () => { $('#offline-banner').hidden = false; });
  window.addEventListener('online', () => {
    $('#offline-banner').hidden = true;
    if (!state.items.length) loadFeed();
  });

  // E2-B1: кнопки «назад/вперёд» браузера не ломают экран.
  window.addEventListener('popstate', () => {
    const m = location.pathname.match(/^\/listing\/([^/]+)/);
    if (m) openDetail(decodeURIComponent(m[1]), { push: false });
    else go('feed');
  });
}

function startCreate() {
  clearDraft();
  draft.editing = null;
  showStep(1);
  go('form');
}

/**
 * E6-3: правка существующего объявления. Форма та же, но отправка идёт
 * `PATCH`, а фото берутся из карточки — добавлять заново не нужно.
 */
async function startEdit(id) {
  let item;
  try {
    item = await apiFetch(API.listing(id), { headers: authHeaders() });
  } catch (err) {
    toast(err.message || 'Не удалось открыть объявление для правки.');
    return;
  }
  clearDraft();
  draft.editing = id;
  draft.categorySlug = item.category?.slug || '';
  draft.photos = (item.photos && item.photos.length ? item.photos : (item.cover ? [item.cover] : []))
    .map((p) => ({ id: p.id, url: p.url }));
  if (item.rejectionReason) draft.rejectionReason = item.rejectionReason;

  const form = $('#listing-form');
  form.elements.title.value = item.title || '';
  form.elements.price.value = item.price ?? '';
  form.elements.priceNegotiable.checked = Boolean(item.priceNegotiable);
  form.elements.price.disabled = Boolean(item.priceNegotiable);
  form.elements.description.value = item.description || '';
  form.elements.condition.value = item.condition || 'used';
  if (item.city?.slug) form.elements.citySlug.value = item.city.slug;
  const radio = form.querySelector('input[name="contactMethod"][value="telegram"]');
  if (radio) radio.checked = true;

  renderPhotoThumbs();
  syncCategorySelection();
  showStep(1);
  go('form');
}

/** Правка: отправляем только изменяемые поля контракта `updateListing`. */
async function submitEdit() {
  const v = formValues();
  const payload = {
    title: v.title,
    categorySlug: draft.categorySlug,
    citySlug: v.citySlug,
    price: v.priceNegotiable ? null : Number(v.price),
    description: v.description,
    condition: v.condition,
    contactMethod: v.contactMethod,
    ...(v.contactMethod === 'phone' ? { phone: v.phone } : {}),
  };

  setSubmitting(true);
  showFormError('');
  try {
    const updated = await apiFetch(API.listing(draft.editing), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify(payload),
    });
    clearDraft();
    draft.editing = null;
    toast(updated.status === 'pending'
      ? 'Изменения сохранены — объявление на проверке'
      : 'Изменения сохранены');
    go('mine');
    await openMine();
  } catch (err) {
    if (err.status === 422 || err.status === 400) showFormError(err.message || 'Проверьте заполнение полей.');
    else if (err.status === 403) showFormError('Менять объявление может только автор.');
    else showFormError(err.message || 'Не удалось сохранить изменения — попробуйте ещё раз.');
  } finally {
    setSubmitting(false);
  }
}

// ── Старт ─────────────────────────────────────────────────────────────────

async function boot() {
  const tg = state.tg;
  if (tg) {
    tg.ready();
    tg.expand?.();
    // Тема приходит через CSS-переменные `--tg-theme-*`, их выставляет сам WebApp.
    state.user = tg.initDataUnsafe?.user || null;
  }

  bindUi();
  bindFormUi();
  bindNavigationUi();
  await loadCatalog();

  state.filters = readFiltersFromUrl();
  renderActiveFilterChips();

  // E2-B1: deep-link `/listing/<id>` открывается сразу в карточке.
  const m = location.pathname.match(/^\/listing\/([^/]+)/);
  if (m) {
    await openDetail(decodeURIComponent(m[1]), { push: false });
  } else {
    go('feed');
    await loadFeed();
  }

  connectEvents();

  // E4-S1: недописанный черновик предлагаем продолжить, но не навязываем экран.
  if (restoreDraft()) toast('Черновик восстановлен');
}

document.addEventListener('DOMContentLoaded', () => {
  boot().catch((err) => {
    showFeedError(err.message || 'Приложение не смогло запуститься.');
  });
});
