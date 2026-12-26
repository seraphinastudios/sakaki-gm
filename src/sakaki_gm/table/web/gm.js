"use strict";
/* The Game Master's page. Every text goes in as text, never as HTML. Secrets are asked
   for only after the warning, and live in this page's memory alone. */

const $ = (id) => document.getElementById(id);
const PLAYING = ["thinking", "telling"];
const STATUS = {
  ready: "Waiting for a player", thinking: "The referee decides", telling: "The story is being told",
  waiting: "No model could tell the story", paused: "Paused",
};
const EDITED = {
  characters: "people and their numbers", log: "the story or whispers", notes: "notes",
  quests: "quests", world: "the world or the place", objects: "places and items",
  object_links: "where people and things are", table_facts: "secrets", table_public: "public texts",
  table_scene: "who was attacked", table_turns: "the story or whispers",
  table_state: "conditions and spell slots", table_fight: "the fight",
  table_whispers: "the story or whispers",
  character_skills: "skills",
};
const SLOW = 300; // milliseconds after which a change says that it waits
const STILL_WAITING = "The last change still waits for the turn to end.";
/* A bite is a weapon to the rules, but nobody carries it. */
const isAttack = (item) => /^Bite( \(.+\))?$/.test(item);
const WHERE = { visible: "In view", hidden: "Hidden here", away: "Somewhere else" };

let state = null, seats = [], options = null, secrets = false, stream = null;
// ``locked``: the cookie is not valid. ``waits``: a change waits for the turn to end.
let locked = false, waits = false, paused = false;
let view = "story", live = null, retry = 0, loading = false, again = false;
// Events that arrive while a state is on its way. The state says which it includes.
let held = [];
let pictures = null, campaigns = null, joining = null;
let told = false; // the server's own notice, which is shown once

// --- talking to the server ---------------------------------------------------------

async function call(method, path, body) {
  // The server refuses what was meant for another campaign than the one being played.
  const campaign = state ? state.campaign : undefined;
  if (state && method === "GET") path += `${path.includes("?") ? "&" : "?"}campaign=${campaign}`;
  let answer;
  try {
    answer = await fetch("/api/gm/" + path, {
      method, credentials: "same-origin", redirect: "manual",
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify({ ...body, campaign }) : undefined,
    });
  } catch {
    throw new Error("The table does not answer. Is it still running?");
  }
  // The table never sends a page elsewhere. A sign-in in front of it does when it runs out.
  if (answer.type === "opaqueredirect") {
    throw new Error("Your sign-in has run out. Reload this page to sign in again.");
  }
  const data = await answer.json().catch(() => ({}));
  if (answer.status === 409 && data.campaign) location.reload();
  if (!answer.ok) {
    const error = new Error(answer.status === 401
      ? "Open the newest link the server printed."
      : data.error || "That did not work.");
    error.status = answer.status;
    error.changed = answer.status === 409 ? data.changed : undefined;
    throw error;
  }
  return data;
}
const get = (path, query = "") => call("GET", path + query);
const post = (path, body = {}) => call("POST", path, body);

/* ``passing`` texts go away by themselves once the table answers again. */
function notice(text, passing = false) {
  $("notice").textContent = text;
  $("notice").className = "";
  $("notice").dataset.passing = passing ? "yes" : "";
  $("notice").hidden = !text;
}

/* Goes away by itself, unless something else is said meanwhile. */
function goodNews(text) {
  notice(text);
  $("notice").className = "good";
  setTimeout(() => { if ($("notice").textContent === text) notice(""); }, 8000);
}

async function load() {
  if (loading) { again = true; return; }
  loading = true;
  const asked = secrets;
  let back = false;
  try {
    const [newest, list] = await Promise.all([get("state", `?secrets=${asked ? 1 : 0}`), get("seats")]);
    if (asked === secrets) {
      state = newest;
      seats = list.seats || [];
      live = state.live;
      // A new link was opened in another tab: this one hears the table again, too.
      if (locked && stream && stream.readyState === EventSource.CLOSED) back = true;
      locked = false;
      paused = state.paused;
      if ($("notice").dataset.passing) notice("");
      if (state.notice && !told) notice(state.notice);
      told = true;
      draw();
      refreshPictures();
      refreshCampaigns();
      if (joining) joining.refresh();
    } else again = true;
  } catch (error) {
    locked = error.status === 401;
    notice(error.message, true);
  }
  loading = false;
  const waiting = held;
  held = [];
  for (const [id, act] of waiting) if (!state || id > state.seq) act();
  if (back) listen();
  if (again) { again = false; load(); }
}

function listen() {
  clearTimeout(retry);
  if (stream) stream.close();
  const mine = stream = new EventSource(`/api/gm/events?secrets=${secrets ? 1 : 0}`
    + (state ? `&campaign=${state.campaign}` : ""));
  const on = (kind, act) => mine.addEventListener(kind, (event) => {
    if (mine !== stream) return;
    let data = {};
    try { data = JSON.parse(event.data) || {}; } catch { /* an empty event */ }
    const id = Number(event.lastEventId), now = () => { if (mine === stream) act(data); };
    if (loading) held.push([id, now]);
    else if (!state || id > state.seq) now();
  });
  mine.onopen = load;
  mine.onerror = async () => {
    if (mine !== stream) return;
    if (!locked) notice("The connection is lost. Trying again…", true);
    if (mine.readyState !== EventSource.CLOSED) return;
    await load();
    if (mine === stream && !locked) retry = setTimeout(listen, 5000);
  };
  on("status", ({ status, acting }) => {
    if (!state) return;
    state.status = status;
    state.acting = acting || "";
    if (!PLAYING.includes(status)) paused = status === "paused";
    if (status === "thinking" && state.secret) state.secret.trouble = "";
    drawStatus();
    drawControls();
    drawFight();
    drawTools();
  });
  on("action", ({ who, text }) => { live = { who, text, dice: [], story: "" }; drawLive(); });
  on("dice", ({ lines }) => { ensureLive().dice = lines || []; drawLive(); });
  on("story", ({ text }) => { ensureLive().story += text; drawLive(); });
  on("withdrawn", () => { if (live) { live.story = ""; drawLive(); } });
  on("told", ({ text }) => { ensureLive().story = text; drawLive(); $("spoken").textContent = text; });
  on("corrected", ({ text, changed }) => {
    if (live) { live.story = text; drawLive(); }
    $("spoken").textContent = `A few words of the story were put right: ${(changed || []).join(" ")}`;
  });
  on("changed", load);
  on("picture", load);
  on("seat", load);
  if (!secrets) return;
  on("gm", (data) => {
    // The dice came just before, as the lines that everybody sees.
    if (state && state.secret) {
      state.secret.verdict = { ...data, dice: ensureLive().dice };
      drawReferee();
    }
  });
  on("trouble", ({ text }) => {
    if (state && state.secret) { state.secret.trouble = text; drawReferee(); }
  });
}

