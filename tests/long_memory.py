"""How well does a table remember a long campaign? Past events, and actions that are about one of them.

Every event is told once, long before the last forty lines. An action names the event it is about. ``kind`` is
how the player says it: in the same words, in other words, misspelled, or in German. Several events are
alike on purpose. Run it with ``python tests/long_memory.py``: no model is needed for the words.
"""
from __future__ import annotations

import sys
import time
from collections import defaultdict
from pathlib import Path

EVENTS = {  # name: (who acts, the action, the story)
    "miller-debt": ("Tess", "I ask the miller why he is so sad.", "The miller admits that he owes sixty silver to a tax collector named Orvik, and that his mule was taken as a pledge."),
    "baker-debt": ("Bram", "I chat with the baker.", "The baker laughs about her oven. She lent her cousin ten silver last winter and never saw it again."),
    "well-voice": ("Tess", "I lean over the old well.", "From deep in the well a child's voice counts to seven, then falls silent. The bucket comes up dry."),
    "well-coin": ("Bram", "I throw a copper into the fountain.", "The copper sinks between lily pads. An old man says that wishes made here come true on market days."),
    "tower-light": ("Tess", "I watch the hill.", "At midnight a green light burns in the ruined tower, although nobody has lived there for a century."),
    "lighthouse": ("Bram", "I talk to the keeper of the lighthouse.", "The keeper has not left the rock in nine years. He asks for tobacco the next time they come."),
    "red-ring": ("Tess", "I search the drowned man.", "On the drowned man's finger sits a ring with a red stone and the letter K engraved inside."),
    "blue-ring": ("Bram", "I look at what the peddler sells.", "The peddler shows a ring with blue glass. It is worth nothing, and she says so herself."),
    "wolf-spared": ("Tess", "I lower my bow and let the wolf go.", "The grey she-wolf limps into the ferns. She looks back once, then she is gone."),
    "wolf-pelts": ("Bram", "I count the furs.", "Twelve pelts hang in the trapper's shed. He sells them in the city before the first snow."),
    "bridge-toll": ("Tess", "I refuse to pay the toll.", "The troll under the bridge lets them pass for a riddle, and swears that next time it will cost a finger."),
    "bridge-broken": ("Bram", "I test the rope bridge.", "Two planks snap and fall into the gorge. The rest of the rope bridge holds, but only one at a time can cross."),
    "priest-lie": ("Tess", "I ask the priest about the missing chalice.", "Father Aldous says he locked the chapel himself. His hands shake, and there is candle wax on his sleeve."),
    "priest-burial": ("Bram", "I help to dig.", "The priest thanks them for the grave. The widow puts a wooden bird on the coffin."),
    "duke-pardon": ("Tess", "I kneel before the duke.", "The duke pardons the poachers, but he wants to see the party at court before midsummer."),
    "duke-hound": ("Bram", "I pet the dog.", "The duke's old hound rolls on its back. The servants say it bites everybody else."),
    "smith-order": ("Tess", "I order a shield from the blacksmith.", "Hilde takes five gold in advance and promises that the shield with the heron will be ready in ten days."),
    "smith-fire": ("Bram", "I work the bellows.", "Sparks fly up to the roof. The apprentice has burned his arm and will not say how."),
    "map-half": ("Tess", "I unfold the parchment.", "It is the left half of a sea chart. An island is marked with a skull, and the edge is cut clean."),
    "map-tavern": ("Bram", "I study the painting over the fireplace.", "The painting shows the coast with ships that never existed. The innkeeper's aunt painted it."),
    "poison-soup": ("Tess", "I smell the soup.", "It smells of bitter almonds. The cook has vanished through the back door and left her apron behind."),
    "soup-prize": ("Bram", "I enter the cooking contest.", "Bram's leek stew wins second place and a ribbon. The judge asks for the recipe."),
    "twin-secret": ("Tess", "I ask the captain about her scar.", "Captain Imre has no scar. It is her twin sister who has one, and who wears her uniform on Sundays."),
    "captain-ship": ("Bram", "I ask when the ship sails.", "The Sea Swallow leaves with the morning tide, with salt and barrels of herring for the north."),
    "ghost-bride": ("Tess", "I speak to the woman in white.", "The dead bride cannot rest until somebody brings her veil back from the crypt of her own family."),
    "wedding": ("Bram", "I dance at the wedding.", "The fiddler plays until dawn. The groom loses a shoe, and everybody drinks to the couple."),
    "tunnel": ("Tess", "I knock on the cellar wall.", "Behind the wine rack it sounds hollow. A narrow passage leads under the street to the old customs house."),
    "mine-shaft": ("Bram", "I climb into the mine.", "The shaft ends in black water. Somebody has written the names of nine miners on the wall."),
    "letter-seal": ("Tess", "I break the seal and read.", "The letter tells somebody called Wren to have the bridge guarded on the night of the new moon."),
    "letter-love": ("Bram", "I give the letter to the seamstress.", "She blushes, reads it twice and hides it in her thimble box. She will not say who wrote it."),
    "oath-orc": ("Tess", "I offer the orc chief peace.", "Chief Gorrak breaks an arrow in two and gives her one half. Whoever shows it may cross his land."),
    "orc-drum": ("Bram", "I listen to the drums.", "The drums come from the east tonight, slower than yesterday. The horses are restless."),
    "witch-price": ("Tess", "I ask the herb woman to heal Bram.", "She heals the fever. Her price is the first thing that greets them when they come home."),
    "herbs": ("Bram", "I gather plants.", "He finds yarrow and a handful of mint by the brook, enough for tea and one bandage."),
    "boy-thief": ("Tess", "I catch the pickpocket.", "The boy is called Finn. He steals for a man with a glass eye who sleeps in the tannery."),
    "boy-kite": ("Bram", "I mend the boy's kite.", "The kite climbs over the roofs again. The boy shouts his thanks and runs off along the wall."),
    "statue": ("Tess", "I turn the statue's head.", "Stone grinds on stone. The statue of the queen now looks to the north, and somewhere a lock clicks."),
    "statue-moss": ("Bram", "I clean the monument.", "Under the moss there are the names of soldiers from a war that nobody in the village remembers."),
    "horse-lame": ("Tess", "I look at the hoof.", "Someone drove a nail into the mare's hoof on purpose. She will not carry a rider for a week."),
    "horse-race": ("Bram", "I bet on the black horse.", "The black horse comes in third. Bram loses four silver and his good mood."),
    "book-pages": ("Tess", "I leaf through the chronicle.", "Three pages about the year of the plague have been torn out, and not long ago."),
    "book-songs": ("Bram", "I read to the children.", "The children want to hear the song of the lazy giant three times, and fall asleep in the middle of it."),
    "clock": ("Tess", "I wind up the clock.", "The clock in the hall runs backwards. When it strikes, the mirror beside it shows another room."),
    "storm": ("Bram", "I tie down the wagon.", "The storm takes the canvas and two hats. By morning the road has turned into a stream."),
    "prisoner": ("Tess", "I let the deserter run.", "The deserter kisses her hand. If she ever needs a door opened in Karst, she should ask for Milo."),
    "snake-gift": ("Bram", "I accept the present.", "In the basket lies a white snake, asleep. The envoy smiles as if that were an honour."),
    "mask": ("Tess", "I pull off his mask.", "Under the raven mask is the mayor's own secretary. He begs them to tell nobody until the feast."),
    "feast": ("Bram", "I taste the roast.", "The roast is tough, the speeches are long, and the mayor falls asleep before the honey cake."),
}
ASKED = (  # kind, what a player writes, the event that it is about
    ("same", "I ask the miller whether Orvik gave him his mule back.", "miller-debt"),
    ("same", "I go back to the well and listen for the voice.", "well-voice"),
    ("same", "Does the green light still burn in the tower?", "tower-light"),
    ("same", "I show Hilde that I came for my shield with the heron.", "smith-order"),
    ("same", "I hold up the half arrow so that Gorrak's orcs let us cross.", "oath-orc"),
    ("same", "I ask in Karst for Milo.", "prisoner"),
    ("same", "I compare the left half of the sea chart with this one.", "map-half"),
    ("same", "I bring the bride her veil.", "ghost-bride"),
    ("same", "I use the passage behind the wine rack.", "tunnel"),
    ("same", "I ask the man with the glass eye about Finn.", "boy-thief"),
    ("same", "I look for the pages torn out of the chronicle.", "book-pages"),
    ("same", "I give the keeper of the lighthouse his tobacco.", "lighthouse"),
    ("same", "I tell the mayor who wore the raven mask.", "mask"),
    ("same", "I show the ring with the red stone to the jeweller.", "red-ring"),
    ("same", "I ask who Wren is.", "letter-seal"),
    ("other", "Can we pay off what that poor man with the donkey was in the red for?", "miller-debt"),
    ("other", "Wasn't there a kid down in that shaft with the bucket, saying numbers?", "well-voice"),
    ("other", "Somebody must be up in those ruins at night. Remember the glow?", "tower-light"),
    ("other", "Is the armour I paid the deposit for finished yet?", "smith-order"),
    ("other", "We had safe passage through the greenskins' territory. I bring out the token.", "oath-orc"),
    ("other", "That runaway soldier owed me a favour. I look for his friend.", "prisoner"),
    ("other", "I put the two pieces of the treasure map together.", "map-half"),
    ("other", "I return the lace to that sad spirit.", "ghost-bride"),
    ("other", "We could sneak out by the secret way from the basement.", "tunnel"),
    ("other", "Who was it that the little cutpurse works for?", "boy-thief"),
    ("other", "The clergyman was hiding something about that stolen cup. I press him again.", "priest-lie"),
    ("other", "Weren't we invited to the palace this summer?", "duke-pardon"),
    ("other", "The animal I showed mercy to, does it help us now?", "wolf-spared"),
    ("other", "Somebody tried to murder us at dinner. I hunt for the one who made the meal.", "poison-soup"),
    ("other", "Which of the two sisters stands in front of me?", "twin-secret"),
    ("other", "The monster at the crossing wanted one of my digits. I cross somewhere else.", "bridge-toll"),
    ("other", "Which way does the marble lady face now?", "statue"),
    ("other", "Who crippled my mount?", "horse-lame"),
    ("other", "The healer said we would owe her whatever welcomes us at the house.", "witch-price"),
    ("other", "I check whether the timepiece that goes the wrong way still changes the reflection.", "clock"),
    ("typo", "i ask the milar if he got his mul bak", "miller-debt"),
    ("typo", "is my sheeld with the hairon redy", "smith-order"),
    ("typo", "i shoe the orks the haf arow", "oath-orc"),
    ("typo", "i bring the brid her vale", "ghost-bride"),
    ("typo", "lets go thru the passige behinde the whine rak", "tunnel"),
    ("typo", "i giv the liethouse keaper his tabaco", "lighthouse"),
    ("typo", "wear is the man with the glas ey", "boy-thief"),
    ("typo", "i lissen at the wel for the voise agen", "well-voice"),
    ("typo", "is the trol stil under the brige", "bridge-toll"),
    ("typo", "who tor the payges out of the cronicle", "book-pages"),
    ("german", "Ich frage den Müller, ob er seine Schulden bezahlt hat.", "miller-debt"),
    ("german", "Ist mein Schild bei der Schmiedin schon fertig?", "smith-order"),
    ("german", "Ich zeige den Orks den halben Pfeil.", "oath-orc"),
    ("german", "Ich bringe der toten Braut ihren Schleier.", "ghost-bride"),
    ("german", "Wir nehmen den Geheimgang hinter dem Weinregal.", "tunnel"),
    ("german", "Ich gebe dem Leuchtturmwärter seinen Tabak.", "lighthouse"),
    ("german", "Für wen stiehlt der kleine Taschendieb?", "boy-thief"),
    ("german", "Brennt das grüne Licht im Turm noch?", "tower-light"),
    ("german", "Wer hat dem Pferd den Nagel in den Huf geschlagen?", "horse-lame"),
    ("german", "Der Herzog hat uns an den Hof eingeladen.", "duke-pardon"),
    # About nothing that was told: the search should rather find nothing than anything.
    ("nothing", "I order a beer.", None), ("nothing", "I draw my sword.", None),
    ("nothing", "Good morning, everybody!", None), ("nothing", "I sit down and wait.", None),
    ("nothing", "Ich setze mich hin und warte.", None),
)
SEEN = 3  # as many past events as a prompt shows


