# Web table: play in the browser, run by local models (design)

Status: approved. The [turn engine](turn-engine.md), the server and the pictures are built; the pages follow.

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
                                     ├─ turn engine: checks → dice and damage → story → changes
                                     ├─ LiteLLM gateway: text and pictures
                                     └─ picture folder: portraits, scenes, maps
```

The Tk desk stays for preparing a campaign. It must be closed during play,
because an open editor can overwrite newer values. The server takes a lock on
the campaign file, and the desk must refuse to open a locked one.

## How a turn works

Today the story is told first and the dice are rolled afterwards. The new order:

1. **Referee** (model, JSON). It gets the scene and the action, and returns:
   - whether the action is possible: an explicit yes or no, with a reason chosen
     from a fixed list;
   - the checks it needs: who, what kind, which target and which weapon or skill;
   - at most one reaction by an enemy, such as a counter-attack;
   - facts to reveal, by id, each tied to "always" or to a check and its outcome.
2. **Dice and damage** (code). The player's action may use only the characters
   they control. Enemy reactions and saving throws are separate, and code rolls
   those too, so nobody is hit without dice. The player's action comes first; an
   enemy that drops from it does not react. An enemy without a recorded weapon
   uses a simple default attack. Code looks up armor class, bonuses and
   proficiency itself, and the model only picks a difficulty level from a list.
   Code then rolls, works out damage, hit points and who drops, and releases the
   facts whose condition was met.
3. **Story** (model, plain text). It gets those results as fixed facts, so it
   knows that Snikket fell before it describes the blow. The text streams to the
   pages.
4. **Suggested changes** (model, short JSON). A separate call may suggest
   a note about what happened, or who left the scene. Code checks field names, types and ranges.
5. **Save.** Everything from the turn is written in one transaction.

Turns run one at a time, in a queue everyone can see.

**When a step fails.** The rolled results are stored as a pending turn before the
story starts. If the story breaks off or the server restarts, the pages get a
"withdrawn" event, remove the partial text and wait for a new story with the
same dice. The campaign itself changes only at step 5. If the suggestions fail,
the turn is saved without them.

**Undo.** The server saves a snapshot before each turn, and the GM can undo the
last one. Seats and invite links live outside the campaign file, so undo never
brings an old link back. If the GM edited something after the turn, undo first
says what would be lost. The pages get the same "withdrawn" event.

### Tried on 2026-12-24

The same seven actions with one small campaign, one run each, sent straight to
Lyra's Ollama. Story first ran on the 30B model only:

| | Story first (today) | Dice first |
| --- | --- | --- |
| "I pull out a wand of fireballs" (she has none) | burned the mill down | refused, within the story |
| "I stab Snikket" | no roll; two checks named the character "Exact Name", copied from the example | attack rolled, miss told as a miss |
| Checks nobody needed | several, one copied from the prompt's example | none |
| Name from turn 1 recalled in turn 7 | yes | yes |

Dice first ran on two models. Without loading time, a turn took 1.2 to 2.3
seconds on `qwen3:30b-a3b-instruct-2507-q4_K_M` and 2.4 to 5.7 on `qwen3:14b`
without thinking. Loading a model added up to 19 seconds.

This is a first look, with clear limits:

- Dice first also got every character's sheet, more of the log and a firmer rule
  about what characters carry. The better results may come from those, not only
  from the order.
- `qwen3:14b` filled in the refusal reason for an ordinary question. The story
  ignored it, but an engine that trusted it would have blocked a legal action.
  Hence the explicit yes or no.
- Prompts stayed under 1,800 tokens. Speed near the full budget is unknown.
- Not tried: streaming, conditional facts, applying damage, and suggested
  changes. The turn engine's pull request must try all four through the gateway.

## What the model sees

Each call gets a fixed budget well under the gateway's 16,384 tokens:

- the acting character's full sheet, and who else is **visibly** present;
- the place, its exits, and the active quests;
- the last 20 or so story lines, without the app's own messages;
- a running recap, renewed by a small model after each scene.

The referee also gets the hit points of the party, how hurt everybody else looks, hidden
creatures and secrets. Code looks up armor class itself.

### Secrets

Players only ever receive what the server sends to their seat. Four rules keep
secrets out of the story:

- Only the referee sees them. The story step gets the facts that code released
  **after** the roll. A failed search for the trapdoor never mentions it.
- The referee's own words stay on the GM page, behind its "Show secrets" button.
  Its refusal reason is a choice from a list, and code writes the sentence that
  the story step gets.
- Players see the die, the bonus and the result. The difficulty number is for
  the GM.
- Every log line records who may see it. The story step and the recap get only
  lines that everyone may see, so a whisper to one player never reaches them.

The campaign file has neither secret texts nor per-player log lines today. Notes,
quests, places, characters and the world prompt each get a separate public text.
What is written there today counts as GM-only until someone writes the public
part, and only that part goes to the story step. A place's name and exits are
public. The players' own characters are the exception: their text goes to their
player and to the story step.

## Models

| Job | Gateway model | Note |
| --- | --- | --- |
| Referee, story, changes | `qwen3:30b-a3b-instruct-2507-q4_K_M` | best in the trial |
| The same, when Lyra is slow to answer | `large`, thinking off | `qwen3:14b` on Lyra and Sirius, `qwen3:8b` on Orion and Vega; the 8B is not tried yet |
| Recaps | `helper-fast` | never uses Lyra |
| Pictures | `flux2-klein-4b`, or `flux2-klein-4b-background` when nobody waits | see [Pictures](#pictures) |
| Finding old notes | `nomic-embed-text:v1.5` | later |

Lyra unloads its model after two idle minutes, and at once when another program
uses the card. The gateway does not report that. It sends the 30B request to a
CPU backup, which can need minutes for a long prompt, or refuses it when the
backup is not available. So:

- The server waits 30 seconds for the first words, which is longer than a normal
  load. Then it cancels and asks `large`. After a refusal it does so at once.
- After one switch it stays on `large` for a few minutes, so a busy card doesn't
  cost 30 seconds every turn.
- The page says "the storyteller is waking up" while it waits.
- The GM page shows which model answered.

Checked through the gateway on 2026-12-24: a cancelled request frees its slot, a
response header names the machine that answered, and the 30B and the 14B both
followed a strict JSON schema. Still to settle: whether the 8B
referees a whole scene well enough. If it doesn't, the table pauses and says why.

## Joining and safety

- **GM page:** opened with a separate secret that the server creates on its own
  machine. Being on the home network is not enough.
- **Seats:** the GM page makes one single-use invite link per seat. The link opens
  a page with a "Join" button, so a chat app's link preview can't use it up.
- **Replacing a link** ends that seat's old session and its open stream at once.
- Every request is checked against its seat on the server, not in the page. A
  player can act only for their own characters, unless the GM allows more. Code
  enforces that, whatever the referee answers.
- Cookies are `HttpOnly` and `SameSite=Strict`. The server checks `Host` and
  `Origin`, so another website can't act for a player.
- The server listens on the home network only, never the internet.
- **From outside**, only through a tunnel that ends on the server's own machine and
  checks who may come in: `--public-url https://NAME`. Links
  then use that address, cookies are `Secure`, and the name is accepted only from the
  machine itself. The table does not check the sign-in, so the tunnel must refuse
  everybody it does not know. `--gm-url https://OTHER-NAME` gives the Game Master's page a
  name of its own, so that it can have a stricter sign-in. Under the players' name it is
  then not found. The tunnel's operator can read the traffic; the models stay local.
