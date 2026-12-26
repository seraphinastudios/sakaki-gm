// The campaigns on the Game Master page: which there are, and making a new one.
//
//   import { mountCampaigns } from "/static/campaigns.js";
//   const campaigns = mountCampaigns(tools);   // gm.js's own dialog, buttons and requests
//   campaigns.refresh();                       // whenever the page loads its state
//
// Everything here is public text or a fixed sentence, so it shows with secrets hidden.

const LOOK_AGAIN = 2000; // milliseconds, while a campaign is being made
const MOST_WISH = 1500;

const numbers = (from, to) => Array.from({ length: to - from + 1 }, (_, at) => [from + at, from + at]);

export function mountCampaigns(tools) {
  const { el, button, card, group, row, quiet, words, form, sure, run, get, post, draw, say } = tools;
  let timer = 0, step = "", latest = 0;

  const create = () => form({
    title: "New campaign", button: "Make it", send: "campaigns/make",
    text: "The model writes places, people and an opening, thinks up several secret stories behind "
      + "them and goes on with the best one. That takes about three minutes, and the present "
      + "campaign can be played on meanwhile.",
    fields: [
      { name: "wish", label: "What would you like to play?", type: "area", most: MOST_WISH,
        help: "A few words are enough, or none for a surprise. The players may read what comes of "
          + "it, so leave out what they should not know." },
      { name: "level", label: "Level of the characters", type: "select", options: numbers(1, 5) },
      { name: "heroes", label: "Ready-made characters to pick from", type: "select",
        options: numbers(0, 4), value: 2 }],
    shape: ({ wish, level, heroes }) => ({ wish, level: Number(level), heroes: Number(heroes) }),
  });

  const starter = () => form({
    title: "Small starter adventure", button: "Add it", send: "campaigns/starter",
    text: "The Missing Brother: an inn, a marsh road and an old mill, for characters of level 2. "
      + "Two ready-made characters come along. It is there at once.",
  });

  const play = async ({ number, title }) => {
    const answer = await form({
      title: `Play ${title}?`, button: "Play it", send: "campaigns/play",
      text: "Everybody's page changes to it. The present campaign stays as it is, and you can come "
        + "back to it here. Each campaign has its own players and links.",
      shape: () => ({ number }),
    });
    if (answer) location.reload();
  };

  const remove = ({ number, title }) => sure(`Remove ${title}?`,
    "It is no longer listed here. Its files are kept in the folder “removed” on the table's computer.",
    "Remove", "campaigns/remove", { number });

  const act = (path, body) => run(() => post(path, body));

  const progress = (making) => card("A new campaign", `step ${making.number} of ${making.of}`, false,
    el("progress", { max: making.of, value: making.number - 1, "aria-label": "A new campaign" }),
    words(making.step + (making.failed ? "" : "…")),
    making.failed ? el("p", { class: "bad" }, making.error)
      : quiet("Turns of the present game come first."),
    row(making.failed && button("Try again", () => act("campaigns/again"), "", { class: "main" }),
      button(making.failed ? "Give up" : "Cancel", () => sure("Give up this campaign?",
        "What was written so far is lost.", "Give it up", "campaigns/forget", {}), "new campaign")));

  const news = (made) => card(`Ready: ${made.title}`, `level ${made.level}`, false,
    words(made.intro),
    el("p", { class: "text story" }, made.opening),
    made.heroes.length > 0 && el("ul", {}, made.heroes.map((hero) => el("li", {},
      el("b", {}, hero.name), `, ${hero.race} ${hero.class}. ${hero.look}`))),
    row(button("Play it", () => play(made), made.title, { class: "main" }),
      button("Close", () => act("campaigns/close", { number: made.number }), made.title)));

  function show({ campaigns, making, made }) {
    draw(group("Campaigns",
      row(button("New campaign", create, "", { disabled: Boolean(making) }),
        button("Starter adventure", starter)),
      making && progress(making),
      made && news(made),
      campaigns.map((one) => card(one.title, one.current ? "being played" : "", false,
        !one.current && row(button("Play", () => play(one), one.title),
          one.number !== 1 && button("Remove", () => remove(one), one.title))))));
    const now = making ? making.error || making.step : made ? `Ready: ${made.title}` : "";
    if (now !== step) say(now);
    step = now;
    clearTimeout(timer);
    if (making && !making.failed) timer = setTimeout(refresh, LOOK_AGAIN);
  }

  async function refresh() {
    const mine = ++latest;
    clearTimeout(timer);
    try {
      const found = await get("campaigns");
      if (mine === latest) show(found);
    } catch {
      // The page itself says so when the table does not answer.
      if (mine === latest) timer = setTimeout(refresh, 5 * LOOK_AGAIN);
    }
  }

  return { refresh };
}