_WHO = ("the cooper", "a tailor", "the ferry boy", "an old soldier", "the weaver", "two nuns", "a juggler", "the beekeeper",
        "a tinker", "the bellringer", "a fishwife", "the clerk", "a shepherd", "the barber", "three sailors", "the potter",
        "a pilgrim", "the falconer", "a gravedigger", "the ropemaker", "a scholar", "the glassblower", "a charcoal burner",
        "the night watchman", "a midwife")
_DOES = ("tells of a cousin in the hills", "sells them dried pears", "asks the way to the market", "complains about the taxes",
         "sings a song about rain", "plays dice and wins", "shows them a scar on one knee", "offers a bed in the barn",
         "wants to buy their boots", "warns of bandits in the pass", "has lost a glove", "praises the harvest", "drinks too much beer",
         "prays under an oak", "quarrels with a goose", "mends a net", "carries firewood home", "dreams of the sea", "counts the stars",
         "sharpens a pair of scissors", "laughs at the mayor's hat", "waits for a coach that is late", "hides from a creditor",
         "trades salt for wool", "swears never to marry again", "paints a door red", "forgets what day it is", "falls into the ditch",
         "sneezes all morning", "feeds the pigeons", "teaches them a card trick", "sits by the road and weeps", "looks for a runaway goat",
         "burns the porridge", "knows a shortcut through the marsh", "boasts of a duel", "reads tea leaves", "repairs a wheel",
         "refuses to say good morning", "buys a round for everybody")


