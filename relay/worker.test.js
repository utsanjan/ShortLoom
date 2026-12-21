// Run with `node --test` in this folder. Telegram, GitHub and D1 are replaced by fakes.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker, { reaction, typing } from "./worker.js";

typing.gapMs = 0; // no waiting between "typing…" signals in tests

class FakeDB {
  rows = new Map();
  prepare(sql) {
    const db = this;
    let args = [];
    return {
      bind(...values) { args = values; return this; },
      async run() {
        if (sql.startsWith("INSERT")) { if (!db.rows.has(args[0])) db.rows.set(args[0], args[1]); }
        if (sql.startsWith("DELETE")) for (const id of [...db.rows.keys()]) if (id < args[0]) db.rows.delete(id);
        return {};
      },
      async all() {
        const ids = [...db.rows.keys()].sort((a, b) => a - b).slice(0, args[0]);
        return { results: ids.map((id) => ({ body: db.rows.get(id) })) };
      },
    };
  }
}

function setup() {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), body: JSON.parse(init.body || "{}") });
    return url.includes("github") ? new Response(null, { status: 204 }) : new Response("{}");
  };
  const env = {
    DB: new FakeDB(), BOT_TOKEN: "bot", WEBHOOK_SECRET: "hook-secret", RELAY_KEY: "relay-key",
    CHAT_ID: "42", GITHUB_TOKEN: "gh", GITHUB_REPO: "me/ShortLoom",
  };
  const waits = [];
  const ctx = { waitUntil: (promise) => waits.push(promise) };
  const send = async (path, body, headers = {}) => {
    const response = await worker.fetch(
      new Request(`https://relay.example${path}`, { method: "POST", headers, body: JSON.stringify(body) }),
      env, ctx,
    );
    await Promise.all(waits);
    return response;
  };
  return { env, calls, send };
}

const hook = { "x-telegram-bot-api-secret-token": "hook-secret" };
const tap = (id, data, chat = 42) => ({
  update_id: id,
  callback_query: { id: `q${id}`, data, message: { message_id: 7, chat: { id: chat } } },
});

test("a tap is answered at once, kept, and starts the review", async () => {
  const { env, calls, send } = setup();
  assert.equal((await send("/telegram", tap(5, "take:abc:2"), hook)).status, 200);
  const methods = calls.map((call) => call.url.split("/").pop());
  assert.deepEqual(methods, ["answerCallbackQuery", "editMessageReplyMarkup", "dispatches"]);
  assert.match(calls[0].body.text, /Take 2 chosen/);
  assert.equal(calls[1].body.reply_markup.inline_keyboard[0][0].callback_data, "noop");
  assert.equal(calls[2].url, "https://api.github.com/repos/me/ShortLoom/actions/workflows/review.yml/dispatches");
  assert.equal(env.DB.rows.size, 1);
});

test("strangers and wrong secrets are turned away", async () => {
  const { env, calls, send } = setup();
  assert.equal((await send("/telegram", tap(5, "take:abc:1"), {})).status, 403);
  assert.equal((await send("/telegram", tap(6, "take:abc:1", 7), hook)).status, 200);
  assert.equal(env.DB.rows.size, 0);
  assert.equal(calls.length, 0);
});

test("a second tap on a finished card is only answered", async () => {
  const { env, calls, send } = setup();
  await send("/telegram", tap(5, "noop"), hook);
  assert.equal(env.DB.rows.size, 0);
  assert.equal(calls.length, 1);
});

test("updates are collected like getUpdates, and confirmed by the offset", async () => {
  const { send } = setup();
  for (const id of [3, 1, 2]) await send("/telegram", { update_id: id, message: { chat: { id: 42 }, text: `m${id}` } }, hook);
  const auth = { authorization: "Bearer relay-key" };
  assert.equal((await send("/getUpdates", { offset: 0 }, {})).status, 401);
  let body = await (await send("/getUpdates", { offset: 0 }, auth)).json();
  assert.deepEqual(body.result.map((u) => u.update_id), [1, 2, 3]);
  body = await (await send("/getUpdates", { offset: 3 }, auth)).json();
  assert.deepEqual(body.result.map((u) => u.update_id), [3]);
});

test("a typed message shows typing while the review starts", async () => {
  const { calls, send } = setup();
  await send("/telegram", { update_id: 9, message: { chat: { id: 42 }, text: "/help" } }, hook);
  const methods = calls.map((call) => call.url.split("/").pop());
  assert.equal(methods.filter((m) => m === "sendChatAction").length, typing.times);
  assert.ok(methods.includes("dispatches"));
  assert.equal(calls.find((call) => call.url.endsWith("sendChatAction")).body.action, "typing");
});

test("a tap gets no typing, only its answer", async () => {
  const { calls, send } = setup();
  await send("/telegram", tap(5, "approve:j"), hook);
  assert.ok(!calls.some((call) => call.url.endsWith("sendChatAction")));
});

test("every button gets a sensible answer", () => {
  for (const data of ["take:a:1", "skipstory:a", "usearticle:a", "approve:j", "regen:j", "reject:j", "title:j", "auto:on", "auto:off",
    "auto:approve", "cancel:j", "retry:j", "menu:next", "menu:pause", "menu:resume", "menu:auto"]) {
    assert.ok(reaction(data).text, data);
  }
  assert.match(reaction("auto:on").text, /on/);
  assert.match(reaction("auto:off").text, /off/);
  assert.equal(reaction("title:j").buttons, undefined); // waits for the title, so keeps its buttons
  assert.match(reaction("auto:approve").text, /auto-approve/);
  assert.equal(reaction("cancel:j").buttons, undefined); // the bot decides what it turns into
});