const ensureLive = () => live || (live = { who: "", text: "", dice: [], story: "" });

// --- building blocks ------------------------------------------------------------------

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "onclick") node.addEventListener("click", value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) if (child) node.append(child);
  return node;
}

/* A button in a list that is drawn again and again. ``about`` tells screen readers which
   of many it is, and lets the focus stay where it was. */
const button = (label, onclick, about = "", props = {}) => el("button", {
  type: "button", onclick, "data-key": `${label}|${about}`,
  "aria-label": about ? `${label}: ${about}` : undefined, ...props }, label);

const quiet = (text) => text && el("p", { class: "quiet" }, text);
const words = (text) => text && el("p", { class: "text" }, text);
const group = (title, ...children) =>
  el("div", { class: "group" }, title && el("h3", {}, title), children);
const card = (title, side, secret, ...children) =>
  el("article", { class: secret ? "card secret" : "card" },
    el("div", { class: "head" }, el("h3", {}, title), side && el("span", {}, side)), children);
const row = (...children) => el("div", { class: "row" }, children);

function put(id, ...children) {
  const box = $(id), focus = document.activeElement;
  const key = box.contains(focus) && focus.dataset.key;
  box.replaceChildren(...children.flat(Infinity).filter(Boolean));
  if (key) refocus(key, box);
}

/* The same button, or another one about the same thing, or the heading. */
function refocus(key, box = document.querySelector("main")) {
  const about = key.slice(key.indexOf("|"));
  const buttons = [...box.querySelectorAll("[data-key]")].filter((b) => !b.disabled && b.offsetParent);
  const next = buttons.find((b) => b.dataset.key === key)
    || (about.length > 1 && buttons.find((b) => b.dataset.key.endsWith(about)))
    || $(`${view}-title`);
  next.focus({ preventScroll: next.dataset.key === key });
}

// --- the dialog --------------------------------------------------------------------------

let closing = null;

function field(spec, at) {
  const id = `field-${at}`;
  if (spec.type === "check") {
    const box = el("input", { type: "checkbox", id });
    box.checked = Boolean(spec.value);
    return [el("label", { class: "tick" }, box, el("span", {}, spec.label)), () => box.checked];
  }
  if (spec.type === "checks") {
    const boxes = spec.options.map(([value, label]) => {
      const box = el("input", { type: "checkbox" });
      box.checked = spec.value.includes(value);
      return [value, box, el("label", { class: "tick" }, box, el("span", {}, label))];
    });
    return [el("fieldset", {}, el("legend", {}, spec.label), boxes.map((entry) => entry[2])),
      () => boxes.filter((entry) => entry[1].checked).map((entry) => entry[0])];
  }
  let input;
  if (spec.type === "select") {
    input = el("select", { id }, spec.options.map(([value, label]) => el("option", { value }, label)));
  } else if (spec.type === "area") {
    input = el("textarea", { id, maxlength: spec.most || 8000 });
  } else {
    input = el("input", { id, type: spec.type || "text", maxlength: spec.most || 80,
      min: spec.min, max: spec.max, autocomplete: "off", readonly: spec.readonly, list: spec.suggest && `${id}-list` });
  }
  if (spec.value !== undefined && spec.value !== null) input.value = spec.value;
  if (spec.help) input.setAttribute("aria-describedby", `${id}-help`);
  const wrap = el("div", { class: spec.type === "number" ? "field small" : "field" },
    el("label", { for: id }, spec.label), input,
    spec.suggest && el("datalist", { id: `${id}-list` },
      spec.suggest.map((value) => el("option", { value }))),
    spec.help && el("span", { class: "quiet", id: `${id}-help` }, spec.help));
  return [wrap, () => {
    if (spec.type !== "number") return input.value;
    if (input.value.trim() === "" && spec.optional) return undefined;
    const number = Number(input.value);
    if (input.value.trim() === "" || !Number.isInteger(number)) {
      input.focus();
      throw new Error(`${spec.label}: please give a whole number.`);
    }
    return number;
  }];
}

/* Asks, sends and closes. Resolves with the server's answer, or null when cancelled.
   ``send`` is an address; ``shape`` turns the fields into the body. Errors stay inside.
   With ``stay`` the button does that, shows its answer and leaves the dialog open.
   With ``only`` a field that was not touched is not sent, so it stays as it is. */
function form({ title, text = "", fields = [], button: label = "Save", danger = false, send,
                shape = (values) => values, stay, only = false, cancel = "Cancel" }) {
  if (closing) closing(null);
  const readers = fields.map((spec, at) => [spec.name, ...field(spec, at)]);
  $("dialog-title").textContent = title;
  $("dialog-text").textContent = text;
  $("dialog-error").textContent = "";
  $("dialog-error").className = stay ? "good" : "bad";
  $("fields").replaceChildren(...readers.map((entry) => entry[1]));
  $("submit").textContent = label;
  $("submit").className = danger ? "danger" : "main";
  $("submit").disabled = false;
  $("cancel").textContent = cancel;
  const before = Object.fromEntries(readers.map(([name, , read]) => {
    try { return [name, JSON.stringify(read())]; } catch { return [name, null]; }
  }));
  const opener = document.activeElement.dataset.key;
  return new Promise((resolve) => {
    const finish = closing = (answer) => {
      if (closing !== finish) return;
      closing = null;
      $("dialog").close();
      // What was written here may be a secret.
      for (const id of ["fields", "dialog-title", "dialog-text", "dialog-error"]) {
        $(id).replaceChildren();
      }
      if (opener && (document.activeElement === document.body
        || !document.activeElement.isConnected)) refocus(opener);
      resolve(answer);
    };
    $("form").onsubmit = async (event) => {
      event.preventDefault();
      if ($("submit").disabled) return;
      if (stay) { $("dialog-error").textContent = stay(); return; }
      try {
        const values = {};
        for (const [name, , read] of readers) {
          const untouched = () => {
            try { return JSON.stringify(read()) === before[name]; } catch { return before[name] === null; }
          };
          if (!only || !untouched()) values[name] = read();
        }
        const body = shape(values);
        $("dialog-error").textContent = "";
        if (!send) { finish(body); return; }
        if (waits) throw new Error(STILL_WAITING);
        notice("");
        $("submit").disabled = true;
        const slow = setTimeout(() => {
          if (closing !== finish) return;
          $("submit").textContent = "Waits for the table…";
          $("cancel").textContent = "Close, it still happens";
        }, SLOW);
        waits = true;
        let answer;
        try { answer = await post(send, body); } finally { waits = false; clearTimeout(slow); }
        finish(answer);
        load();
      } catch (error) {
        if (closing !== finish) { notice(error.message); return; }
        $("dialog-error").textContent = error.message;
        $("submit").disabled = false;
        $("submit").textContent = label;
        $("cancel").textContent = cancel;
      }
    };
    $("dialog").showModal();
    if (danger) $("cancel").focus();
  });
}

