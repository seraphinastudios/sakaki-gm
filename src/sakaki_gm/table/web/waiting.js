// The page of a player whose character is not in the story yet. It hears no events and
// shows nothing of the story: it only asks how things stand.

import { attempt, button, describe, el, kindOf, mountMaker } from "/static/making.js";

const LOOK_AGAIN = 3000;
const SAID = {
  sent: "Your character is with the Game Master now. This page goes on by itself.",
  approved: "You are in. The story brings you to the others at the next quiet moment.",
  arriving: "You are coming into the story right now…",
};
const $ = (id) => document.getElementById(id);

let campaign;
let maker = null;
const drawn = {};      // what each part shows, so that it is only drawn again after a change

async function call(path, data) {
  let answer;
  try {
    answer = await fetch(path, {
      cache: "no-store", redirect: "manual", signal: AbortSignal.timeout(20000),
      ...(data && { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...data, campaign }) }),
    });
  } catch {
    throw new Error("The table cannot be reached. Check your connection.");
  }
  if (answer.type === "opaqueredirect") {
    throw new Error("Your sign-in has run out. Reload this page to sign in again.");
  }
  const body = await answer.json().catch(() => ({}));
  if (body.waiting === false) {
    location.replace("/");
    return new Promise(() => {});  // nothing else happens on this page
  }
  if (answer.status === 409 && body.campaign && campaign && body.campaign !== campaign) location.reload();
  if (!answer.ok) {
    const error = new Error(body.error || "That did not work. Try again in a moment.");
    error.status = answer.status;
    throw error;
  }
  return body;
}
const api = {
  get: (path) => call(`/api/making/${path}`),
  post: (path, data) => call(`/api/making/${path}`, data),
};

/** Draws a part when its data changed. The focus goes to its heading when its place is gone. */
function part(name, data, heading, draw) {
  const now = JSON.stringify(data);
  if (drawn[name] === now) return;
  const first = drawn[name] === undefined;
  drawn[name] = now;
  const focus = document.activeElement;
  draw();
  if (!first && focus !== document.body && !focus.isConnected) $(heading).focus();
}

async function choose(path, data) {
  await api.post(path, data);
  await load();
  if (document.activeElement === document.body) $("heading").focus();  // the button is gone
}

function drawNow(state) {
  maker?.stop();
  maker = null;
  $("now").hidden = false;
  $("heading").textContent = state.state === "draft"
    ? `Who will you be, ${state.seat.name}?` : `You, ${state.seat.name}`;
  const box = el("div");
  $("character").replaceChildren(box);
  if (state.state === "draft") {
    maker = mountMaker(box, {
      api, level: state.level, ideas: state.ideas, start: state.character,
      done: (form) => choose("send", { form }),
    });
  } else if (state.character) {
    box.append(el("h3", {}, state.character.form.name), describe(state.character));
  } else box.append(el("p", {}, "You play somebody who travels with the party already."));
}

const said = (state) => (state.note && state.state === "draft"
  ? `Not yet: ${state.note}` : SAID[state.state] || (state.everybody
    ? "You come into the story as soon as your character is finished."
    : "Your Game Master looks at your character before you come into the story."));

/** People to pick, closed at first so that a phone shows all of them. */
function drawOffers(id, people, path, name, about) {
  $(id).hidden = !people.length;
  $(id).lastElementChild.replaceChildren(...people.map((person) => {
    const problem = el("p", { class: "bad", role: "alert" });
    const pick = button(`Play ${name(person)}`, () => attempt(pick,
      (text) => { problem.textContent = text; }, () => choose(path, { id: person.id })));
    return el("details", { class: "offer" }, about(person), problem, el("div", { class: "make-row" }, pick));
  }));
}

function draw(state) {
  campaign = state.campaign;
  $("title").textContent = state.title || "Welcome to the table";
  $("text").textContent = state.text;
  $("text").hidden = !state.text;
  if ($("said").textContent !== said(state)) $("said").textContent = said(state);
  maker?.level(state.level);  // what the guest is writing stays
  part("now", [state.state, state.note, state.seat, state.character, state.ideas], "heading",
    () => drawNow(state));
  part("heroes", state.heroes, "heading", () => drawOffers("heroes", state.heroes, "hero",
    ({ form }) => form.name, (hero) => [
      el("summary", {}, `${hero.form.name}, ${kindOf(hero)}`), describe(hero)]));
  part("companions", state.companions, "heading", () => drawOffers("companions", state.companions, "companion",
    ({ name }) => name, ({ name, text }) => [el("summary", {}, name),
      el("p", {}, text || "Nobody has said much about them yet.")]));
}

let loading = null;
const load = () => (loading ||= look().finally(() => { loading = null; }));

async function look() {
  try {
    draw(await call("/api/waiting"));
    $("problem").textContent = "";
  } catch (error) {
    if (error.status === 401) {
      for (const id of ["now", "heroes", "companions"]) $(id).hidden = true;
    }
    if ($("problem").textContent !== error.message) $("problem").textContent = error.message;
  }
}

async function watch() {
  if (!document.hidden) await load();
  setTimeout(watch, LOOK_AGAIN);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
watch();