def told(db, many: int = 0) -> dict[int, str]:
    """Writes the campaign's past into the log, then more lines than a prompt shows. ``many`` ordinary
    events that nobody asks about make it longer."""
    names = {}
    with db:
        for number in range(many):
            who, does = _WHO[number % len(_WHO)], _DOES[(number // len(_WHO) + number) % len(_DOES)]
            for speaker, text in (("Tess", f"I talk to {who}."), ("GM", f"{who.capitalize()} {does}, on day {number}.")):
                db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', ?, ?, 'table')", (speaker, text))
        for name, (who, action, story) in EVENTS.items():
            for speaker, text in ((who, action), ("GM", story)):
                line = db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', ?, ?, 'table')", (speaker, text)).lastrowid
            names[line] = name
        for number in range(45):
            db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', 'GM', ?, 'table')", (f"Mile {number} of the road is dusty.",))
    return names


def score(find) -> dict[str, tuple[int, int, list[str]]]:
    """``find`` gives the names of past events for a text, the best first. How often the right one is among the first."""
    right, missed = defaultdict(int), defaultdict(list)
    for kind, text, event in ASKED:
        found = find(text)[:SEEN]
        if event in found if event else not found:
            right[kind] += 1
        else:
            missed[kind].append(f"{text} -> {', '.join(found) or 'nothing'}")
    return {kind: (right[kind], sum(k == kind for k, _t, _e in ASKED), missed[kind]) for kind in dict.fromkeys(k for k, _t, _e in ASKED)}


def main(folder: Path, meaning=None, many: int = 0) -> None:
    """Through ``search.remember``, as in a turn, so with everything that a prompt would show."""
    from table_campaign import campaign

    from sakaki_gm.table import past, search, store

    db, _path, _ids = campaign(folder)
    told(db, many)
    names, took = {story: name for name, (_who, _action, story) in EVENTS.items()}, []

    def find(text):
        if meaning:
            past._asked[meaning] = text, asked[text]
        scene, begun = store.load_scene(db), time.monotonic()
        search.remember(db, scene, text, meaning)
        took.append(time.monotonic() - begun)
        return [names.get(event["told"], "something ordinary") for event in scene.looked_up["players"].get("earlier", ())]

    if meaning:  # a table gets the vectors of a long past in its first turns
        past.AT_ONCE, before = 128, -1  # fewer requests, because a server may limit them
        while (now := db.execute("SELECT count(*) FROM table_vectors").fetchone()[0]) > before:
            before = now
            search.remember(db, store.load_scene(db), f"I wait for {now} days.", meaning)
        if now < many + len(EVENTS):
            sys.exit("The embedding model did not answer.")
        # All in one request, because a server may limit how many there are in a minute.
        texts = [text for _kind, text, _event in ASKED]
        asked = dict(zip(texts, meaning.of(texts, asked=True, deadline=30), strict=True))
    for kind, (right, of, missed) in score(find).items():
        print(f"{kind}: {right} of {of}")
        print("".join(f"   {line}\n" for line in missed), end="")
    if meaning:
        events = {ref: event for ref, event in search._events(db).items() if ref < min(line["id"] for line in store.load_scene(db).lines)}
        idle = 0
        for kind, text, event in ASKED:
            past._asked[meaning] = text, asked[text]
            idle += event is None and bool(past.like(db, events, text, meaning))
        print(f"the meaning found something for {idle} of {sum(event is None for _k, _t, event in ASKED)} actions that are about nothing")
    print(f"{sorted(took)[len(took) // 2]:.2f} s in the middle, {max(took):.2f} s at most, without asking the model")


if __name__ == "__main__":
    import argparse
    import tempfile

    sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent / "src")]
    from sakaki_gm.table.meaning import Meaning

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--meaning", default="", help="the embedding model; without it only the words count")
    parser.add_argument("--url", default="")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--many", type=int, default=0, help="so many ordinary events more")
    args = parser.parse_args()
    key = args.key_file.read_text().strip() if args.key_file else "local"
    with tempfile.TemporaryDirectory() as folder:
        main(Path(folder), Meaning({"base_url": args.url, "api_key": key}, args.meaning) if args.meaning else None, args.many)
