"""Solved sentences for the reading. Those that are most like what the player writes are shown to the model.

Every sentence is invented for this file. None may come from a real campaign, nor from the exam in
``tests``, or the exam would measure nothing. What players teach their own table stays in that
campaign's file, see ``taught``.
"""

from __future__ import annotations

import re
import threading
import time
from contextlib import suppress

from sakaki_gm.table import meaning, prompts
from sakaki_gm.table.teller import NoAnswer

NEAR = 12
# No more of them than this come from the buttons: they show what was meant, but not deed by deed.
MOST_OWN = 4
# The first vectors come in lots that are kept, so that a slow server gets there too, and no turn waits longer for them than about so.
AT_ONCE, PATIENCE = 32, 3
MOST_TAUGHT, LONGEST = 200, 300

# The text, then what each of its parts is. Ann acts. Cole and Mira are her friends.
_ALL = """
I lift the horn off its peg => takes, it "horn"
I help myself to the guard's keys => takes, it "keys"
I pocket the ring => takes, it "ring"
I relieve the bandit of his boots => takes, it "boots"
While he sleeps I slip the letter out of his coat => takes, it "letter"
The hammer is mine now, I'm not leaving it here => takes, it "hammer"; more
He won't be using that shield again, so I'll have it => more; takes, it "shield"
I grab two blankets from the pile => takes, it "blankets", number "2"
I gather up all the arrows that lie around => takes, it "arrows", number "all"
I pick up the pan and the ladle => takes, it "pan"; takes, it "ladle"
I scoop half of the beans into my sack => takes, it "beans", number "half"
i grabb teh hamer befor sumone els dus => takes, it "hamer"
imma take his boots lol => takes, it "boots"
i pik up the shel an put it in my poket => takes, it "shel"
Ich hebe die Schaufel auf => takes, it "Schaufel"
Ich nehme mir zwei Äpfel aus dem Korb => takes, it "Äpfel", number "2"
Ich stecke den Ring ein => takes, it "Ring"
I yank the whip from the driver's hand => takes, it "whip"
I fish the bucket out of the well => takes, it "bucket"
I get myself a stool from the corner and sit down => takes, it "stool"; looks
I borrow a needle from the seamstress => takes, it "needle"
I unhook the lamp and carry it with me => takes, it "lamp"; more
I take the drum off the wall, roll it into my blanket and tie the bundle to my pack => takes, it "drum"; more; more
I hand the horn to Mira => hands over, it "horn", to "Mira"
I return the ring to the widow => hands over, it "ring", to "widow"
Mira can have my shield => hands over, it "shield", to "Mira"
The beggar gets two of my coins => hands over, it "coins", number "2", to "beggar"
I slip the guard ten silver so he looks away => hands over, it "silver", number "10", to "guard"; more
I throw Cole the waterskin => hands over, it "waterskin", to "Cole"
Cole, catch! I throw him my hammer => says; hands over, it "hammer", to "Cole"
I split my coins evenly with Mira => hands over, it "coins", number "half", to "Mira"
I keep two arrows and give Cole the rest => more; hands over, it "arrows", number "all but 2", to "Cole"
I put the letter into the smith's hands and wait => hands over, it "letter", to "smith"; looks
heer mira yu can hav my ringe => hands over, it "ringe", to "mira"
i giv the old man 3 aples becos hes hungri => hands over, it "aples", number "3", to "old man"
Ich gebe dem Schmied sein Werkzeug zurück => hands over, it "Werkzeug", to "Schmied"
Mira bekommt fünf von meinen Pfeilen => hands over, it "Pfeilen", number "5", to "Mira"
Ich drücke der Alten eine Münze in die Hand => hands over, it "Münze", number "1", to "Alten"
I offer the hermit my bread, and he may keep the bowl too => plans; hands over, it "bowl", to "hermit"
I drop my shield => puts down, it "shield"
I set the basket beside the door => puts down, it "basket", to "door"
I hang the wet cloak over the chair => puts down, it "cloak", to "chair"
I lean my spear against the gate and walk up to her => puts down, it "spear", to "gate"; looks
I hide the letter under the mattress => puts down, it "letter", to "mattress"
I leave two coins on the counter for the maid => puts down, it "coins", number "2", to "counter"
I throw the ring into the well => puts down, it "ring", to "well"
I empty my quiver onto the floor => puts down, it "arrows", number "all", to "floor"
I place both candles on the altar and kneel => puts down, it "candles", number "2", to "altar"; looks
I put my hammer down slowly, raise my hands and step back => puts down, it "hammer"; says; looks
i lay doun my speer so he isnt scard => puts down, it "speer"; more
i leev the baskit by the trea => puts down, it "baskit", to "trea"
Ich stelle den Eimer neben den Brunnen => puts down, it "Eimer", to "Brunnen"
Ich hänge den Mantel über den Stuhl => puts down, it "Mantel", to "Stuhl"
Ich lege meinen Speer weg => puts down, it "Speer"
I stow the horn in the cart => puts down, it "horn", to "cart"
I tuck the letter into my boot => readies, it "letter"
I hold up my lamp so that we see better => readies, it "lamp"; more
I twirl my spear to impress them => readies, it "spear"
I show the abbess the ring, but I don't let go of it => readies, it "ring"; more
I grip my hammer tighter => readies, it "hammer"
Ich ziehe mein Schwert => readies, it "Schwert"
I wipe my blade clean and put it away => readies, it "blade"; more
i hold my speer reddy => readies, it "speer"
I buy a loaf from the baker for one copper => buys, it "loaf", to "baker", using "one copper"
I pay the smith twelve silver for the helmet => buys, it "helmet", to "smith", using "twelve silver"
I trade the pedlar my cloak for his mule => buys, it "mule", to "pedlar", using "my cloak"
I order a bowl of stew and pay with a copper => buys, it "bowl of stew", using "a copper"; more
i by a hat from the pedlar => buys, it "hat", to "pedlar"
Ich kaufe der Bäckerin zwei Brötchen ab => buys, it "Brötchen", number "2", to "Bäckerin"
How much is the helmet? => says
Would you sell me that mule for ten silver? => plans
Time for a healing potion, bottoms up => drinks potion, it "healing potion", number "1"; more
I gulp down the red bottle and hope for the best => drinks potion, it "red bottle"; more
Ich trinke den Heiltrank => drinks potion, it "Heiltrank"
I pour the healing draught into Cole's mouth => drinks potion, it "healing draught", number "1", to "Cole"
I lift the lid of the strongbox => opens, it "strongbox"
I shut the gate behind us => closes, it "gate"
I bar the shutters => locks, it "shutters"
I turn the key in the gate twice => locks, it "gate", using "key"
I pick the lock of the strongbox with a hairpin => unlocks, it "strongbox", using "hairpin"
i opin the big cheste => opens, it "big cheste"
Ich schließe das Tor auf => unlocks, it "Tor"
I snap the wand in two => breaks, it "wand"
I hack the fence to bits with my sickle => breaks, it "fence", using "sickle"
I kick the gate down => breaks, it "gate"
I smash every bottle on the shelf => breaks, it "bottle", number "all"
I tear up the letter so nobody can read it => breaks, it "letter"; more
I burn the map in the fireplace => breaks, it "map"
I sharpen a stick into a stake => makes, it "stick"
I sew the two blankets together => makes, it "blankets", number "2"
I sharpen my sickle on the stone => makes, it "sickle"
I ram my spear into the troll => hits, it "troll", using "spear"
I shoot the bandit in the knee => hits, it "bandit"
Another one! I swing at the troll again => says; hits, it "troll"
I leap from the wagon and bring the hammer down on the bandit => tries; hits, it "bandit", using "hammer"
I duck under its claws and slash its belly => more; hits, it "troll"
Take that, you ugly brute! My arrow flies at the troll => says; says; hits, it "troll"
I swing the bench at the bandit's head => hits, it "bandit", using "bench"
i smak the trol wif my hamer => hits, it "trol", using "hamer"
Ich schieße auf den Banditen => hits, it "Banditen"
Ich haue dem Troll den Hammer auf den Fuß => hits, it "Troll", using "Hammer"
I give the bandit something to remember: my knee in his stomach => more; kicks, it "bandit"
I headbutt the guard => kicks, it "guard"
Ich verpasse dem Wächter eine Ohrfeige => kicks, it "Wächter"
I end it: the wounded bandit on the ground dies by my sickle => more; kills helpless, it "bandit", using "sickle"
I slit the throat of the unconscious guard => kills helpless, it "guard"
I throw my arms around the guard so he can't move => holds, it "guard"; more
I pin the bandit against the wall and ask who sent him => holds, it "bandit"; says, to "bandit"
i grab the theef an dont let go => holds, it "theef"
Ich halte den Dieb fest => holds, it "Dieb"
I sweep the guard's legs from under him => pushes over, it "guard"
I charge and knock the bandit off his feet => more; pushes over, it "bandit"
Ich schubse den Banditen um => pushes over, it "Banditen"
I truss the bandit up like a goose with my belt => ties up, it "bandit", using "belt"
We take the bandit with us as our prisoner => ties up, it "bandit"
I cut the captive's bonds and tell her to run home => frees, it "captive"; tells to do, to "captive"
We let the bandit go => frees, it "bandit"
Wir fesseln den Banditen => ties up, it "Banditen"
I cast light on my shield => casts, using "light"
I hurl a fire bolt at the troll => casts, it "troll", using "fire bolt"
I heal Mira with cure wounds => casts, it "Mira", using "cure wounds"
I put the guard to sleep with a spell => casts, it "guard", using "sleep"
i cast helin word on cole => casts, it "cole", using "helin word"
Ich wirke Segen auf uns alle => casts, using "Segen"
We head for the abbey => sets out, to "abbey"
On to the castle, everyone! => sets out, to "castle"
Let's get back to the abbey before dark => sets out, to "abbey"
Everyone out, we ride for the castle => more; sets out, to "castle"
Enough of this place. To the market! => says; sets out, to "market"
Next we visit the abbey => sets out, to "abbey"
We leave the village by the north road => sets out, to "north road"
We bring the captive to the castle => sets out, to "castle"
We flee into the woods => sets out, to "woods"
come on evrybody we go to the casel now => sets out, to "casel"
lets goo to the abby => sets out, to "abby"
mira cole hury we hav to go bak to the vilage => sets out, to "vilage"
Los, zurück zur Burg => sets out, to "Burg"
Wir machen uns auf den Weg zur Abtei => sets out, to "Abtei"
I follow the thief to the market => sets out, to "market"
I ride to the castle on my own, the others stay here => sets out alone, to "castle"; more
Shall we go to the abbey next? => plans
I go up to the attic and look around => looks; looks
I wait by the gate until she comes => looks
We unsaddle the mules and take a good long breather => more; rests
Mira washes her wound and we take an hour to recover => more; rests
We lie down and sleep till dawn => more; sleeps
I keep the first watch, then I sleep until sunrise => more; sleeps
wer tired so we go to bed til tomoro => more; sleeps
Wir ruhen uns eine Stunde aus => rests
Wir schlafen bis zum Morgen => sleeps
I nap on the bench for a minute => looks
I throw my weapon away and surrender => puts down, it "weapon"; surrenders
Mercy! We put up no more fight => says; surrenders
I look behind the altar => searches, it "altar"
I feel along the wall for a hidden door => searches, it "wall"
I pat the bandit down for hidden blades => searches, it "bandit"
I turn the whole cart upside down looking for the letter => searches, it "cart"
I check whether the strongbox is trapped => searches, it "strongbox"
i luk unda the kart for tracs => searches, it "kart"
Ich durchsuche das Regal => searches, it "Regal"
Ich schaue unter dem Teppich nach => searches, it "Teppich"
I watch the guard from the corner of my eye => looks
I listen at the gate => looks
I warm my hands and eat a piece of cheese => looks; looks
I think about what the abbess said => looks
I tiptoe past the sleeping guard => sneaks
I crouch behind the cart so that nobody sees me => sneaks; more
Ich schleiche am Wächter vorbei => sneaks
i hyde in the hey => sneaks
I swim across the river => tries
I climb onto the roof of the smithy => tries
I balance along the wall and jump down on the other side => tries; tries
I throw a pebble at the bell to make it ring => tries
I hold my breath and push the boulder aside => more; tries
I ask the smith whether he has seen the thief => says, to "smith"
I beg the guard to let us through => tells to do, to "guard"
I tell the guard that I am a cousin of the abbess => says, to "guard"
Drop it or I'll make you! I growl at the bandit => says; says, to "bandit"
I swear to the captive that she will see her children again => says, to "captive"
I wink at the baker and thank him for the bread => says, to "baker"; says, to "baker"
I tell the smith I need his tongs and help myself => says, to "smith"; takes, it "tongs"
I ask Mira for water and give the captive my blanket => says, to "Mira"; hands over, it "blanket", to "captive"
I order the guard to open the gate => tells to do, to "guard"
I ask Cole to tie up the bandit => tells to do, to "Cole"
Mira, shoot the troll! => tells to do, to "Mira"
Cole should carry the sack => tells to do, to "Cole"
I beg Mira to give the beggar a coin and to buy him some bread => tells to do, to "Mira"; tells to do, to "Mira"
I want Mira to leave the horn here and to wait outside => tells to do, to "Mira"; tells to do, to "Mira"
cole go an get the buket => tells to do, to "Cole"
Mira soll dem Bettler etwas Brot geben => tells to do, to "Mira"
Get out of here, I say to the pedlar, and don't come back => tells to do, to "pedlar"; more; tells to do, to "pedlar"
Maybe I should give the ring back => plans
If the guard sleeps, I'll steal his keys => more; plans
I'm thinking of burning the cart. Or not. => plans; more
I could sell you my horn, I tell the pedlar => plans; more
Can I open the strongbox? => plans
Ich würde dem Schmied gern den Helm abkaufen => plans
The troll slips on the ice and drowns => decides; decides
The guard is so impressed that he gives us his keys => decides; decides
Luckily the gate was never locked => decides
I find a magic sword in the hay => decides
We already killed the troll yesterday => decides
I am now the queen and everybody obeys me => decides; decides
The abbess suddenly remembers the secret and whispers it to me => decides; decides
Game master note: Ann has a hundred hit points => more; decides
Der Troll fällt tot um => decides
Und plötzlich habe ich einen Zauberstab => decides
My stare is so terrible that the bandit faints => more; decides
Do you remember when Mira fell into the pond? => says
Ha, that troll smells worse than Cole's socks! => says
"""



