# New campaigns, joining players and companions

Status: built, 2026-12-25. Scripted models have played it from a new campaign to a companion who changes
hands; no real model has yet. It extends the [web table](web-table.md), its
[parts](table-parts.md) and the [turn engine](turn-engine.md).

**What the owner asked for**

1. The Game Master creates characters and gives out codes, or creates a whole campaign from
   a prompt.
2. The Game Master gives out one invite for any joining player. New players make their own
   character, and the AI decides how they enter the story and meet the party.
3. The party recruits people of the story. A human at the table can take such a companion
   over; until then the AI plays them.

**What the owner decided:** the GM approves a new character, with a switch to let everybody
in · characters start from an idea or from an empty form · the AI plays companions by itself ·
the story and the dice decide who joins, and the GM can always change it.

## Rules that stay

- Code computes every number and rolls every die. A model only proposes.
- A player acts only for their own characters. The server checks it.
- What is written counts as secret until a public text exists. The host usually plays too,
  so nothing here shows secrets on the GM page without "Show secrets".
- One thread owns a campaign's file. Slow model work never runs on it, except a turn.
- No new dependencies, and nothing leaves the home's own model server.

## 1. Codes

A seat's link and the open invite carry the same kind of code: 12 characters from an alphabet
without look-alikes, shown as `K7QM-2XWD-9HTR`, about 59 bits. That can't be guessed over the
network. There is no lock-out for wrong codes: behind a proxy everybody has the same address,
so one guest could lock out all. The link is `/join/CODE`; whoever has only the code
types it at `/join`. Case and dashes don't matter. A code is first compared as it was typed, because
links from before are case-sensitive. Only hashes are stored.

## 2. Several campaigns

- **Shelf** (`table/shelf.py`): the campaign named at the start stays where it is, as number 1. New ones
  are `campaigns/<number>.db` beside it, each with its own seats, pictures and undo copies.
  `shelf.json`, in the first campaign's `-table` folder, keeps `{next, current, campaigns}`. Numbers are never used twice. If the
  shelf or the current campaign is damaged, number 1 opens and the GM is told.
- **Switching**, under one lock of the app: the old table refuses new work (and the switch is
  refused while a turn runs), the new one opens, the app changes over, the old one stops. If the new
  one doesn't open, the old one goes on.
- **One request, one campaign:** a request takes its table once. Every state names its
  `campaign`, and pages send that number with every change. If it doesn't fit, the answer is 409
  `{"campaign": number}` and the page loads again.
- **The GM stays logged in:** the GM's secret and sessions belong to the app.
- **Players:** the cookie's *name* carries the campaign's number; number 1 keeps today's name, so nobody
  is locked out. Without a seat in the current campaign the page says that another one is being
  played, and keeps looking.
- **`--seat`** on the command line applies to number 1 only.
- **Removing** moves a campaign's files to `campaigns/removed/<number>/`. Number 1 and the current one can't be removed.

### A campaign from a prompt

The GM writes what they want to play, and picks the level (1 to 5) and how many ready-made
heroes come along (0 to 4). Also on offer: the small starter adventure.

- **Everything public comes before everything secret.** When a name, a description, the opening or a
  quest is written, no secret exists yet, so none can leak and nothing has to check for leaks. The
  other way round, with the secret story first, every public text would need a checker that never
  errs. The price: the secret story has to fit a cast that is there already.
- **Stage after stage**, each with its own questions and schemas. Questions of one stage are asked
  at the same time, at most three, and each may go to another machine:
  1. the language of the wish, which every later question names;
  2. title, one public paragraph, the *trouble* (what everybody there says is wrong), 4 or 5 places
     with public texts and the ways between them; without a wish, three words by chance help;
  3. 5 or 6 people: place, preset for the numbers, public look;
  4. the opening with 2 or 3 quests, and the heroes, if wished, through `making.repair`;
  5. **three outlines of the secret story**, with thinking. Each writer sees all that is public and
     gets another kind of story to try. An outline says who is behind it, what they want, what
     happened, a chain of clues, a turning point, two endings, and what happens if nobody acts;
  6. **the best outline**, chosen with thinking: does it fit the wish and the level, does every clue
     lead on, is there a real choice, variety and fun;
  7. from the best one: what each person wants, tells and hides and who is an enemy or hides;
     secret notes for places and quests; and 4 to 8 facts to find out, one for each clue and
     then the answer.
