"use strict";

/* The players' page. The first half is plain logic without a page, so that it can be
   tested with node. The second half shows it. Text from models and players only ever
   goes through textContent. */

const MAX_ACTION = 1000;
const PAGE_OF_LOG = 50;
const STATUS = new Set(["ready", "thinking", "telling", "waiting", "paused"]);
const busy = (status) => status === "thinking" || status === "telling" || status === "waiting";
const squeeze = (text) => String(text ?? "").split(/\s+/).filter(Boolean).join(" ");
const newestId = (lines) => (lines.length ? lines[lines.length - 1].id : 0);

/* The server's last lines are the truth: an undone turn disappears here too. Older
   lines stay only when nothing can be missing between them and the new ones. */
function mergeLog(old, fresh) {
  if (fresh.length < PAGE_OF_LOG) return { lines: fresh, more: false };
  const from = fresh[0].id;
  const joined = old.some((line) => line.id >= from);
  const kept = joined ? old.filter((line) => line.id < from) : [];
  return { lines: [...kept, ...fresh], more: null };
}

const newTurn = (after, more) =>
  ({ after, who: "", action: "", turn: null, dice: [], story: "", whole: true, done: false, ...more });

/* The turn being played, after one more event. Returns null when there is none. */
function step(live, kind, data, after) {
  if (kind === "action") {
    return newTurn(after, { who: data.who || "", action: data.text || "" });
  }
  if (kind === "dice") {
    const other = live && live.turn !== null && live.turn !== data.turn;
    const turn = !live || other ? newTurn(after) : live;
    // The story comes after the dice, so from here on nothing of it is missing.
    return { ...turn, turn: data.turn, dice: [...(data.lines || [])], story: "", whole: true, done: false };
  }
  if (kind === "story") {
    // Without the beginning the pieces make no sense: "told" brings the whole story.
    if (!live) return newTurn(after, { whole: false });
    if (!live.whole) return live;
    return { ...live, story: (live.done ? "" : live.story) + (data.text || ""), done: false };
  }
  if (kind === "withdrawn") {
    return live && { ...live, story: "", done: false, whole: true };
  }
  if (kind === "told") {
    const other = live && live.turn !== null && data.turn !== undefined && live.turn !== data.turn;
    const turn = !live || other ? newTurn(after) : live;
    return { ...turn, turn: data.turn ?? turn.turn, story: data.text || "", whole: true, done: true };
  }
  return live;
}

/* Is this turn in the log by now? */
function inLog(live, lines) {
  return lines.some((line) => line.id > live.after && (
    (live.done && line.kind === "story" && squeeze(line.text) === squeeze(live.story))
    || (live.action && line.kind === "action" && line.who === live.who
      && squeeze(line.text) === squeeze(live.action))));
}

/* What is left of the turn after a new state. ``gap`` says that events were missed. */
function settle(live, state, gap) {
  const after = newestId(state.log);
  if (live && (state.status === "ready" || inLog(live, state.log))) live = null;
  if (!busy(state.status)) return gap ? null : live;
  const whole = state.status === "thinking";
  if (!live) return whole ? null : newTurn(after, { whole, who: state.acting || "" });
  if (!gap) return live;
  if (live.done || (state.acting && live.who && live.who !== state.acting)) {
    return newTurn(after, { whole, who: state.acting || "" });
  }
  return { ...live, story: "", whole };
}

/* "Tess: STR check — d20 14 +5 = 19 — success" in parts, or null for anything else. */
function readDice(text) {
  const parts = /^(.+?) — (d20 .+?) = (-?\d+) — (.+)$/s.exec(text);
  if (!parts) return null;
  const [, what, sum, total, result] = parts;
  return { what, sum, total, result, won: /^(success|hit|critical hit)\b/.test(result) };
}

