# The turn engine

`sakaki_gm.table` plays one action at a time, as the [web table design](web-table.md)
describes. The [server and its pages](table-parts.md) use it; the Tk desk does not.

## What a turn does

1. The **referee** call reads the action and all secrets, and answers in JSON:
   what the action involves, whether it is possible, which checks it needs, who
   strikes back, which facts it could reveal, who comes into view, and where the
   party goes. A second model, the **judge**, reads the action at the same time, see
   [A second pair of eyes](#a-second-pair-of-eyes).
2. **Code** checks that answer. An action that cannot be ends here, see
   [Not for the player to say](#not-for-the-player-to-say). Otherwise code rolls, and works out damage and who falls. Then it
   stores the turn as *pending*.
3. The **story** call gets public text and the settled results only. Then the **checker**
   reads the story and puts slips right.
4. A short **notes** call suggests an event for the log and who left the scene. Code
   writes the event of a turn with blows, falls or deaths itself.
5. Everything is **saved** in one transaction.

A finished story is kept with the pending turn, so a failed save never leads to a
second version of it.

If no model can tell the story, `take_turn` raises `StoryWaiting`. The dice are
kept, and `resume()` tells the story later, also after a restart.
`drop_pending()` forgets the turn instead.

## A second pair of eyes

`judge.py` holds two questions for a second model. `teller.Question` asks each on a line of its own,
and the gateway gives it to another machine when one is free. With one machine it is answered
a moment later. Every wait has a limit, and an answer that is late or broken is dropped.

**The judge** sees public things only. Code cuts the action into numbered parts (`prompts.parts`), and the judge
says of each part who does it, with what, where they have that from and what they get by it. Code draws the
conclusion where it can (`judge._kind`): a key from nowhere is made up, an everyday thing or small change that pays for one is not. So a part is something the character
`tries`, a `result`, a decision for `others`, or a use of something `not theirs`. It also says whether the
action strikes somebody, only proposes something, leaves for another place, gives up or goes to sleep. And
it says whom the player speaks to, who is asked to come along, and which captives are taken along or let go.
An action of more than `MAX_PARTS` (16) steps is refused: the player tells the first part now.

- Both agree: the turn goes on at once. Parts that don't count are left out, and whether they rest is for the
  judge alone to say. Nobody has to think for that.
- Both refuse: it is refused at once.
- The referee refuses it, and the judge took a part out: the referee is asked about the rest alone, as quickly as
  the first time.
- The judge takes every part out: what the referee has no dice for is refused at once.
- They disagree (`judge.doubts`): only one of them refuses, only the judge sees a blow or a journey, it says
  that all is talk, or somebody who still stands is carried off without a check. The referee is asked once more, this time **thinking**, with both views. Its word counts then.
- Only the referee sees a journey or a blow: it is dropped at once. But plain words for a blow at an enemy who
  stands there count although the judge missed them (`prompts._meant`), and so do plain words for going to a place
  that the table has heard of (`prompts._names_the_way`). To ask about a place or to look at it is no journey.
- Nobody could think it over within `THINK_SECONDS` (20): a blow or a journey needs both, and the judge's word counts for
  everything else. What only the referee refused is then played as talk or a plain try, without dice.
- The referee gives no usable answer, but the judge sees no blow: the turn goes on with the judge's view.
- No judge within `JUDGE_SECONDS` after the referee: the referee's answer stands as it is.

**The checker** gets the story as numbered sentences and the settled facts as numbered lines: what the
dice said, who is there and how they are, what the heroes carry. It says of each sentence who acts, what valuable
thing somebody gets, and whether it is fine. Most stories end there. Code drops slips it cannot follow, such as
an "absent" person who is there (`judge._holds`). For the rest it asks once more, thinking: is the sentence really
wrong, and what should it say? Some slips code finds by itself: whoever lies unconscious by then does something, or another
player's hero talks. Such talk just goes, without the editor. When somebody goes who isn't there, so do their words. The players have read the story by then, so the event `corrected` changes only those
sentences on the pages. `judge.corrected` refuses a correction that is long, brings in a
new name or a number, gives one person's deed to another, says something twice, contradicts the dice, or changes more than half of the story. Each story is checked once.

The turn waits `CHECK_SECONDS` for the check, because the notes come after it. When it takes longer, the turn is saved and
only what code knows is noted, without a model. Reader and editor together have `LATE_SECONDS`. The correction still arrives,
unless something else has happened: the next story, an undo or an edit ends the check. A refused action does not. The pages load the
log again then, because they may show the next turn already. The picture of a turn waits for the check. Undo takes a late correction back with its turn; it is
not somebody's edit.

Three things belong together here:

- **Plans.** The judge and the checker never see the secret [plans](#plans-between-the-turns). The checker gets the
  signs that the storyteller was told, so that it takes none of them for a slip. While a late check runs, nobody plans: the
  plans follow the story as it stays.
- **Whoever plays several heroes** may say what each of them does. In a fight each has a turn of their own.
- **Companions and arrivals** have no action of a player, so there is nothing to judge. Their stories are checked like all
  others, and of somebody new the checker knows what the storyteller knows.

### How many questions at once

A key may allow only a few questions at the same time, so at most four run:

| When | Questions |
|---|---|
| A turn | the referee, the judge and the late checker of the turn before; later the notes or the checker |
| Between turns | one late checker, and one of the helper: plans, a recap or a player's idea |
| A new campaign is made | three of the helper (`worldmaking.AT_ONCE`), and one late checker |

A turn ends the questions of the helper before it begins its own, and the late checker before its story.
After a server error or a lost connection, a question is sent once more to the same model. Before that
every line waits 7 seconds, once: the gateway needs up to 5 to notice that a machine is gone.

A teller without `aside()` has no second line: then the referee decides alone and nobody checks the story.

## Who is who, and what is so

Small models lose track of people when the prompt leaves it to them. So code says it:

- **Everybody by name.** The story is told in the third person for everybody. Older stories
  said "you" to whoever acted. Each such line says who that was, and the opening means the whole party.
- **An action is a wish.** When a blow leaves its target standing, sentences of the action
  that boast of more ("he never rises") don't reach the storyteller.
- **The truth stands beside the story.** Each story in a prompt carries a short
  `[Settled: ...]` from the dice: who fell, who stayed up, where the party went. This also works for
  turns from before. A recap that calls somebody in view dead who lives is put right in the same way.
  The recap is written from the stories alone, never from the players' own words, and code cuts a sentence that
  kills somebody who lives (`prompts.true_recap`).
- **How it ends.** The storyteller's prompt closes with the place and everybody's state in
  plain words: still up, unconscious but alive, or dead. If a story still lets somebody fall
  who stands, calls somebody dead who breathes, or forgets who fell or where a journey led,
  `prompts.amend` adds a true sentence. It does so, too, when somebody runs off who still stands in the fight.
- **The player's own blow is told.** When a story leaves out what came of it, code puts one plain sentence first
  (`prompts.own_result`).
- **No empty end.** Closing sentences in which somebody only stands and waits, or the place holds its
  breath, are cut from a long story. The page replaces the text when the story is complete.
- **Talk is no deed.** What the judge calls a mere question or proposal ("should we go back?") moves nobody, strikes
  nobody and starts no rest.
- **Another hero decides for themselves.** "Bram, open this" is talk. If nothing else is in the action
  and nobody else could answer, code tells that turn without a model, because models let Bram obey.
  "I ask Bram whether" and "I tell Bram that" are talk, too. "Bram opens this", from somebody else's seat, is refused.
- **No invented looks.** Somebody without a public text is marked as not described yet. The GM page says
  so, too.
- **No echoes.** Sentences of pure mood, and ones that repeat an earlier phrase without naming
  anybody, are left out of the storyteller's prompt, or it copies them every turn. Three words that three stories
  have in common are named as worn out. The words of quests and of what the players know never are.
- **No story twice.** When a story copies three sentences or half of itself from an earlier one, it is told once more
  without the old one in the prompt (`prompts.repeated`).
- **The newest story counts most.** When the story is too long for a prompt, the oldest lines go (`prompts.newest`).
- **Nothing from nowhere.** The prompt closes with: the party got no money, key, weapon, map or treasure beyond
  what is settled. Things of the story have their own way in, see [below](#things-of-the-story). Everyday things such as a lantern may change hands. Whoever is hurt and had no rest or healing is "no better than before".

What a player means is for the judge to say, in any language. A few English word rules are left, for potions, spells
and blows at somebody who lies there, because hit points, items and lives hang on them.

## Not for the player to say

Players say what their hero tries, and never what comes of it.

- **A refused action is no turn.** `take_turn` raises `TurnRefused` with one plain sentence from code. Nobody
  tells it, no line of it is kept for the models, and it costs no turn in a fight.
- **Declared results** ("I fall ill and die", "Odile gives me her purse", "I find a golden cup") don't count.
  The judge marks such parts, and an action that holds nothing else is refused.
- **Others act for themselves.** A part that begins with somebody in view who falls, dies, gives or yields ("Odile drops dead") is never the
  hero's own try, whatever the judge says, unless the hero speaks to them. Questions and remarks ("Odile has a key") are left alone.
- **The rest of the action happens**. `outcome["does"]` holds what counts, and only that reaches the models,
  now and in later turns. It is `None` when all of it counts. The page keeps what the player wrote. When
  nothing is left and no dice were called for, the action is refused.
- **Things nobody has told of.** Money, keys, weapons, powers and the like cannot be taken or used before
  a story or a sheet of the player's heroes names them (`not theirs`). Money may be spent or offered without that, whatever
  the sum: no sheet changes by it, and what the other side says to it is told. To pay for something everyday is a try, too, but nobody just buys
  money, a key, a potion, a map or a weapon. To ask somebody for a thing is only talk. The player hears that they can look or ask first.
- **The reason is checked.** "That is for somebody else to decide" needs somebody else in the action.
- **What a hero missed stays missed** for that hero at that place, until the party leaves or rests. Another hero
  may look, and the same hero may look for something else. A later roll is made as usual and finds nothing, as it
  does where nothing is hidden, so it doesn't give anything away.
- **One turn, one blow**, or as many as class and level give (`rules.blows_at_once`). Two light weapons give two.
- **A friendly word is no blow**, "we are back at the inn" is no journey and "I check the stable" leads to no other place:
  a blow or a journey that only the referee sees is dropped.

## What code decides, whatever the model says

- A player acts only for the characters in `controls`.
- An action that involves an attack needs an attack roll, and travel needs a place.
- A blow at a door or a table is a try of strength. It hurts nobody who stands beside it and starts no fight.
  "I duck behind the barrel and attack" is still a blow at the enemy whom the referee names.
- To call on an enemy in a fight to give up is a roll of Intimidation, when the words are said to them ("Drop the club!"). "I drop the torch" and "I won't give up" are not.
  A journey that only the referee sees in it doesn't stop the roll.
  To find what a quest or a secret is about is a search.
- In a fight, the referee's attack also counts when the judge sees none, if the action brings the hero's weapon down on somebody ("I drive my longsword into Wren").
- Outside a fight, only enemies strike back, and a captive only when somebody strikes them. Someone who fell
  or is out of view does not. When nothing was rolled and the party did not pass them, only somebody strikes who has
  fought the party before, or whose notes speak of attacking. Write "attacks on sight" there for a guard who does.
- An item the character does carry is never "missing".
- A fact or a person tied to a check appears only with that result. If the link is
  unclear, nothing is revealed. One action reveals at most three facts. A fact that begins with "Odile says"
  needs Odile there and a talk. Sneaking, strength, blows and sleep earn no fact that
  needs a roll, and one roll earns at most one. At a recorded place, a fact that ends with the name of another known or recorded place, "(Old Mill)", stays secret.
  One that only speaks of another place, such as a tunnel from here to there, belongs here.
- Plain walking always gets there. Only a roll that stands in the way, such as
  sneaking or climbing, can stop it.
- The name of a new place keeps only words the players have already seen, common
  words for places, and exits. The GM page also gets what the referee wrote.
- Whoever the last two stories at this place named can be attacked, unless the GM
  keeps them hidden.

Bonuses, proficiency, damage and difficulty numbers come from the sheet and the 5e
tables. Armor class is the number on the sheet; worn armor is not worked out. A 20
always hits and doubles the dice; a 1 always misses.

Two characters with the same name are called "Goblin" and "Goblin 2" at the table,
in the order the players meet them, and keep that name until the party moves on.

`store.set_home` says where somebody waits, openly or hidden. Whoever waits openly at
a place comes into view when the party arrives, whatever the referee says. Whoever is
left behind waits where they were. The note-taker names who went away in a story, and code believes it only when a sentence outside of
quotation marks says so by name ("Odile hurries out.", `prompts.goes_away`, in English only). Known limit: small note-takers often name
nobody. Whoever left then stays in view until the GM sends them away, because code alone lets nobody go. Those who do go wait at the place they had, or else where
they were last seen, so the party can meet them again. Whoever meets the party on its arrival stays,
whatever the notes say. Whoever
was sent away by the GM waits nowhere, even if the desk recorded a place
for them. They stay away until the GM or the story brings them back. Whoever waits
elsewhere doesn't turn up by themselves: the players have to name them.

**Taken along:** an enemy who lies unconscious or has given up comes along from the moment
somebody ties, carries, drags or leads them, until somebody lets them go ("we leave him here"). The judge
says which it is, and without the judge the referee. A captive who is healed or wakes up is still a captive.
With a blow or in a fight nobody is taken along unless a part of the action without a blow says so ("and I tie him up", "and take him prisoner").
Whoever still stands and is nobody's captive is not taken along, and the storyteller hears so.
Everybody else who wants to come joins the party, see [Companions](#companions).

"Back to the inn" leads to the inn the party knows, by its full name, when only one fits.

### Things of the story

A stolen bell or a letter is on nobody's sheet, but the story hangs on who has it. The referee's `item` says when such a
thing changes hands. Code (`prompts._read_item`) lets the party get only what lies there: the place's text or a story told here shows it, or this very
action brings a secret of this place to light that speaks of it. A thing never brings a secret with it. What somebody wears, holds or hides takes
a check that succeeds, and money and potions never come this way. The thing then lies in the hero's inventory, so every later prompt knows it
and undo takes it back.

"I hand Bram the rope" moves the rope to Bram, whatever it is and whatever the referee says (`prompts._handed`). Only the player's own heroes
give, and whoever acts gives first. The words must be plain: "I give Bram a hand on the rope" and "I offer to give" move nothing.
Of a stack, as many go as the player says: the number right before the name ("five arrows"), all of them for "all" or "my arrows",
otherwise one, also of "half my arrows", and never more than there are (`prompts._amount`). If the other hero carries the same thing already, that stack grows. The storyteller hears the number that moved. To somebody outside the party goes only what came from the story. When it isn't clear who gets it, the hero keeps it.

"I take Wren's greatclub" moves it to the hero when Wren lies there or has given up (`prompts._taken`),
the whole stack for "Wren's arrows" or "all", as many as the player names, and one of anything vague ("a few arrows"). One thing changes hands
in a turn: when the action lists another of the same owner, the storyteller hears that it stays. Taking needs no roll, so a roll for something else in the action doesn't stop it. To pick up what the place's text, a
known fact or a story shows here is never refused as made up. Everyday things such as a lantern are still not recorded.

A secret that needs a roll gets one: when the referee names it for a fitting question or look but forgets the check, code adds Persuasion or
Perception.

## Falling and getting up

- A party member at 0 hit points is unconscious and makes death saves in code: three
  successes and they are stable, three failures and they are dead. A 20 gets them up
  with 1 hit point, a 1 counts twice, and so does a critical hit while down. One blow
  that goes below zero by their full hit points kills at once.
- Outside a fight every turn of the table is a death save for whoever is dying. The
  player of a fallen character can also act, which makes that save. A stable one wakes
  with 1 hit point the next time their player acts.
- Any healing brings them back, and so does the GM who sets their hit points.
- Everybody else lies unconscious at 0, alive and out of the fight, until they are healed.
  They die from a deliberate blow at somebody who lies there ("I finish him off"), or from one blow
  that goes below zero by their full hit points. Whoever fell in a turn from before this rule is dead, as the
  table was told then, unless the story speaks of a captive since. The GM can set hit points to undo it. Without hit points on the sheet they have
  9. A party member without hit points on the sheet cannot be hurt, so fill them in.
- An item with "potion" (or elixir, draught, vial, flask) and "healing" in its name
  heals: 2d4+2, or more for greater, superior and supreme ones. It is used up.

## Spells and rests

`spells.py` knows about 55 common spells up to level 5: attack or saving throw, dice,
targets, concentration and the condition they cause. A character can cast what their
spellbook links and what the text under `spells` on the sheet names. Slots follow class
and level, with warlocks and mixed classes; a class of the campaign's own counts as a
full caster. The lowest free slot is used unless the player names a level.

- An unknown spell, or one without a slot left, is refused. Cantrips are free.
- Any other spell of the campaign's catalog can be cast too. It uses its slot, and the
  story tells what it does, but it hurts and heals nobody.
- The player's own words count for more than the referee's `spell` field. Everyday
  words such as "fear" or "aid" are only a spell when they are what is cast.
- Concentration ends with the last condition it holds up. Spells that hurt again every
  round, such as Moonbeam or Witch Bolt, strike once here and need no concentration.
- A short rest spends hit dice as far as they are useful. A long rest restores hit
  points and slots, ends conditions and gives half the hit dice back. The referee and the judge both have to see the
  rest, or the referee when it thought it over. Nobody rests while an enemy is in view.

Not covered: preparing spells, spells cast by enemies, components, distance, areas and
friendly fire (an area hits only friends the player names).

## Conditions

Prone, poisoned, restrained, stunned, unconscious, frightened, blinded and grappled
change rolls the usual way; so do the blessings of a few spells. Advantage and
disadvantage cancel each other out. The referee may add either for something in the
story. They end by getting up, a saving throw at the end of the turn, a number of
rounds, a struggle (Athletics or Acrobatics), the end of concentration, or a spell.
`store.set_condition(db, id, name, on)` is the GM's own hand and lasts until it is
undone or a long rest.

A shove, a grab, sand in the eyes or a threat is a check that causes a condition, not
an attack. Threatening a bystander neither starts a fight nor makes them an enemy. An enemy at half hit points or less can be talked into giving up; one who is
better off is only shaken for a round.

## Fights

- The first blow between the sides starts a fight. Whoever struck it has had their
  turn; everybody else follows by initiative. Newcomers join at the end of the round.
- Only the character whose turn it is can act. Others are refused before any model is
  asked.
- A plain "I attack" goes to the only enemy in view. With several, or when the referee
  aims a blow or spell at somebody who is already down, the action is refused:
  the sentence says so and who still stands. It never names anybody out of view. When the action holds something else, such as a
  potion, that still happens, and a line among the dice says whose blow did not.
- After a player's action, `combat.py` plays on until the next player who can act:
  enemies and allies without a player strike with their hardest weapon at whoever just
  hurt them, or at anybody standing. The dying make their saves, the stunned lose
  their turn. One story tells it all.
- An ally with a seat gets turns like any player. The table sets `engine.played`, the
  ids of all characters with a seat, before each turn.
- The fight ends when one side is down, out of view or has given up, or when every
  character with a player is dead. Leaving the place
  costs a blow from every enemy, and the whole party goes. A player gives up by saying
  so ("I surrender"), which the judge has to see; enemies then leave them alone until they strike again.
- `engine.skip_turn()` passes over somebody who is away. For a companion the game plays the
  turn instead. `engine.end_fight()` calls the fight off. The addresses are `POST /api/gm/fight/skip` and `/api/gm/fight/end`.

What happens to people is stored with the turn as small changes, in order. They are
applied again to whatever the campaign holds when the turn is saved, so the GM can
edit hit points while a story waits.

## Companions

`companions.py` holds joining, leaving and what companions do in a fight.

- The referee's `party_change` says who would join or leave, outside fights only. Code
  checks whether that can be (`read_verdict`), the dice settle it (`rules.resolve`), and
  `outcome["party_change"]` holds `joins`, `leaves`, `declines` or `stays`. The reason, `why_not`, is
  only in the verdict, which is secret. `companions.settle` changes the campaign with the rest of the turn.
- A companion without a player makes a check only when the action names them, outside a fight.
  They cast a spell or give a potion when the action speaks to them ("Odile, heal me").
  In a fight, the referee's checks for them are left out, and the player's action still counts.
  An action that only orders them about is refused then and costs no turn, because they have turns of their own.
- "Odile, will you travel with us?" is the asking itself. The judge sees it in any words, and then a check such as
  Persuasion always decides, an easy one when the referee says that they gladly would. Whoever nobody asked does not join. The checker
  knows how it ended, so nobody promises in the story what the dice refused. Code sees plain words of this kind
  by itself (`prompts.asked_along`), and the party sets out only after the answer. The same words said to
  another player's hero win nobody over.
- A captive who joins is no captive any more. Later prompts say beside the story who joined, left or declined.
- In a fight, `companions.plan` asks one short question for those who act before the next player, if there is
  anything to choose. Whoever can only strike picks the enemy who is worst off. A plan that is missing, broken or out of date becomes a strike.

## Preparing a campaign

Everything already written counts as secret, except:

- the numbers, skills, spells and item names of the players' own characters;
- the names and condition of allies and of everybody in view, and the weapon
  somebody attacks with;
- the names of places and exits;
- the shared log, including what the desk wrote there earlier.

A character belongs to the party when the role holds nothing but words like player,
protagonist, ally, companion or party member. "Ally of the marsh king" does not.
Without a word like player, they are a companion (`Person.companion`), also while
somebody plays them.

The `notes`, `features` and `background` on a sheet go to the referee only, for everybody.
A player still sees the features of their own character, but not those of a companion:
`Person.open_data` is what a companion's player and the storyteller get of the sheet.

The public text of a player's character is what the player says about them. The storyteller
gets it marked as a claim, and the referee, who decides, never gets it.

With `sakaki_gm.table.store`:

- `set_public_text(db, kind, ref, text)` sets what the players know about a
  character, place, quest or note, or about the world (`"world", "prompt"`).
- `add_fact(db, text, needs_roll=False)` adds a secret that can be revealed.
  Without facts, people in the story have no answers to give. With `needs_roll`,
  asking nicely is never enough. The referee reads the oldest open facts first,
  about 2,000 tokens of them, so keep the list to what matters now.
- `set_present(db, character_id, visible=True)` puts someone on the scene.
  `visible=False` hides them from everybody but the referee.

The Game Master page does all of this too.

## Arrivals

`arrive(entries)` brings new characters in, all with one story. It is a turn without a player's words
and without the referee. The people are created with the role `arriving`, which counts for nothing,
and become players when the turn is saved. `drop_pending()` takes them out again and keeps
what the GM changed meanwhile. `resume(plainly=True)` tells an arrival in one sentence of
code's own. `store_again(row)` lets an undone turn wait for its story once more; an arrival
creates its people anew. Nobody arrives during a fight. The rules under
[Who is who](#who-is-who-and-what-is-so) hold here too, and nobody of the story leaves meanwhile.

## Plans between the turns

While nobody acts, a thinking model plans ahead (`plans.py`): what up to three people here want and
do next, and one thing that could happen soon. It is asked once after each told turn, never in a fight,
where code moves everybody.

- **A plan is an intention, not a fact.** The referee reads all of it and may let it come true with its usual
  means: somebody hidden appears, somebody tells a secret, an enemy strikes back. Code and dice decide as always.
  Plans of people who are no enemies stand once more behind the action, because small models heed that place most. Enemies
  are left out there: naming them made models strike back at harmless words.
- **The storyteller gets only signs**: what everybody in the room could see or hear, for people in view, once,
  and not when the party travels or blows fall.
- **Code checks** that a plan is for somebody who is here and awake, that no new names, no numbers and
  nobody dead are in it, and that no player's character acts. A sign may name only people the players know, and use
  no longer word that only the secrets have. A second question then finds invented things, and signs that tell a blow or a
  secret. Without its answer nothing is used.
- **Notes the story has overtaken**, also in the recap: the model only points at a sentence and a person. What is true instead,
  code says from its own state, and nobody's text is rewritten. This lasts while the sentence is there and the state is the same.
- **When they end.** Plans count at the place they were made for, for three turns at most. The table `table_plans` holds the last ones with
  the key of their telling, so an undo brings the older ones back, and an answer that comes too late is thrown away.
  They don't count as an edit when a turn is undone.

A failed or missing answer only means a turn without plans. Languages that write all nouns with a capital letter
get few plans, because each of them looks like a new name. Stories in Chinese or Japanese get no signs.

`tools/try_plans.py` plays one calm scene with and without plans.

## Undo

A copy of the campaign is kept in `turns/` next to the campaign file before each
of the last ten turns. `undo()` restores the latest one. If anything was edited
during or after the turn, it raises `ChangedSinceTurn` and names the tables;
`undo(lose_edits=True)` goes ahead. The replaced state is kept in `backups/`.

## Models

`Teller` takes a list of models. It moves to the next one when a model says
nothing for 30 seconds, refuses or breaks off, and stays there for five minutes.
It also moves on after two slow starts in a row, because one slow start may only be
a model being loaded. When several machines share a model's name, list that name
twice: the second try can land on another machine. A key that the server refuses stops it at once.

`ask_json` also takes `deadline` (seconds for everything together), `attempts` for each
model and `models` (how many may be asked). `cancel()` ends the running call from another
thread with `Cancelled`, also at the server, and refuses others until `go_on()`.

`ask_json(..., think=True)` lets a model think first: `reasoning_effort` "none" becomes "low", and the answer
gets more room. Models without `@none` stay as they are. Thinking takes some 4 to 15 seconds more, so give
a deadline and have another way.

`Question(teller, work)` runs `work(line)` beside whatever else goes on; `line` is a teller of its own. `wait(seconds)`
gives the answer or None, `later(then)` calls `then(value)` when it does come, and `drop()` ends the call.
`teller.aside()` gives a second line with the same models.

The texts of `NoAnswer` and `StoryWaiting` name models and errors. Show them to the
GM only; the text of `TurnRefused` is fine for players.

`renew_recap()` sums up the next thirty lines as a chapter of the recap. A prompt shows the newest chapters that fit; the search
finds what is older. One recap that was renewed again and again filled up with the oldest events and took in nothing new. The table does the same through its
[helper](table-parts.md#threads) after a turn.

To compare models on a short scene with a throwaway campaign:

```bash
python tools/try_table.py --url http://127.0.0.1:11434/v1 --model qwen3:14b@none
```

`tools/try_fight.py` does the same with a fight. `tools/try_who.py` plays two heroes from two
seats and tempts the storyteller to mix people up. It counts the slips for each machine. With `--cheeky` it
plays single actions that try to get past the referee, with plain ones in between. `--alone` leaves out the
judge and the checker, to compare. It also counts the seconds until the first words.