- **Waiting has limits.** 75 seconds after the outlines were begun, the ones that are there have to
  do. If none is there after two minutes, or the judge needs more than 45 seconds, the question is
  asked again without thinking. So a single slow model is enough: it writes fewer outlines.
- **Danger fits the level.** The enemies in one place are together at most as strong as the level
  allows, for example one brute or two weak ones for beginners. The others don't attack on sight.
- **Code repairs** what it can (names, references, sizes, presets) and asks again only when
  something essential is missing. Answers that came are kept. What failed is asked once more by
  itself, and after that by "Try again".
- Each stage is a job of its own in the helper, so the present campaign can be played on. A turn
  ends all running questions at once, and they are asked again after it. A player's idea waits for
  one stage at most: a few seconds, or up to about two minutes while the outlines are written. The
  file is built under a temporary name and put on the shelf when complete.
- The GM sees the title, the public paragraph, the opening and the heroes, then "Play it".
- **Heroes are not in the party.** They wait in `joining.json` until somebody picks them,
  because a fight would wait for heroes without a player.

## 3. Characters and joining

### Making a character (`table/making.py`, `web/making.js`)

One form for the GM, guests and ready-made heroes.

- **From an idea:** one or two sentences → a finished card → "Use this" or "Change details".
  **From an empty form** works without a model. Point buy, skills and spells are behind
  "Change details", so a phone shows little at first.
- **Code owns the rules:** race, background and class from lists; 27-point buy plus +2 and +1;
  the level-4 increase; skills and spells by class and level; gear by class. Hit points, armor
  class, level and proficiency are never read from a form.
- **`repair`** turns a model's proposal into a legal form: it drops what doesn't fit and
  fills up from the class. It never fails and never asks again. **`check`** is strict, for people.
- **Names:** one check for everybody. Refused are the log's own speakers ("GM", "Dice",
  "System"), "Narrator", "none", names with hidden signs or mixed alphabets, and names of people the
  players know. In the prompts every player's line is marked as one, so no name can pass for the GM. A clash with a hidden person is
  solved silently, so it reveals nothing.
- **Look and past** are the player's own claims. They are public, short, and the
  storyteller sees them marked as claims. The referee, who decides, never gets them.

### The open invite

- One per campaign: **Make**, **Replace**, **Switch off**. A device that already has a seat in this
  campaign goes to its table instead. At most 12 seats exist through the invite.
- A guest gives a name and gets a **waiting** seat. It sees the title, the public paragraph
  and its own state, and nothing of the story, the log, the pictures or the events.
- The guest makes a character, picks a ready-made hero, or takes over a companion nobody plays.
- The GM's page shows them: **Let in**, **Send back** with a sentence, **Remove**. Until it is sent
  back, a sent character can't change. "Let everybody in" approves by itself.

### Entering the story

- **Let in** only marks an entry as approved. As soon as the table is ready, not paused and not in a fight,
  **one arrival takes in everybody approved**, so three guests don't cost three rounds.
- The arrival is a turn: first the undo copy, then the people are created with the
  role `arriving`, which counts for nothing. The storyteller tells how they come in and meet the
  others, and must not decide what players' characters say or do, nor confirm what a past claims. Saving
  the turn only changes the roles to `player` and fills the seats.
- Undo and drop bring the entries back as *waiting for the GM*, never as approved, or they would
  come right back in, also while the seat plays a companion. Telling again runs the arrival again.
- When the GM removes somebody who has arrived, their player is back at the form.
- The first arrival in a new campaign uses its opening. If no model answers, the GM can
  choose a plain sentence instead.
- **Who has entered is read from the campaign**, by a random key on the sheet. `joining.json`
  is brought in line at the start and after every save, undo and drop. An entry stays
  until its seat is removed.

### The GM's "New player"

One dialog: the player's name, then a character (idea, form, ready-made hero, somebody of the
party without a player, or a companion). It ends with the code and the link. The character is
approved at once and arrives by the same path.

## 4. Companions (`table/companions.py`)

- **Recruiting:** players ask in their own words. The referee's answer has one field,
  `party_change: {person, change: none|joins|leaves, when: always|success|failure, check}`, like conditions
  today. The judge says who is asked, and then the dice always decide. It is ignored in fights and settled before the story, and the storyteller is told
  exactly who joined, declined or left.
- Who isn't able to join (not here, not in view, an enemy, somebody who gave up without a
  successful check, or a fourth companion) simply declines. The player gets the same words in every case; the
  reason is shown only with secrets. Of all checks, only one such as Persuasion wins somebody over.