const sure = (title, text, label, send, body) =>
  form({ title, text, button: label, danger: true, send, shape: () => body });

/* A button without a dialog. */
async function run(work) {
  notice("");
  try {
    await work();
    load();
  } catch (error) {
    notice(error.message);
  }
}

/* One change at a time: each keeps a connection open until the turn is over. */
const change = (path, body) => run(async () => {
  if (waits) throw new Error(STILL_WAITING);
  waits = true;
  const slow = setTimeout(() =>
    notice("This happens as soon as the table is free.", true), SLOW);
  try { await post(path, body); } finally { waits = false; clearTimeout(slow); }
});

// --- running the table ---------------------------------------------------------------------

async function takeBack(title, text, label, send) {
  if (!await form({ title, text, button: label, danger: true })) return;
  notice("");
  try {
    await post(send, { lose_edits: false });
  } catch (error) {
    if (!error.changed) { notice(error.message); return; }
    const what = [...new Set(error.changed.map((name) => EDITED[name] || "other details"))];
    await sure("Your changes would be lost", "You changed something after this turn: "
      + `${what.join(", ") || "it is not known what"}. Going back also takes that back.`,
      "Lose my changes", send, { lose_edits: true });
  }
  load();
}

function drawStatus() {
  const online = seats.filter((seat) => seat.online).length;
  $("status").textContent = [
    state.status === "ready" ? STATUS.ready
      : (STATUS[state.status] || state.status) + (state.acting ? ` for ${state.acting}` : "")
        + (state.status === "waiting" ? ". The dice are kept." : ""),
    paused && state.status !== "paused" && "pauses after this turn",
    seats.length && `${online} of ${seats.length} players here`,
  ].filter(Boolean).join(" · ");
}

function drawControls() {
  const { status } = state, playing = PLAYING.includes(status);
  const stuck = Boolean(state.pending) && !playing;
  put("controls",
    button(paused ? "Go on" : "Pause", () => run(async () => {
      const wanted = !paused;
      await post("pause", { paused: wanted });
      paused = wanted;
    })),
    stuck && button("Tell the story now", () => run(() => post("finish")), "", { class: "main" }),
    stuck && state.pending.arrival
      && button("Say it in one sentence", () => run(() => post("joining/plain"))),
    stuck && button("Drop the turn", () => sure("Drop this turn?",
      state.pending.arrival ? "Whoever was coming in waits for you among the players again."
        : `“${state.pending.action}” is forgotten together with its dice.`,
      "Drop the turn", "drop", {})),
    !stuck && button("Undo", () => takeBack("Undo the last turn?",
      "The campaign goes back to before it. The turn, its dice and its story are gone.",
      "Undo the turn", "undo"), "", { disabled: playing || !state.can_undo }),
    !stuck && button("Retell", () => takeBack("Tell the last story again?",
      "The dice stay. The story is replaced by a new one.", "Tell it again", "retell"),
      "", { disabled: playing || !state.can_undo }),
  );
}

/* Whose turn it is in a fight, and the two ways to help it along. */
function drawFight() {
  const { fight, status, pending } = state;
  const busy = { disabled: PLAYING.includes(status) || Boolean(pending) };
  const next = () => state.fight && state.fight.order.find((person) => person.now);
  const now = next(), who = now ? now.name : "everybody";
  const companion = now && state.party.some((person) => person.id === now.id && person.companion);
  const skip = companion ? "Let the AI play this turn" : "Skip";
  put("fight", fight && group(`Fight, round ${fight.round}`,
    el("ol", { class: "order" }, fight.order.map((person) =>
      el("li", { "aria-current": person.now ? "true" : undefined }, person.name))),
    row(
      button(skip, () => form({
        title: companion ? `Let the AI play this turn of ${who}?` : `Skip ${who}?`,
        button: skip, danger: true, send: "fight/skip",
        text: companion ? "For a player who is away. They keep their companion and play the next turn."
          : now ? `${who} does nothing this round, and the fight goes on. For a player who is away.`
          : "Nobody of the party can act now. The fight goes on without them.",
        shape: () => {
          // They may have acted while this was open.
          if (!state.fight || (next() || {}).id !== (now || {}).id) {
            throw new Error("Somebody else's turn has come. Close this and look again.");
          }
          return {};
        },
      }), who, busy),
      button("End fight", () => sure("End the fight?",
        "The turn order is gone and nobody strikes any more. Wounds stay. For when they flee, "
        + "give up or talk.", "End the fight", "fight/end", {}), "", busy))));
}

// --- the story ---------------------------------------------------------------------------------

const line = ({ id, kind, who, text, picture }) => [
  el("p", { class: kind, "data-line": id }, kind === "action" && el("b", {}, `${who}: `), text),
  picture && pictures && pictures.inStory(picture)];

/* The line at the top stays where it is, also when a picture appears above it. */
function keepingPlace(box, draw) {
  const edge = box.getBoundingClientRect().top;
  const top = (node) => node.getBoundingClientRect().top;
  const read = [...box.querySelectorAll("[data-line]")]
    .find((node) => node.getBoundingClientRect().bottom > edge);
  const was = read && top(read);
  draw();
  const same = read && box.querySelector(`[data-line="${read.dataset.line}"]`);
  if (same) box.scrollTop += top(same) - was;
}

function drawStory() {
  const box = $("log"), low = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  keepingPlace(box, () =>
    put("log", state.log.length ? state.log.map(line) : quiet("Nothing has happened yet.")));
  if (low) box.scrollTop = box.scrollHeight;
  drawTools();
}

/* Nobody plays yet and nothing was told: a new owner needs a campaign first. */
const isEmpty = () => !state.log.length && !state.party.length;

function drawTools() {
  const { turn, status } = state;
  put("story-tools",
    isEmpty() && [
      el("p", {}, "Begin with a campaign: let one be made from a few words of yours, "
        + "or take the small starter adventure."),
      button("Choose a campaign", () => { show("campaign"); $("campaign-title").focus(); }, "",
        { class: "main" })],
    turn && button("Edit the last story", () => form({
      title: "Edit the last story", text: "Everybody sees the new text.", send: "story",
      fields: [{ name: "text", label: "Story", type: "area", value: turn.story }],
      shape: ({ text }) => ({ turn: turn.id, text }),
    }), "", { disabled: Boolean(state.pending) || PLAYING.includes(status) }),
    seats.some((seat) => !seat.waiting) && button("Whisper", () => whisper()),
    turn && turn.model && quiet(`Told by ${turn.model}${turn.machine ? ` on ${turn.machine}` : ""}`));
}