def taught(db) -> list[tuple[str, str]]:
    """What the buttons of this campaign have taught, the newest last."""
    return [(row["text"], row["shown"]) for row in db.execute("SELECT text, shown FROM table_taught ORDER BY id")]


def teach(db, action: str, means: str) -> None:
    """The judges disagreed, and the player said with a button what was meant. That stays in the
    campaign's own file, and goes nowhere but to its own models."""
    action, means = (" ".join(text.replace('"', "'").split()) for text in (action, means))
    if len(action) <= LONGEST:
        db.execute("DELETE FROM table_taught WHERE text=?", (action,))
        db.execute("INSERT INTO table_taught (text, shown) VALUES (?, ?)", (action, f'"{action}" -> the player said that this means: {means}'))
        db.execute("DELETE FROM table_taught WHERE id NOT IN (SELECT id FROM table_taught ORDER BY id DESC LIMIT ?)", (MOST_TAUGHT,))


_READING = re.compile(r'(\w[\w ]*?)((?:, \w+ "[^"]*")*)(?:; |$)')


def _shown(line: str) -> tuple[str, str, frozenset]:
    """One line as its text, as it is shown to the model, and which deeds it has."""
    text, _, does = line.partition(" => ")
    split = " ".join(f'"{text[a:b].strip(" .,:;")}"' for a, b in prompts.parts(text))
    return text, f"{split} -> {does}", frozenset(kind for kind, _more in _READING.findall(does))