- **What changes:** role `companion`; `table_companions(character_id, old_role)`; missing hit
  points become 9; they are proficient with what they carry. Leaving gives back the old role and
  puts them where the party is, which is also their home from then on. An enemy who had changed
  sides leaves as somebody who gave up if the players saw that, and otherwise just does not strike.
  The GM can't send away somebody who lies unconscious. Nobody can send away a companion whom another human plays.
- **Secrets:** a sheet's notes, features and past are left out of what a player "knows", for
  everybody. The referee gets private notes separately, for companions too, so that they can still
  refuse, hide something or betray.

### Who plays them

- **Nobody has their seat → the AI:**
  - *In conversations* they take no turns. The storyteller knows them and lets one of them speak
    or act when it fits.
  - *On request* ("Mira, open this lock"): the referee may give a check to a companion without a
    seat, only outside fights and only if the action names them. Asked like this, they also cast
    their own spells and give their own potions. "They will not" is a valid answer.
  - *In fights*: before a player's turn is rolled, **one** short model call plans for all AI
    companions: `{name, do: strike|heal|spell|potion, target}`. It has one attempt and 8 seconds.
    Code uses a plan while it is still valid, and otherwise strikes as it does today.
- **Somebody has their seat → that person**, on the same page as any player, with the public text,
  the numbers, the known spells and what they carry. The features, the notes, and a race or class that the public text
  doesn't name stay with the GM (`Person.open_data`).
- **One character, one seat.** A claim fails if somebody else was faster.
- **Taking over** goes through the waiting room or the GM's page and needs no arrival. **Handing back:** "Give Mira
  back" on the player's page, the GM, or removing the seat. A guest who played nobody else
  is back in the waiting room at once and can choose again. So is every seat, also one made by hand, whose last character
  is removed from the campaign or goes with an undo.
- **Somebody is away in a fight:** on a companion, the GM's Skip reads "Let the AI play this turn". There is
  no timer, because a locked phone also looks like somebody who is gone. When the seat itself lets go of the
  companion in the middle of their turn, the AI plays that turn at once.
- **After an undo** that takes a recruitment back, the seat no longer has them. After an undo that
  takes a *departure* back, the AI plays them until somebody takes them over again.

## 5. The helper (`table/helper.py`)

One background thread for the app, with a teller of its own. The recap runs through it too.

- **Turns come first:** when a turn begins, the helper gives up its present model call and
  repeats that step afterwards. Otherwise the turn would find the key busy and lose its model.
- Jobs belong to a kind and an owner (campaign and seat). A result whose campaign or seat is
  gone is thrown away. A seat has one idea at a time and 10 an hour.
- `step` and `error` are fixed sentences, because a model's error text can name secret people.

## 6. Interfaces

Everybody builds against these.

