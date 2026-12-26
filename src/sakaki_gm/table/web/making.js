// Making a character: one form for guests and the Game Master.
//
//   const maker = mountMaker(element, { api, level, ideas, start, done });
//   maker.level(2);  // the party's level changed: the numbers follow, the texts stay
//   maker.stop();    // before the element goes away
//
// ``api`` has get(path) and post(path, data) for "options" and "idea", and throws errors
// whose message can be shown. ``done(form)`` sends the finished form; what it throws is shown
// in place. ``start`` is a character to go on with. Also needs /static/making.css.

export const ABILITIES = [["str", "Strength"], ["dex", "Dexterity"], ["con", "Constitution"],
  ["int", "Intelligence"], ["wis", "Wisdom"], ["cha", "Charisma"]];
const LOOK_AGAIN = 1500;

/** An element with attributes and children. Text is always text, never HTML. */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === false || value === null) continue;
    if (key === "onclick") node.addEventListener("click", value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((child) => child || child === 0));
  return node;
}
export const button = (label, onclick, props = {}) =>
  el("button", { type: "button", onclick, ...props }, label);

/** Runs something slow and says what went wrong. The button is off meanwhile, but keeps the focus. */
export async function attempt(pressed, say, work) {
  if (pressed.getAttribute("aria-disabled")) return;
  say("");
  pressed.setAttribute("aria-disabled", "true");
  try {
    await work();
  } catch (error) {
    say(error.message);
  }
  pressed.removeAttribute("aria-disabled");
}

/* ---- Rules that the page needs while somebody is still choosing. The server checks all. ---- */

const named = (list, name) => list.find((one) => one.name === name);

/** The skills that go on when the class or the background changes, filled up to the number. */
export function fitSkills(chosen, kind, background) {
  const free = kind.skills.from.filter((name) => !background.skills.includes(name));
  const wanted = [...chosen, ...kind.suggested.skills, ...free].filter((name) => free.includes(name));
  return [...new Set(wanted)].slice(0, kind.skills.count);
}

/** The form after another class was chosen: its numbers and spells, but the same person. */
export function changeClass(form, name, options) {
  const kind = named(options.classes, name);
  const background = named(options.backgrounds, form.background);
  const { name: _name, race, look, past, skills, background: _old, ...numbers } = kind.suggested;
  return { ...form, ...structuredClone(numbers), skills: fitSkills([], kind, background) };
}

export function pointsLeft(form, options) {
  const costs = new Map(options.costs.map(({ score, cost }) => [score, cost]));
  return options.points - Object.values(form.abilities).reduce((sum, score) => sum + costs.get(score), 0);
}

const several = (count, what) => `${count} ${count === 1 ? what.replace(/s$/, "") : what}`;

/** What is wrong among the details, as a sentence, or "". */
export function detailProblem(form, options) {
  const kind = named(options.classes, form.class);
  const left = pointsLeft(form, options);
  if (left < 0) return `The abilities cost ${several(-left, "points")} too much.`;
  if (form.plus_two === form.plus_one) return "+2 and +1 go to two different abilities.";
  const lists = [["skills", form.skills, kind.skills.count]];
  for (const what of ["cantrips", "spells"]) {
    lists.push([what, form.spells.filter((name) => kind[what].from.includes(name)), kind[what].count]);
  }
  for (const [what, chosen, count] of lists) {
    if (chosen.length !== count) return `Choose ${several(count, what)}. You have ${chosen.length} now.`;
  }
  return "";
}

/* ---- Showing a character ---- */

const signed = (score) => {
  const bonus = Math.floor((score - 10) / 2);
  return bonus < 0 ? `−${-bonus}` : `+${bonus}`;
};

export const kindOf = ({ form, level }) => `${form.race} ${form.class}, level ${level}`;

/** Everything about a finished character, without its name. */
export function describe(character) {
  const { form, hp, ac, abilities, skills } = character;
  return el("div", { class: "made" },
    el("p", {}, `${kindOf(character)}. Once: ${form.background.toLowerCase()}.`),
    form.look && el("p", {}, form.look), form.past && el("p", {}, form.past),
    el("dl", { class: "scores" }, ABILITIES.map(([key, label]) => el("div", {},
      el("dt", { title: label }, key.toUpperCase()), el("dd", {}, signed(abilities[key]), " ",
        el("small", {}, String(abilities[key])))))),
    el("p", { class: "quiet" }, `Hit points ${hp}, armor class ${ac}. Skills: ${skills.join(", ")}.`
      + (form.spells.length ? ` Spells: ${form.spells.join(", ")}.` : "")));
}

