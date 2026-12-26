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
   lines stay only when nothing can be missing between them and the new ones. An undo
   gives numbers out again, so the line where they meet must also be the same one. The
   state also tells which of the older lines, from the asked one on, have a picture now. */
function mergeLog(old, fresh, asked, pictures = {}) {
  if (fresh.length < PAGE_OF_LOG) return { lines: fresh, more: false };
  const from = fresh[0].id;
  const joined = old.some((line) => line.id === from && line.text === fresh[0].text);
  const kept = (joined ? old.filter((line) => line.id < from) : [])
    .map((line) => (line.id >= asked ? { ...line, picture: pictures[line.id] } : line));
  return { lines: [...kept, ...fresh], more: null };
}

const newTurn = (more) => ({ who: "", text: "", dice: [], story: "", done: false, ...more });

/* The turn being played, after one more event. Returns null when there is none. */
function step(live, kind, data) {
  const turn = live || newTurn();
  switch (kind) {
    case "action": return newTurn({ who: data.who || "", text: data.text || "" });
    // The same dice may come again, and the story starts over after them. After a finished
    // story they belong to a turn that nobody typed.
    case "dice": return { ...(turn.done ? newTurn() : turn), dice: [...(data.lines || [])], story: "", done: false };
    case "story":
      return { ...turn, story: (turn.done ? "" : turn.story) + (data.text || ""), done: false };
    case "withdrawn": return live && { ...live, story: "", done: false };
    case "told": return { ...turn, story: data.text || "", done: true };
    // A few words of it were put right after a second reading.
    case "corrected": return live && { ...live, story: data.text || live.story };
    default: return live;
  }
}

/* The unfinished turn of a new state. The log may be a moment newer and hold it already. */
function unfinished(state) {
  if (!state.live) return null;
  const live = newTurn(state.live);
  const last = state.log.findLast((line) => line.kind === "story");
  return live.story && last && squeeze(last.text) === squeeze(live.story) ? null : live;
}

/* "Tess: STR check — d20 14 +5 = 19 — success" in parts. A line without a die, such as
   healing, has only ``what`` and ``result``. Null for a plain sentence. */
function readDice(text) {
  const roll = /^(.+?) — (d20 (\d+).*?|helpless)(?: = (-?\d+))? — (.+)$/s.exec(text);
  if (roll) {
    const [, what, sum, die, total, result] = roll;
    return { what, sum, total: total ?? die ?? "", result, won: /^(success|hit|critical hit|back up)\b/.test(result) };
  }
  const note = /^(.+?) — (.+)$/s.exec(text);
  return note && { what: note[1], sum: "", total: "", result: note[2], won: null };
}

/* Who plays somebody of the party. */
const playedBy = (one) => (one.player ? `Played by ${one.player}`
  : one.companion ? "Companion, played by the storyteller" : "");

/* Whose turn it is in a fight, or null when anybody may act. */
const onTurn = (state) => state?.fight?.order?.find((one) => one.now) || null;

/* Why nothing can be sent now, or "" when it can. */
function whyNot({ state, online, elsewhere, sending, slow, length, me }) {
  if (elsewhere) return "Nothing can be sent to this campaign now. Your text is kept.";
  if (!state) return "Opening the table…";
  if (!online) return "The connection is lost. Your text is kept while the page tries again.";
  if (!state.mine.length) return "You have no character yet. Ask your Game Master for one.";
  if (state.status === "paused") return "The Game Master has paused the table.";
  if (state.status === "waiting") {
    return "The storyteller cannot be reached. The dice are kept, and it tries again by itself.";
  }
  if (busy(state.status)) {
    if (slow) return "The storyteller is waking up. This can take a little while.";
    const whose = state.acting ? `${state.acting}’s turn` : "A turn";
    const then = state.paused ? "The table pauses after it." : "You can write ahead.";
    return `${whose} is being ${state.status === "telling" ? "told" : "worked out"}. ${then}`;
  }
  if (!STATUS.has(state.status)) return "The table is not ready yet.";
  if (sending) return "Sending…";
  if (me === null) return "This was written for somebody you no longer play. Choose above who does it.";
  const now = onTurn(state);
  if (now && me && now.id !== me.id) {
    return state.mine.some((one) => one.id === now.id)
      ? `It is ${now.name}’s turn. Choose ${now.name} above to act.`
      : `It is ${now.name}’s turn. ${me.name} has to wait. You can write ahead.`;
  }
  if (length > MAX_ACTION) return `Please keep it under ${MAX_ACTION} characters. It has ${length} now.`;
  return "";
}

