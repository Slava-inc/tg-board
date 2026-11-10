#!/usr/bin/env node
// Снимок экрана живого таргета через CDP + текстовый срез. Только для отладки
// (вход в B1a, ручные проверки стенда).
// Использование: node shot.mjs <cdp-port> <out.png> [substring-url] [--qr] [--expr "JS"]
import { readFileSync, writeFileSync } from "node:fs";

const argv = process.argv.slice(2);
const flagValue = (name) => {
  const at = argv.indexOf(name);
  return at === -1 ? null : argv[at + 1];
};
const qrOnly = argv.includes("--qr");
const expr = flagValue("--expr");
const plain = argv.filter((a, i) => !a.startsWith("--") && (expr === null || i !== argv.indexOf("--expr") + 1));
const [port = "9333", out = "/tmp/shot.png", needle = ""] = plain;

const list = await fetch(`http://127.0.0.1:${port}/json/list`).then((r) => r.json());
const page = list.find((t) => t.type === "page" && String(t.url).includes(needle));
if (!page) {
  console.error("no page target; open:", list.map((t) => `${t.type} ${t.url}`).join(" | "));
  process.exit(2);
}
const ws = new WebSocket(page.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
const call = (method, params = {}) =>
  new Promise((resolve, reject) => {
    const msgId = ++id;
    pending.set(msgId, { resolve, reject });
    ws.send(JSON.stringify({ id: msgId, method, params }));
  });
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  const slot = pending.get(msg.id);
  if (!slot) return;
  pending.delete(msg.id);
  msg.error ? slot.reject(new Error(JSON.stringify(msg.error))) : slot.resolve(msg.result);
});
await new Promise((resolve) => ws.addEventListener("open", resolve, { once: true }));

if (expr) {
  const evaluated = await call("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  console.log(JSON.stringify({ url: page.url, value: evaluated.result?.value ?? null }, null, 2));
} else {
  // --qr: кадрируем по фактической рамке QR-канваса, а не по фиксированным
  // координатам. Жёсткий clip (x:500,y:120,400x300) раньше давал пустое
  // изображение, потому что канвас рисуется асинхронно и лежит иначе
  // при разном размере окна.
  let clip;
  if (qrOnly) {
    const box = await call("Runtime.evaluate", {
      expression: `(() => {
        const canvases = [...document.querySelectorAll("canvas")].filter((c) => {
          const r = c.getBoundingClientRect();
          return r.width >= 120 && r.height >= 120 && r.width <= 600;
        });
        if (!canvases.length) return null;
        const r = canvases[0].getBoundingClientRect();
        return { x: r.x, y: r.y, width: r.width, height: r.height, scale: 1 };
      })()`,
      returnByValue: true,
    });
    clip = box.result?.value ?? undefined;
    if (!clip) console.error("QR-канвас не найден — сохраню весь экран");
  }
  const shot = await call("Page.captureScreenshot", {
    format: "png",
    ...(clip ? { clip } : {}),
  });
  writeFileSync(out, Buffer.from(shot.data, "base64"));
  // текстовый срез страницы, чтобы понимать, на каком шаге вход
  const text = await call("Runtime.evaluate", {
    expression: "document.body.innerText.slice(0, 1200)",
    returnByValue: true,
  });
  console.log(JSON.stringify({ url: page.url, out, bytes: readFileSync(out).length, text: text.result.value }));
}
ws.close();
process.exit(0);