function drawLive() {
  put("live", live && [
    live.text && line({ kind: "action", who: live.who, text: live.text }),
    live.dice.map((text) => line({ kind: "dice", text })),
    live.story && line({ kind: "story", text: live.story }),
  ]);
}

async function whisper(seat) {
  let name;
  const sent = await form({
    title: "Whisper to a player", text: "Only this player reads it. The storyteller never does.",
    button: "Whisper", send: "whisper",
    fields: [
      { name: "seat", label: "Player", type: "select", value: seat,
        options: seats.filter((one) => !one.waiting).map(({ id, name }) => [id, name]) },
      { name: "text", label: "Text", type: "area", most: 2000 }],
    shape: ({ seat: to, text }) => {
      name = seats.find(({ id }) => id === Number(to))?.name;
      return { seat: Number(to), text };
    },
  });
  if (sent) goodNews(`${name} has your message.`);
}

// --- people ----------------------------------------------------------------------------------------

const hurt = (person) => form({
  title: `Hit points of ${person.name}`, send: "hp", button: "Change",
  text: person.hp === undefined ? "" : `Now ${person.hp ?? "?"} of ${person.hp_max ?? "?"}.`,
  fields: [
    { name: "how", label: "What happens", type: "select",
      options: [["-", "Loses"], ["+", "Gets back"], ["=", "Is set to"]] },
    { name: "amount", label: "Hit points", type: "number", min: 0, max: 9999 }],
  shape: ({ how, amount }) => (how === "=" ? { character: person.id, hp: amount }
    : { character: person.id, change: how === "-" ? -amount : amount }),
});

/* Some conditions come from spells alone. The card shows them, but they are not set here. */
const afflict = (person, all, now = all.filter((name) => state.conditions.includes(name))) => form({
  title: `Conditions of ${person.name}`, send: "conditions", button: "Change",
  text: "What you set here lasts until you, a spell or the rules end it.",
  fields: [{ name: "names", label: "Conditions", type: "checks", value: now,
    options: state.conditions.map((name) => [name, name]) }],
  shape: ({ names }) => ({ character: person.id,
    on: names.filter((name) => !now.includes(name)),
    off: now.filter((name) => !names.includes(name)) }),
});

const known = (kind, ref, name, text) => form({
  title: `What the players know: ${name}`, send: "public",
  text: "Players and the storyteller read this. Leave it empty to say nothing.",
  fields: [{ name: "text", label: "Public text", type: "area", value: text }],
  shape: (values) => ({ kind, text: values.text,
    ...(kind === "place" ? { here: ref } : { ref }) }),
});

const place = (person, where) => change("scene", { character: person.id, where });

const removePerson = (person) => sure(`Remove ${person.name}?`,
  "The sheet and everything they carry are deleted. Undoing a turn may not bring them back.",
  "Remove", "people/remove", { id: person.id });

const recruit = (person) => change("companions/add", { character: person.id });
const dismiss = (person) => sure(`${person.name} leaves the party?`,
  "They stay behind where the party is now. A player who plays them loses them.",
  "Leave the party", "companions/remove", { character: person.id });

/* The player of somebody of the party, or who else speaks for them. */
function playedBy(person) {
  const seat = seats.find(({ characters }) => (characters || []).includes(person.id));
  const who = seat ? `played by ${seat.name}` : person.companion ? "played by the AI" : "nobody plays them yet";
  return person.companion ? `Companion, ${who}` : who[0].toUpperCase() + who.slice(1);
}

const ABILITIES = [["str", "Strength"], ["dex", "Dexterity"], ["con", "Constitution"],
  ["int", "Intelligence"], ["wis", "Wisdom"], ["cha", "Charisma"]];
const abilityFields = (scores) => ABILITIES.map(([name, label]) =>
  ({ name, label, type: "number", min: 1, max: 30, value: scores[name],
    optional: !Number.isInteger(scores[name]) }));
const abilities = (values) => Object.fromEntries(ABILITIES.map(([name]) => [name, values[name]]));

/* Every place the page knows by name. Without secrets that is only what the players know. */
function placeNames() {
  const { places = [], people = [] } = state.secret || {};
  return [...new Set([state.location, ...state.exits, ...places.map(({ name }) => name),
    ...people.map(({ place: at }) => at)])].filter(Boolean).sort();
}

const waiting = (person) => [
  { name: "place", label: "Waits at", value: person && person.place, suggest: placeNames(),
    help: "The party meets them when it gets there." },
  { name: "lurks", label: "Out of sight there", type: "check", value: person && person.lurks }];

const SPELLS_HELP = "The names of what they can cast, besides a spellbook in the campaign.";

function editPerson(person) {
  form({
    title: `Edit ${person.name}`, send: "people/edit", only: true,
    fields: [
      { name: "name", label: "Name", value: person.sheet_name },
      !person.party && { name: "role", label: "Role", value: person.role,
        help: "“Enemy” strikes back. The players never see it." },
      { name: "text", label: "What the players know", type: "area", value: person.text },
      { name: "notes", label: "Secret notes for the referee", type: "area", value: person.notes },
      { name: "spells", label: "Spells", type: "area", value: person.spells, help: SPELLS_HELP },
      { name: "ac", label: "Armor class", type: "number", min: 1, max: 40, value: person.ac },
      { name: "hp_max", label: "Most hit points", type: "number", min: 1, max: 9999,
        value: person.hp_max, optional: person.hp_max === null },
      ...(person.where === "away" ? waiting(person) : []),
      ...abilityFields(person.abilities),
    ].filter(Boolean),
    shape: (values) => ({ id: person.id, name: values.name, role: values.role, text: values.text,
      notes: values.notes, spells: values.spells, ac: values.ac, hp_max: values.hp_max,
      place: values.place, lurks: values.lurks,
      abilities: abilities(values) }),
  });
}

