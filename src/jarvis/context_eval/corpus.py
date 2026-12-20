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
    """About 1,500 turns over 61 days: mentions on their days, small talk around them."""

    rng = random.Random(f"{seed}:{owner.owner_id}")
    language = _LANGUAGE[owner.owner_id]
    by_day: dict[str, list] = {}
    for mention in owner.mentions:
        by_day.setdefault(mention.said_on, []).append(mention)
    turns: list[Turn] = []
    day = START
    while day <= END:
        iso = day.isoformat()
        mentions = list(by_day.get(iso, []))
        for number in range(rng.choice((1, 2, 2, 3))):
            session = f"{owner.owner_id}-{iso}-{number + 1}"
            lines = rng.sample(_SMALL_TALK[language], k=rng.randint(4, 6))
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
