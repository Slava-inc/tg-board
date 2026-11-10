/**
 * Диагностика: открывает страницу и печатает все ошибки консоли и исключения.
 *
 *   node tools/debug-app.mjs [url]
 *
 * Используется, когда смоук-прогон падает и нужно увидеть настоящую причину,
 * а не только «карточек нет».
 */
import { WebSocket } from 'ws';

const TARGET = process.argv[2] || 'http://127.0.0.1:8090/';
const CDP_HTTP = 'http://127.0.0.1:9333';

const res = await fetch(`${CDP_HTTP}/json/new?about:blank`, { method: 'PUT' });
const { webSocketDebuggerUrl } = await res.json();
const ws = new WebSocket(webSocketDebuggerUrl);

let nextId = 1;
const pending = new Map();
const send = (method, params = {}) => {
  const id = nextId++;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve) => pending.set(id, resolve));
};

ws.on('message', (raw) => {
  const msg = JSON.parse(raw.toString());
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg.result);
    pending.delete(msg.id);
    return;
  }
  if (msg.method === 'Runtime.exceptionThrown') {
    const d = msg.params.exceptionDetails;
    console.log('EXCEPTION:', d.exception?.description || d.text);
    (d.stackTrace?.callFrames || []).slice(0, 4)
      .forEach((f) => console.log(`   at ${f.functionName || '(anon)'} ${f.url}:${f.lineNumber + 1}:${f.columnNumber + 1}`));
  }
  if (msg.method === 'Runtime.consoleAPICalled') {
    console.log(`console.${msg.params.type}:`,
      msg.params.args.map((a) => a.value ?? a.description ?? a.type).join(' '));
  }
  if (msg.method === 'Network.requestWillBeSent') {
    console.log('REQ', msg.params.request.url);
  }
  if (msg.method === 'Network.responseReceived') {
    console.log('RES', msg.params.response.status, msg.params.response.url);
  }
  if (msg.method === 'Network.loadingFailed') {
    console.log('FAIL', msg.params.errorText, msg.params.requestId);
  }
});

ws.on('open', async () => {
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Page.enable');
  await send('Page.navigate', { url: TARGET });
  await new Promise((r) => setTimeout(r, 4000));

  const probe = await send('Runtime.evaluate', {
    expression: `JSON.stringify({
      screen: document.body.dataset.screen,
      apiType: typeof API,
      bootType: typeof boot,
      cards: document.querySelectorAll('#feed .card').length,
      feedHTML: document.getElementById('feed').innerHTML.slice(0, 200),
    })`,
    returnByValue: true,
  });
  console.log('PROBE:', probe.result.value);
  ws.close();
  process.exit(0);
});
