"""Build the fictional conversation archive and the evidence notes.

The archive interleaves each owner's mentions with ordinary small talk and
look-alike distractors (other vehicles, other trips, other people) so that
retrieval experiments (phase 1) face realistic noise. Deterministic: the same
seed always builds the same archive. Fictional data only.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass

from .stories import ASKED_ON, OWNERS, Owner, Question

START = dt.date(2026, 10, 20)
END = dt.date(2026, 12, 19)


@dataclass(frozen=True)
class Turn:
    turn_id: str
    owner_id: str
    session_id: str
    said_on: str
    speaker: str  # owner | jarvis
    text: str
    project: str
    mention_id: str | None = None


_SMALL_TALK = {
    "hinglish": (
        "Aaj Pune mein kaafi garmi hai yaar.",
        "Kal raat India ka match dekha, last over tak gaya.",
        "Ek accha sa gaana chala do.",
        "Office mein aaj meetings hi meetings thi.",
        "Dinner mein kya banau, kuch idea do.",
        "Road pe ek Fortuner dekhi, mast lag rahi thi.",
        "Ladakh ke photos dekh raha tha Instagram pe.",
        "Kal Kunal ka message aaya tha, baad mein reply karunga.",
        "Weekend pe movie dekhne ka mann hai.",
        "Mausam ka haal batao kal ka.",
        "Thoda motivation de do, aaj aalas aa raha hai.",
        "Ek joke sunao.",
        "Kal subah 7 baje ka alarm laga do.",
        "Mumbai mein traffic hamesha itna kyun hota hai?",
        "Rohan bol raha tha Goa mein naya cafe khula hai.",
        "Mere laptop ki battery jaldi khatam ho rahi hai.",
        "Aaj gym nahi gaya, kal pakka jaunga.",
        "Petrol ka rate phir badh gaya kya?",
    ),
    "hi": (
        "आज जयपुर में बहुत ठंड है।",
        "कोई अच्छा भजन लगा दो।",
        "स्कूल में आज बच्चों की परीक्षा थी।",
        "खाने में आज दाल बाटी बनाई।",
        "कल सुबह छह बजे का अलार्म लगा दो।",
        "पड़ोसी ने नई स्विफ्ट खरीदी है।",
        "टीवी पर ऋषिकेश के बारे में एक कार्यक्रम देखा।",
        "मौसम कैसा रहेगा कल?",
        "बाज़ार में सब्ज़ियाँ बहुत महंगी हो गई हैं।",
        "कोई अच्छी किताब बताओ पढ़ने के लिए।",
        "आज बहुत थकान है।",
        "अमित का फ़ोन आया था, सब ठीक है।",
        "दिवाली की सफ़ाई अभी बाकी है।",
        "मुझे एक कहानी सुनाओ।",
        "गाने की आवाज़ थोड़ी कम करो।",
        "शाम को पार्क गई थी।",
    ),
    "en": (
        "It's really humid in Hyderabad today.",
        "Play something calm, I need to focus.",
        "Remind me to drink water every hour.",
        "What's a good quick lunch idea?",
        "The traffic on the ORR was terrible this morning.",
        "I watched a documentary about Patagonia last night.",
        "Priya says the new coffee place near Hitech City is good.",
        "Set an alarm for 6:30 tomorrow.",
        "My phone keeps running out of storage.",
        "Tell me a fun fact.",
        "I saw a ThinkPad ad on the metro today.",
        "Our team had a long standup today.",
        "Any good sci-fi books you'd recommend?",
        "I'm thinking of learning to cook biryani properly.",
        "What's the weather this weekend?",
        "Bruno chewed up another slipper.",
    ),
}

# Look-alike lines: each is said once, on a fixed pseudo-random day. They share
# words with real mentions (vehicles, trips, people, prices) but never change a
# gold answer, so retrieval must pick the right line, not any matching word.
_LOOKALIKES = {
    "A": (
        "Papa ki Alto ab bahut purani ho gayi hai, unko nayi gaadi chahiye.",
        "Rohan bol raha tha uski Thar ka mileage bahut kam hai.",
        "Kunal ne office ke liye naya MacBook liya hai.",
        "Neha ko Goa bahut pasand hai, har saal jaati hai.",
        "Office wale Ladakh trip plan kar rahe hain, main unke saath nahi ja raha.",
        "Jimny ke liye naye seat covers dekh raha tha online.",
        "Royal Enfield ki chain lubricate karni hai is weekend.",
        "Ek colleague apna purana iPhone bech raha hai.",
        "Spiti ke roads ke videos dekh raha tha YouTube pe, kaafi risky lagte hain.",
        "Kaza mein homestay ke reviews padh raha tha.",
        "FC Road pe naya veg restaurant khula hai, kabhi try karenge.",
        "Meera ne logo ke teen drafts bheje hain.",
        "Client ne homepage ka colour change karne ko bola.",
        "Neha aur jiju ki anniversary June mein hai.",
        "Rohan ki behen ki shaadi February mein hai.",
        "Sinhagad pe weekends pe bahut bheed hoti hai.",
        "Tata ki nayi electric gaadiyan kaafi achhi lag rahi hain.",
        "Mere building mein kisi ne nayi Creta li hai.",
        "Bike service center wale ka call aaya tha, appointment ke liye.",
        "Flight ke tickets aaj kal bahut mehenge ho gaye hain.",
        "Goa mein Rohan ka cousin rehta hai.",
        "Pixel ke ads har jagah dikh rahe hain.",
        "Budget phones mein Redmi accha hai sun raha hoon.",
        "Trek ke liye naye shoes lene hain.",
        "Website ka staging server aaj down tha.",
    ),
    "B": (
        "पड़ोसी की Creta लाल रंग की है।",
        "अमित बता रहा था दिल्ली में बहुत प्रदूषण है।",
        "स्कूल की प्रिंसिपल पिछले साल वाराणसी गई थीं।",
        "रसोई के लिए नया मिक्सर देख रही थी।",
        "चाय की दुकान पर आज बहुत भीड़ थी।",
        "ट्रेन का सफ़र मुझे हमेशा अच्छा लगता है।",
        "Activa के लिए नया हेलमेट लेना है।",
        "भाभी ने दिवाली पर गुलाबी साड़ी खरीदी।",
        "बच्चों को आज गणित में भिन्न पढ़ाए।",
        "अखबार में पढ़ा कि मार्बल की कीमतें बढ़ गई हैं।",
        "पड़ोस में किसी के बाथरूम का काम चल रहा है, बहुत शोर है।",
        "मेरी सहेली सुनीता ऋषिकेश में योग सीखने गई है।",
        "पापा का पुराना स्कूटर अब भी चलता है।",
        "अमित की बेटी का जन्मदिन अगले महीने है।",
        "टीवी पर गाड़ियों की सर्विस का एक विज्ञापन देखा।",
        "जयपुर में नया कॉफ़ी कैफ़े खुला है।",
        "किचन की चिमनी बहुत अच्छी चल रही है।",
        "स्कूल की बस का रंग बदल दिया गया है।",
        "त्योहारों में रेलवे स्टेशन पर बहुत भीड़ रहती है।",
        "ऑनलाइन टाइल्स के डिज़ाइन देख रही थी, बस ऐसे ही।",
    ),
}

# Everyday variety: templates x fillers give ~150 distinct lines per dev owner,
# each said once, so the index holds many unique, unrelated sentences (a real
# archive is mostly unique text, not repeated small talk).
_VARIETY = {
    "A": (
        (
            "Aaj {food} khaya {place} mein.",
            "{person} ka phone aaya tha, {topic} ke baare mein.",
            "{day} ko {activity} karne ka mann hai.",
            "{place} mein aaj {weather} thi.",
            "{person} ne {item} ki photo bheji.",
        ),
        {
            "food": ("pav bhaji", "misal", "biryani", "dosa", "vada pav", "momos"),
            "place": (
                "Koregaon Park",
                "Baner",
                "Hinjewadi",
                "Kothrud",
                "Aundh",
                "Wakad",
            ),
            "person": ("Sneha", "Vikram", "Pooja", "Rahul", "Mummy", "Karan"),
            "topic": ("cricket", "office", "shaadi", "movie", "stock market", "IPL"),
            "day": ("Monday", "Tuesday", "Thursday", "Friday", "Saturday", "Sunday"),
            "activity": ("cycling", "swimming", "shopping", "cleaning", "reading"),
            "weather": ("baarish", "dhoop", "thand", "humidity", "dhundh"),
            "item": ("naye shoes", "painting", "puppy", "garden", "cake", "bookshelf"),
        },
    ),
    "B": (
        (
            "आज {place} से {food} मंगवाई।",
            "{person} का फ़ोन आया था, {topic} के बारे में।",
            "{day} को {activity} का सोचा है।",
            "{place} में आज {weather} थी।",
            "{person} ने {item} की फ़ोटो भेजी।",
        ),
        {
            "food": ("कढ़ी", "खीर", "गट्टे की सब्ज़ी", "मिस्सी रोटी", "दाल", "खिचड़ी"),
            "place": ("मानसरोवर", "वैशाली नगर", "मालवीय नगर", "राजा पार्क", "सांगानेर"),
            "person": ("मम्मी", "पापा", "सुनीता", "कविता", "नीलम", "पूजा"),
            "topic": ("शादी", "बच्चों की पढ़ाई", "बाज़ार", "पूजा", "त्योहार", "मौसम"),
            "day": ("सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शनिवार", "रविवार"),
            "activity": ("सिलाई", "बागवानी", "खरीदारी", "सफ़ाई", "पढ़ाई"),
            "weather": ("धूप", "ठंड", "बारिश", "धुंध", "उमस"),
            "item": ("नई साड़ी", "बगीचे", "केक", "किताबों", "रंगोली", "मिठाई"),
        },
    ),
}
_VARIETY_LINES = 150


def _variety(owner_id: str, rng: random.Random) -> list[str]:
    spec = _VARIETY.get(owner_id)
    if spec is None:
        return []
    templates, fillers = spec
    lines: set[str] = set()
    for _ in range(_VARIETY_LINES * 20):  # bounded: stops even if combos run out
        if len(lines) >= _VARIETY_LINES:
            break
        template = rng.choice(templates)
        lines.add(template.format(**{k: rng.choice(v) for k, v in fillers.items()}))
    return sorted(lines)


_REPLIES = {
    "hinglish": (
        "Theek hai, ho gaya.",
        "Samajh gaya.",
        "Accha idea hai!",
        "Bilkul, bata deta hoon.",
        "Noted.",
    ),
    "hi": ("ठीक है।", "समझ गई।", "ज़रूर।", "अच्छा, बताती हूँ।", "हो गया।"),
    "en": ("Sure.", "Got it.", "Done.", "Sounds good.", "Noted."),
}

_LANGUAGE = {"A": "hinglish", "B": "hi", "C": "en"}


def build_archive(owner: Owner, *, seed: int = 20261220) -> list[Turn]:
    """About 1,300-1,600 turns over 61 days: mentions on their days, small talk,
    look-alike lines and everyday variety around them."""

    rng = random.Random(f"{seed}:{owner.owner_id}")
    language = _LANGUAGE[owner.owner_id]
    by_day: dict[str, list] = {}
    for mention in owner.mentions:
        by_day.setdefault(mention.said_on, []).append(mention)
    placing = random.Random(f"{seed}:{owner.owner_id}:lookalike")
    days = (END - START).days + 1
    lookalikes_by_day: dict[str, list[str]] = {}
    extra = list(_LOOKALIKES.get(owner.owner_id, ())) + _variety(
        owner.owner_id, placing
    )
    for line in extra:
        iso = (START + dt.timedelta(days=placing.randrange(days))).isoformat()
        lookalikes_by_day.setdefault(iso, []).append(line)
    turns: list[Turn] = []
    day = START
    while day <= END:
        iso = day.isoformat()
        mentions = list(by_day.get(iso, []))
        for number in range(rng.choice((1, 2, 2, 3))):
            session = f"{owner.owner_id}-{iso}-{number + 1}"
            lines = rng.sample(_SMALL_TALK[language], k=rng.randint(4, 6))
            if number == 0:
                for line in lookalikes_by_day.get(iso, ()):
                    lines.insert(placing.randint(0, len(lines)), line)
            if mentions and number == 0:
                for mention in mentions:
                    lines.insert(rng.randint(0, len(lines)), mention)
                mentions = []
            for line in lines:
                is_mention = not isinstance(line, str)
                text = line.text if is_mention else line
                project = line.project if is_mention else "personal"
                turns.append(
                    Turn(
                        f"{owner.owner_id}{len(turns):05d}",
                        owner.owner_id,
                        session,
                        iso,
                        "owner",
                        text,
                        project,
                        line.mention_id if is_mention else None,
                    )
                )
                turns.append(
                    Turn(
                        f"{owner.owner_id}{len(turns):05d}",
                        owner.owner_id,
                        session,
                        iso,
                        "jarvis",
                        rng.choice(_REPLIES[language]),
                        project,
                    )
                )
        day += dt.timedelta(days=1)
    return turns


def owners(split: str | None = None) -> tuple[Owner, ...]:
    return tuple(o for o in OWNERS if split is None or o.split == split)


def mention_index(owner: Owner) -> dict:
    return {m.mention_id: m for m in owner.mentions}


def render_evidence(owner: Owner, question: Question) -> str:
    """The note JARVIS would hand the model: the owner's own words with dates."""

    index = mention_index(owner)
    header = (
        f"Today is {ASKED_ON}. Memory: things {owner.name} told JARVIS earlier, "
        "verbatim, with the date each was said."
    )
    lines = [header]
    for mention_id in sorted(question.evidence, key=lambda m: index[m].said_on):
        mention = index[mention_id]
        lines.append(
            f"- said on {mention.said_on} (project: {mention.project}): {mention.text}"
        )
    return "\n".join(lines)