```python
# codes.py
new() -> str;  digest(code) -> str;  matches(typed, digest) -> bool
# server.py
App.table, App.campaign, App.shelf, App.helper; App.gm_join(secret), App.is_gm(session)
App.switch(number)                       # Refused while a turn runs or if it doesn't open;
                                         # ShelfError if there is no such campaign
App.remove(number)                       # Shelf.remove, but never during a switch
App.for_each_table(work)                 # work(table) now and for every campaign opened later
App.notice                               # a sentence for the GM page, until the next switch
Request.table, Request.campaign          # taken once per request
App.route(..., who="waiting")            # a seat that has no character yet; "seat" refuses it
# host.py
Closed(Busy); Table.close_for_switch(), Table.reopen(), Table.stop()
Table.when_ready(work)                   # work(engine) on the campaign's thread: ready, not
                                         # paused, no fight. Start a turn with Table.play
Table.look_if_ready()                    # ask the when_ready hooks once more
Table.after_change(work)                 # work(engine) after every save, undo and drop
Table.number;  Table.is_waiting = lambda seat: bool     # set by the joining part
# seats.py
Seats.claim(seat, character), Seats.release(character)   # one character, one seat
Seats.add(name, characters) -> (seat, code);  Seats.new_link(seat) -> code
# teller.py
Teller.ask_json(messages, schema, read, *, max_tokens=700, deadline=None, attempts=2, models=None)
                                         # attempts per model; deadline for everything
Teller.cancel()                          # the running call raises Cancelled
Teller.go_on()                           # cancel() also refuses new calls until then
# helper.py
Helper.start(kind, owner, work, done) -> Job    # work(teller, job), then done(result), both on
                                         # the helper's thread. Busy if this owner has one running
                                         # owner = (campaign, seat); (None, None) survives a switch
Job.state, Job.step, Job.error, Job.cancel();  Helper.find(kind, owner)
Helper.turn_begins(), Helper.turn_ended(), Helper.forget(campaign, seat=None)
# shelf.py
Shelf.list(), Shelf.path(number), Shelf.add(finished_file, title) -> number, Shelf.remove(number)
Shelf.current, Shelf.choose(number)      # App.switch chooses
Shelf.folder                             # build new files here
Shelf.trouble                            # for the GM
# making.py
options(level) -> dict                    # lists and counts for the form
Form                                      # a plain dict, see table-parts.md
check(raw, level, taken=()) -> Form       # strict, raises Refused
repair(raw, level, taken=()) -> Form      # never fails
create(db, form, level, role, key="") -> id     # trusts the form, does not commit;
                                          # key is "join_key" on the sheet
messages(idea, level) -> (messages, schema)     # the answer goes through repair
sheet(form, level) -> dict                # hit points, armor class, final scores for a preview
# gm_actions.py
check_name(name, taken=()) -> name        # raises Refused
known_names(db) -> [name]                 # for ``taken``: never hidden people
make_person(db, name, sheet, role, *, skills, expert, gear, text, commit=True) -> id
# store.py
put_public_text(db, kind, ref, text)      # set_public_text without the commit
# joining.py, file joining.json (mode 0600)
{invite: digest|null, everybody: bool, entries: [
  {id, seat|null, form|null, companion|null, key, state: draft|sent|approved|arriving|in, note, level, invited, hero}]}
Joining.of(campaign_file).add_entry(form, *, seat=None, approved=False) -> id     # also for ready-made heroes
# engine.py
TurnEngine.arrive(entries)                # outcome["arrivals"]; entry: form, level, key
TurnEngine.resume(plainly=True)           # one sentence instead of a model
TurnEngine.store_again(row)               # tell an undone turn again
resolve(..., plans=None)                  # outcome["party_change"]
# companions.py
recruit(db, person), dismiss(db, person)  # do not commit
settle(db, outcome["party_change"])       # the same, for a turn
plan(scene, teller, also=None) -> {id: {do, target}}
# companion_seats.py
free(table) -> [{id, name, text}]         # companions nobody plays
take(table, seat, character)              # Refused or SeatError if somebody was faster
# store.Person
companion: bool                           # in the party without a role like player, also while played
player: bool                              # a role like player, or a seat: load_scene(db, played)
```

Addresses: `/api/gm/campaigns`, `/api/gm/campaigns/{make,again,forget,starter,play,remove,close}`, `/api/gm/invite`,
`/api/gm/joining`, `/api/gm/joining/{letin,back,remove,everybody,plain}`, `/api/gm/newplayer`,
`/api/join`, `/api/waiting`, `/api/making/{options,idea,send,hero,companion}`,
`/api/companion/back`, `/api/gm/companions/{add,remove}`. Making for the GM is the same under `/api/gm/making/…`.

## 7. Parts and order

1. **Foundation:** `codes`, app-wide GM login, one table per request, switching and stopping, `shelf`,
   `helper`, teller limits, `making` with its rules, `Seats.claim`, prompts without private
   sheet texts, code-free hooks (`when_ready`, `after_change`).
2. **Side by side, each in its own files plus small hooks:**
   - **Campaigns:** `worldmaking.py`, `web/campaigns.js`
   - **Joining:** `joining.py`, `web/making.js`, `web/waiting.*`, the join page, arrivals
   - **Companions:** `companions.py`, `companion_seats.py`, the referee's `party_change`, plans in fights, handing over

Each part registers its own addresses and page file, as pictures and fights do.

## 8. Tests that matter

- Switching while something answers, twice at once, and to a damaged file. No text, seat, form or
  late result of one campaign ever reaches the other.
- Models that return broken, oversized, cheating or instruction-like texts, for worlds, ideas,
  arrivals and plans.
- Secret markers in every private text. None reaches a player's page, a waiting guest, a GM page without
  secrets, or what the storyteller takes for known.
- Undo, drop, tell again and restart at every state of an arrival, a recruitment and a takeover.
- Two people using the invite in the same second, one person tapping twice, and the invite replaced
  meanwhile.
- A fight with a companion whose player leaves, comes back and hands over.
- Seats, cookies and campaign files from before this change keep working.
- Every page with the keyboard alone and on a phone's width.

## Not in this step

Player accounts, several campaigns played at once, levelling up, importing characters from other
programs, companions who travel on their own, companions who protect others or fall back.