function personCard(person, full) {
  // ``full`` is the same person with secrets, when those are shown.
  const all = full || person, name = person.name;
  const numbers = all.hp !== undefined && [
    all.hp !== null && `HP ${all.hp}/${all.hp_max ?? "?"}`, `AC ${all.ac}`].filter(Boolean).join(" · ");
  const what = [all.race, all.class, all.level && `level ${all.level}`].filter(Boolean).join(" ");
  const where = full && !full.party ? full.where : "visible";
  const conditions = full ? full.conditions
    : state.conditions.filter((name) => (person.effects || []).includes(name));
  return card(name, [person.condition, ...(person.effects || conditions), numbers].filter(Boolean).join(" · "),
    where !== "visible",
    quiet([what, full && full.role, full && full.where === "away" && full.place
      && `waits at ${full.place}${full.lurks ? ", out of sight" : ""}`]
      .filter(Boolean).join(" · ")),
    isParty(person) && quiet(playedBy(person)),
    all.text ? words(all.text) : quiet("No public text yet, so the storyteller cannot say what they are or look like."),
    full && full.notes && words(`Secret: ${full.notes}`),
    full && full.skills.length > 0 && quiet(`Skills: ${full.skills.join(", ")}`),
    full && full.spells && quiet(`Spells: ${full.spells}`),
    full && full.items.some(isAttack) && quiet(`Attacks: ${full.items.filter(isAttack).join(", ")}`),
    full && !full.items.every(isAttack)
      && quiet(`Carries: ${full.items.filter((item) => !isAttack(item)).join(", ")}`),
    row(
      where !== "away" && button("Hit points", () => hurt(all), name),
      where !== "away" && state.conditions.length > 0
        && button("Conditions", () => afflict(all, conditions), name),
      !full && button("Public text", () => known("character", person.id, name, person.text), name),
      full && button("Edit", () => editPerson(full), name),
      !isParty(person) && where !== "visible" && button("Show", () => place(person, "visible"), name),
      !isParty(person) && where !== "hidden" && button("Hide", () => place(person, "hidden"), name),
      !isParty(person) && where !== "away" && button("Send away", () => place(person, "away"), name),
      isParty(person) ? person.companion && button("Leaves the party", () => dismiss(person), name)
        : button("Joins the party", () => recruit(person), name),
      full && button("Remove", () => removePerson(person), name)));
}
const isParty = (person) => state.party.some(({ id }) => id === person.id);

function drawPeople() {
  const full = new Map(state.secret ? state.secret.people.map((p) => [p.id, p]) : []);
  const list = (people) => people.map((person) => personCard(person, full.get(person.id)));
  const at = (where) => [...full.values()].filter((p) => p.where === where);
  put("people-tools",
    button("New player character", newPlayer), button("New person or enemy", newPerson));
  put("people-list",
    group("The party", state.party.length ? list(state.party)
      : quiet(isEmpty() ? "Nobody yet."
        : "Nobody yet. Under Players you can make a link for everybody who may join.")),
    group(WHERE.visible, state.here.length ? list(state.here) : quiet("Nobody else.")),
    state.secret && group(WHERE.hidden, at("hidden").length ? list(at("hidden")) : quiet("Nobody.")),
    state.secret && group(WHERE.away, at("away").length ? list(at("away")) : quiet("Nobody.")));
}

async function choices() {
  options = options || await get("options");
  return options;
}

async function newPlayer() {
  let kit;
  try { kit = await choices(); } catch (error) { notice(error.message); return; }
  const first = {
    title: "New player character",
    text: "Everything else follows the class: abilities, hit points, armor, skills and weapons.",
    fields: [
      { name: "name", label: "Name" },
      { name: "class", label: "Class", type: "select", value: "Fighter",
        options: Object.keys(kit.classes).map((name) => [name, name]) },
      { name: "level", label: "Level", type: "select",
        options: [1, 2, 3, 4, 5].map((level) => [level, level]) },
      { name: "race", label: "People (elf, dwarf, human…)" },
      { name: "text", label: "Who they are", type: "area",
        help: "The other players and the storyteller read this, too." },
      { name: "own", label: "Set the numbers, skills and weapons myself", type: "check" }],
    button: "Next",
    shape: (values) => {
      if (!values.name.trim()) throw new Error("Give the character a name.");
      return { ...values, level: Number(values.level) };
    },
  };
  const { own, ...basics } = await form(first) || {};
  if (!basics.name) return;
  const defaults = kit.classes[basics.class], sheet = defaults.levels[basics.level - 1];
  const summary = ABILITIES.map(([key, label]) => `${label} ${sheet[key]}`).join(", ");
  await form({
    title: `${basics.name}, ${basics.class} ${basics.level}`,
    text: own ? "" : `${summary}. Hit points ${sheet.hp_max}, armor class ${sheet.ac}. `
      + `Skills: ${defaults.skills.join(", ")}. Weapons: ${defaults.weapons.join(", ")}.`
      + (sheet.spells ? ` Spells: ${sheet.spells}.` : ""),
    button: "Create", send: "players",
    fields: own ? [
      ...abilityFields(sheet),
      { name: "hp", label: "Hit points", type: "number", min: 1, max: 9999, value: sheet.hp_max },
      { name: "ac", label: "Armor class", type: "number", min: 1, max: 40, value: sheet.ac },
      { name: "skills", label: "Skills", type: "checks", value: defaults.skills,
        options: kit.skills.map((name) => [name, name]) },
      { name: "weapons", label: "Weapons", type: "checks", value: defaults.weapons,
        options: kit.weapons.map((name) => [name, name]) },
      { name: "spells", label: "Spells", type: "area", value: sheet.spells, help: SPELLS_HELP }] : [],
    shape: (values) => (own ? { ...basics, abilities: abilities(values), hp: values.hp,
      ac: values.ac, skills: values.skills, weapons: values.weapons, spells: values.spells } : basics),
  });
}

async function newPerson() {
  let kit;
  try { kit = await choices(); } catch (error) { notice(error.message); return; }
  form({
    title: "New person or enemy", send: "people", button: "Create",
    fields: [
      { name: "name", label: "Name", help: "Several with one name are numbered: Goblin, Goblin 2." },
      { name: "role", label: "Role", type: "select", options: [
        ["npc", "Somebody in the story"], ["enemy", "Enemy: strikes back"],
        ["companion", "Companion: travels with the party"]] },
      { name: "preset", label: "How strong", type: "select", options: kit.presets.map(
        ({ id, label, ac, hp }) => [id, `${label} (armor class ${ac}, ${hp} hit points)`]) },
      { name: "where", label: "Where", type: "select",
        options: ["hidden", "visible", "away"].map((key) => [key, WHERE[key]]) },
      ...waiting(null).map((spec) => ({ ...spec, label: `If somewhere else: ${spec.label.toLowerCase()}` })),
      { name: "count", label: "How many", type: "number", min: 1, max: 8, value: 1 },
      { name: "hp", label: "Other hit points", type: "number", min: 1, max: 9999, optional: true },
      { name: "ac", label: "Other armor class", type: "number", min: 1, max: 40, optional: true },
      { name: "text", label: "What the players know", type: "area" },
      { name: "notes", label: "Secret notes for the referee", type: "area" }],
  });
}