- `--links-file FILE` keeps the secret links out of a service's log.
- The page is plain HTML, CSS and JavaScript served by the table, with no
  outside fonts, scripts or build step.
- Model text is shown as text, never as HTML.
- The server uses Python's standard library, as `net/` does. New text goes to
  the pages over server-sent events.

## The GM page

One extra page for the host: pause the table, edit or retell the last story,
undo a turn, change HP, whisper to one player, and see the dice and the secrets.

The host usually plays a character too (owner's choice, 2026-12-24). So the AI
runs the game alone, and the page opens without secrets. It lists only the party
and visible creatures, without enemy numbers. Hidden creatures, enemy armor class
and hit points, refusal reasons, difficulty numbers and GM-only texts appear only
after a "Show secrets" button that warns first. Pause, undo and retell work
without it.

## Pictures

Built in `table/pictures.py`, with a panel for the GM page in `web/pictures.js`.

- **Who draws:** the home gateway's image route, on whichever of Sirius, Lyra and
  Vega is free. A picture took about 3 seconds in the first tries on 2026-12-24 and
  25, and 16 to 28 when the model had to load or the background model drew it.
- **When:** one at a time, and only started while the table is ready or paused,
  because drawing can unload the chat model. The table never waits for a picture, but a
  story may start later while one is being drawn. When no machine can draw, the GM page
  says so and the GM can ask again.
- **New places** get a picture by themselves, through the background model. While no
  machine is free or the server does not answer, the table tries again after 1, 2, 5, 10
  and 15 minutes, then gives up. A refused key or request ends it at once. The GM can
  switch this off.
- **Secrets:** a picture for the players is described with public texts, visible names
  and told stories only. For a player's own character, the sheet's race, class, gender,
  sex, age and appearance are used too, and the whole party sees that picture: keep
  secrets out of those fields. Code writes the description, not a model. The first picture of
  something is shown at once, which can be switched off. Later ones, and everything
  drawn from secrets or in the GM's own words, wait until the GM shows them.
- **One style text** counts for the whole campaign. Portraits leave out the person's
  name, because the model paints it across the picture, unless it says what they are,
  such as "Goblin Boss". Looks and gender are a guess
  unless the public text or the sheet mentions them.
- **Tasteful only:** sexual words are refused or left out of the description. Nothing
  checks the finished picture.
- **Files** lie in the campaign's table folder, named after their content, together with
  a small database that says what each one shows and whether players may see it. It is
  not in the campaign file, so undo neither loses a picture nor counts one as an edit.
  Only PNG, JPEG and WebP are accepted, and their hidden data is removed.
- **By hand:** the GM can add pictures from their own device.
- **The key** lies in `~/.config/dnd-gm/images.key`, or where `SAKAKI_PICTURES_KEY_FILE`
  says; `SAKAKI_PICTURES_URL` sets another server. Without a key everything else works.

`imgdb`, the first plan for storage, would have made PyQt5 a required install.

Not tried yet: how much a picture delays the next story, and a real refusal followed
by the second try.

## Order of work

Each is its own pull request.

1. Local network only ([#1](https://github.com/seraphinastudios/sakaki-gm/pull/1)).
2. The turn engine, without a window: the five steps, secrets, snapshot and undo,
   the model switch, one retry for broken JSON. It repeats the trial above.
3. The server and the player page: seats, streaming story, dice, party. A command
   on the server's machine prints the invite links until the GM page exists.
4. The GM page.
5. **Play one evening, then decide what comes next.**
6. Pictures.
7. Combat: initiative, conditions, monsters. Quests and recaps on the page.

General fixes can be offered to the original project. The rest goes in new files
where possible, to keep conflicts small. The studio allows squash merges only,
so each update from the original arrives as one commit, and later ones can
conflict again with changes already taken.

## Not covered yet

- Playing from outside the house.
- Speech, in or out: the lab has no documented service for it.
- The shipped spells and equipment look like SRD text but carry no attribution.
  That needs a check before more rules content is added.