/* Why nothing can be sent now, or "" when it can. */
function whyNot({ state, online, sending, slow, length }) {
  if (!state) return "Opening the table…";
  if (!online) return "The connection is lost. Your text is kept while the page tries again.";
  if (!state.mine.length) return "You have no character yet. Ask your Game Master for one.";
  if (state.status === "paused") return "The Game Master has paused the table.";
  if (state.status === "waiting") {
    return "The storyteller cannot be reached. The dice are kept, and the story goes on later.";
  }
  if (busy(state.status)) {
    if (slow) return "The storyteller is waking up. This can take a little while.";
    const whose = state.acting ? `${state.acting}’s turn` : "A turn";
    return state.status === "telling"
      ? `${whose} is being told. You can already write what comes next.`
      : `${whose} is being worked out. You can already write what comes next.`;
  }
  if (!STATUS.has(state.status)) return "The table is not ready yet.";
  if (sending) return "Sending…";
  if (length > MAX_ACTION) return `Please keep it under ${MAX_ACTION} characters. It has ${length} now.`;
  return "";
}

/* What to do with a sent text, now that the state is new: "done" when it became a turn,
   "wait" when it may still become one, "restore" when it did not. */
function fate(sent, state, now) {
  const text = squeeze(sent.text);
  if (state.log.some((line) => line.id > sent.after && line.kind === "action"
      && line.who === sent.who && squeeze(line.text) === text)) return "done";
  if (state.status !== "ready") return "wait";
  return now - sent.at < 4000 ? "wait" : "restore";
}