// --- seats --------------------------------------------------------------------------------------------

async function showLink(name, link) {
  if (!link) return;
  const address = new URL(link, location.href).href;
  const done = form({
    title: `Link for ${name}`, button: "Copy the link", cancel: "Close",
    text: "Send it to this player only. It works once and is not shown again.",
    fields: [{ name: "link", label: "Link", value: address, most: 2000, readonly: true }],
    stay: () => copy($("field-0")),
  });
  $("field-0").select();
  await done;
}

function copy(input) {
  // The clipboard interface needs https, which a table at home does not have.
  input.focus();
  input.select();
  let worked = false;
  try { worked = document.execCommand("copy"); } catch { /* then by hand */ }
  if (!worked && navigator.clipboard) navigator.clipboard.writeText(input.value).catch(() => {});
  return worked ? "Copied." : "Please copy the marked link by hand.";
}

const plays = (value) => ({ name: "characters", label: "Plays", type: "checks", value,
  options: state.party.map(({ id, name, companion }) => [id, companion ? `${name} (companion)` : name]) });

const recast = (seat) => form({
  title: `Characters of ${seat.name}`, send: "seats/characters",
  text: "The link stays the same, and the player's page follows at once.",
  fields: [plays(seat.characters || [])],
  shape: ({ characters }) => ({ seat: seat.id, characters }),
});

async function newLink(seat) {
  const answer = await sure(`New link for ${seat.name}?`,
    "The old link and the device that uses it stop working at once.",
    "Make a new link", "seats/link", { seat: seat.id });
  if (answer) showLink(seat.name, answer.link);
}

function drawSeats() {
  const names = new Map(state.party.map(({ id, name }) => [id, name]));
  put("seat-tools", joining && button("New player", joining.newPlayer, "", { class: "main" }));
  put("seat-list", seats.length ? group("Everybody with a link", seats.map((seat) => card(seat.name,
    seat.waiting ? "" : seat.online ? "here" : "not here", false,
    quiet(seat.waiting ? "Waits to come in" : `Plays ${(seat.characters || []).map((id) => names.get(id))
      .filter(Boolean).join(", ") || "nobody yet"}`),
    row(!seat.waiting && button("Whisper", () => whisper(seat.id), seat.name),
      button("Characters", () => recast(seat), seat.name),
      button("New link", () => newLink(seat), seat.name),
      button("Remove", () => sure(`Remove ${seat.name}?`,
        seat.waiting ? "Their device is cut off at once, and the character is gone."
          : "Their device is cut off at once. The character stays.",
        "Remove", "seats/remove", { seat: seat.id }), seat.name))))) : quiet("No players yet."));
}

// --- the campaign ----------------------------------------------------------------------------------------

const travel = () => form({
  title: "Move the party", send: "location", button: "Move",
  fields: [
    { name: "place", label: "Where to", value: state.location, suggest: placeNames(),
      help: state.exits.length ? `Known ways: ${state.exits.join(", ")}` : undefined },
    { name: "together", label: "Everybody who is here comes along", type: "check" }],
});

const editPlace = (old) => form({
  title: old ? `Edit ${old.name}` : "New place", send: "place", only: Boolean(old && old.id),
  fields: [
    !old && { name: "name", label: "Name" },
    { name: "text", label: "What the players know", type: "area",
      value: old && state.place_recorded ? state.place_text : "" },
    { name: "description", label: "Secret notes for the referee", type: "area",
      value: old ? old.description : "" },
    !old && { name: "exit", label: "There is a way there from here", type: "check", value: true },
  ].filter(Boolean),
  // Where the party is may be only a name so far. Then this records it.
  shape: (values) => ({ ...values, ...(old ? { id: old.id, name: old.name } : {}) }),
});

const editFact = (fact) => form({
  title: fact ? "Edit the secret" : "New secret", send: "facts",
  text: "One thing the players can find out. The referee decides when, by what they do.",
  fields: [
    { name: "text", label: "Secret", type: "area", most: 500, value: fact && fact.text },
    { name: "needs_roll", label: "Only with a successful roll", type: "check",
      value: fact && fact.needs_roll },
    fact && { name: "revealed", label: "The players know it", type: "check", value: fact.revealed },
  ].filter(Boolean),
  shape: (values) => ({ ...values, id: fact ? fact.id : undefined }),
});

const editNote = (note) => form({
  title: note ? "Edit the note" : "New note", send: "notes", only: Boolean(note),
  fields: [
    { name: "title", label: "Title", value: note && note.title,
      help: "The players see it once there is a public text." },
    { name: "text", label: "Public text, as a handout", type: "area", value: note && note.text },
    { name: "content", label: "Secret text", type: "area", value: note && note.content }],
  shape: (values) => ({ ...values, id: note ? note.id : undefined }),
});

const editQuest = (quest) => form({
  title: quest ? "Edit the quest" : "New quest", send: "quests", only: Boolean(quest),
  fields: [
    { name: "name", label: "Name", value: quest && quest.name,
      help: "The players see it once there is a public text." },
    { name: "text", label: "What the players know", type: "area", value: quest && quest.text },
    { name: "description", label: "Secret notes", type: "area", value: quest && quest.description },
    { name: "status", label: "Status", value: quest ? quest.status : "active" }],
  shape: (values) => ({ ...values, id: quest ? quest.id : undefined }),
});

const editWorld = (world) => form({
  title: "The world", send: "world", only: true,
  fields: [
    { name: "text", label: "What the players know", type: "area", value: world.text,
      help: "Also sets the storyteller's tone." },
    { name: "prompt", label: "Secret notes for the referee", type: "area", value: world.prompt }],
});

const remove = (what, name, send, id, more = {}) => sure(`Remove this ${what}?`, name, "Remove", send, { id, ...more });

