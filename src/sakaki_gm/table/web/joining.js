// The waiting room on the Game Master page, and the dialog for a new player.
//
//   import { mountJoining } from "/static/joining.js";
//   const joining = mountJoining(element, { get, post, load, notice, copy, sure });
//   joining.refresh();     // whenever the page loads its state
//   joining.newPlayer();
//
// The tools are those of gm.js. Also needs /static/making.css.

import { attempt, button, describe, el, kindOf, mountMaker } from "/static/making.js";

const row = (...children) => el("div", { class: "row" }, children);
const quiet = (text) => el("p", { class: "quiet" }, text);
const SAID = {
  draft: "is still choosing a character",
  sent: "waits for you",
  approved: "comes in at the next quiet moment",
  arriving: "is coming into the story",
};

export function mountJoining(root, { get, post, load, notice, copy, sure }) {
  let state = null;
  let drawn = "";
  let maker = null;

  const heading = el("h2", { id: "joining-title", tabindex: "-1" });
  const problem = el("p", { class: "bad", role: "alert" });
  const body = el("div");
  const dialog = el("dialog", { "aria-labelledby": "joining-title" }, heading, body, problem);
  document.body.append(dialog);
  dialog.addEventListener("close", () => {
    if (dialog.open) return;  // the event comes late, and the next step is there already
    maker?.stop();
    maker = null;
    body.replaceChildren();  // the link is not shown again
    // What opened it may have been drawn again meanwhile.
    if (document.activeElement === document.body) document.getElementById("seats-title").focus();
  });

  /** Another step of the same dialog. */
  function step(title, nodes, focus) {
    maker?.stop();
    maker = null;
    heading.textContent = title;
    problem.textContent = "";
    body.replaceChildren(...nodes.filter(Boolean));
    if (!dialog.open) dialog.showModal();
    (focus || heading).focus();
  }
  const close = (label) => button(label, () => dialog.close());

  const inDialog = (text) => { problem.textContent = text; };

  /* -- the waiting room -- */

  async function refresh() {
    let newest;
    try { newest = await get("joining"); } catch { return; }  // gm.js says why
    state = newest;
    const now = JSON.stringify(state);
    if (now === drawn) return;
    drawn = now;
    draw();
  }

  async function change(path, data) {
    await post(path, data);
    await refresh();
    load();
  }
  const act = (label, about, path, data, props = {}) => {
    const pressed = button(label, () => attempt(pressed, notice, () => change(path, data)),
      { "data-key": `${label}|${about}`, "aria-label": about && `${label}: ${about}`, ...props });
    return pressed;
  };
  const ask = (label, about, onclick) => button(label, onclick,
    { "data-key": `${label}|${about}`, "aria-label": about && `${label}: ${about}` });

  function draw() {
    const focus = document.activeElement;
    const key = root.contains(focus) && focus.dataset.key;
    const everybody = el("input", { type: "checkbox", "data-key": "everybody" });
    everybody.checked = state.everybody;
    everybody.addEventListener("change", () => attempt(everybody, notice, async () => {
      try {
        await change("joining/everybody", { on: everybody.checked });
      } catch (error) {
        everybody.checked = state.everybody;
        throw error;
      }
    }));
    root.replaceChildren(...[
      el("div", { class: "group" }, el("h3", {}, "Invite link"),
        quiet(state.invite
          ? `Anybody who has it can ask to join. ${state.places} places are left.`
          : "One link for everybody who may join. Each makes a character, and you let them in."),
        row(state.invite
          ? [ask("Replace the link", "", () => replaceInvite()),
            act("Switch it off", "", "invite", { on: false })]
          : ask("Make an invite link", "", (event) => attempt(event.target, notice, makeInvite))),
        el("label", { class: "tick" }, everybody, el("span", {}, "Let everybody in without asking me"))),
      state.entries.length > 0 && el("div", { class: "group" }, el("h3", {}, "Waiting to come in"),
        state.entries.map(drawEntry)),
      state.heroes.length > 0 && el("div", { class: "group" }, el("h3", {}, "Ready-made heroes"),
        quiet("Whoever joins can pick one."),
        state.heroes.map((hero) => el("details", { class: "card" },
          el("summary", {}, `${hero.form.name}, ${kindOf(hero)}`), describe(hero),
          row(ask("Remove", hero.form.name, () => sure(`Remove ${hero.form.name}?`,
            "Nobody can pick this hero any more.", "Remove", "joining/remove", { id: hero.id })))))),
    ].filter(Boolean));
    if (key) {
      const next = [...root.querySelectorAll("[data-key]")].find((one) => one.dataset.key === key);
      (next || document.getElementById("seats-title")).focus({ preventScroll: true });
    }
    const asking = state.entries.filter((entry) => entry.state === "sent").length;
    document.querySelector('nav [data-view="seats"]').textContent = asking ? `Players (${asking})` : "Players";
  }

  function drawEntry(entry) {
    const { id, name } = entry;
    const who = entry.form ? entry.form.name : entry.companion;
    const tell = entry.state === "sent" || entry.state === "approved";
    return el("article", { class: "card" },
      el("div", { class: "head" }, el("h3", {}, name),
        el("span", {}, entry.joined ? SAID[entry.state] : "has not opened the link yet")),
      who && el("p", {}, `${entry.form ? "Wants to play" : "Wants to take over"} ${who}`),
      entry.form && describe(entry),
      !entry.form && who && quiet(`${name} will see ${who}'s numbers, spells and everything they carry.`),
      entry.state === "draft" && entry.note && quiet(`You said: ${entry.note}`),
      entry.state !== "arriving" && row(
        entry.state === "sent" && act("Let in", name, "joining/letin", { id }, { class: "main" }),
        tell && ask("Send back", name, () => sendBack(entry)),
        ask("Remove", name, () => sure(`Remove ${name}?`,
          "Their device is cut off at once, and the character is gone.",
          "Remove", "joining/remove", { id }))));
  }

  function sendBack({ id, name }) {
    const note = el("textarea", { id: "back-note", maxlength: 300, required: true });
    const send = button("Send back", () => attempt(send, inDialog, async () => {
      await change("joining/back", { id, note: note.value });
      dialog.close();
    }), { class: "main" });
    step(`Send it back to ${name}`, [
      el("div", { class: "make-field" }, el("label", { for: "back-note" }, "What should be different?"), note),
      row(send, close("Cancel")),
    ], note);
  }

  /* -- links -- */

  async function makeInvite() {
    showLink("Invite link", "Send it to everybody who may join. It works until you replace it or "
      + "switch it off, and is not shown again.", await post("invite", { on: true }));
    refresh();
  }
  function replaceInvite() {
    const go = button("Replace it", () => attempt(go, inDialog, makeInvite), { class: "danger" });
    step("Replace the invite link?", [
      el("p", {}, "The old one stops working at once. Whoever has joined already stays."),
      row(go, close("Cancel")),
    ]);
  }

  function showLink(title, text, { link, code }) {
    const input = el("input", { id: "joining-link", readonly: true });
    input.value = new URL(link, location.href).href;
    const said = el("p", { class: "good", role: "status" });
    step(title, [
      el("p", {}, text),
      el("div", { class: "make-field" }, el("label", { for: "joining-link" }, "Link"), input),
      el("p", {}, "Or type this code on the join page: ", el("strong", {}, code)),
      said,
      row(button("Copy the link", () => { said.textContent = copy(input); }, { class: "main" }), close("Close")),
    ], input);
    input.select();
  }

  /* -- a new player -- */

  async function newPlayer() {
    await refresh();
    if (!state) return;
    askWho("", "new", state.level);
  }

  function askWho(name, choice, level) {
    const called = el("input", { id: "new-name", maxlength: 40, autocomplete: "off" });
    called.value = name;
    const plays = el("select", { id: "new-plays" },
      el("option", { value: "new" }, "A new character"),
      state.heroes.map(({ id, form }) => el("option", { value: `hero ${id}` }, `${form.name}, a ready-made hero`)),
      state.people.map((person) => el("option", { value: `person ${person.id}` },
        `${person.name}, ${person.companion ? "who travels along" : "of the party"}`)));
    plays.value = choice;
    const levels = el("select", { id: "new-level" }, [1, 2, 3, 4, 5].map((one) => el("option", { value: one }, String(one))));
    levels.value = level;
    const levelField = el("div", { class: "make-field" }, el("label", { for: "new-level" }, "Level"), levels);
    const next = el("button", { type: "submit", class: "main" });
    const sees = quiet("The player will see their numbers, spells and everything they carry.");
    const follow = () => {
      sees.hidden = !state.people.some(({ id, companion }) => companion && plays.value === `person ${id}`);
      levelField.hidden = plays.value !== "new";
      next.textContent = plays.value === "new" ? "Next" : "Make the link";
    };
    plays.addEventListener("change", follow);
    follow();
    const form = el("form", {},
      el("div", { class: "make-field" }, el("label", { for: "new-name" }, "The player's name"), called),
      el("div", { class: "make-field" }, el("label", { for: "new-plays" }, "Plays"), plays),
      sees, levelField, row(next, close("Cancel")));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const who = called.value.trim();
      if (!who) {
        inDialog("Say what this player is called.");
        called.focus();
        return;
      }
      if (plays.value === "new") {
        makeCharacter(who, Number(levels.value));
        return;
      }
      const [kind, id] = plays.value.split(" ");
      attempt(next, inDialog, () => create(who, { [kind]: Number(id) }));
    });
    step("New player", [form], called);
  }

  function makeCharacter(name, level) {
    const box = el("div");
    step(`A character for ${name}`, [box, row(button("Back", () => askWho(name, "new", level)), close("Cancel"))]);
    maker = mountMaker(box, {
      level, ideas: state.ideas,
      api: { get: (path) => get(`making/${path}`), post: (path, data) => post(`making/${path}`, data) },
      done: (form) => create(name, { form, level }),
    });
  }

  async function create(name, what) {
    const answer = await post("newplayer", { name, ...what });
    showLink(`Link for ${name}`, "Send it to this player only. It works once, for one device, and is not "
      + "shown again.", answer);
    load();
  }

  return { refresh, newPlayer };
}