/* ---- Making one ---- */

export function mountMaker(root, { api, level, ideas = true, start = null, done, label = "Use this character" }) {
  let options = null;
  let timer = 0;
  let stopped = false;
  let shown = 0;       // each view has a number, so that a late answer changes nothing
  let written = "";    // the idea, for another try
  let number = 0;
  let current = null;  // the form in view
  const id = () => `make-${++number}`;

  /** Replaces the view. The focus follows when it was inside, or its button is gone. */
  function show(nodes, focus) {
    shown += 1;
    current = null;
    clearTimeout(timer);
    const inside = root.contains(document.activeElement);
    root.replaceChildren(...nodes.flat().filter(Boolean));
    if (inside && focus) focus.focus();
    return shown;
  }
  const alarm = () => el("p", { class: "bad", role: "alert" });
  const into = (problem) => (text) => { problem.textContent = text; };

  function field(text, input, help) {
    input.id = id();
    const about = help && el("span", { class: "quiet", id: `${input.id}-help` }, help);
    if (about) input.setAttribute("aria-describedby", about.id);
    return el("div", { class: "make-field" }, el("label", { for: input.id }, text), input, about);
  }
  function select(choices, value, onchange) {
    const input = el("select", {}, choices.map(([key, text]) => el("option", { value: key }, text)));
    input.value = value;
    input.addEventListener("change", () => onchange(input.value));
    return input;
  }

  /* -- from an idea -- */

  function askIdea() {
    const problem = alarm();
    const text = el("textarea", { rows: 3, maxlength: 600 });
    text.value = written;
    const go = button("Make this character", () => attempt(go, into(problem), async () => {
      written = text.value;
      await api.post("idea", { idea: written, level });
      if (!stopped) think();
    }), { class: "main" });
    show([
      field("Who would you like to play?", text,
        "One or two sentences are enough, such as “a shy giant who bakes and hates violence”."),
      problem,
      el("div", { class: "make-row" }, go, button("Fill in a form instead", () => fill(null))),
    ], text);
  }

  function think() {
    const said = el("p", { role: "status" }, "Your character is being thought up. This can take a minute.");
    const other = button("Fill in a form instead", () => fill(null));
    const view = show([said, el("div", { class: "make-row" }, other)], other);
    const look = async () => {
      let idea;
      try {
        idea = await api.get("idea");
      } catch {
        idea = { state: "working" };  // the next try may get through
      }
      if (stopped || view !== shown) return;
      if (idea.state === "working") timer = setTimeout(look, LOOK_AGAIN);
      else if (idea.state === "done" && idea.character.level === level) propose(idea.character);
      else {
        askIdea();
        root.querySelector("[role=alert]").textContent = idea.error || "That did not work. Please try again.";
      }
    };
    look();
  }

  function propose(character) {
    const problem = alarm();
    const use = button(label, () => attempt(use, into(problem), () => done(character.form)), { class: "main" });
    const name = el("h3", { tabindex: "-1" }, character.form.name);  // read out when it is finished
    show([
      name, describe(character), problem,
      el("div", { class: "make-row" }, use, button("Change details", () => fill(character.form)),
        button("Another idea", askIdea)),
    ], name);
    current = character.form;
  }

  /* -- the form -- */

  /** ``refit``: the form is of another level, so its numbers start again. */
  async function fill(given, refit = false) {
    const wait = el("p", { role: "status", tabindex: "-1" }, "One moment…");
    const view = show([wait], wait);
    current = given;
    const wanted = level;
    let found;
    try {
      found = options || await api.get(`options?level=${wanted}`);
    } catch (error) {
      if (stopped || view !== shown) return;
      const problem = alarm();
      const again = button("Try again", () => fill(given, refit));
      show([problem, el("div", { class: "make-row" }, again)], again);
      current = given;
      problem.textContent = error.message;
      return;
    }
    if (stopped || view !== shown) return;
    if (wanted !== level) { fill(given, Boolean(given)); return; }
    options = found;
    drawForm(structuredClone(refit ? changeClass(given, given.class, options) : given || options.classes.find(({ name }) => name === "Fighter").suggested),
      Boolean(given));
  }

  function drawForm(form, open) {
    const problem = alarm();
    const texts = {};
    const text = (key, tag, title, help) => {
      const input = el(tag, { maxlength: options.longest[key], autocomplete: "off" });
      input.value = form[key];
      input.addEventListener("input", () => { form[key] = input.value; });
      texts[key] = input;
      return field(title, input, help);
    };
    const names = (list) => list.map(({ name }) => [name, name]);
    const details = el("details", {}, el("summary", {}, "Abilities, skills and spells"));
    details.open = open;
    const inside = el("div");
    details.append(inside);
    const redraw = () => inside.replaceChildren(...drawDetails(form));
    redraw();
    const use = button(label, () => {
      const wrong = detailProblem(form, options);
      if (wrong) {
        details.open = true;
        problem.textContent = wrong;
        return;
      }
      attempt(use, into(problem), () => done(form));
    }, { class: "main" });
    show([
      text("name", "input", "Name"),
      el("div", { class: "make-pair" },
        field("Class", select(names(options.classes), form.class, (value) => {
          Object.assign(form, changeClass(form, value, options));
          redraw();
        })),
        field("People", select(options.races.map((name) => [name, name]), form.race,
          (value) => { form.race = value; })),
        field("Before the adventure", select(names(options.backgrounds), form.background, (value) => {
          form.background = value;
          form.skills = fitSkills(form.skills, named(options.classes, form.class),
            named(options.backgrounds, value));
          redraw();
        }))),
      text("look", "textarea", "What others see"),
      text("past", "textarea", "Where they come from and what they want",
        "Everybody at the table can read this. The storyteller takes it as your word, not as proven."),
      el("p", { class: "quiet" }, "The numbers follow the class. Look at them or change them here:"),
      details, problem,
      el("div", { class: "make-row" }, use, ideas && button("Start from an idea instead", askIdea)),
    ], texts.name);
    current = form;
  }

  function drawDetails(form) {
    const kind = named(options.classes, form.class);
    const background = named(options.backgrounds, form.background);
    const left = el("p", { role: "status" });
    const count = () => { left.textContent = `${pointsLeft(form, options)} of ${options.points} points left.`; };
    count();
    const plus = (title, key) => field(title, select(ABILITIES, form[key], (value) => { form[key] = value; }));
    const group = (title, ...children) => el("fieldset", {}, el("legend", {}, title), children);

    function ticks(what, from, limit, key, given = "") {
      if (!limit) return null;
      const said = el("p", { class: "quiet", role: "status" });
      const say = () => {
        const chosen = form[key].filter((name) => from.includes(name)).length;
        said.textContent = `${given}Choose ${limit}. ${chosen} chosen.`;
      };
      say();
      return group(what, said, el("div", { class: "make-ticks" }, from.map((name) => {
        const box = el("input", { type: "checkbox" });
        box.checked = form[key].includes(name);
        box.addEventListener("change", () => {
          form[key] = form[key].filter((one) => one !== name);
          if (box.checked) form[key].push(name);
          say();
        });
        return el("label", {}, box, el("span", {}, name));
      })));
    }

    return [
      group("Abilities", left,
        el("div", { class: "make-scores" }, ABILITIES.map(([key, title]) => field(title, select(
          options.costs.map(({ score }) => [score, score]), form.abilities[key],
          (value) => { form.abilities[key] = Number(value); count(); })))),
        el("div", { class: "make-pair" }, plus("Gets +2", "plus_two"), plus("Gets +1", "plus_one"),
          form.increase.map((value, at) => field(at ? "And +1 more" : "From experience, +1",
            select(ABILITIES, value, (chosen) => { form.increase[at] = chosen; }))))),
      ticks("Skills", kind.skills.from.filter((name) => !background.skills.includes(name)),
        kind.skills.count, "skills", `${background.skills.join(" and ")} come with the background. `),
      ticks("Cantrips", kind.cantrips.from, kind.cantrips.count, "spells"),
      ticks("Spells", kind.spells.from, kind.spells.count, "spells"),
      el("p", { class: "quiet" }, `Carries: ${kind.gear.join(", ")}.`),
    ].filter(Boolean);
  }

  /** After a reload an idea may still be on its way. */
  async function begin() {
    if (start) { fill(start.form, start.level !== level); return; }
    if (!ideas) { fill(null); return; }
    askIdea();
    const view = shown;
    const idea = await api.get("idea").catch(() => ({}));
    if (stopped || view !== shown || root.querySelector("textarea").value) return;
    if (idea.state === "working") think();
    else if (idea.state === "done" && idea.character.level === level) propose(idea.character);
  }

  begin();
  return {
    level(next) {
      if (next === level) return;
      level = next;
      options = null;
      if (current) fill(current, true);
    },
    stop() { stopped = true; clearTimeout(timer); },
  };
}