function drawCampaign() {
  const secret = state.secret;
  const plain = (title, entries) => entries.length > 0 && group(title,
    entries.map(({ name, title: heading, text }) => card(name || heading, "", false, words(text))));
  put("campaign-list",
    group("Where the party is", card(state.location || "Nowhere yet", "", false,
      words(state.place_text) || quiet("The players know nothing about this place."),
      secret && secret.place && secret.place.description
        && words(`Secret: ${secret.place.description}`),
      quiet(state.exits.length ? `Ways out: ${state.exits.join(", ")}` : ""),
      row(button("Move the party", travel),
        secret ? button("Edit",
          () => editPlace(secret.place || { name: state.location, description: "" }), "this place")
          : button("Public text", () => known("place", state.location, state.location, state.place_recorded ? state.place_text : ""), "place"),
        button("New place", () => editPlace(null))))),
    group("The world", card("World", "", false,
      words(state.world_text) || quiet("No public text yet. It also sets the storyteller's tone."),
      secret && secret.world.prompt && words(`Secret: ${secret.world.prompt}`),
      row(secret ? button("Edit", () => editWorld(secret.world), "world")
        : button("Public text", () => known("world", "prompt", "the world", state.world_text), "world")))),
    secret ? [
      group("Secrets the players can find out",
        row(button("New secret", () => editFact(null))),
        secret.facts.map((fact) => card(fact.text, fact.revealed ? "known"
          : fact.needs_roll ? "needs a roll" : "open", !fact.revealed,
          row(button("Edit", () => editFact(fact), fact.text),
            button("Remove", () => remove("secret", fact.text, "facts/remove", fact.id), fact.text))))),
      group("Quests",
        row(button("New quest", () => editQuest(null))),
        secret.quests.map((quest) => card(quest.name, quest.status, !quest.text, words(quest.text),
          quest.description && words(`Secret: ${quest.description}`),
          row(button("Edit", () => editQuest(quest), quest.name),
            button("Remove", () => remove("quest", quest.name, "quests/remove", quest.id), quest.name))))),
      group("Notes and handouts",
        row(button("New note", () => editNote(null))),
        secret.notes.map((note) => card(note.title || "Untitled", note.text ? "handout" : "", !note.text,
          words(note.text), note.content && words(`Secret: ${note.content}`),
          row(button("Edit", () => editNote(note), note.title),
            button("Remove", () => remove("note", note.title, "notes/remove", note.id), note.title))))),
    ] : [
      state.known.length > 0 && group("What the players found out", state.known.map(words)),
      plain("Quests", state.quests), plain("Handouts", state.handouts),
      quiet("Secrets, quests and notes can be prepared after “Show secrets”."),
    ]);
}

// --- things ----------------------------------------------------------------------------------------------

const editThing = (list, thing, at) => form({
  title: thing ? "Change the thing" : "New thing", send: "things",
  fields: [
    { name: "name", label: "Name", value: thing && thing.name },
    { name: "text", label: "What everybody sees of it", type: "area", most: 300, value: thing && thing.text },
    { name: "at", label: "Who has it, or where it is", type: "select", value: at,
      options: list.holders.map((holder) => [holder.at, holder.name]) },
    { name: "count", label: "How many", type: "number", min: 1, max: 9999, value: thing ? thing.count : 1 },
    { name: "sort", label: "Sort", type: "select", value: thing ? thing.sort : "plain",
      options: list.sorts.map((sort) => [sort, sort]) },
    { name: "owner", label: "Whose it is", type: "select", value: thing && thing.owner_id ? String(thing.owner_id) : "",
      options: [["", "nobody's, or whoever has it"], ...state.secret.people.map(({ id, name }) => [String(id), name])] },
    { name: "state", label: "Its state, such as broken", value: thing && thing.state },
    { name: "hidden", label: "Hidden: the players do not see it", type: "check", value: thing && thing.hidden },
    { name: "spot", label: "Where exactly it is hidden", most: 200, value: thing && thing.spot }],
  shape: ({ owner, ...values }) => ({ ...values, owner: owner ? Number(owner) : undefined,
    ...(thing ? { id: thing.id, was: thing.was } : {}) }),
});

const editDoor = (list, holder, door) => form({
  title: door ? "Change the door" : "New door", send: "doors",
  fields: [
    { name: "name", label: "Name", value: door && door.name },
    !door && { name: "to", label: "The way it is on leads to" },
    { name: "state", label: "State", type: "select", value: door ? door.state : "closed",
      options: list.door_states.map((one) => [one, one]) }].filter(Boolean),
  shape: (values) => ({ ...values, at: holder.at, id: door ? door.id : undefined }),
});

function thingCard(list, thing, at, where = "") {
  const side = [thing.new && "new", thing.sort !== "plain" && thing.sort, thing.hidden && "hidden", thing.state];
  return card(thing.count > 1 ? `${thing.name} (${thing.count})` : thing.name, side.filter(Boolean).join(", "), thing.hidden,
    words(thing.text), thing.spot && words(`Hidden: ${thing.spot}`),
    quiet([where, thing.owner && `Belongs to ${thing.owner}`].filter(Boolean).join(". ")),
    !thing.box && row(button("Change", () => editThing(list, thing, at), thing.name),
      button("Remove", () => remove("thing", thing.name, "things/remove", thing.id, { was: thing.was }), thing.name)));
}

function drawThings() {
  const list = state && state.secret && state.secret.things;
  if (!list) { put("things-list"); return; }
  const fresh = list.holders.flatMap((holder) => holder.things.filter((thing) => thing.new)
    .map((thing) => thingCard(list, thing, holder.at, holder.name)));
  put("things-list",
    list.maybe.length > 0 && group("Is this real?",
      quiet("Earlier stories spoke of these things, and they are on nobody's list."),
      list.maybe.map(({ name, who }) => card(name, `with ${who}`, false, row(
        button("It is real", () => change("things/maybe", { name, real: true }), name),
        button("It is not", () => change("things/maybe", { name, real: false }), name))))),
    list.twice.length > 0 && group("Two people had these",
      quiet("A thing is in one place only, so it stayed with one of them. Move it if that is wrong."),
      words(list.twice.join(", "))),
    fresh.length > 0 && group("New", fresh),
    (fresh.length > 0 || list.twice.length > 0) && row(button("I have seen these", () => change("things/seen"))),
    list.holders.map((holder) => group(holder.name,
      holder.at.startsWith("in:") && quiet("Players do not see what is in here until somebody has it."),
      row(button("New thing", () => editThing(list, null, holder.at), holder.name),
        holder.at.startsWith("place:") && button("New door", () => editDoor(list, holder, null), holder.name)),
      holder.things.filter((thing) => !thing.new).map((thing) => thingCard(list, thing, holder.at)),
      holder.doors.map((door) => card(door.name, door.state, false, quiet(`To ${door.to}`),
        row(button("Change", () => editDoor(list, holder, door), `${door.name} at ${holder.name}`),
          button("Remove", () => remove("door", door.name, "doors/remove", door.id), `${door.name} at ${holder.name}`)))))));
}

// --- the referee -----------------------------------------------------------------------------------------

/* Who joined or left, and why not: the players only hear that they did not. */
function partyChange(wish, settled) {
  if (!wish) return null;
  const asked = wish.change === "joins" ? "join the party" : "leave the party";
  const done = settled && settled.change === wish.change;
  return words(done ? `${settled.person} ${wish.change} the party.`
    : `${wish.person} does not ${asked}. ${wish.why_not || "The dice or the turn were against it."}`);
}

