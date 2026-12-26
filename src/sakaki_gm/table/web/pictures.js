// Pictures on the Game Master page.
//
//   import { mountPictures } from "/static/pictures.js";
//   const pictures = mountPictures(element, { secrets: () => secretsAreShown,
//     campaign: () => numberOfTheCampaign });
//   pictures.refresh();   // on a "picture" or "changed" event, and when secrets toggle
//   pictures.inStory(line.picture);   // the picture of a turn, for the story
//
// The page also needs <link rel="stylesheet" href="/static/pictures.css">.

const HOME = "/api/gm/pictures";
const LONGEST_SIDE = 1536;
const EARLIER = 12;  // pictures of earlier turns that are added at once

/** An element with properties and children. Text is always text, never HTML. */
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null));
  return node;
}

async function request(path, data, campaign) {
  const options = data === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...data, campaign }),
  };
  if (data === undefined && campaign) path += `&campaign=${campaign}`;
  let answer;
  try {
    answer = await fetch(HOME + path, { credentials: "same-origin", redirect: "manual", ...options });
  } catch {
    throw new Error("The table did not answer.");
  }
  if (answer.type === "opaqueredirect") throw new Error("Your sign-in has run out. Reload this page.");
  const body = await answer.json().catch(() => ({}));
  if (answer.status === 409 && body.campaign) location.reload();
  if (!answer.ok) throw new Error(body.error || "That did not work.");
  return body;
}

/** Drawn again in the browser: smaller, upright, and without a photo's hidden data. */
async function shrink(file) {
  let image;
  try {
    image = await createImageBitmap(file);
  } catch {
    throw new Error("This file is not a picture the browser can open.");
  }
  const scale = Math.min(1, LONGEST_SIDE / Math.max(image.width, image.height));
  const canvas = el("canvas", {
    width: Math.max(1, Math.round(image.width * scale)),
    height: Math.max(1, Math.round(image.height * scale)),
  });
  canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
  image.close();
  // Browsers that cannot write WebP answer with a PNG, which works as well.
  return canvas.toDataURL("image/webp", 0.88).split(",")[1];
}