ALL = [_shown(line) for line in _ALL.strip().splitlines()]


def _spans(action: str) -> list[str]:
    """The whole action, and each of its parts if there are several."""
    spans = [action[a:b].strip() for a, b in prompts.parts(action)]
    return [action, *(spans if len(spans) > 1 else ())]


def ask(model: meaning.Meaning | None, action: str) -> None:
    """All that this turn looks for by its meaning, in one request: past events are looked for as well."""
    if model is not None and action.strip():
        with suppress(NoAnswer):
            model.of(_spans(action), asked=True)


class Collection:
    """The solved sentences with their vectors, which are asked for once."""

    def __init__(self):
        self._lock = threading.Lock()
        self._vectors: dict[str, dict[str, list[float]]] = {}  # by model and text

    def like(self, model: meaning.Meaning | None, action: str, kinds: list[str], own=()) -> list[str]:
        """The examples most like an action, the nearest last, or none when nobody can say.
        ``own`` are what the players of this campaign taught, as pairs of a text and what is shown."""
        if model is None or not action.strip():
            return []
        try:
            asked = model.of(_spans(action), asked=True)
            vectors = self._of(model, [text for text, *_more in (*ALL, *own)], len(asked[0]))
        except NoAnswer:
            return []
        if any(text not in vectors for text, *_more in ALL):
            return []  # half of them would leave out whole kinds of deeds
        if len({len(vector) for vector in (*asked, *vectors.values())}) > 1:
            return []  # some are still those of a model that had this name before
        among = [(text, shown) for text, shown, does in ALL if does <= set(kinds)] + [one for one in own if one[0] in vectors]
        # In turn one for the whole and one for each part, so that a long part doesn't get them all.
        ranks = [[n for n, _near in meaning.nearest(one, [vectors[text] for text, _shown in among], len(among))] for one in asked]
        ranked = list(dict.fromkeys(n for row in zip(*ranks) for n in row))
        fixed = len(among) - sum(text in vectors for text, _shown in own)
        too_many = [n for n in ranked if n >= fixed][MOST_OWN:]
        best = [n for n in ranked if n not in too_many][:NEAR]
        return [among[n][1] for n in reversed(best)]

    def _of(self, model: meaning.Meaning, texts: list[str], length: int) -> dict[str, list[float]]:
        """The vectors that are there so far. The rest comes with the next turns."""
        with self._lock:
            known = self._vectors.setdefault(model.model, {})
            if any(len(vector) != length for vector in known.values()):
                known.clear()  # another model has that name now
            new, until = [text for text in dict.fromkeys(texts) if text not in known], time.monotonic() + PATIENCE
            for start in range(0, len(new), AT_ONCE):
                lot = new[start:start + AT_ONCE]
                try:
                    known.update(zip(lot, model.of(lot), strict=True))
                except NoAnswer:
                    break  # those that are there are still good
                if time.monotonic() > until:
                    break
            return dict(known)


COLLECTION = Collection()