/* What people of the story mean to do. Thought up between the turns, and never a fact. */
const plansCard = ({ turn, people, soon, wrong }) => card("Secret plans", `after turn ${turn}`, true,
  people.map(({ name, wants, next, shows }) => words(`${name} wants: ${wants} Next: ${next}`
    + (shows ? ` To be seen: ${shows}` : ""))),
  soon && words(`Soon: ${soon.what}` + (soon.shows ? ` To be seen: ${soon.shows}` : "")),
  wrong.map(({ text, sentence, truth }) => words(`Out of date in ${text}: “${sentence}” Now: ${truth}`)),
  row(button("Clear the plans", () => change("plans/clear"))));

function drawReferee() {
  const secret = state && state.secret, last = secret && secret.verdict;
  if (!secret) { put("referee-list"); return; }
  const parts = [];
  if (secret.trouble) parts.push(card("No model answered", "", true, words(secret.trouble)));
  if (last) {
    const { verdict, outcome } = last;
    const facts = new Map(secret.facts.map((fact) => [`F${fact.id}`, fact.text]));
    const texts = (ids) => ids.map((id) => facts.get(id) || id).join("; ");
    const open = verdict.reveals.map(({ fact }) => fact).filter((id) => !outcome.facts.includes(id));
    parts.push(card("The last verdict", `turn ${last.turn}`, true,
      last.action && words(`Action: ${last.action}`),
      partyChange(verdict.party_change, outcome.party_change),
      outcome.does != null && words(`What counts of it: ${outcome.does || "only the dice"}`),
      verdict.ruling && words(`Ruling: ${verdict.ruling}`),
      outcome.rolls.map((roll, at) => el("p", { class: "dice" }, (last.dice[at] || "")
        + (Number.isInteger(roll.target_number) ? ` (needed ${roll.target_number})` : "")
        + (roll.reaction ? " (strikes back)" : ""))),
      outcome.facts.length > 0 && words(`Found out: ${texts(outcome.facts)}`),
      open.length > 0 && words(`Missed: ${texts(open)}`),
      outcome.appears.length > 0 && words(`Comes into view: ${outcome.appears.join(", ")}`),
      outcome.move_to && words(`Goes to: ${outcome.move_to}`),
      verdict.move && verdict.move.wanted && verdict.move.wanted !== outcome.move_to
        && words(`The referee wanted: ${verdict.move.wanted}`)));
  } else parts.push(quiet("No turn yet."));
  if (secret.plans) parts.push(plansCard(secret.plans));
  if (secret.recap) parts.push(card("Recap for the models", "", false, words(secret.recap)));
  if (secret.whispers.length) {
    const names = new Map(seats.map(({ id, name }) => [id, name]));
    parts.push(group("Whispers", secret.whispers.map(({ seat, text }) =>
      card(`To ${names.get(seat) || "somebody who left"}`, "", true, words(text)))));
  }
  put("referee-list", parts);
}

// --- the whole page ----------------------------------------------------------------------------------------

function draw() {
  drawStatus();
  drawControls();
  drawFight();
  drawStory();
  drawLive();
  drawPeople();
  drawSeats();
  drawCampaign();
  drawThings();
  drawReferee();
}

function show(name) {
  view = name;
  document.querySelector("main").dataset.view = name;
  for (const tab of document.querySelectorAll("nav button")) {
    const now = tab.dataset.view === name;
    if (now) tab.setAttribute("aria-current", "true"); else tab.removeAttribute("aria-current");
  }
  if (name === "story") $("log").scrollTop = $("log").scrollHeight;
}

function setSecrets(on) {
  secrets = on;
  document.body.classList.toggle("secrets", on);
  $("secrets").textContent = on ? "Hide secrets" : "Show secrets";
  $("secrets").setAttribute("aria-pressed", String(on));
  for (const name of ["referee", "things"]) document.querySelector(`nav [data-view="${name}"]`).hidden = !on;
  if (!on) {
    if (["referee", "things"].includes(view)) show("people");
    if (state) { delete state.secret; draw(); }
  }
  listen();
  load();
  refreshPictures();
}

/* Pictures are a part of their own, which may be missing. */
const refreshPictures = () => pictures && pictures.refresh();
async function findPictures() {
  try {
    const { mountPictures } = await import("/static/pictures.js");
    document.head.append(el("link", { rel: "stylesheet", href: "/static/pictures.css" }));
    pictures = mountPictures($("pictures-list"), { secrets: () => secrets, campaign: () => state?.campaign });
    if (state) drawStory();
  } catch {
    return;
  }
  document.querySelector('nav [data-view="pictures"]').hidden = false;
  refreshPictures();
}

/* So is the list of campaigns, which shares this page's dialog. */
const refreshCampaigns = () => campaigns && campaigns.refresh();
async function findCampaigns() {
  try {
    const { mountCampaigns } = await import("/static/campaigns.js");
    campaigns = mountCampaigns({ el, button, card, group, row, quiet, words, form, sure, run,
      get, post, draw: (...parts) => put("campaigns", ...parts),
      say: (text) => { $("spoken").textContent = text; } });
  } catch {
    return;
  }
  if (state) refreshCampaigns();
}

async function findJoining() {
  const { mountJoining } = await import("/static/joining.js");
  document.head.append(el("link", { rel: "stylesheet", href: "/static/making.css" }));
  joining = mountJoining($("joining"), { get, post, load, notice, copy, sure });
  if (state) drawSeats();
  joining.refresh();
}

$("secrets").addEventListener("click", async () => {
  if (secrets) { setSecrets(false); return; }
  const yes = await form({
    title: "Show the secrets?", button: "Show secrets", danger: true, cancel: "Keep playing",
    text: "You will see hidden people, enemy numbers, notes and everything the players have not "
      + "found out yet. If you play a character yourself, this spoils the story for you.",
  });
  if (yes) setSecrets(true);
});
$("cancel").addEventListener("click", () => closing && closing(null));
$("dialog").addEventListener("cancel", (event) => { event.preventDefault(); if (closing) closing(null); });
for (const tab of document.querySelectorAll("nav button")) {
  tab.addEventListener("click", () => show(tab.dataset.view));
}
// Coming back with the browser's button must not bring secrets back.
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
window.addEventListener("pagehide", () => { if (stream) stream.close(); });
show(matchMedia("(min-width: 900px)").matches ? "people" : "story");
listen();
load();
findPictures();
findCampaigns();
findJoining().catch(() => notice("The part for new players could not be loaded. Reload this page."));
