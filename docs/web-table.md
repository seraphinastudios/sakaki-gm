# Web table: play in the browser, run by local models (design)

Status: proposal. Nothing here is built yet.

## Goal

Friends open a page on a phone or PC at home and play D&D together. A local
model is the Game Master. Code rolls the dice and keeps the numbers. Campaign
text, pictures and keys stay in the house.

## Why not the current table

`net/` shares chat and who is present, not the campaign. A desk on another PC
opens its own campaign file, calls the model with its own key, and can read all
GM secrets. So players get a page served by one process, and that process is the
only one that touches the campaign, the model or the pictures.

```text
phones and PCs ── browser page ──► table server (Lyra)
                                     ├─ campaign file (SQLite), the only writer
                                     ├─ turn engine: checks → dice → story → changes
                                     ├─ LiteLLM gateway: text, later pictures
                                     └─ imgdb library: portraits, scenes, maps
```

The Tk desk stays for preparing a campaign. It must be closed during play,
because an open editor can overwrite newer values.

## How a turn works

Today the story is told first and the dice are rolled afterwards. The new order:

1. **Referee.** The model gets the scene and the action, and answers with a
   short JSON list of checks, or a reason why the action is impossible.
2. **Dice.** Code looks up the bonus, rolls and scores.
3. **Story.** The model gets the results as fixed facts and tells what happens.
   The text streams to every page.
4. **Changes.** Code applies damage and spent uses itself. The model may only
   suggest a few other changes, such as a new place or a note. Code checks field
   names, types and ranges first.

Before each turn the server saves a snapshot, so the last turn can be undone.
Turns run one at a time, in a queue everyone can see.

### Tried on 2026-12-24

The same seven actions, on Lyra, with one small campaign, one run each:

| | Story first (today) | Dice first |
| --- | --- | --- |
| "I pull out a wand of fireballs" (she has none) | burned the mill down | refused, within the story |
| "I stab Snikket" | no roll; two checks named the character "Exact Name", copied from the example | attack rolled, miss told as a miss |
| Checks nobody needed | several, two copied from the prompt's example | none |
| Name from turn 1 recalled in turn 7 | yes | yes |

Dice first ran on two models. With the model loaded, one turn took about
2 seconds on `qwen3:30b-a3b-instruct-2507-q4_K_M` and 4 to 6 on `qwen3:14b`
without thinking. Loading a model added up to 19 seconds. This is a
first look, not a measurement of quality over a long campaign.

## What the model sees

Each call gets a fixed budget well under the gateway's 16,384 tokens:

- the acting character's full sheet, and who else is present with HP and AC;
- the place, its exits, and the active quests;
- the last 20 or so story lines, without the app's own messages;
- a running recap, renewed by a small model after each scene.

**Secrets.** Players only ever receive what the server sends to their seat.
GM notes marked secret go to the referee step, which may name facts to reveal.
The story step gets only those, so it can't blurt out the rest.

## Models

| Job | Gateway model | Note |
| --- | --- | --- |
| Referee and story | `qwen3:30b-a3b-instruct-2507-q4_K_M` | best in the trial; its backup runs on a CPU and is slow |
| The same, when Lyra's card is busy | `large`, thinking off | several machines |
| Recaps, picture prompts | `helper-fast` | never uses Lyra |
| Finding old notes | `nomic-embed-text:v1.5` | later |

Lyra's card is held whenever another program draws on it, and its model is then
unloaded. The server therefore switches to `large` after a short wait and shows
which model answered.

## Joining and safety

- The GM page makes one invite link per seat. Opening it sets a cookie for that
  seat; the link can be replaced at any time.
- The server listens on the home network only, never the internet.
- Every request is checked against its seat on the server, not in the page.
- The page is plain HTML, CSS and JavaScript served by the table, with no
  outside fonts, scripts or build step.
- Model text is shown as text, never as HTML.
- The server uses Python's standard library, as `net/` does. New text goes to
  the pages over server-sent events.

## The GM page

One extra page for the host: pause the table, edit or retell the last story,
undo a turn, change HP, whisper to one player, and see the dice and the secrets.

## Pictures

- Pictures come through the gateway's image route once it exists. Sirius draws
  first, then Lyra.
- Drawing can push a chat model off the same card, so pictures are drawn between
  scenes and play never waits for them.
- Each campaign gets its own `imgdb` library. A campaign table links an object,
  such as `character:3`, to a picture's hash, its role and whether players may
  see it. `imgdb` also gets the object as a tag, for browsing. Its library part
  works without its window; this was tried with two stand-in pictures.
- Pictures can also be added by hand.

## Order of work

Each is its own pull request.

1. Local network only ([#1](https://github.com/seraphinastudios/sakaki-gm/pull/1)).
2. The turn engine, without a window: dice first, checked changes, snapshot and
   undo, timeouts, one retry for broken JSON.
3. The server and the player page: seats, streaming story, dice, party.
4. The GM page.
5. **Play one evening, then decide what comes next.**
6. Pictures.
7. Combat: initiative, conditions, monsters. Quests and recaps on the page.

General fixes can be offered to the original project. The rest goes in new files
where possible, so its updates stay easy to merge.

## Not covered yet

- Playing from outside the house.
- Speech, in or out: the lab has no documented service for it.
- The shipped spells and equipment look like SRD text but carry no attribution.
  That needs a check before more rules content is added.