function page() {
  const $ = (id) => document.getElementById(id);
  const body = document.body;
  const story = $("story");
  const field = $("text");
  const wide = matchMedia("(min-width: 900px)");

  let state = null;
  let lines = [];
  let more = false;
  let live = null;
  let whispers = [];      // whispers that the log does not hold yet
  let online = false;
  let ended = false;
  let gap = false;        // events were missed since the last state
  let sending = false;
  let slow = false;
  let spokenDice = null;
  const shown = new Map();

  function make(tag, look, text, ...children) {
    const node = document.createElement(tag);
    if (look) node.className = look;
    if (text !== undefined && text !== null) node.textContent = text;
    node.append(...children);
    return node;
  }
  function photo(address, alt = "") {
    if (typeof address !== "string" || !address.startsWith("/pictures/")) return null;
    const image = make("img");
    image.alt = alt;
    image.src = address;
    image.addEventListener("error", () => image.remove());
    return image;
  }
  function say(text) {
    const spoken = $("spoken");
    spoken.append(make("p", "", text));
    while (spoken.childElementCount > 3) spoken.firstChild.remove();
  }
  const some = (...nodes) => nodes.filter(Boolean);

  /* ---- Kept on this device: drafts and sent texts ---- */

  const memory = {
    key: (name) => `table.${state.seat.id}.${name}`,
    get(name) {
      try { return JSON.parse(localStorage.getItem(this.key(name))); } catch { return null; }
    },
    set(name, value) {
      try {
        if (value === null || value === "") localStorage.removeItem(this.key(name));
        else localStorage.setItem(this.key(name), JSON.stringify(value));
      } catch { /* A full or blocked storage only costs the draft after a reload. */ }
    },
  };

  /* ---- The story ---- */

  const paragraphs = (text) =>
    String(text).split(/\n+/).filter((part) => part.trim()).map((part) => make("p", "", part));

  function drawLine({ kind, who, text }) {
    if (kind === "action") return make("p", "did", null, make("b", "", who), text);
    if (kind === "dice") {
      const dice = readDice(text);
      if (!dice) return make("div", "dice", text);
      return make("div", `dice ${dice.won ? "won" : "lost"}`, null,
        make("span", "", dice.what), make("small", "", dice.sum),
        make("span", "result", dice.result), make("span", "total", dice.total));
    }
    if (kind === "whisper") {
      return make("div", "whisper", null, make("h3", "", "Whispered to you alone"), ...paragraphs(text));
    }
    return make("div", "told", null, ...paragraphs(text));
  }

  const atEnd = () => story.scrollHeight - story.scrollTop - story.clientHeight < 80;
  const toEnd = () => { story.scrollTop = story.scrollHeight; };

  /* Follows new text only for a reader who is at the end. */
  function keepingPlace(draw, isNew = true) {
    const follow = atEnd();
    const before = story.scrollHeight;
    draw();
    const grew = story.scrollHeight > before;
    if (follow) toEnd();
    else if (grew && isNew) $("newest").hidden = false;
    if (grew && isNew && !wide.matches && body.dataset.view !== "story") $("news").hidden = false;
  }

  function drawLog() {
    const wanted = new Set(lines.map((line) => line.id));
    for (const [id, one] of shown) {
      if (!wanted.has(id)) { one.node.remove(); shown.delete(id); }
    }
    let place = $("log").firstChild;
    for (const line of lines) {
      let one = shown.get(line.id);
      const same = one && one.text === line.text && one.kind === line.kind && one.who === line.who;
      if (!same) {
        const node = drawLine(line);
        if (one) {
          if (place === one.node) place = node;
          one.node.replaceWith(node);
        }
        one = { node, text: line.text, kind: line.kind, who: line.who };
        shown.set(line.id, one);
      }
      if (one.node === place) place = place.nextSibling;
      else $("log").insertBefore(one.node, place);
    }
    $("older").hidden = !more;
  }

  function drawLive() {
    const nodes = [];
    if (live) {
      if (live.action) nodes.push(drawLine({ kind: "action", who: live.who, text: live.action }));
      for (const text of live.dice) nodes.push(drawLine({ kind: "dice", text }));
      if (live.story) {
        const told = drawLine({ kind: "story", text: live.story });
        if (!live.done) told.classList.add("telling");
        nodes.push(told);
      } else if (state && busy(state.status)) {
        nodes.push(make("p", "awaited", state.status === "waiting"
          ? "The story of this turn is still to come."
          : state.status === "telling" ? "The story is being told…" : "The dice are out…"));
        if (state.status === "thinking" && !live.dice.length) nodes.pop();
      }
    }
    for (const { text } of whispers) nodes.push(drawLine({ kind: "whisper", text }));
    $("live").replaceChildren(...nodes);
    $("empty").hidden = !state || lines.length > 0 || nodes.length > 0;
  }

  async function loadOlder() {
    const button = $("older");
    if (!lines.length || button.disabled) return;
    button.disabled = true;
    const first = lines[0].id;
    try {
      const answer = await fetch(`/api/log?before=${encodeURIComponent(first)}`);
      if (!answer.ok) throw new Error();
      const older = (await answer.json()).log.filter((line) => line.id < first);
      if (lines.length && lines[0].id === first) {
        const fromEnd = story.scrollHeight - story.scrollTop;
        const focused = document.activeElement === button;
        lines = [...older, ...lines];
        more = older.length >= PAGE_OF_LOG;
        drawLog();
        story.scrollTop = story.scrollHeight - fromEnd;
        if (!more && focused) story.focus({ preventScroll: true });
      }
      button.textContent = "Earlier in the story";
    } catch {
      button.textContent = "That did not work. Try again";
    } finally {
      button.disabled = false;
    }
  }

  /* ---- Beside the story ---- */

  function conditionWord(condition, effects) {
    const words = [condition, ...(effects || [])].filter(Boolean);
    if (!words.length) return null;
    const look = condition === "down" || condition === "badly wounded" ? "state grave"
      : condition === "wounded" || (effects || []).length ? "state hurt" : "state";
    return make("p", look, words.join(", "));
  }

  const asList = (value) => (Array.isArray(value) ? value : String(value || "").split("\n"))
    .map((item) => String(item).trim()).filter(Boolean);

  function block(title, content) {
    if (!content) return null;
    return make("div", "block", null, make("h3", "", title), content);
  }
  function list(items, look) {
    const all = asList(items);
    return all.length ? make("ul", look, null, ...all.map((item) => make("li", "", item))) : null;
  }
  const words = (text) => (String(text || "").trim() ? make("p", "", String(text).trim()) : null);
  const vital = (name, value, look, ...extra) =>
    make("div", look, null, make("dt", "", name), make("dd", "", value, ...extra));

  function drawSheet(me) {
    const kind = [me.race, me.class].filter(Boolean).join(" ");
    const about = [me.level ? `Level ${me.level}` : "", kind].filter(Boolean).join(" ");
    const vitals = make("dl", "vital");
    if (me.hp !== null && me.hp !== undefined) {
      vitals.append(vital("Hit points", me.hp, "", make("small", "", me.hp_max ? ` of ${me.hp_max}` : "")));
    }
    if (me.ac !== null && me.ac !== undefined) vitals.append(vital("Armor class", me.ac, ""));
    const state = [me.condition, ...(me.effects || [])].filter(Boolean).join(", ");
    if (state) vitals.append(vital("Condition", state, "words"));
    let bar = null;
    if (me.hp_max > 0) {
      bar = make("meter");
      bar.max = me.hp_max;
      bar.low = me.hp_max * 0.3;
      bar.high = me.hp_max * 0.6;
      bar.optimum = me.hp_max;
      bar.value = Math.max(0, me.hp || 0);
      bar.setAttribute("aria-hidden", "true");
    }
    const names = ["str", "dex", "con", "int", "wis", "cha"].filter((name) => Number.isFinite(me.abilities?.[name]));
    const abilities = names.length ? make("dl", "abilities", null, ...names.map((name) => {
      const bonus = Math.floor((me.abilities[name] - 10) / 2);
      return vital(name.toUpperCase(), bonus < 0 ? `−${-bonus}` : `+${bonus}`, "",
        make("small", "", me.abilities[name]));
    })) : null;
    return make("article", "sheet", null, ...some(
      make("div", "top", null, ...some(photo(me.picture),
        make("div", "", null, make("h2", "", me.name), ...some(about && make("p", "quiet", about))))),
      vitals.childElementCount && vitals, bar, abilities,
      block("Skills", list(me.skills, "words-list")),
      block("Carries", list(me.items, "items")),
      block("Spells", words(asList(me.spells).join("\n"))),
      block("Features", words(asList(me.features).join("\n"))),
      block("Notes", words(asList(me.notes).join("\n")))));
  }

  function drawPerson(person, more) {
    return make("li", "person", null, ...some(photo(person.picture),
      make("div", "", null, ...some(make("strong", "", person.name),
        more && make("p", "quiet", more), conditionWord(person.condition, person.effects)))));
  }

  /* A panel is only drawn again when something in it changed, so open parts, the
     reading place and the focus stay. */
  const drawn = {};
  function panel(id, data, draw) {
    const now = JSON.stringify(data);
    if (drawn[id] === now) return;
    drawn[id] = now;
    const open = new Set([...$(id).querySelectorAll("details[open]")].map((one) => one.dataset.name));
    $(id).replaceChildren(...draw());
    for (const one of $(id).querySelectorAll("details")) one.open = open.has(one.dataset.name);
  }

  function drawSide() {
    const s = state;
    panel("sheet", s.mine, () => (s.mine.length ? s.mine.map(drawSheet)
      : [make("p", "quiet", "You have no character yet. Ask your Game Master for one.")]));

    panel("people", [s.party, s.here, s.seats], () => some(
      s.party.length && make("section", "", null, make("h2", "", "Your party"),
        make("ul", "", null, ...s.party.map((one) => drawPerson(one, one.player && `Played by ${one.player}`)))),
      make("section", "", null, make("h2", "", "Also here"), s.here.length
        ? make("ul", "", null, ...s.here.map((one) => drawPerson(one, one.text)))
        : make("p", "quiet", "Nobody else that you can see.")),
      make("section", "", null, make("h2", "", "At the table"),
        make("ul", "", null, ...s.seats.map((seat) => make("li", "seat", null, make("span", "", seat.name),
          make("span", seat.online ? "here" : "quiet", seat.online ? "here now" : "away")))))));

    panel("journal", [s.location, s.place_text, s.exits, s.quests, s.handouts, s.known, s.scene_picture], () => some(
      make("section", "", null, ...some(scenePhoto(), make("h2", "", s.location || "Somewhere"), words(s.place_text),
        block("Ways from here", list(s.exits, "words-list")))),
      s.quests.length && make("section", "", null, make("h2", "", "Quests"),
        ...s.quests.map((quest) => make("div", "block", null, ...some(make("h3", "", quest.name), words(quest.text))))),
      s.handouts.length && make("section", "", null, make("h2", "", "Handouts"), ...s.handouts.map((one) => {
        const part = make("details", "", null, make("summary", "", one.title), make("p", "", one.text));
        part.dataset.name = one.title;
        return part;
      })),
      s.known.length && make("section", "", null, make("h2", "", "What you know"), list(s.known, "known"))));
  }

  function scenePhoto() {
    const image = photo(state.scene_picture, "The scene");
    if (image) image.className = "place-picture";
    return image;
  }

  function drawHead() {
    $("place").textContent = state.location || "The table";
    document.title = state.location ? `${state.location} · The table` : "The table";
    const address = state.scene_picture;
    const good = typeof address === "string" && address.startsWith("/pictures/");
    $("scene").hidden = !good;
    if (good) {
      for (const image of [$("scene").firstElementChild, $("picture").querySelector("img")]) {
        if (image.getAttribute("src") !== address) image.src = address;
      }
    }
    const fight = state.fight;
    $("fight").hidden = !fight;
    if (fight) {
      $("round").textContent = `Round ${fight.round}`;
      const order = (fight.order || []).map((one) => {
        const item = make("li", "", one.name);
        if (one.now) item.setAttribute("aria-current", "true");
        return item;
      });
      $("order").replaceChildren(...order);
      const now = order.find((item) => item.hasAttribute("aria-current"));
      if (now) $("order").scrollLeft = now.offsetLeft - $("order").offsetLeft - 12;
    }
  }

  function show(view) {
    body.dataset.view = view;
    if (view !== "story") {
      if (body.dataset.side !== view) $("side").scrollTop = 0;
      body.dataset.side = view;
    } else {
      $("news").hidden = true;
    }
    markNav();
  }
  function markNav() {
    const current = wide.matches ? body.dataset.side : body.dataset.view;
    for (const button of document.querySelectorAll("nav button")) {
      button.setAttribute("aria-current", String(button.dataset.view === current));
    }
  }

  /* ---- What your character does ---- */

  const chosen = () => state && (state.mine.find((one) => String(one.id) === $("who").value) || state.mine[0]);

  function drawAct() {
    const reason = ended ? "" : whyNot({ state, online, sending, slow, length: squeeze(field.value).length });
    const can = !ended && reason === "";
    $("send").disabled = !can || !field.value.trim();
    $("reason").textContent = reason
      || (can && matchMedia("(pointer: fine)").matches ? "Enter sends, Shift and Enter starts a new line." : "");
    $("send").textContent = sending ? "Sending…" : "Send";
  }

  function drawWho() {
    const mine = state.mine;
    const select = $("who");
    const signature = JSON.stringify(mine.map((one) => [one.id, one.name]));
    if (select.dataset.for !== signature) {
      const before = select.value || String(memory.get("who") ?? "");
      select.replaceChildren(...mine.map((one) => {
        const option = make("option", "", one.name);
        option.value = one.id;
        return option;
      }));
      if (mine.some((one) => String(one.id) === before)) select.value = before;
      select.dataset.for = signature;
    }
    select.hidden = mine.length < 2;
    $("ask").textContent = mine.length === 1 ? `What does ${mine[0].name} do?`
      : mine.length ? "Tell what happens next as" : "What happens next?";
  }

  function grow() {
    field.style.height = "auto";
    field.style.height = `${field.scrollHeight + 2}px`;
  }
  function write(text) {
    field.value = text;
    memory.set("draft", text);
    grow();
    drawAct();
  }

  /* A text that did not become a turn goes back into the field, before anything newer. */
  function restore(sent) {
    memory.set("sent", null);
    const now = field.value.trim();
    if (squeeze(now) !== squeeze(sent.text)) write(now ? `${sent.text}\n${now}` : sent.text);
    if (state.mine.some((one) => one.id === sent.character)) $("who").value = String(sent.character);
  }

  function checkSent() {
    const sent = memory.get("sent");
    if (!sent || sending || !sent.accepted) return;
    const what = fate(sent, state, Date.now());
    if (what === "done") memory.set("sent", null);
    if (what === "restore") restore(sent);
    if (what === "wait" && state.status === "ready") setTimeout(load, 4200);
  }

  async function send() {
    const text = field.value.trim();
    const me = chosen();
    if (!text || !me || sending || ended
        || whyNot({ state, online, sending, slow, length: squeeze(text).length })) return;
    // The same text after a lost answer keeps its request, so it can never count twice.
    const last = memory.get("sent");
    const again = last && !last.accepted && last.text === text && last.character === me.id;
    const sent = again ? last : {
      request: Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join(""),
      character: me.id, who: me.name, text, after: newestId(state.log),
    };
    sent.accepted = false;
    sent.at = Date.now();
    memory.set("sent", sent);
    sending = true;
    $("problem").textContent = "";
    drawAct();
    let trouble = "";
    try {
      const answer = await fetch("/api/act", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ character: sent.character, text, request: sent.request }),
        signal: AbortSignal.timeout(20000),
      });
      if (answer.ok) {
        // The refusal may already have come and put the text back.
        if (memory.get("sent")?.request === sent.request) {
          memory.set("sent", { ...sent, accepted: true, at: Date.now() });
          const now = field.value;
          if (now.trim() === text) write("");
          else if (now.trimStart().startsWith(text)) write(now.trimStart().slice(text.length).trimStart());
        }
        show("story");
        toEnd();
      } else {
        const said = (await answer.json().catch(() => ({}))).error;
        if (answer.status < 500) memory.set("sent", null);
        trouble = typeof said === "string" && said ? said : "That could not be sent. Your text is kept.";
        load();
      }
    } catch {
      trouble = "It is not certain that this arrived. Your text is kept, and sending it again is safe.";
      load();
    }
    sending = false;
    $("problem").textContent = trouble;
    drawAct();
  }

  /* ---- The server ---- */

  let changes = 0;     // events that make an answer already on its way too old
  let loading = false;
  let loadAgain = false;

  async function load() {
    if (ended) return;
    if (loading) { loadAgain = true; return; }
    loading = true;
    try {
      for (let tries = 0; tries < 6; tries += 1) {
        loadAgain = false;
        const before = changes;
        const answer = await fetch("/api/state", { cache: "no-store", signal: AbortSignal.timeout(20000) });
        if (answer.status === 401 || answer.status === 403) { end(); return; }
        if (!answer.ok) throw new Error();
        const fresh = await answer.json();
        if (changes === before || tries === 5) take(fresh);
        if (changes === before && !loadAgain) break;
      }
    } catch {
      lost();
    } finally {
      loading = false;
    }
  }

  function take(fresh) {
    const first = !state;
    for (const name of ["mine", "party", "here", "quests", "handouts", "known", "seats", "log", "exits"]) {
      if (!Array.isArray(fresh[name])) fresh[name] = [];
    }
    const missed = gap;
    gap = false;
    const hadMore = more;
    const before = newestId(lines);
    state = fresh;
    const merged = mergeLog(lines, fresh.log);
    const keptOlder = merged.lines.length > fresh.log.length;
    more = merged.more ?? (keptOlder ? hadMore : true);
    lines = merged.lines;
    live = settle(live, fresh, missed);
    whispers = whispers.filter((one) => !fresh.log.some((line) =>
      line.kind === "whisper" && line.id > one.after && line.text === one.text));

    if (first) {
      field.readOnly = false;
      write(memory.get("draft") || "");
    }
    drawHead();
    drawWho();
    keepingPlace(() => { drawLog(); drawLive(); }, first ? false : newestId(lines) > before);
    if (first) { toEnd(); requestAnimationFrame(toEnd); }
    drawSide();
    checkSent();
    watchWaiting();
    drawAct();
  }

  /* The seat was given to another device, or taken away. */
  function end() {
    ended = true;
    stream?.close();
    clearTimeout(retry);
    $("link").textContent = "";
    $("problem").textContent = "This device no longer has a seat at the table. "
      + "Ask your Game Master for a new link. Your text is kept here.";
    drawAct();
  }

  let stream = null;
  let retry = 0;
  let wait = 1000;
  let hiddenAt = 0;

  function lost() {
    if (ended) return;
    stream?.close();
    stream = null;
    online = false;
    gap = true;
    $("link").textContent = state ? "Reconnecting…" : "Connecting…";
    drawAct();
    clearTimeout(retry);
    retry = setTimeout(connect, wait);
    wait = Math.min(wait * 2, 15000);
  }

  function connect() {
    if (ended) return;
    clearTimeout(retry);
    stream?.close();
    const mine = new EventSource("/api/events");
    stream = mine;
    mine.addEventListener("open", async () => {
      online = true;
      await load();
      if (stream === mine && online) {
        wait = 1000;
        $("link").textContent = "";
      }
    });
    // A refused stream says nothing about why, so ask for the state: that tells.
    mine.addEventListener("error", () => {
      if (stream !== mine) return;
      const refused = !online;
      lost();
      if (refused) checkSeat();
    });
    for (const [kind, react] of Object.entries(reactions)) {
      mine.addEventListener(kind, (event) => {
        if (stream !== mine) return;
        let data;
        try { data = JSON.parse(event.data) || {}; } catch { return; }
        if (kind !== "story" && kind !== "refused") changes += 1;
        react(data);
      });
    }
  }

  async function checkSeat() {
    try {
      const answer = await fetch("/api/state", { cache: "no-store" });
      if (answer.status === 401 || answer.status === 403) end();
    } catch { /* Not reachable: the next try comes by itself. */ }
  }

  let waking = 0;
  function watchWaiting() {
    clearTimeout(waking);
    waking = 0;
    slow = false;
    if (state && (state.status === "thinking" || state.status === "telling") && !live?.story) {
      waking = setTimeout(() => { slow = true; drawAct(); }, 10000);
    }
  }

  function turnEvent(kind) {
    return (data) => {
      keepingPlace(() => {
        live = step(live, kind, data, newestId(lines));
        drawLive();
      }, kind !== "withdrawn");
      if (kind === "dice" && live.dice.length) {
        const text = live.dice.join(". ");
        if (spokenDice !== `${data.turn} ${text}`) say(text);
        spokenDice = `${data.turn} ${text}`;
      }
      if (kind === "told") say(live.story);
      if (kind !== "story") {
        watchWaiting();
        drawAct();
      } else if (waking) {
        clearTimeout(waking);
        waking = 0;
        slow = false;
        drawAct();
      }
    };
  }

  const reactions = {
    action: turnEvent("action"),
    dice: turnEvent("dice"),
    story: turnEvent("story"),
    withdrawn: turnEvent("withdrawn"),
    told: turnEvent("told"),
    status({ status, acting }) {
      if (!state) return;
      const starts = status === "telling" && state.status !== "telling";
      state.status = status;
      state.acting = acting || "";
      if (starts && !live) live = newTurn(newestId(lines), { who: state.acting });
      if (starts) live.whole = true;
      keepingPlace(drawLive, false);
      watchWaiting();
      drawAct();
      if (status === "ready") load();
    },
    changed: () => load(),
    picture: () => load(),
    refused({ text }) {
      const sent = state && memory.get("sent");
      if (sent) restore(sent);
      $("problem").textContent = text || "That did not start. Your text is kept.";
      drawAct();
    },
    whisper({ text }) {
      keepingPlace(() => {
        whispers.push({ text: text || "", after: newestId(lines) });
        drawLive();
      });
      say(`Whispered to you alone: ${text || ""}`);
      load();
    },
  };

  /* ---- Hands on ---- */

  for (const button of document.querySelectorAll("nav button")) {
    button.addEventListener("click", () => show(button.dataset.view));
  }
  $("older").addEventListener("click", loadOlder);
  $("newest").addEventListener("click", () => { toEnd(); story.focus({ preventScroll: true }); });
  story.addEventListener("scroll", () => { if (atEnd()) $("newest").hidden = true; }, { passive: true });
  $("scene").addEventListener("click", () => $("picture").showModal());
  $("act").addEventListener("submit", (event) => { event.preventDefault(); send(); });
  $("who").addEventListener("change", () => { memory.set("who", $("who").value); });
  field.addEventListener("input", () => {
    memory.set("draft", field.value);
    if (!ended) $("problem").textContent = "";
    keepingPlace(grow, false);
    drawAct();
  });
  field.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    if (!matchMedia("(pointer: fine)").matches) return;
    event.preventDefault();
    send();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("picture").open && body.dataset.view !== "story" && !wide.matches) {
      show("story");
      document.querySelector('nav [data-view="story"]').focus();
    }
  });
  wide.addEventListener("change", markNav);

  // A phone's keyboard covers the page instead of shrinking it, so follow what is visible.
  const seen = window.visualViewport;
  function fit() {
    if (seen.scale > 1.01) return;     // zoomed in by hand
    const follow = atEnd();
    document.documentElement.style.setProperty("--height", `${seen.height}px`);
    window.scrollTo(0, 0);
    if (follow) toEnd();
  }
  if (seen) seen.addEventListener("resize", fit);

  // A phone that slept may hold a dead connection that still looks open.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (ended) return;
    if (!online || Date.now() - hiddenAt > 20000) {
      gap = true;
      wait = 1000;
      connect();
    }
  });
  window.addEventListener("online", () => { wait = 1000; connect(); });

  markNav();
  connect();
}

if (typeof document === "undefined") {
  module.exports = { mergeLog, step, settle, inLog, readDice, whyNot, fate, newTurn };
} else {
  page();
}