# Scale check: many more unique lines, including other people's vehicles,
# phones and trips (so the search meets look-alikes at scale). The nouns are
# chosen so that no gold answer changes: no owner's own vehicle, trip, phone or
# named person from the stories appears.
_SCALE = {
    "A": (
        (
            "{person} ne nayi {vehicle} li, {number} ki padi.",
            "{person} {place} trip pe ja raha hai {month} mein.",
            "{person} ka naya {phone} {number} ka aaya.",
            "{place} mein {food} ke liye {number} rupaye diye.",
            "{person} se {topic} pe {number} minute baat hui.",
            "{day} ko {activity} kiya, {number} calories gayi.",
        ),
        {
            "person": (
                "Sneha",
                "Vikram",
                "Pooja",
                "Rahul",
                "Karan",
                "Ishaan",
                "Tanvi",
                "Aditya",
            ),
            "vehicle": (
                "Swift",
                "Nexon",
                "Verna",
                "Scorpio",
                "Baleno",
                "Honda City",
                "XUV700",
            ),
            "phone": ("Samsung S25", "OnePlus 14", "Redmi Note", "Vivo X200"),
            "place": (
                "Manali",
                "Udaipur",
                "Kerala",
                "Ooty",
                "Coorg",
                "Lonavala",
                "Mahabaleshwar",
            ),
            "month": ("March", "April", "May", "June", "July"),
            "food": ("pav bhaji", "biryani", "dosa", "momos", "thali", "pizza"),
            "topic": ("cricket", "office", "shaadi", "movie", "IPL", "stocks"),
            "day": ("Monday", "Tuesday", "Thursday", "Friday", "Saturday", "Sunday"),
            "activity": ("cycling", "swimming", "running", "yoga", "gym"),
        },
    ),
    "B": (
        (
            "{person} ने नई {vehicle} ली, {number} की पड़ी।",
            "{person} {month} में {place} घूमने जा रही है।",
            "{person} का नया {phone} {number} का आया।",
            "{place} वाली दुकान से {food} {number} रुपये में लिया।",
            "{person} से {topic} पर {number} मिनट बात हुई।",
            "{day} को {activity} की, {number} मिनट लगे।",
        ),
        {
            "person": ("सुनीता", "कविता", "नीलम", "पूजा", "रेखा", "मीनू", "सीमा", "अंजलि"),
            "vehicle": (
                "Swift",
                "Nexon",
                "Verna",
                "Scorpio",
                "Baleno",
                "Honda City",
                "XUV700",
            ),
            "phone": ("Samsung फ़ोन", "OnePlus फ़ोन", "Redmi फ़ोन", "Vivo फ़ोन"),
            "place": ("उदयपुर", "केरल", "ऊटी", "मनाली", "पुष्कर", "माउंट आबू", "जोधपुर"),
            "month": ("अप्रैल", "मई", "जून", "जुलाई", "अगस्त"),
            "food": ("मिठाई", "सब्ज़ी", "फल", "मसाले", "दाल", "आटा"),
            "topic": ("शादी", "बच्चों की पढ़ाई", "बाज़ार", "त्योहार", "मौसम"),
            "day": ("सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शनिवार", "रविवार"),
            "activity": ("सिलाई", "बागवानी", "योग", "सफ़ाई", "पढ़ाई"),
        },
    ),
}


def scaled_archive(owner: Owner, extra: int, seed: int = 20261220) -> list[Turn]:
    """The owner's archive plus ``extra`` unique owner lines over the same days."""

    turns = build_archive(owner, seed=seed)
    spec = _SCALE.get(owner.owner_id)
    if spec is None or extra <= 0:
        return turns
    templates, fillers = spec
    rng = random.Random(f"{seed}:{owner.owner_id}:scale")
    days = (END - START).days + 1
    seen = {t.text for t in turns}
    added: list[Turn] = []
    attempts = 0
    while len(added) < extra and attempts < extra * 20:
        attempts += 1
        values = {k: rng.choice(v) for k, v in fillers.items()}
        values["number"] = str(rng.randint(2, 99_999))
        text = rng.choice(templates).format(**values)
        if text in seen:
            continue
        seen.add(text)
        said_on = (START + dt.timedelta(days=rng.randrange(days))).isoformat()
        added.append(
            Turn(
                turn_id=f"{owner.owner_id}-scale-{len(added):06d}",
                owner_id=owner.owner_id,
                session_id=f"{owner.owner_id}-scale-{said_on}",
                said_on=said_on,
                speaker="owner",
                text=text,
                project="personal",
                mention_id=None,
            )
        )
    return turns + added