export function mountPictures(root, { secrets = () => false, campaign = () => undefined } = {}) {
  const ask = (path, data) => request(path, data, campaign());
  let latest = 0;
  let styleSaved = "";

  const message = el("p", { className: "pic-message", hidden: true });
  message.setAttribute("role", "status");
  const say = (text, bad = false) => {
    message.textContent = text;
    message.hidden = !text;
    message.classList.toggle("bad", bad);
  };

  /** Runs one request with its button switched off, and says what went wrong. */
  const run = async (button, work, done = "") => {
    button.disabled = true;
    say("");
    try {
      await work();
      say(done);
    } catch (error) {
      say(error.message, true);
    } finally {
      button.disabled = false;
    }
    await refresh();
  };

  const thing = el("select", { required: true });
  const words = el("textarea", {
    rows: 2, maxLength: 800, placeholder: "Optional: evening light, seen from the gate…",
  });
  const shape = el("select", {},
    el("option", { value: "", textContent: "Usual shape" }),
    el("option", { value: "wide", textContent: "Wide" }),
    el("option", { value: "tall", textContent: "Tall" }),
    el("option", { value: "square", textContent: "Square" }));
  const useSecrets = el("input", { type: "checkbox" });
  const secretsRow = el("label", { className: "pic-check", hidden: true }, useSecrets,
    "Use the secrets too, and keep it behind “Show secrets” until players see it.");
  const drawButton = el("button", { type: "submit", className: "main", textContent: "Draw" });
  const file = el("input", {
    type: "file", accept: "image/png,image/jpeg,image/webp", hidden: true,
  });
  const addButton = el("button", { type: "button", textContent: "Add from this device" });
  const noKey = el("p", {
    className: "pic-note", hidden: true,
    textContent: "Drawing is off: the key for pictures is not on the table's computer yet. "
      + "Pictures can still be added by hand.",
  });
  const form = el("form", { className: "pic-form" },
    el("label", {}, "What", thing),
    el("label", {}, "In your words", words),
    el("label", {}, "Shape", shape),
    secretsRow,
    el("div", { className: "pic-buttons" }, drawButton, addButton, file));

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run(drawButton, async () => {
      await ask("", {
        object: thing.value, words: words.value, shape: shape.value,
        secrets: secrets() && useSecrets.checked,
      });
      words.value = "";
    }, "It will be drawn between two turns.");
  });
  addButton.addEventListener("click", () => {
    if (thing.reportValidity()) file.click();
  });
  file.addEventListener("change", () => {
    const [chosen] = file.files;
    file.value = "";
    if (chosen) {
      // Read before the wait: the switches may change while the picture shrinks.
      const target = { object: thing.value, secrets: secrets() && useSecrets.checked };
      run(addButton, async () => ask("/add", { ...target, picture: await shrink(chosen) }), "Added. Players see it once you show it.");
    }
  });

  const style = el("textarea", { rows: 3, maxLength: 500 });
  const auto = el("input", { type: "checkbox" });
  const turns = el("input", { type: "checkbox" });
  const atOnce = el("input", { type: "checkbox" });
  const saveStyle = el("button", { type: "button", textContent: "Save style" });
  saveStyle.addEventListener("click", () => run(saveStyle, async () => {
    const saved = await ask("/settings", { style: style.value });
    style.value = styleSaved = saved.settings.style;
  }, "Saved. It counts for new pictures."));
  for (const [box, key] of [[turns, "turns"], [auto, "auto"], [atOnce, "show_at_once"]]) {
    box.addEventListener("change", () => run(box, () => ask("/settings", { [key]: box.checked })));
  }
  const settings = el("details", { className: "pic-settings" },
    el("summary", { textContent: "Style and switches" }),
    el("label", {}, "Style of every picture in this campaign", style),
    saveStyle,
    el("label", { className: "pic-check" }, turns, "Draw a picture for each turn"),
    el("label", { className: "pic-check" }, auto, "Draw each new place by itself"),
    el("label", { className: "pic-check" }, atOnce,
      "Show a first picture to the players at once, if it was made from public text only"));

  const jobs = el("ul", { className: "pic-jobs" });
  const gallery = el("ul", { className: "pic-gallery" });
  const withheld = el("p", { className: "pic-note", hidden: true });
  const earlierTitle = el("summary");
  const earlierGallery = el("ul", { className: "pic-gallery" });
  const earlierMore = el("button", { type: "button", textContent: "Show more" });
  const earlier = el("details", { className: "pic-settings", hidden: true },
    earlierTitle, earlierGallery, earlierMore);
  let wanted = 0;
  earlier.addEventListener("toggle", () => {
    wanted = earlier.open ? EARLIER : 0;
    refresh();
  });
  earlierMore.addEventListener("click", () => { wanted += EARLIER; refresh(); });
  root.classList.add("pictures");
  root.replaceChildren(form, noKey, message, jobs, gallery, earlier, withheld, settings);

  function jobRow(job) {
    const text = {
      waiting: "waits for a quiet moment", drawing: "is being drawn…", failed: job.text,
    }[job.state];
    const stop = el("button", {
      type: "button", textContent: job.state === "failed" ? "Dismiss" : "Cancel",
      hidden: job.state === "drawing",
    });
    stop.addEventListener("click", () => run(stop, () => ask("/forget", { job: job.id })));
    return el("li", { className: job.state },
      el("span", {}, el("b", { textContent: job.label }), " ", text), stop);
  }

  function card(picture) {
    const image = el("img", {
      src: picture.address, alt: `Picture of ${picture.label}`, loading: "lazy",
      width: picture.width, height: picture.height,
    });
    const show = el("button", {
      type: "button", className: picture.shown ? "" : "main",
      textContent: picture.shown ? "Hide" : "Show to players",
      hidden: !picture.exists && !picture.object.startsWith("place:"),
    });
    show.addEventListener("click", () => run(show,
      () => ask("/show", { id: picture.id, shown: !picture.shown })));
    const remove = el("button", { type: "button", textContent: "Remove" });
    remove.addEventListener("click", () => {
      if (window.confirm(`Remove this picture of ${picture.label} for good?`)) {
        run(remove, () => ask("/remove", { id: picture.id }));
      }
    });
    let state = picture.shown ? "Players see this" : "Not shown";
    if (picture.renamed) state = "The name has changed. Show it again if it still fits.";
    return el("li", {},
      el("a", { href: picture.address, target: "_blank", rel: "noopener" }, image),
      el("b", { textContent: picture.label }),
      el("span", { className: picture.shown ? "pic-state shown" : "pic-state", textContent: state }),
      picture.prompt ? el("details", {}, el("summary", { textContent: "Description used" }),
        el("p", { textContent: picture.prompt })) : null,
      el("div", { className: "pic-buttons" }, show, remove));
  }

  const shownLists = new Map();
  let shownThings = "";
  let lastThings = [];
  let showsSecrets = false;

  /** Leaves an open menu alone, and never swaps the choice for another one. */
  function renderThings(things) {
    const list = JSON.stringify(things);
    if (list === shownThings) return;
    const chosen = thing.value;
    const first = shownThings === "";
    shownThings = list;
    lastThings = things;
    thing.replaceChildren(...things.map((entry) => el("option", {
      value: entry.object, textContent: entry.known ? entry.label : `${entry.label} (secret)`,
    })));
    if (first) return;
    if (!things.some((entry) => entry.object === chosen)) {
      thing.prepend(el("option", { value: "", textContent: "Choose…" }));
    }
    thing.value = things.some((entry) => entry.object === chosen) ? chosen : "";
  }

  /** Left alone when nothing changed, so that an open description stays open. */
  function renderGallery(list, pictures) {
    const now = JSON.stringify(pictures);
    if (now !== shownLists.get(list)) list.replaceChildren(...pictures.map(card));
    shownLists.set(list, now);
  }

  function forgetSecrets() {
    showsSecrets = false;
    useSecrets.checked = false;
    renderGallery(gallery, []);
    renderGallery(earlierGallery, []);
    jobs.replaceChildren();
    renderThings(lastThings.filter((entry) => entry.known));
  }

  function render(data) {
    renderThings(data.things);
    showsSecrets = secrets();
    secretsRow.hidden = !secrets();
    drawButton.disabled = !data.can_draw;
    noKey.hidden = data.can_draw;
    if (style.value === styleSaved) style.value = styleSaved = data.settings.style;
    turns.checked = data.settings.turns;
    auto.checked = data.settings.auto;
    atOnce.checked = data.settings.show_at_once;
    const waiting = data.jobs.map(jobRow);
    if (data.trouble) {
      waiting.push(el("li", {}, `The picture of the new place has to wait. ${data.trouble}`));
    }
    if (data.turn_trouble) {
      waiting.push(el("li", {}, `The last turn has no picture yet. ${data.turn_trouble}`));
    }
    jobs.replaceChildren(...waiting);
    earlier.hidden = !data.earlier_turns;
    earlierTitle.textContent = `Pictures of earlier turns: ${data.earlier_turns}`;
    earlierMore.hidden = data.earlier_turns <= wanted;
    renderGallery(earlierGallery, data.earlier);
    renderGallery(gallery, data.pictures);
    withheld.hidden = !data.withheld;
    withheld.textContent = data.withheld
      ? `${data.withheld} more behind “Show secrets”.` : "";
  }

  const large = el("dialog", { className: "pic-large" });
  document.body.append(large);

  /** The picture of a turn, larger, with what can be done about it. */
  function enlarge(picture) {
    const problem = el("p", { className: "pic-message bad", hidden: true });
    const act = (label, path, data, question) => {
      const button = el("button", { type: "button", textContent: label });
      button.addEventListener("click", async () => {
        if (question && !window.confirm(question)) return;
        button.disabled = true;
        try {
          await ask(path, { id: picture.id, ...data });
          large.close();
        } catch (error) {
          problem.textContent = error.message;
          problem.hidden = button.disabled = false;
        }
      });
      return button;
    };
    const close = el("button", { type: "button", className: "main", textContent: "Close" });
    close.addEventListener("click", () => large.close());
    large.setAttribute("aria-label", picture.alt);
    large.replaceChildren(el("img", { src: picture.address, alt: picture.alt }), problem,
      el("div", { className: "pic-buttons" },
        act(picture.shown ? "Hide from players" : "Show to players", "/show", { shown: !picture.shown }),
        act("Remove", "/remove", {}, "Remove this picture for good?"), close));
    large.showModal();
    close.focus();
  }

  // The story is drawn again and again. The same element does not load its picture anew.
  const inLog = new Map();
  function inStory(picture) {
    const key = JSON.stringify(picture);
    if (inLog.has(key)) return inLog.get(key);
    // Afterwards, when the new story with its new elements is on the page.
    queueMicrotask(() => {
      for (const [old, node] of inLog) if (!node.isConnected) inLog.delete(old);
    });
    const { address, alt, width, height, shown } = picture;
    const button = el("button", { type: "button", className: "pic-story" },
      el("img", { loading: "lazy", alt: "", width, height, src: address }),
      shown ? null : el("span", { textContent: "Players do not see this yet" }));
    button.dataset.key = `Picture|${address}`;
    button.setAttribute("aria-label",
      `${alt}: show the picture larger${shown ? "" : ". Players do not see it yet"}`);
    button.addEventListener("click", () => enlarge(picture));
    inLog.set(key, button);
    return button;
  }

  async function refresh() {
    const mine = ++latest;
    const withSecrets = secrets();
    if (showsSecrets && !withSecrets) forgetSecrets();
    try {
      const data = await ask(`?secrets=${withSecrets ? 1 : 0}&earlier=${wanted}`);
      if (mine === latest && withSecrets === secrets()) render(data);
    } catch (error) {
      if (mine === latest) say(error.message, true);
    }
  }

  refresh();
  return { refresh, inStory };
}