/* What became of a sent text: "done" when it is a turn, "wait" when that is not known
   yet, "restore" when it did not become one. */
function fate(sent, state, live, now) {
  const same = (who, text) => who === sent.who && squeeze(text) === squeeze(sent.text);
  if (live && same(live.who, live.text)) return "wait";
  if (state.log.some((line) => line.id > sent.after && line.kind === "action"
      && same(line.who, line.text))) return "done";
  // So much happened since that the log no longer reaches back: it was surely played.
  if (sent.accepted && state.log.length >= PAGE_OF_LOG && state.log[0].id > sent.after + 1) return "done";
  return state.status !== "ready" || now - sent.at < 4000 ? "wait" : "restore";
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
  let elsewhere = false;  // the table plays a campaign without a seat for this device
  let ended = false;
  let sending = false;
  let slow = false;
  let turnOf;             // whose turn it was in the last state
  let spokenDice = "";
  const shown = new Map();

  function make(tag, look, text, ...children) {
    const node = document.createElement(tag);
    if (look) node.className = look;
    if (text !== undefined && text !== null) node.textContent = text;
    node.append(...children);
    return node;
  }
  function photo(address, alt = "", more = {}) {
    if (typeof address !== "string" || !address.startsWith("/pictures/")) return null;
    const image = Object.assign(make("img"), more);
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
  const holds = (log, whisper) => log.some((line) => line.kind === "whisper" && line.text === whisper);
  const some = (...nodes) => nodes.filter(Boolean);

  /* ---- Kept on this device: drafts and sent texts ---- */

  const memory = {
    key: (name) => `table.${state.campaign}.${state.seat.id}.${name}`,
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
      if (dice.won === null) {
        return make("div", "dice", null, make("span", "", dice.what),
          make("span", "outcome", null, make("span", "result", dice.result)));
      }
      return make("div", `dice ${dice.won ? "won" : "lost"}`, null,
        make("span", "", dice.what), make("span", "total", dice.total),
        make("span", "outcome", null, make("span", "result", dice.result), make("small", "", dice.sum)));
    }
    if (kind === "whisper") {
      return make("div", "whisper", null, make("h3", "", "Whispered to you alone"), ...paragraphs(text));
    }
    return make("div", "told", null, ...paragraphs(text));
  }

  const atEnd = () => story.scrollHeight - story.scrollTop - story.clientHeight < 80;
  const toEnd = () => { story.scrollTop = story.scrollHeight; };

  /* Follows new text only for a reader who is at the end. For everybody else the line at
     the top stays where it is, also when a picture appears above it. In the turn that is
     being told, which is drawn anew each time, that is the end of the last line before it. */
  function keepingPlace(draw, isNew = true) {
    const follow = atEnd();
    const before = story.scrollHeight;
    const edge = story.getBoundingClientRect().top;
    const inLog = [...$("log").children].find((node) => node.getBoundingClientRect().bottom > edge);
    const read = follow ? null : inLog || $("log").lastElementChild;
    const place = () => read.getBoundingClientRect()[inLog ? "top" : "bottom"];
    const was = read && place();
    draw();
    if (read?.isConnected) story.scrollTop += place() - was;
    const grew = story.scrollHeight > before;
    if (follow) toEnd();
    else if (grew && isNew) $("newest").hidden = false;
    if (grew && isNew && !wide.matches && body.dataset.view !== "story") $("news").hidden = false;
  }

  /* The picture of a turn comes later than its text, which stays as it is. */
  function placePicture(one, picture) {
    const now = JSON.stringify(picture ?? null);
    if (one.picture === now) return;
    one.picture = now;
    one.node.querySelector(".enlarge")?.remove();
    if (!picture) return;
    const { address, alt, width, height } = picture;
    const button = enlarging(address, alt, { loading: "lazy", width, height });
    // It may only have been a short outage: the next state tries again.
    button?.firstChild.addEventListener("error", () => { one.picture = undefined; });
    one.node.append(...some(button));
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
      placePicture(one, line.picture);
      if (one.node === place) place = place.nextSibling;
      else $("log").insertBefore(one.node, place);
    }
    $("older").hidden = !more;
  }

  function drawLive() {
    const nodes = [];
    if (live) {
      if (live.text) nodes.push(drawLine({ kind: "action", who: live.who, text: live.text }));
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
    for (const text of whispers) nodes.push(drawLine({ kind: "whisper", text }));
    $("live").replaceChildren(...nodes);
    $("empty").hidden = !state || lines.length > 0 || nodes.length > 0;
  }

  async function loadOlder() {
    const button = $("older");
    if (!lines.length || button.disabled) return;
    button.disabled = true;
    const first = lines[0].id;
    try {
      const answer = await fetch(`/api/log?before=${encodeURIComponent(first)}&campaign=${state.campaign}`);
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
        load();     // a picture may have changed meanwhile, and nothing told about these lines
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

  /* A bite is a weapon to the rules, but nobody carries it. */
  const isAttack = (item) => /^Bite( \(.+\))?$/.test(item);

  function drawSheet(me) {
    const kind = [me.race, me.class].filter(Boolean).join(" ");
    const about = [me.level ? `Level ${me.level}` : "", kind].filter(Boolean).join(" ");
    const vitals = make("dl", "vital");
    if (me.hp !== null && me.hp !== undefined) {
      vitals.append(vital("Hit points", me.hp, "", make("small", "", me.hp_max ? ` of ${me.hp_max}` : "")));
    }
    if (me.ac || me.ac === 0) vitals.append(vital("Armor class", me.ac, ""));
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
    const names = ["str", "dex", "con", "int", "wis", "cha"].filter((name) => Number(me.abilities?.[name]) > 0);
    const abilities = names.length ? make("dl", "abilities", null, ...names.map((name) => {
      const bonus = Math.floor((me.abilities[name] - 10) / 2);
      return vital(name.toUpperCase(), bonus < 0 ? `−${-bonus}` : `+${bonus}`, "",
        make("small", "", me.abilities[name]));
    })) : null;
    return make("article", "sheet", null, ...some(
      make("div", "top", null, ...some(photo(me.picture),
        make("div", "", null, make("h2", "", me.name), ...some(about && make("p", "quiet", about),
          me.companion && make("p", "quiet", "A companion of the party"))))),
      vitals.childElementCount && vitals, bar, abilities,
      block("Trained in", list(me.skills, "words-list")),
      block("Attacks", list(asList(me.items).filter(isAttack), "items")),
      block("Carries", list(asList(me.items).filter((item) => !isAttack(item)), "items")),
      block("Spells", words(asList(me.spells).join("\n"))),
      block("Features", words(asList(me.features).join("\n"))),
      block(me.companion ? "What is known" : "Notes", words(asList(me.notes).join("\n"))),
      me.companion && giveBack(me)));
  }

  function giveBack(me) {
    const button = make("button", "", `Give ${me.name} back`);
    button.type = "button";
    button.addEventListener("click", () => {
      $("handing-title").textContent = `Give ${me.name} back?`;
      $("handing-text").textContent = "From now on the storyteller plays them again. " + (state.mine.length > 1
        ? "Only your Game Master can give them back to you."
        : "You leave the story until you have chosen somebody else to play.");
      $("handing-problem").textContent = "";
      $("handing").querySelector("form").onsubmit = (event) => { event.preventDefault(); handBack(me); };
      $("handing").showModal();
      $("keep").focus();
    });
    return button;
  }

  async function handBack(me) {
    if ($("hand").disabled) return;
    $("hand").disabled = true;
    $("handing-problem").textContent = "";
    let trouble = "";
    try {
      const answer = await fetch("/api/companion/back", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ character: me.id, campaign: state.campaign }),
        redirect: "manual",
        signal: AbortSignal.timeout(20000),
      });
      if (answer.type === "opaqueredirect") trouble = SIGN_IN;
      else if (!answer.ok) trouble = (await answer.json().catch(() => ({}))).error || "That did not work. Try again.";
    } catch {
      trouble = "The table does not answer. Try again.";
    }
    $("hand").disabled = false;
    $("handing-problem").textContent = trouble;
    if (!trouble) {
      $("handing").close();
      document.querySelector('nav [data-view="sheet"]').focus();
      say(`The storyteller plays ${me.name} again.`);
    }
    load();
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
        make("ul", "", null, ...s.party.map((one) => drawPerson(one, playedBy(one))))),
      make("section", "", null, make("h2", "", "Also here"), s.here.length
        ? make("ul", "", null, ...s.here.map((one) => drawPerson(one, one.text)))
        : make("p", "quiet", "Nobody else that you can see.")),
      make("section", "", null, make("h2", "", "At the table"),
        make("ul", "", null, ...s.seats.map((seat) => make("li", "seat", null, make("span", "", seat.name),
          make("span", seat.online ? "here" : "quiet", seat.online ? "here now" : "away")))))));

    panel("journal", [s.location, s.place_text, s.exits, s.things, s.doors, s.quests, s.handouts, s.known, s.scene_picture], () => some(
      make("section", "", null, ...some(scenePhoto(), make("h2", "", s.location || "Somewhere"), words(s.place_text),
        block("Ways from here", list(s.exits, "words-list")),
        block("What is around you", list([...s.things, ...s.doors.map((door) => `${door.name} to ${door.to}: ${door.state}`)], "words-list")))),
      s.quests.length && make("section", "", null, make("h2", "", "Quests"),
        ...s.quests.map((quest) => make("div", "block", null, ...some(make("h3", "", quest.name), words(quest.text))))),
      s.handouts.length && make("section", "", null, make("h2", "", "Handouts"), ...s.handouts.map((one) => {
        const part = make("details", "", null, ...some(make("summary", "", one.title),
          enlarging(one.picture, one.title), make("p", "", one.text)));
        part.dataset.name = one.title;
        return part;
      })),
      s.known.length && make("section", "", null, make("h2", "", "What you know"), list(s.known, "known"))));
  }

  const scenePhoto = () => enlarging(state.scene_picture, "The scene");

  /* A picture that was hidden or removed does not stay open either. */
  function closeOldPicture() {
    const address = $("picture").querySelector("img").getAttribute("src");
    if ($("picture").open && !JSON.stringify([state, lines]).includes(address)) $("picture").close();
  }
  function enlarge(address, name) {
    const image = $("picture").querySelector("img");
    image.src = address;
    image.alt = name;
    $("picture").setAttribute("aria-label", name);
    $("picture").showModal();
  }
  function enlarging(address, name, more) {
    const image = photo(address, "", more);
    if (!image) return null;
    const button = make("button", "enlarge", null, image);
    button.type = "button";
    button.setAttribute("aria-label", `${name}: show the picture larger`);
    button.addEventListener("click", () => enlarge(address, name));
    image.addEventListener("error", () => button.remove());
    return button;
  }

  function drawHead() {
    $("place").textContent = state.location || "The table";
    document.title = state.location ? `${state.location} · The table` : "The table";
    const address = state.scene_picture;
    const good = typeof address === "string" && address.startsWith("/pictures/");
    $("scene").hidden = !good;
    const small = $("scene").firstElementChild;
    if (good && small.getAttribute("src") !== address) small.src = address;
    const fight = state.fight;
    $("fight").hidden = !fight;
    if (fight) {
      const now = onTurn(state);
      const own = now && state.mine.some((one) => one.id === now.id);
      const whose = !now ? "" : own && state.mine.length === 1 ? " · Your turn" : ` · ${now.name}’s turn`;
      $("round").textContent = `Round ${fight.round}${whose}`;
      const order = (fight.order || []).map((one) => {
        const item = make("li", "", one.name);
        if (one.now) item.setAttribute("aria-current", "true");
        return item;
      });
      $("order").replaceChildren(...order);
      const current = order.find((item) => item.hasAttribute("aria-current"));
      if (current) $("order").scrollLeft = current.offsetLeft - $("order").offsetLeft - 12;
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

  // With the name, because the number of somebody who is undone is given out again.
  const key = (one) => `${one.id} ${one.name}`;
  const chosen = () => state?.mine.find((one) => key(one) === $("who").value) ?? null;

  function drawAct() {
    const reason = ended ? "" : whyNot({ state, online, elsewhere, sending, slow, length: squeeze(field.value).length, me: chosen() });
    const can = !ended && reason === "";
    $("send").disabled = !can || !field.value.trim();
    $("reason").textContent = reason
      || (can && matchMedia("(pointer: fine)").matches ? "Enter sends, Shift and Enter starts a new line." : "");
    $("send").textContent = sending ? "Sending…" : "Send";
  }

  /* Acts as this character. When the player lost it, a written text waits for a choice,
     so that it never becomes somebody else's action by itself. */
  function choose(wanted) {
    const select = $("who");
    const known = state.mine.some((one) => key(one) === wanted);
    const ask = !known && wanted && field.value.trim() && state.mine.length > 0;
    select.querySelector('option[value=""]')?.remove();
    if (ask) {
      const option = make("option", "", "Choose…");
      option.value = "";
      select.prepend(option);
    }
    select.value = known ? wanted : ask || !state.mine.length ? "" : key(state.mine[0]);
    if (known || ask) memory.set("who", wanted);
    drawAsk();
  }

  function drawAsk() {
    const mine = state.mine;
    const one = mine.length === 1 && chosen();
    $("who").hidden = !mine.length || Boolean(one);
    $("ask").textContent = one ? `What does ${one.name} do?`
      : mine.length ? "Tell what happens next as" : "What happens next?";
  }

  function drawWho() {
    const mine = state.mine;
    const select = $("who");
    const signature = JSON.stringify(mine.map(key));
    if (select.dataset.for !== signature) {
      const before = select.value || String(memory.get("who") ?? "");
      select.replaceChildren(...mine.map((one) => {
        const option = make("option", "", one.name);
        option.value = key(one);
        return option;
      }));
      select.dataset.for = signature;
      choose(before);
    }
    // The turn passed to one of this player's characters: act as that one, and say so.
    // A text that is already written belongs to the character it was written for.
    const now = onTurn(state);
    if (now?.id !== turnOf) {
      turnOf = now?.id;
      const own = now && mine.find((one) => one.id === now.id);
      if (own) {
        if (!field.value.trim()) choose(key(own));
        say(`It is ${now.name}’s turn.`);
      }
    }
  }

  function grow() {
    field.style.height = "auto";
    field.style.height = `${field.scrollHeight + 2}px`;
  }
  function write(text) {
    field.value = text;
    memory.set("draft", text);
    if (!text && !chosen()) choose("");
    grow();
    drawAct();
  }

  /* A text that did not become a turn goes back into the field, before anything newer. */
  function restore(sent) {
    memory.set("sent", null);
    const now = field.value.trim();
    if (squeeze(now) !== squeeze(sent.text)) write(now ? `${sent.text}\n${now}` : sent.text);
    choose(`${sent.character} ${sent.who}`);
    drawAct();
  }

  function checkSent() {
    const sent = memory.get("sent");
    if (!sent || sending) return;
    const what = fate(sent, state, live, Date.now());
    const arrived = what === "done" || (live && live.who === sent.who && squeeze(live.text) === squeeze(sent.text));
    if (!sent.accepted) {
      // The answer was lost, so the text is still in the field, unless it did arrive.
      if (!arrived) return;
      memory.set("sent", { ...sent, accepted: true });
      $("problem").textContent = "";
      if (squeeze(field.value) === squeeze(sent.text)) write("");
    }
    if (what === "done") memory.set("sent", null);
    if (what === "restore") restore(sent);
    if (what === "wait" && state.status === "ready") setTimeout(load, 4200);
  }

  /* When it is not clear what an action means, each way to read it is a button. */
  let asking = null;

  function ask(labels, sent) {
    asking = labels?.length && sent ? { ...sent, labels } : null;
    const box = $("choices");
    box.replaceChildren(...(asking ? [...labels, "Something else: I’ll write it again"] : []).map((label, number) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.addEventListener("click", () => {
        if (number < labels.length) { send(number); return; }
        ask(null);
        $("problem").textContent = "";
        field.focus();
      });
      return button;
    }));
    box.hidden = !asking;
  }

  async function send(choice) {
    const text = choice === undefined ? field.value.trim() : asking.text;
    const me = choice === undefined ? chosen() : { id: asking.character, name: asking.who };
    if (!text || !me || sending || ended
        || whyNot({ state, online, elsewhere, sending, slow, length: squeeze(text).length, me })) return;
    // The same text after a lost answer keeps its request, so it can never count twice.
    const last = memory.get("sent");
    const again = last && !last.accepted && last.text === text && last.character === me.id && last.who === me.name
      && (choice === undefined || last.choice === choice);
    const sent = again ? last : {
      request: Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join(""),
      character: me.id, who: me.name, text, choice, after: newestId(state.log),
    };
    ask(null);
    const byButton = document.activeElement === $("send");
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
        body: JSON.stringify({ character: sent.character, text, request: sent.request, choice: sent.choice, campaign: state.campaign }),
        redirect: "manual",
        signal: AbortSignal.timeout(20000),
      });
      if (answer.type === "opaqueredirect") {
        // An earlier try may have arrived, so the next one keeps its number.
        trouble = SIGN_IN;
        load();
      } else if (answer.ok) {
        // The refusal may already have come and put the text back.
        if (memory.get("sent")?.request === sent.request) {
          memory.set("sent", { ...sent, accepted: true, at: Date.now() });
          setTimeout(() => { if (heard < sent.at) checkStream(); }, 4000);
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
    // A refusal can come before this answer, and its reason must stay.
    if (trouble) $("problem").textContent = trouble;
    drawAct();
    // The button cannot keep the focus while nothing can be sent. Leave a player who moved on alone.
    const idle = [document.body, $("send")].includes(document.activeElement);
    if (byButton && idle && $("send").disabled) (matchMedia("(pointer: fine)").matches ? field : story).focus({ preventScroll: true });
  }

  /* ---- The server ---- */

  /* A character who is not in the story yet has a page of its own. */
  async function waitsOutside(answer) {
    if (answer.status !== 403 || !(await answer.json().catch(() => ({}))).waiting) return false;
    ended = true;
    stream?.close();
    location.replace("/waiting");
    return true;
  }

  let loading = false;
  let loadAgain = false;
  let current = false;   // the state belongs to this connection
  let missed = [];       // events that a state on its way may not hold yet

  async function load() {
    if (ended) return;
    if (loading) { loadAgain = true; return; }
    loading = true;
    const from = stream;
    try {
      do {
        loadAgain = false;
        if (current) missed = [];
        const asked = lines[0]?.id;
        const answer = await fetch(asked ? `/api/state?from=${asked}` : "/api/state",
          { cache: "no-store", redirect: "manual", signal: AbortSignal.timeout(20000) });
        if (answer.status === 401) { end(); return; }
        if (await waitsOutside(answer)) return;
        signedOut = answer.type === "opaqueredirect";
        elsewhere = answer.status === 409;
        if (!answer.ok) throw new Error();
        const fresh = await answer.json();
        if (state && fresh.campaign !== state.campaign) { leave(); return; }
        if (stream === from) take(fresh, asked);
        else loadAgain = true;
      } while (loadAgain && stream === from);
    } catch {
      if (stream === from) lost();
    } finally {
      loading = false;
      if (loadAgain) load();
    }
  }

  function take(fresh, asked) {
    const first = !state;
    for (const name of ["mine", "party", "here", "quests", "handouts", "known", "seats", "log", "exits", "things", "doors"]) {
      if (!Array.isArray(fresh[name])) fresh[name] = [];
    }
    const hadMore = more;
    const before = newestId(lines);
    state = fresh;
    const merged = mergeLog(lines, fresh.log, asked, fresh.older_pictures);
    const keptOlder = merged.lines.length > fresh.log.length;
    more = merged.more ?? (keptOlder ? hadMore : true);
    lines = merged.lines;
    live = unfinished(fresh);
    // Events are applied when they come, and once more on a state that is older than they are.
    for (const { id, kind, data } of missed.filter((one) => one.id > fresh.seq)) {
      if (kind === "status") { state.status = data.status; state.acting = data.acting || ""; }
      else live = step(live, kind, data);
      if (kind === "changed" || kind === "picture") loadAgain = true;
    }
    missed = [];
    current = true;
    whispers = whispers.filter((text) => !holds(fresh.log, text));

    if (first) {
      field.readOnly = false;
      write(memory.get("draft") || "");
    }
    drawHead();
    drawWho();
    keepingPlace(() => { drawLog(); drawLive(); }, first ? false : newestId(lines) > before);
    if (first) { toEnd(); requestAnimationFrame(toEnd); }
    drawSide();
    closeOldPicture();
    checkSent();
    watchWaiting();
    drawAct();
  }

  /* Another campaign is played, and this device has a seat there too. Nothing of this
     one may stay on the page. */
  function leave() {
    ended = true;
    stream?.close();
    clearTimeout(retry);
    location.reload();
  }

  /* The seat was given to another device, or taken away. */
  function end() {
    ended = true;
    stream?.close();
    clearTimeout(retry);
    $("link").textContent = "";
    $("problem").textContent = state
      ? "This device no longer has a seat at the table. Ask your Game Master for a new link."
      : "This device has no seat at the table yet. Open the link your Game Master gave you, or ask for one.";
    if (!state) for (const part of [$("asking"), $("writing"), document.querySelector("nav")]) part.hidden = true;
    drawAct();
  }

  // The table never sends a page elsewhere. A sign-in in front of it does when it runs out.
  const SIGN_IN = "Your sign-in has run out. Reload this page to sign in again. Your text is kept.";
  const ELSEWHERE = "Another campaign is being played right now. This page keeps looking for yours.";
  let signedOut = false;
  let stream = null;
  let retry = 0;
  let wait = 1000;
  let heard = 0;       // when the last event came
  let hiddenAt = 0;

  function lost() {
    if (ended) return;
    stream?.close();
    stream = null;
    online = false;
    current = false;
    missed = [];
    $("link").textContent = signedOut ? SIGN_IN : elsewhere ? ELSEWHERE : state ? "Reconnecting…" : "Connecting…";
    drawAct();
    clearTimeout(retry);
    retry = setTimeout(connect, wait);
    wait = Math.min(wait * 2, 15000);
  }

  function connect() {
    if (ended) return;
    clearTimeout(retry);
    stream?.close();
    online = false;
    current = false;
    missed = [];
    heard = Date.now();
    drawAct();
    const mine = new EventSource(state ? `/api/events?campaign=${state.campaign}` : "/api/events");
    stream = mine;
    retry = setTimeout(() => { if (stream === mine) lost(); }, 15000);
    mine.addEventListener("open", async () => {
      clearTimeout(retry);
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
        heard = Date.now();
        let data;
        try { data = JSON.parse(event.data) || {}; } catch { return; }
        const id = Number(event.lastEventId);
        if (current && id <= state.seq) return;
        if (loading || !current) missed.push({ id, kind, data });
        if (current || kind === "refused" || kind === "whisper") react(data);
      });
    }
  }

  /* A stream can die without a word. Look at the state when it is quiet for long, and
     open a new one when things happened that it did not tell. */
  async function checkStream() {
    if (!online || !current || ended || loading) return;
    const mine = stream;
    const since = heard;
    const now = () => JSON.stringify([state.status, newestId(lines), live?.story || "", live?.text || ""]);
    const before = now();
    await load();
    if (stream !== mine || !online || now() === before) return;
    setTimeout(() => { if (stream === mine && online && heard === since) connect(); }, 2000);
  }
  let lookedAt = 0;
  setInterval(() => {
    const last = Math.max(heard, lookedAt);
    if (document.hidden || Date.now() - last < 25000) return;
    lookedAt = Date.now();
    checkStream();
  }, 5000);

  async function checkSeat() {
    try {
      const answer = await fetch("/api/state", { cache: "no-store", redirect: "manual" });
      if (answer.status === 401) { end(); return; }
      if (await waitsOutside(answer)) return;
      if (answer.ok && state && (await answer.json()).campaign !== state.campaign) { leave(); return; }
      signedOut = answer.type === "opaqueredirect";
      elsewhere = answer.status === 409;
      if (signedOut || elsewhere) $("link").textContent = signedOut ? SIGN_IN : ELSEWHERE;
      drawAct();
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
        live = step(live, kind, data);
        drawLive();
      }, kind !== "withdrawn");
      if (kind === "dice" && live.dice.length && spokenDice !== live.dice.join(". ")) {
        spokenDice = live.dice.join(". ");
        say(spokenDice);
      }
      if (kind === "action") spokenDice = "";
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
    corrected(data) {
      keepingPlace(() => { live = step(live, "corrected", data); drawLive(); }, false);
      say(`A few words of the story were put right: ${(data.changed || []).join(" ") || data.text}`);
    },
    status({ status, acting }) {
      if (!state) return;
      // Nothing but the pause can have changed then, and only the state tells.
      if (status === state.status && (acting || "") === state.acting) load();
      state.status = status;
      state.acting = acting || "";
      keepingPlace(drawLive, false);
      watchWaiting();
      drawAct();
      if (status === "ready") load();
    },
    changed: () => load(),
    picture: () => load(),
    refused({ text, choices }) {
      const sent = state && memory.get("sent");
      if (sent) restore(sent);
      ask(choices, sent);
      $("problem").textContent = text || "That did not start. Your text is kept.";
      drawAct();
    },
    whisper({ text }) {
      if (!holds(lines, text)) keepingPlace(() => { whispers.push(text); drawLive(); });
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
  // The room for the story changes with the field, a notice or a phone's keyboard.
  let following = true;
  story.addEventListener("scroll", () => {
    following = atEnd();
    if (following) $("newest").hidden = true;
  }, { passive: true });
  new ResizeObserver(() => { if (following) toEnd(); }).observe(story);
  $("keep").addEventListener("click", () => $("handing").close());
  $("scene").addEventListener("click", () => enlarge(state.scene_picture, "The scene"));
  $("act").addEventListener("submit", (event) => { event.preventDefault(); send(); });
  $("who").addEventListener("change", () => { choose($("who").value); drawAct(); });
  field.addEventListener("input", () => {
    memory.set("draft", field.value);
    if (chosen()) memory.set("who", $("who").value);
    else if (state && !field.value.trim()) choose("");
    if (!ended) $("problem").textContent = "";
    ask(null);  // the buttons belong to the text as it was
    grow();
    drawAct();
  });
  field.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    if (!matchMedia("(pointer: fine)").matches) return;
    event.preventDefault();
    send();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !document.querySelector("dialog[open]") && body.dataset.view !== "story" && !wide.matches) {
      show("story");
      document.querySelector('nav [data-view="story"]').focus();
    }
  });
  wide.addEventListener("change", markNav);

  // A phone's keyboard covers the page instead of shrinking it, so follow what is visible.
  const seen = window.visualViewport;
  function fit() {
    if (seen.scale > 1.01) return;     // zoomed in by hand
    body.classList.toggle("short", seen.height <= 460);
    document.documentElement.style.setProperty("--height", `${seen.height}px`);
    window.scrollTo(0, 0);
  }
  if (seen) {
    seen.addEventListener("resize", fit);
    fit();
  }

  // A phone that slept may hold a dead connection that still looks open.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (ended) return;
    if (!online || Date.now() - hiddenAt > 20000) {
      wait = 1000;
      connect();
    }
  });
  window.addEventListener("online", () => { wait = 1000; connect(); });

  markNav();
  connect();
}

if (typeof document === "undefined") {
  module.exports = { mergeLog, step, unfinished, readDice, onTurn, playedBy, whyNot, fate };
} else {
  page();
}
