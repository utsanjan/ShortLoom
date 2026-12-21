// ShortLoom's Telegram relay, a free Cloudflare Worker.
//
// Telegram discards button taps that aren't collected within a few minutes, and ShortLoom runs
// on GitHub only now and then. So this Worker takes every update the moment it happens: it
// answers taps at once, keeps the update in a D1 database, and starts the review workflow.
// ShortLoom then collects the updates from /getUpdates, just as it would from Telegram.

const TELEGRAM = "https://api.telegram.org";
const MAX_BATCH = 100;
// Telegram shows "typing…" for about 5 seconds per call, and a Worker may keep working for
// about 30 seconds after it answers. So a typed message gets "typing…" for most of the wait.
export const typing = { times: 6, gapMs: 4500 };

export default {
  async fetch(request, env, ctx) {
    const { pathname } = new URL(request.url);
    if (request.method === "POST" && pathname === "/telegram") return receive(request, env, ctx);
    if (request.method === "POST" && pathname === "/getUpdates") return collect(request, env);
    return new Response("Not found", { status: 404 });
  },
};

function same(a, b) {
  // Compares secrets in constant time.
  const x = new TextEncoder().encode(a || "");
  const y = new TextEncoder().encode(b || "");
  if (x.length !== y.length || x.length === 0) return false;
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

let ready = false;
async function table(env) {
  if (!ready) {
    await env.DB.prepare(
      "CREATE TABLE IF NOT EXISTS updates (id INTEGER PRIMARY KEY, body TEXT NOT NULL)",
    ).run();
    ready = true;
  }
}

function chatOf(update) {
  const message = update.callback_query ? update.callback_query.message : update.message;
  return String(((message || {}).chat || {}).id || "");
}

async function bot(env, method, payload) {
  const response = await fetch(`${TELEGRAM}/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  return response.ok;
}

// What a tap shows at once, and what its buttons turn into. The full reply comes from ShortLoom
// a minute later, when the review workflow has run.
export function reaction(data) {
  const [kind, second, number] = (data || "").split(":");
  const done = (label) => [[{ text: label, callback_data: "noop" }]];
  switch (kind) {
    case "take":
      return { text: `✅ Take ${number} chosen. Starting your video.`, buttons: done(`✅ Take ${number}`) };
    case "skipstory":
      return { text: "Skipped", buttons: done("⏭ Skipped") };
    case "usearticle":
      return { text: "🔎 Reading the article", buttons: done("🔎 Reading the article") };
    case "approve":
      return { text: "✅ Approved. It's scheduled in a minute.", buttons: done("✅ Approved") };
    case "regen":
      return { text: "🔁 Remaking it in another format", buttons: done("🔁 Remaking") };
    case "reject":
      return { text: "❌ Rejected", buttons: done("❌ Rejected") };
    case "title":
      return { text: "✏️ Send me the new title" };
    case "auto":
      return {
        text: { on: "🤖 Turning on full autopilot", approve: "✅ Turning on auto-approve" }[second] ||
          "✋ Turning automatic mode off",
      };
    case "cancel":
      return { text: "One moment…" };
    case "retry":
      return { text: "🔁 Trying again", buttons: done("🔁 Trying again") };
    case "menu":
      return {
        text: { next: "🎬 Starting a video", pause: "⏸ Pausing", resume: "▶️ Resuming" }[second] ||
          "One moment…",
      };
    case "noop":
      return { text: "Already done" };
    default:
      return { text: "Got it" };
  }
}

async function keepTyping(env, chatId) {
  for (let i = 0; i < typing.times; i++) {
    await bot(env, "sendChatAction", { chat_id: chatId, action: "typing" });
    if (i < typing.times - 1) await new Promise((resolve) => setTimeout(resolve, typing.gapMs));
  }
}

async function startReview(env) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return;
  const response = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/review.yml/dispatches`,
    {
      method: "POST",
      headers: {
        authorization: `Bearer ${env.GITHUB_TOKEN}`,
        accept: "application/vnd.github+json",
        "user-agent": "shortloom-relay",
      },
      body: JSON.stringify({ ref: env.GITHUB_BRANCH || "main" }),
    },
  );
  if (!response.ok) console.log(`GitHub answered ${response.status}`);
}

async function receive(request, env, ctx) {
  const secret = request.headers.get("x-telegram-bot-api-secret-token");
  if (!same(secret, env.WEBHOOK_SECRET)) return new Response("Forbidden", { status: 403 });
  const update = await request.json();
  if (chatOf(update) !== String(env.CHAT_ID)) return new Response("ok"); // a stranger's message
  const query = update.callback_query;
  if (query && query.data === "noop") {
    await bot(env, "answerCallbackQuery", { callback_query_id: query.id, text: "Already done" });
    return new Response("ok");
  }
  await table(env);
  await env.DB.prepare("INSERT OR IGNORE INTO updates (id, body) VALUES (?, ?)")
    .bind(update.update_id, JSON.stringify(update))
    .run();
  if (query) {
    const { text, buttons } = reaction(query.data);
    const answer = { callback_query_id: query.id };
    if (text) answer.text = text;
    await bot(env, "answerCallbackQuery", answer);
    if (buttons && query.message) {
      await bot(env, "editMessageReplyMarkup", {
        chat_id: query.message.chat.id,
        message_id: query.message.message_id,
        reply_markup: { inline_keyboard: buttons },
      });
    }
  }
  ctx.waitUntil(startReview(env));
  // A tap gets its answer at once. A typed message gets "typing…", until the reply comes.
  if (update.message) ctx.waitUntil(keepTyping(env, update.message.chat.id));
  return new Response("ok");
}

async function collect(request, env) {
  const auth = request.headers.get("authorization") || "";
  if (!same(auth.replace(/^Bearer /, ""), env.RELAY_KEY)) {
    return Response.json({ ok: false, description: "Unauthorized" }, { status: 401 });
  }
  const { offset = 0 } = await request.json().catch(() => ({}));
  await table(env);
  if (offset > 0) await env.DB.prepare("DELETE FROM updates WHERE id < ?").bind(offset).run();
  const { results } = await env.DB.prepare("SELECT body FROM updates ORDER BY id LIMIT ?")
    .bind(MAX_BATCH)
    .all();
  return Response.json({ ok: true, result: results.map((row) => JSON.parse(row.body)) });
}
