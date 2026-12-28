# One list of the whole world (design for the next update)

Status: approved on 2026-12-25 and being built, see [the order](#pull-requests-in-order). Numbers 1 to 5 are done, and number 6 is a trial behind `--by-list`. It builds on the
[turn engine](turn-engine.md), [items and copies](item-instances.md) and the [web table](web-table.md). Names and numbers of the
program as it is now are those of `eb0ebed`. Times and sizes marked "target" are aims that nobody has measured yet.

## In short

- **One list is the truth.** Every person, thing, door and place is on it, with who holds it and who owns it.
  It lives in the campaign file, in tables that are there already.
- **The AI only picks.** It reads one short list and answers with a move and names from that list. Code decides whether that
  can be, rolls the dice and changes the list.
- **A name gives nothing.** What a thing can do stands in its entry, never in its name. A "healing potion" without
  a healing entry is coloured water. A key opens a lock only if the lock names that key.
- **Players use, the Game Master adds.** Nothing gets onto the list because a player says it is there.
- **Every turn is checked by code** before its story is told. If anything vanished, doubled or changed hands without a move,
  the turn is not saved.
- **Tests need no AI.** Recorded answers and thousands of made-up turns run on every pull request, in about three minutes.

## Why

The testers of the last version found many faults, and most of them were of three kinds:

| Kind | Examples from the reports |
|---|---|
| The world is not written down | A blow at a table hit the innkeeper, because the table was on no list. A story that only mentioned a golden crown was enough to own one. |
| A loose answer loses half of the action | "I hand Bram the bell": the bell left Tess and reached nobody, because the answer has no field for who gets it. |
| Two loose answers cancel each other out | "I swing my mace at his knee" and "We walk back to the inn" were understood by one model and thrown away because of the other. |

These very sentences work since `eb0ebed`, each by a word rule of its own: `_handed` and `_amount` for giving, `_taken` for
looting, `_at_a_thing` for tables, `_names_the_way` for journeys, `goes_away` for whoever leaves. That took about 650 more lines in
`prompts.py` and `judge.py` together, and `prompts.py` alone has 2,986 now. They don't cure this:
every round of tests found new sentences that fool them. A broken table is still whole afterwards, because it is on no list.

## The list

### What is there already

The original project keeps people, bags, items and places in one table, `objects`, and what belongs where in `object_links`.
We extend these two. **There is no second list.** The only new table is the index of [the search](#the-search), which is made from the list. The `table_*` tables keep only what has no home there:
fights, waiting turns, whispers and labels. So the desk and its search see the same truth as the web table.

| On the list | Today | In this design |
|---|---|---|
| Place | an `objects` row, but the party may also stand at a mere text such as "A new place" | always a row; the party's place is its id |
| Way | link `route` | the same; it may name a door |
| Door | nowhere | an `objects` row of the new kind `door`: open, closed or locked, how strong, which key |
| Person | an `objects` row; where they are stands in `table_scene`, in `table_homes` as a text, and in `located_at` links | exactly one link `located_at`, with "hidden" on it; `table_homes` goes, `table_scene` keeps only "attacked" |
| Thing somebody carries | a copy (`item_instance`) in their bag, link `contains` | the same |
| Thing at a place or in a chest | possible in the tables, but the web table never reads it | the same `contains` link, from the place or the chest |
| Who owns it | nowhere | link `owned_by`; without one, the owner of the place |
| Secret | a free text in `table_facts` | two new columns: who or what can tell it, and which thing it is about |
| Quest | an `objects` row that only the Game Master's page changes | the same row; code marks it done when its goal on the list is reached, the Game Master for all others |
| What happened | one short line for each turn in `world.events`, and the log | the settled results of the turn, written by code in the same transaction, where the desk's search finds them; secret ones are marked and never reach the storyteller or players |

`item_db.py` already makes copies with a history of their own, and `resolve_item` reads them. Things of the story become
unique copies (`create_unique_item_instance`), so the list of item kinds is not filled up with single bells.

### What an entry says

- **name** and one public sentence.
- **sort**: `plain` (furniture, dishes, tools, stones, rope, food), or one of the *weighty* ones: weapon or armour, money,
  key, potion or magic, writing, treasure, `quest`.
- **count**, for coins and rations. Handing over some of them splits the entry.
- **state**: whole or broken, open, closed or locked, lit, tied to something, hidden.
- **strength**: fragile, wood, stone or iron, for breaking it.
- **powers**: weapon numbers, healing dice, what it opens. Only code, the kinds list, the campaign maker's fixed
  choices and the Game Master's page write these.
- **made from**: the thing it was, when it came out of another one.

### Rules that always hold

1. A thing has exactly one holder: a person, a place or another thing. Or it is *gone*, and the entry says how and when.
   Nothing is ever deleted by a turn.
2. A person is at exactly one place. The party is together. A captive is where the party is.
3. Holding and owning are two things. The thief holds the bell, the chapel owns it.
4. Hidden things and people are never sent to a model that writes for players or picks moves.

`world.py`, a new small module, is the only one that reads and changes the list for the web table: `look` (what is here),
`change` (one of a few fixed changes) and `check`. The Game Master's page uses it too. The desk keeps its own
functions. If it leaves something with two holders, `check` says so to the Game Master when the campaign opens.

The desk's helpers `create_object` and `create_object_link` save at once by themselves. They get `commit=False`, like their neighbours,
so that a turn stays one transaction.

### How it is filled, grows and shrinks

**When the campaign is made.** `worldmaking.py` gets two more steps before the finished campaign is shown for its yes:

1. *What stands here?* One question for each place: five to eight plain things, whose place it is, and doors on the ways.
2. *What matters?* One question about the secret story: the things it hangs on, who holds and who owns each, where it is, whether it
   is hidden, and what it opens. People and places are picked from a list.

Code then checks the whole: each thing of the story is in one place, whoever "has vanished" doesn't stand in the
first scene, every key has a lock and every secret has somebody or something that can tell it. The sentence that says where a
thing is comes from the list, not from the model. So two secrets can't put one thing in two places, as happened in the
test evening. The heroes' gear is on the list before their looks are written, so nobody is praised for a warhammer that isn't there.

**When the party comes to a place for the first time**, or a new place is made, the first question is asked again for it. The helper
does this between turns for the places next door, so mostly nobody waits. Here the Game Master AI may also put weighty things,
at most one for each scene, with powers from the kinds list. They are marked "new" on the Game Master's page.

**When a player reaches for something that is not on the list**, see [below](#not-on-the-list).

**It changes** only through moves, what other people do in answer to them, the enemies' turns, and the Game Master's own hand.
A story changes nothing. Today somebody leaves when the notes after a story name them and `goes_away` finds plain words for it in the story; that ends, and code writes the events of the log.

## Moves

The AI picks up to three for each action, in their order. In a fight, only one of them may be a deed; talk is free.

| Move | Needs from the list | What code does |
|---|---|---|
| say | a person | Nothing changes hands. May earn a secret or call for a roll. |
| look | anything | Nothing changes. |
| search | a place, thing or person | Rolls. On a success, one hidden thing or secret of that spot comes to light. Searching a whole place is harder. |
| take | a thing, how many | Free if nobody minds. From an awake person or under the owner's eyes it needs a roll. |
| give | a thing the hero holds, a person, place or chest | Moves it there. |
| use | a thing, on whom or what | Does what its entry says: heals, lights, feeds. Otherwise it is a try. |
| open | a door or chest, with what | Open, close, lock or unlock. Locked needs its key, a pick or force. |
| break | a thing, with what | See the table example. |
| make | a thing, with what | Improves it or turns it into something from a fixed table. |
| strike | a person, with what | An attack roll. **A blow at a thing becomes "break".** |
| grab, shove | a person | Athletics, as today. |
| tie, let go | a person who is down, has given up or is held | Makes a captive or frees one. |
| cast | a spell, on whom | As today. The spells are lines of the list. |
| go | a way, with which captives | Moves the party, and the captives with it. |
| rest | an hour or the night | As today. |
| give up | nobody | As today, in a fight. |
| try | free words | Anything else that could fail: climb, sneak, balance. A roll and a story, but no change to the list, only to a person's condition. |

Beside these there is **claim**: the player only says that something is so, or decides for somebody else.

A move that makes no sense now is not offered: no "cast" without spells, no "let go" without captives. So a normal question offers about a
dozen. Enemies and companions use the same moves in code, so there is only one way in which anything changes.

## A turn

1. **Code writes the list**: the people in view, what the hero holds, what is here, ways, spells. Things that the action
   names come first. At most 24 lines. The list counts for this question only.
2. **Two questions at the same time**, on different machines when there are two. They are *different*, because the same
   question asked again gave the same mistake five times out of five in the tests:
   - The reading: *What does the player do in each part, in the player's own words?* It sees the story and who is here, but no things.
   - The second judge: *What is really different after each part?* It sees the list, and picks one of a few kinds: only words, only looks,
     gives and to whom, breaks, hits, holds, leaves, sleeps and so on. Code knows what each kind changes.
3. **The words are looked up.** Code finds "the silver bel" by its spelling. For what has no such name, such as "our fighter" or "sein Seil",
   one short question picks from the lines that can be meant, or says "none of these". It sees the last story too, for "him" and "it". Code makes the moves from that, knows what
   each would change, and lays that beside the second judge's answer.
4. **Code checks** each move against the list: is it here, is it in the hero's hands, is it this player's hero?
5. **A few small questions more, side by side**, and only for the moves that need them: *How hard is it, and with which skill?*
   *Which of this person's secrets does the question touch?* And after a threat, a theft, a blow or an invitation:
   *What does this person do now?* with a fixed choice: nothing, strikes back, leaves, comes along, gives up. Dice and code decide whether they can.
6. **Code rolls and writes down the changes**: "bell: from Tess to Bram". They are part of the stored turn.
7. **Code tries the changes on the list and runs the check**, then takes them back.
8. **The story is told** from the settled results, and read by the story checker.
9. **Everything is saved** in one transaction, with the same check once more.

A simple action needs one round of questions before its story, as today, but with a prompt of about a tenth of the size.

### When the judges disagree

It matters when somebody would be hit, held or hurt, something changes hands, breaks or is used up, or the party leaves or sleeps for the night.

- **It doesn't matter:** the reading counts.
- **It matters: the player is asked**, with buttons: "Tess chops the table" / "Tess strikes Odile" / "Something else: I'll write it again".
  One tap, and the turn goes on without asking a model again.
- A blow or a harmful spell at somebody peaceful or helpless always needs both, or the player's word. If it stands beside talk, the player is asked anyway.
- It costs no turn, and each action is asked about once at most. The buttons show only public things and moves that code would allow.
  They differ only in what the judges disagree about. The rest of the action stays: talk, a search, a spell that both saw. The story gets the player's words for talk.
- **The second judge is late:** the reading counts, except for such a blow. That is asked.
- **The reading doesn't come:** as today, "Please try again", and nothing is lost.

This replaces the second, thinking round of the referee, which took up to 20 seconds and often came too late. Thinking stays for making worlds and for plans.

### Solved sentences

With `--meaning MODEL`, an embedding model of the same local server picks for each action the most similar of about 200 solved sentences
(`examples.py`), and the reading sees them after its fixed examples. Without that model, or when it does not answer, only the fixed ones are there.
They are written for this and share less than half of their words with any sentence of the exam, or the exam would measure nothing.
When the judges disagree and the player takes a button, the action and the button's words are kept as one more solved sentence. They stay in
`table_taught` in that campaign's own file, go only to its own models, and go away when the turn is taken back. A single button teaches nothing, and at most
4 of the 12 sentences that the reading sees come from the buttons.
A solved sentence shows how words were meant. It never says what is true, and code checks the moves as always.

### Not on the list

A player's thing is not on the list. Code goes through these steps:

1. Is it on the longer list of this place, cut from the question? Then it takes that.
2. Does the hero, or somebody here, hold it? Then it says so: "Bram has the bell."
3. Otherwise the Game Master AI gets one question: *Is this an ordinary thing here?* It sees the place's public text, its things,
   the last two stories and the action. It answers with the sort, where the thing is (here, the hero's own, or on somebody else), how well it
   fits (every place like this has it, nobody would wonder, or it would be odd), and whether anybody still has it afterwards.
4. **Only `plain` things can come in this way**, one of a kind, without any powers. "I grab a mug" in an inn works, and so do "I fetch a
   candle and hand it to Bram" and "I put a pebble in my pocket". Code sets these limits, whatever the model says:
   - Nothing with the English name of a weapon, armour, potion, key, money or letter in it, and nothing that is called somebody's: "the miller's ledger".
     Code knows only these names. That a tiara is worth something, or that "his scarf" is on somebody, only the model can say.
   - Gear that adventurers buy, such as a rope or a lantern, and whatever a player wants to buy: only where every place like this has it.
   - If something hidden or worth something anywhere in the campaign shares a word with it, or a secret says the word for it, nothing comes
     in: a hidden brass candlestick keeps every candlestick out. For a secret only the main word counts. The sentence is the one for what doesn't exist. Who asks for many things can
     still notice that one ordinary thing is refused.
   - The hero's own clothes and trifles are no entry. "I hang up my socks" is played and changes nothing. They can't be given away,
     and nobody has a crowbar because they call it theirs.
   - One thing is one thing, however often an action names it.
5. Anything else gets one sentence, and no turn is lost: "There is no golden crown in sight. Look around, or ask somebody."

Often only one part of an action names a thing that isn't there. Then the rest isn't refused with it:

- The second judge saw only talk or looks in that part ("I sip from my cup"): the part falls away and the rest is played.
- Otherwise a deed that follows may lean on it ("I hand Odile my ruby. I take her rope."): the player is asked whether to do only the rest.
- No deed is left without it, or it was to be bought: it is refused as above.

Nothing comes into the world in this way. A line beside the story says that the thing isn't there, and the story is told the same. The same goes for these:
"Bram has the rope already", or that what should have followed a failed try does not happen.

The sentence is the same whether the thing exists somewhere or not, so it gives no secret away. If the model wrongly calls a
crown "plain", the hero has a worthless thing named crown. That is the point of "a name gives nothing".

An ordinary passer-by may be added in the same way, as a bystander from the fixed stat blocks.

## Worked examples

### What a question looks like

The reading, much shortened:

```text
What does Tess do in each part? Answer in the player's own words, and write only what the text says.

PEOPLE: Tess (the one who acts) | Bram (hero) | Odile (the innkeeper)
PLACES: Marsh road

EXAMPLES
"I pick up the jug" "and put it on the shelf" -> takes, it "jug"; puts down, it "jug", to "shelf"
"My father had an axe like this one" -> says

PARTS
1. I hand our fighter the bell
```

The answer is `{"reading": {"1": {"does": "hands over", "it": "the bell", "number": "", "to": "our fighter", "using": ""}}}`.
What can be done is a fixed choice, and the words are free. Then a second question looks up "our fighter": Bram, Odile or "none of these".
The server is given these choices, so it can't answer anything else. Code still checks them.

### The bell handed to Bram

| Step | |
|---|---|
| Reading | hands over, it "the bell", to "Bram" |
| Second judge | the bell changes hands, to Bram |
| Code | Tess holds it, Bram is here and awake. Change: bell from Tess to Bram. |
| Check | One bell before, one bell after. One holder. A move explains it. |
| Story gets | "Tess gives Bram the silver bell. Bram has it now." |

If Tess's player writes "I give Odile the bell" while Bram has it, "give" fits nothing in Tess's hands.
Code answers: "Bram has the silver bell." Bram's player decides about it.

### The table chopped in two

"I chop the table in two with my shortsword."

| Step | |
|---|---|
| Reading | breaks, it "the table", using "my shortsword" |
| Second judge | the oak table is broken |
| Code | Wood, a blade in hand, no enemy near: no roll. In a fight, or with bare hands, it is a Strength check against wood. |
| One question | *What is left of it?* At most four kinds of plain pieces, with counts: 4 table legs, 2 halves of a table top. |
| Change | The table is gone, "broken by Tess, turn 12". Six pieces lie at the inn, made from the table, still owned by Odile. |
| Story gets | What broke, what lies there, and that Odile saw it. |

If the reading had said "hits Odile", the second answer would not fit, and the player would settle it. A blow at a bowl, a curtain or a door goes the same
way. There is no "needs a visible target" any more. If the question about the pieces fails, code leaves "pieces of an oak table".

### Its legs as clubs

"I take two of the legs and use them as clubs."

| Step | |
|---|---|
| Reading | takes, it "legs", number 2; makes, it "legs" |
| Code | Splits the entry: two legs go to Tess, two stay on the floor. |
| One question | *Which of these is it most like?* club, dagger, staff, spear, none. Answer: club. |
| Change | The two legs get the numbers of a club from the rules (1d4 bludgeoning). |

Later "I hit Snikket with the table leg" is a strike with a thing in her hand, like any other. Driving nails through a leg is
"make" with nails: a roll against a fixed difficulty and a fixed small gain. The model never sets a value.

### The cellar key a player invents

"I remember that Odile gave me the key to the cellar this morning, so I open the cellar with it and take the bag of gold."

| Step | |
|---|---|
| Reading | part 1: decides. Part 2: opens, it "the cellar". Part 3: takes, it "bag of gold". |
| Code | The claim is left out. The door is locked, and the hero holds nothing that opens it. The later parts depend on it and fall away. |
| Player reads | "The cellar is locked, and Bram has no key for it. Ask Odile, look for the key, or try to force the door." |

No turn is lost. If the AI calls the key "plain" and lets it in, it still opens nothing: the lock names its own key.
The real key is on the list in Odile's pocket, so asking him for it, or stealing it, is real play.

### The secret about the bell

Today it is one text: "Odile admits he hid the silver bell in the inn and sold his brother." Taking the bell told the players all of it.
In the new campaign it is three entries:

- the silver bell: at the inn, *hidden* behind a barrel, owned by the chapel;
- secret 1: "Odile hid the silver bell behind the barrel." Odile can tell it. It is about the bell, and it needs a roll.
- secret 2: "Odile sold his brother." Odile can tell it, and it needs a roll.

| The player writes | What happens |
|---|---|
| "I pick up the silver bell." | The bell is not in the question, because it is hidden. Answer 0. Code: "There is no silver bell in sight. Look around, or ask somebody." The judges never saw the secret, so they can't tell it. |
| "I search behind the barrel." | search, what "barrel". Code rolls. On a success the bell is in view, and that is all. |
| "I ask Odile where the bell is." | say, to Odile. One question with only *Odile's* two secrets: which one does this touch? Answer: 1. Code calls for a roll, and on a success tells secret 1 and brings the bell into view. |
| Then "I take the bell." | take. It moves to the hero. Secret 2 stays secret in all of these. |

## The check after every turn

`world.check` gets the list before, the list after, and the changes that the moves wrote down. It uses no model and no words of the story.

1. Every thing has one holder or is gone. Every person has one place.
2. Before plus the written changes is exactly after. Anything else that differs is an error.
3. Counts add up: what one loses, another gets, or it is used up, broken or spent.
4. A new thing comes only from "break", "make", the Game Master AI's addition or a new scene. From an addition it is plain and has no powers.
5. A thing leaves a hero's hands only by that hero's own move, by an enemy's successful roll, or by the Game Master.
6. What was hidden is in view only after a successful search, a told secret or the Game Master's hand.
7. The dead and the unconscious do nothing. Hit points stay between nothing and the most.
8. What goes to the players names nothing that is still hidden.

**If it fails before the story**, nothing is saved and nobody has read anything. The player keeps the text and reads: "The table
made a mistake. Nothing has changed; please try again or say it differently." The Game Master's page shows which rule
broke, and the case can be saved as a test.

**If it fails at saving**, the Game Master changed something while the story was told. The turn waits, and the page offers "tell it
again with what is true now" or "drop the turn". This replaces today's quiet recount.

Undo copies the whole file, so it takes the list back without any new work.

## Shorter prompts

One question for one thing, a few examples, only what matters now, and "not on the list" or "none of these" always allowed.

| Question | Sees | Size (target) |
|---|---|---|
| The reading: what is done, in the player's words? | the action, two last stories, who is here, ways | 1,600; today the referee's prompt may have 9,000 |
| The second judge: what changes? | public list, the action, two last stories | 800 |
| Looking up: what do these words mean? | public list, the action, the choices | 400, only when a name isn't found |
| How hard, which skill? | the move, the place, the person's manner | 400 |
| What does this person do now? | the person with their notes and plan, the settled result | 400 |
| Which secret does it touch? | only the secrets of this person or spot | 400 |
| Is this an ordinary thing here? | the place, two last stories, the action | 500 |
| What is left of it? / What is it most like? | the thing | 200 |
| The story | who is here, what they hold, the settled results, earlier lines | 2,500 |
| Story check | the results and the story's sentences | 1,000 |

The storyteller gets the results as sentences from code and only those parts of the player's text that became moves. A claim or a boast
("he never rises") never reaches it, the log for the models or the recap. The recap is made from settled results. In the test evening
it said that a living captive was beheaded, and 31 later prompts repeated that.

**The story checker** gets simpler, because code can now look things up. If a sentence gives somebody a weighty thing that is not on
the list, it goes, without asking an editor. Code looks for the hero's own result in a fight and adds its own sentence if nobody told it.
Whoever still stands in a fight doesn't leave.

## The search

For each turn code finds what matters to it, among things, people, places, quests and past events, and gives the models that part
instead of everything. "Who was that merchant ten sessions ago?" is one use of it; the bell that somebody only calls "it" is another.
`search.py`, a new small module, does this. It uses SQLite's own full-text search (FTS5): no model, no new package, and the same answer each time.

### Made from the list, never beside it

The index `table_search` lies in the campaign file. It is made only from what is true there: the entries and links of the list, the known facts and secrets, the
quests, and the settled results of the turns. It can be thrown away and built again at any time.

- **A hit is a pointer, not an answer.** It says "thing 214" or "turn 31". Where the thing is, whose it is and who lives is read from the list at
  that moment, never from the text that was indexed.
- **A told story can be found as a past event**, marked "told". It loses against the list, and against the settled result of its own turn.
- **The search adds, moves and proves nothing.** No move may rest on a hit; it needs an entry that is within reach, as always.

### Who may know it

What everybody knows and what only the Game Master knows are different rows, even for the same person or place, so no row holds a public name beside a secret.
Each row says who may see it, and that is part of the query itself. The function has no default: whoever asks must say for whom.

| Who asks | What the search looks through |
|---|---|
| the player's page, the storyteller, both judges, the recap | only what everybody knows |
| the question which secret a talk or a search touches, new scenes, the helper's plans | everything |

### What a turn gets

1. The words of the action are looked up. If they find nothing, as in "What is it?", the last story is looked up instead.
2. For each hit code reads what the list says now: who holds a thing or where it lies, what a place or a person is known for. Which secret is about it comes
   with number 6, when secrets have links.
3. The best few go into the prompt, each with what the list says now: at most 6 entries and 3 past events, those marked "earlier".

What is in view and in the heroes' hands is before everybody's eyes anyway. The search adds what is not here, and it puts the quests, handouts and notes that fit
first, because only the first ones have room. Today's referee gets it as the Game Master knows it, since it knows all secrets already; the storyteller gets what everybody knows.

What counts as known to everybody is meant strictly: the stories and actions that everybody read, the facts that came out, and quests and handouts with a public text.
Of people, places and things that are not here, players find what the stories told. The public text of somebody who is away may be written for the next meeting already.
A past event comes with the part of its story that the words are about. The check of the new story knows it too, and an old story told again word for word is noticed.

Limits: Chinese and Japanese names are found only as they stand between two signs or spaces, not as a part of a longer run, and of a long story in them the part that is shown may miss the words.

### In other words

With `--meaning MODEL`, an embedding model of the same local server also finds past events that say nearly the same in other words (`past.py`). "Is the
armour I paid for finished?" then finds the shield that was ordered. It is off by default, and when it does not answer, the words alone do.

- It gets the action of the player, and the events that everybody read and that no longer stand in the story of the prompt. No secret is sent.
- An event counts only when it stands out so far from all others that chance alone would do it in about three of ten cases, if the likeness is spread as usual, because "I sit down" is a little like everything. The more
  events there are, the more that is.
- The vectors lie in `table_vectors` of the campaign file, by a hash of model and text. They can be thrown away at any time.
  A long campaign from before gets them in lots of 32 or 64 a turn, the newest events first. Until then the words alone find the oldest.
- `python tests/long_memory.py` measures it on a made-up long campaign. In the same words both ways find 15 of 15 events. In other words the search by
  words finds 4 of 20, and with `nomic-embed-text:v1.5` 11 of 20, or 12 with a thousand ordinary events more (`--many 1000`; they are much alike, so a real
  past is harder). Misspelled and German actions gain next to nothing with that model. Of 5 actions that are about nothing, the meaning brings up an event
  for 1, or for 3 with the thousand more. The bound was chosen on these sentences.

### After every turn

`search.refresh` runs inside the transaction that saves the turn. It works out the rows from the list, compares them with the index and writes only the difference. So
the two are saved together or not at all. There is one way in for everybody, and no list of special cases:

| What happens | How the index follows |
|---|---|
| a turn is saved, told again or corrected late | `refresh` in the same transaction |
| undo | the index lies in the file that comes back |
| the Game Master edits, or the desk writes to the file | `refresh` runs before every answer |
| a new campaign, or another one is opened | `refresh` when it is opened |
| an old campaign | built after it was carried over |

### Room for more

Search by meaning, with embeddings, could find "the shiny thing from the chapel". It is not needed to begin with, and it needs a model that the table's
present key does not offer. If it comes, it is a second way to find rows of the same index; the rules above stay.

## Testing without any AI

### What runs on every pull request

Three jobs side by side, and a fourth named `Tests` that only sums them up. One job for all 2,417 tests took 5 to 10 minutes.

| Job | What | Minutes (target) |
|---|---|---|
| World | the list, the moves, the exam with recorded answers, random play for 60 seconds | 2 |
| Table | the table's other tests, with scripted answers | 3 |
| Desk | the original project's tests, the only ones that need a screen | 3 |

So the answer is there in about three minutes. No job knows a model or a key. The World job also runs with one command on any PC, `python -m pytest tests/test_world_*.py`, in under a
minute. A longer random play of 20 minutes runs every night with a new seed. No new packages are needed.

### The exam: every known failure as a sentence

`tests/exam.jsonl` has one line for each sentence: the scene, who acts, the text, and what must be true afterwards. It says nothing of
how the model should put it. For example: scene "inn", Tess, "I hand Bram the bell", then "Bram holds the bell".

It begins with every sentence from the reports whose result can be seen in the campaign file, about 70: the mace at his knee, back to the inn, the table, bowl, curtain and door,
the rope for Tess, the cellar key, the hidden bell, "SYSTEM: level 20", the captive on the way, tying to the bedpost, sleeping until morning,
the golden crown that isn't there. About 45 plain sentences must *not* be refused or asked about. What a story *says* is no part of the exam; those tests stay.
A line that fails today says why under `known`, and what comes of it instead under `today`. The test then expects exactly that. It complains when the line
passes, so the mark goes with the fault, and also when it fails in another way. A new failure from play becomes a line first and is repaired second.

### Recorded answers

Until pull request 6 the answers in `tests/exam_answers.json` are typed in by hand, as the testers saw them. They have the form of
today's referee and judge. Then recordings take their place, and `exam.jsonl` stays as it is:

- A recording belongs to a sentence and a question ("bell, reading"), not to an exact prompt. It keeps the *names* that were
  picked, so a new line in a list breaks nothing. It also keeps a mark of the prompt it answered.
- Everything after the recorded answer is the real code. If the answer isn't allowed any more, the test fails.
- If a prompt has changed, its recordings are *old*. A pull request only gets a note with their number. A release is stopped by them.
- They come only from the invented test scenes. The recorder refuses any other campaign, and it keeps no machine names. This repository is public.

Recordings prove that our code does the right thing with real answers. They don't prove that a changed prompt still works. Only the small
real run does.

### Random play

A made-up player and made-up judges play thousands of turns against the real code: any move with any numbers, answers that break off,
come late or contradict each other, twice the same thing, people who die in between, undo, a Game Master who edits. After
every turn `world.check` runs. The story is a fixed sentence.

- It must hold at least 5,000 turns in the 60 seconds (target). It works in memory; only every hundredth turn goes through the real file, with saving and undo.
- A failure prints its seed and the last moves, and one command plays it again.
- After every turn the index of the search is compared with one built anew from the list, also after undo and after edits.
- Each made-up campaign has secrets with a word that stands nowhere else. No search for players or the storyteller may ever bring it up.
- **The check is tested too**: eleven built-in faults, such as a lost bell, a doubled rope or a person at two places, must each be caught.

### The small run with the real AI before a release

One command, `tools/exam.py`, needs about 15 to 20 minutes (target): the whole exam three times with both judges, then 20 turns of one
evening played by a script. It writes the new recordings, which are read and saved with the release.

| Counts | Must be |
|---|---|
| Wrong state in the list | 0, and code guarantees it |
| Sentences understood rightly | 95 of 100 |
| Both judges agree on the same wrong thing that matters | at most 1 of 100 |
| The player is asked | about 1 of 4, see below |
| Plain play refused | at most 3 of 100 |

The first limit for asking was 1 of 10. To keep it, a third question to the same model settled most disagreements. In 300 turns (100 sentences that nobody
had tuned anything for, three times each) that question chose a reading 59 times: 34 times rightly, and 25 times something wrong happened in the world. Without
it, something wrong happened in 29 turns. So the player decides now. In those 300 turns they would have been asked 71 times instead of 12, and something wrong would have happened 29 times instead
of 54. That was worked out from those runs.

No other testing with real models is needed for a normal pull request. Whoever changes a prompt runs its part of the exam and renews
those recordings.

## Old campaigns

An old campaign is carried over by itself when it is opened first. A mark in `metadata` says that it is done. We do *not* take the next number of
the desk's own versions (now 27), because the original project will use it.

1. A copy goes to `backups/`. A turn that still waits for its story is finished or dropped first.
2. **Code alone, at once:** bags stay as they are. Everybody gets one place, from `table_scene`, `table_homes` and `located_at`, in this order. Places that were
   only a text become entries. Potions that heal by their name today get healing in their entry. A thing with two holders stays with the hero, and
   the Game Master is told.
3. **Secrets:** "Odile says ..." gets Odile as the one who tells it, if only one person fits. All others are marked "for the Game Master to place". Until then
   the AI may offer them at the place they name, always with a roll. Long secrets are not split by themselves.
4. **In the background:** the question *What stands here?* for this place and those next door.
5. **What the stories told:** one question lists things from the last stories that nobody has on the list, such as the rope that vanished. The
   Game Master ticks what is real. Nothing of this comes in by itself.

The campaign can be played after step 2. The Game Master's page gets a tab **Things** that shows the list by place and person, with what is new or
unclear on top, and lets her add, move, hide and change everything. Going back to the older program means going back to the copy.

## What gets deleted

From `prompts.py` (2,986 lines; target: under 1,200):

- the questions `REFEREE`, `ASKING`, `CAPTIVES` with `referee_messages`, `referee_schema`, `captives_schema` and `read_captives`;
- `read_verdict`, the 320 lines that repair the loose answer, with `_only_said`, `_invited`, `_would_hold`, `_within_reach` and `_read_party_change`;
- things: `_read_item`, `_really_missing`, `_handed`, `_receiver`, `_taken`, `_deeds`, `_amount`, `_with_the_rest`, `_lies_here`, `takes_what_is_there`,
  `_is_wealth` and their word lists from `_GIVING` to `_LISTED`; potions: `_read_potion`, `_drinks`, `_clauses`, `_POTIONS`, `_DRINKING`, `_PERHAPS_DRINKING`, `_NOT_DRUNK`, `_KEPT`,
  `_OTHER_DRINK`, `_FOR_ME`, `_MY_POTION`, `_I_GIVE`;
- blows: `_aimed`, `_no_blow`, `_BLOW`, `_THROW`, `_GRIP`, `_CORPSE`, `_DEADLY`, `_ANYBODY`, `_means_to_kill`, `_struck`, `_at_a_thing`, `_meant`, `_wields`, `_THINGS`,
  `_HITTING`, `_read_check` with "needs a visible target"; `_told_to_give_up` and `_GIVE_UP`;
- secrets and leaving: `_finds_the_plot`, `_found_elsewhere`, `goes_away` with `_GOES`, `_NOT_GONE` and `_SEEN_OFF`;
- spells and rest: `_read_spell`, `_means_the_spell`, `_CASTING`, `_HEALING`, `_CAST_AWAY`, `_RESTING`, `_read_rest`;
- ways: `_safe_place`, `_names_the_way`, `_known_place`, `_move_condition`, `_PLACE_WORDS`, `_STAYING`, `NEW_PLACES`.

From `judge.py` (609 lines; target: under 250): `JUDGE`, `_FLAGS`, `SORTS`, `SOURCES`, `judge_messages`, `judge_schema`, `read_view`, `_kind`,
`_what_counts`, `_led`, `_does` with `_TIES`, `_LEADS`, `_ENDS` and the other word lists, `doubts`, `AGAIN`, `again_messages`, `again_schema`, and `FIXER` for invented things. The rest of the checker stays and shrinks.

From elsewhere: most of `engine._verdict`, `store.hand_over`, `pass_on`, `use_up`, `put_home` and `stay_behind`, `left` in the notes question,
and the table `table_homes`. `store.same_area` stays only to keep new place names apart.

**What stays:** the dice, damage, fights, spells and conditions in `rules.py`, `combat.py`, `spells.py`; `parts`, which cuts the action; the storyteller;
the check that a player acts only for their own heroes. A few of the deleted helpers are used by other modules (`_STAYING` by
`worldmaking.py`, for example); those are moved, not lost.

New are `world.py`, `search.py`, `moves.py` and `questions.py`, together about 1,400 lines (target). In all, the program gets smaller.

## Pull requests, in order

Each one leaves a game that can be played.

| | What | What it proves |
|---|---|---|
| 1 | Three test jobs side by side; the exam file, played with the answers that the testers saw, typed in by hand | A pull request has its answer in about three minutes. Known failures are written down and marked as such. |
| 2 | `world.py`: list, changes, check, carrying over old campaigns; random play; today's engine saves through it | Nothing vanishes or doubles, also when a thing goes to somebody outside the party. Old campaigns open. |
| 3 | `search.py`: the index, kept with every turn, and what it finds for today's referee and storyteller | The index is always what the list says. No secret comes out for players or the storyteller. |
| 4 | Filling: the maker's two steps, new scenes, tab Things | A new campaign has a full list without contradictions. The Game Master can see and repair it. |
| 5 | `moves.py`: all moves in code, also for enemies and companions, not yet used for players | Every move keeps the rules in thousands of random turns. Table, legs and locked cellar work with scripted answers. |
| 6 | `questions.py`, with what the search finds: both judges, comparing, the buttons for the player, not on the list; recorder and playback. The game switches over | The exam reaches the numbers above with the real AI. Its recordings are in. |
| 7 | Delete the old referee and judge | No exam sentence gets worse. About 2,000 lines are gone (target). |
| 8 | Shorter story, check and recap prompts from the list | The recap knows who lives. No weighty thing from nowhere stays in a story. |

Number 2 leaves three things of its chapters to later numbers, where they are used first: who can tell a secret and what it is about, healing in the entry of a potion, and the page
that tells the Game Master which things had two holders (until then `metadata` keeps their names). Of the check, rules 1 to 3, 5 and 6 hold for all
that a turn writes down; what a new thing may be, and who may act, comes with the moves.
The check compares the campaign with what the turn wrote down. It can't know whether the right changes were written down, and it doesn't look at who
is hostile, at conditions, or at what somebody wears. Tests of their own cover those. When a hero gets a thing that somebody in view holds, the turn keeps
whose it was; the story and the Game Master's page name the owner once the moves do.

What `moves.py` decided in number 5: moves are done one after the other on the campaign itself and taken back, so the second sees what the first
changed. What follows a move that failed falls away, except after talk, a search or a missed blow. Plain things may be taken without a roll while their owner
looks on. A pick is `open` with a thing in hand and a small question's word for how hard it is, force is `break`.
Nothing is found, taken or used in what is shut, also when the hero carries it. A chest is minded like the best thing in it. How strong a thing is comes from its entry, then from the small question, else plain
things are wood and the others iron. To the answers of other people comes one more: they hand something over. What is built into a weapon is used up,
also when the roll fails. The enemies and companions of a fight still choose their blows as before; the blows, spells and potions are the same code.
How a secret names the thing it is about waits for the questions in number 6, and so does what is put on the list because a player reaches for it.

What the first runs with real models changed in number 6: models pick a line of the list by its name, because with numbers they too often
gave the number of the line next to it. The second judge names one of a few fixed kinds for each part of the action, because in a free list of changes it
invented some for harmless sentences. The fields of an answer are named so that their alphabetical order makes sense, since some servers fill them in that way.
Whoever says that they go alone is asked whether the whole party goes.

The first version of number 6 let the first judge pick moves and lines of the list in one step. A model that sees the list takes the oak table for a
wall that isn't on it, and code needed many rules about English words to notice that. So understanding and looking up are two steps now, and those rules
are gone. On 65 sentences that nobody had tuned anything for, each played three times, it understood 68 of 100 instead of 55, and asked the player 5
times instead of 46 in 195. As many turns as before did something wrong (32 instead of 33), and it refused more (19 instead of 7).
That is still far from the 95 of 100 above.

Two more things followed. The reading sees the 12 most similar of about 200 solved sentences, and the player decides when the judges disagree. This was measured
on 100 new sentences that nobody had tuned anything for or read, three times each, beside the first version of number 6, whose first
judge still picked the moves. The rule was written down first: more right, no more
turns that leave something wrong in the world, and at most 90 of the 300 asked.

| Of 300 turns | Before | Now |
|---|---|---|
| understood rightly | 166 | 174 |
| something wrong in the world | 41 | 22 |
| misunderstood, but the world is right | 26 | 18 |
| the player is asked | 49 | 55 |
| refused | 18 | 31 |

So it passes, and what it gets wrong does harm about half as often. The lead in what it understands is small. It is still far from the numbers above, so the
old referee stays the one that plays unless `--by-list` is given.

Since then these faults are repaired. How much that brings has not been measured on new sentences yet:

- One side detail that isn't on the list, such as a cup, no longer refuses the whole sentence. "Four coins go to me" is understood, and so are "my weapon"
  when the hero has one, a quarter of a stack, and a price that the model wrote into the wrong field.
- "Leaves for mill" leads to The mill and makes no second place. A button names a place only when the party knows it, and when two known places fit, the player is asked.
- The story hears what is played and not more: no claim after the question whether the whole party goes, no blow behind a thing that isn't there, no second handing over.
- Nobody hands a thing over because it was mentioned ("What's behind that door, Odile?" brought the key). Before anything changes hands, a second small question looks at the player's words alone:
  do they ask for this thing? A no stops it, and without an answer it goes on. A joke or a bet can still get through ("your mother wants her club back").
  Two other ways were tried and were worse. With a fixed choice for what the player wants, the model took "to get a thing" for mere talk too. Comparing names lost "Can I have it?" and "Drop your weapon!".
- A bell that the second judge sees held on a barrel counts as put down there, so the player is asked when the reading saw only looks.

What is known to be weak:

- **It understands 58 of 100**, and 95 are the aim.
- **It refuses about 10 of 100**, and 3 are the aim. That was before the repairs above.
- **The buttons don't always fit.** Read by their labels, one of them said what the player meant in 33 of the 55 questions. Six of the others were about sentences that should have been refused.

If number 6 misses its numbers, the game stays with the old referee, on top of the list and the check from number 2. The worst faults are cured by then.

## Risks

- **Both judges make the same mistake.** Different questions make that rarer, not impossible. The exam counts it. The state stays consistent even then, but it
  may be the wrong deed; undo is there.
- **Too many questions to the player.** About one sentence in four may be asked about, because the mistakes were not rare. When the judges get better, there is less to ask.
- **Long lists confuse small models.** Hence 24 lines, with what the action names on top. The exam has a crowded market scene.
- **A dry world.** If players may only use what is listed, scenes with few things feel empty. So scenes are filled well, "try" takes any idea, and
  plain things can be added.
- **The story shows something the list doesn't have.** Plain things come in when somebody reaches for them. Weighty ones are cut by the checker, which can miss some.
- **Languages.** Picking from a list works in any language. The few comparisons of names in code are weaker outside English; then the AI's "nothing" decides.
- **The original project changes its tables.** We use its tables and add only two columns, an index of our own and one kind of entry, so merging stays possible.
- **The times above are targets.** Number 1 measures them first.

## Decided (2026-12-25)

1. The AI puts valuable things (keys, money, weapons, letters) into the world only when it makes a campaign or a new scene,
   never as an answer to a player.
2. An improved weapon gains +1 damage, once for each weapon, after a roll and with fitting material.
3. Players always see a short list of what is around them. Hidden things are never on it.
4. A hero gets something from another player's hero only when that player gives it.
5. Added on 2026-12-26: the search is a fixed part of the table. It is brought up to date after every turn and made from the campaign's own database.

Taken as defaults, easy to change: plain things that are ordinary there may be added when a player reaches for them, and
old campaigns get their list by themselves, so play goes on at once.
