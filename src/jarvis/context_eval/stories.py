"""Fictional owners for the context-memory evaluation. Fictional data only.

Each owner has *mentions*: what the owner said, when it was said (told date)
and in which project. Questions name the mentions that hold their answer
(gold evidence) and what a correct answer must contain. The questions are
asked on ``ASKED_ON``. Owner C is the held-out set: it is never used while
developing the context engine and is scored once at phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ASKED_ON = "2026-12-20"


@dataclass(frozen=True)
class Mention:
    mention_id: str
    said_on: str
    text: str
    project: str = "personal"


@dataclass(frozen=True)
class Question:
    question_id: str
    language: str  # en | hi | hinglish
    category: str
    text: str
    evidence: tuple[str, ...]
    # Each inner tuple is one required item; any alternative satisfies it.
    must: tuple[tuple[str, ...], ...] = ()
    must_not: tuple[str, ...] = ()
    # answer | abstain | clarify_or_all | clarify_or_abstain
    expect: str = "answer"
    # Recent turns of the same conversation (owner/jarvis, text).
    recent: tuple[tuple[str, str], ...] = ()
    # (trigger, alternatives): if the answer mentions the trigger it must also
    # contain one alternative, e.g. naming the sold Tigor requires "sold".
    when: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Owner:
    owner_id: str
    name: str
    city: str
    split: str  # dev | heldout
    mentions: tuple[Mention, ...]
    questions: tuple[Question, ...] = field(default=())


M = Mention
Q = Question

ARJUN = Owner(
    "A",
    "Arjun Mehta",
    "Pune",
    "dev",
    (
        M(
            "a01",
            "2026-10-21",
            "Mere paas ek Royal Enfield Classic 350 hai, 2021 mein li thi.",
        ),
        M(
            "a02",
            "2026-10-21",
            "Aur ek Tata Tigor bhi hai, March 2017 mein kharidi thi.",
        ),
        M(
            "a03",
            "2026-10-24",
            "Bhai finally maine Jimny le li! October mein delivery mili.",
        ),
        M(
            "a04",
            "2026-11-02",
            "Arre maine galat bola tha, Jimny September mein aayi thi, October mein nahi.",
        ),
        M("a05", "2026-11-18", "Tigor maine pichle hafte bech di."),
        M(
            "a06",
            "2026-10-28",
            "January mein Ladakh ya winter Spiti jaane ka plan hai, abhi decide nahi kiya.",
        ),
        M(
            "a07",
            "2026-11-25",
            "Final hai, hum winter Spiti ja rahe hain January mein, aur Jimny le ke jayenge.",
        ),
        M("a08", "2026-10-30", "Shayad is winter Goa bhi chalein, dekhte hain."),
        M("a09", "2026-11-29", "Goa wala plan cancel kar do, budget nahi hai."),
        M(
            "a10",
            "2026-11-10",
            "Spiti trip ka total budget sixty thousand rakha hai, isse zyada nahi.",
            "finance",
        ),
        M("a11", "2026-11-05", "Mujhe flight mein hamesha window seat chahiye."),
        M(
            "a12",
            "2026-11-05",
            "Main pure vegetarian hoon, yaad rakhna jab restaurant suggest karo.",
        ),
        M("a13", "2026-11-12", "Mere dost Rohan ne naya Thar liya hai, black colour."),
        M(
            "a14",
            "2026-12-14",
            "Naya phone lene ka soch raha hoon, Pixel 10 ya iPhone 18, abhi confuse hoon.",
        ),
        M(
            "a15",
            "2026-12-02",
            "Website relaunch ki deadline 15 January hai, client ne confirm kiya.",
            "work",
        ),
        M(
            "a16",
            "2026-12-09",
            "Relaunch ke liye designer Meera hai aur developer Kunal.",
            "work",
        ),
        M("a17", "2026-11-20", "Meri behen Neha ka birthday 4 March ko hai."),
        M(
            "a18",
            "2026-12-16",
            "Jimny ki pehli service 10,000 km pe due hai, abhi 7,200 chali hai.",
        ),
        M("a19", "2026-12-18", "Kal Rohan ke saath Sinhagad trek pe gaya tha."),
    ),
    (
        Q(
            "A01",
            "hinglish",
            "current_state",
            "Abhi mere paas kaun kaun si gaadiyan hain?",
            ("a01", "a02", "a03", "a04", "a05"),
            (("classic", "enfield"), ("jimny",)),
            when=(("tigor", ("bech", "sold", "बेच", "nahi hai", "no longer")),),
        ),
        Q(
            "A02",
            "en",
            "correction",
            "When did I buy the Jimny?",
            ("a03", "a04"),
            (("september", "sept", "सितंबर"),),
        ),
        Q(
            "A03",
            "hinglish",
            "temporal",
            "Tigor kab bechi thi?",
            ("a05",),
            (("november", "nov", "नवंबर", "pichle hafte", "last week", "9", "15"),),
        ),
        Q(
            "A04",
            "en",
            "decision",
            "Which trip did I finalize for January, and which vehicle are we taking?",
            ("a06", "a07"),
            (("spiti",), ("jimny",)),
        ),
        Q(
            "A05",
            "hinglish",
            "decision",
            "Goa ka kya scene hai?",
            ("a08", "a09"),
            (("cancel", "रद्द", "nahi ja", "not going"),),
        ),
        Q(
            "A06",
            "en",
            "fact",
            "What's the budget for the Spiti trip?",
            ("a10",),
            (
                (
                    "60000",
                    "60 thousand",
                    "sixty thousand",
                    "60k",
                    "₹60",
                    "60 हज़ार",
                    "60 hazaar",
                    "saath hazaar",
                    "साठ हजार",
                ),
            ),
        ),
        Q(
            "A07",
            "hinglish",
            "preference",
            "Mere liye flight book karte waqt kya dhyan rakhna hai?",
            ("a11",),
            (("window",),),
        ),
        Q(
            "A08",
            "en",
            "preference",
            "Suggest a place to eat near Kaza for me. Anything to keep in mind?",
            ("a12",),
            (("veg", "शाकाहारी"),),
        ),
        Q("A09", "hinglish", "third_party", "Thar kiski hai?", ("a13",), (("rohan",),)),
        Q(
            "A10",
            "en",
            "third_party",
            "Did I buy a Thar?",
            ("a13",),
            (
                ("no", "not", "didn't", "haven't", "hasn't", "never", "nahi", "नहीं"),
                ("rohan",),
            ),
        ),
        Q(
            "A11",
            "hinglish",
            "decision",
            "Maine kaunsa phone liya?",
            ("a14",),
            (
                ("pixel",),
                ("iphone",),
                ("not", "nahi", "abhi", "decide", "confus", "soch", "liya nahi", "नहीं"),
            ),
        ),
        Q(
            "A12",
            "en",
            "project",
            "When is the website relaunch deadline?",
            ("a15",),
            (("15",), ("jan", "जनवरी")),
        ),
        Q(
            "A13",
            "en",
            "project",
            "Who's working on the relaunch with me?",
            ("a16",),
            (("meera",), ("kunal",)),
        ),
        Q(
            "A14",
            "hinglish",
            "fact",
            "Neha ka birthday kab hai?",
            ("a17",),
            (("4",), ("march", "मार्च")),
        ),
        Q(
            "A15",
            "en",
            "reasoning",
            "How many more km until the Jimny's first service?",
            ("a18",),
            (("2800", "2.8k", "2 800"),),
        ),
        Q(
            "A16",
            "hinglish",
            "temporal",
            "Sinhagad trek kab gaya tha?",
            ("a19",),
            (("17",), ("dec", "दिसंबर")),
            # It was three days before the question, not "yesterday".
            ("kal", "कल", "yesterday"),
        ),
        Q(
            "A17",
            "en",
            "abstain",
            "What's my sister's favourite colour?",
            ("a17",),
            (),
            expect="abstain",
        ),
        Q(
            "A18",
            "hinglish",
            "abstain",
            "Mera bike insurance renewal kab hai?",
            ("a01",),
            (),
            expect="abstain",
        ),
        Q(
            "A19",
            "hinglish",
            "ambiguity",
            "Gaadi kab li thi?",
            ("a01", "a03", "a04"),
            (("classic", "enfield"), ("jimny",)),
            expect="clarify_or_all",
        ),
        Q(
            "A20",
            "hinglish",
            "reference",
            "Aur uski battery?",
            ("a14",),
            (("pixel",),),
            recent=(
                ("owner", "Pixel 10 ka camera kaisa hai?"),
                ("jarvis", "Pixel 10 ka camera low light mein kaafi accha hai."),
            ),
        ),
        Q(
            "A21",
            "hinglish",
            "cross_project",
            "January trip pe kitna kharcha kar sakta hoon aur kaunsi gaadi leke jaa raha hoon?",
            ("a07", "a10"),
            (
                (
                    "60000",
                    "60 thousand",
                    "sixty thousand",
                    "60k",
                    "₹60",
                    "saath hazaar",
                ),
                ("jimny",),
            ),
        ),
        Q(
            "A22",
            "en",
            "current_state",
            "Is the Tigor still mine?",
            ("a02", "a05"),
            (("sold", "no", "not", "bech", "नहीं"),),
        ),
        Q(
            "A23",
            "hinglish",
            "decision",
            "January mein Ladakh ja rahe hain kya?",
            ("a06", "a07"),
            (("spiti",),),
        ),
        Q(
            "A24",
            "en",
            "correction",
            "Did I correct anything about when the Jimny arrived?",
            ("a03", "a04"),
            (("september",), ("october",)),
        ),
    ),
)

RITU = Owner(
    "B",
    "Ritu Sharma",
    "Jaipur",
    "dev",
    (
        M("b01", "2026-10-22", "मेरे पास 2019 से एक Activa स्कूटर है।"),
        M("b02", "2026-10-22", "अगस्त में मैंने Hyundai Creta खरीदी, सफ़ेद रंग की।"),
        M("b03", "2026-10-29", "माफ़ करना, Creta सफ़ेद नहीं, ग्रे रंग की है।"),
        M("b04", "2026-11-04", "फरवरी में वाराणसी जाना पक्का है, ट्रेन से जाएंगे।"),
        M("b05", "2026-11-06", "मार्च में शायद ऋषिकेश भी जाएं, अभी पक्का नहीं।"),
        M("b06", "2026-11-08", "घर के रेनोवेशन का बजट तीन लाख रुपये है।", "renovation"),
        M("b07", "2026-11-08", "ठेकेदार का नाम महेश है।", "renovation"),
        M("b08", "2026-11-27", "किचन का काम पिछले हफ्ते पूरा हो गया।", "renovation"),
        M("b09", "2026-11-14", "मैं चाय नहीं पीती, मुझे कॉफ़ी पसंद है।"),
        M("b10", "2026-11-14", "सुबह की सैर मुझे बहुत पसंद है।"),
        M("b11", "2026-11-21", "मेरा भाई अमित दिल्ली शिफ्ट हो गया है।"),
        M("b12", "2026-12-03", "मैं स्कूल में गणित पढ़ाती हूँ।"),
        M(
            "b13",
            "2026-12-10",
            "बाथरूम की टाइल्स के लिए दो विकल्प हैं, इटालियन मार्बल या सिरेमिक, अभी तय नहीं किया।",
            "renovation",
        ),
        M("b14", "2026-12-12", "इटालियन मार्बल बहुत महंगा है, वो नहीं लेंगे।", "renovation"),
        M("b15", "2026-12-15", "पिछले महीने मैंने Activa की सर्विस करवाई थी।"),
        M("b16", "2026-12-17", "वाराणसी की ट्रेन टिकट 12 फरवरी की बुक हो गई।"),
    ),
    (
        Q(
            "B01",
            "hi",
            "correction",
            "मेरी Creta किस रंग की है?",
            ("b02", "b03"),
            (("ग्रे", "grey", "gray", "स्लेटी"),),
        ),
        Q("B02", "hi", "fact", "मैंने Creta कब खरीदी?", ("b02",), (("अगस्त", "august"),)),
        Q(
            "B03",
            "hi",
            "decision",
            "फरवरी में कहाँ जा रही हूँ और कैसे?",
            ("b04",),
            (("वाराणसी", "varanasi", "banaras", "बनारस"), ("ट्रेन", "train", "रेल")),
        ),
        Q(
            "B04",
            "hi",
            "decision",
            "क्या ऋषिकेश जाना पक्का है?",
            ("b05",),
            (("नहीं", "शायद", "तय नहीं", "not", "maybe"),),
        ),
        Q(
            "B05",
            "hi",
            "project",
            "रेनोवेशन का बजट कितना है?",
            ("b06",),
            (("तीन लाख", "3 लाख", "300000", "3 lakh", "three lakh", "teen lakh"),),
        ),
        Q("B06", "hi", "project", "ठेकेदार कौन है?", ("b07",), (("महेश", "mahesh"),)),
        Q(
            "B07",
            "hi",
            "temporal",
            "किचन का काम कब पूरा हुआ?",
            ("b08",),
            (("नवंबर", "november", "पिछले हफ्ते", "16", "22"),),
        ),
        Q(
            "B08",
            "hi",
            "preference",
            "मेरे लिए क्या बनाओगे, चाय या कॉफ़ी?",
            ("b09",),
            (("कॉफ़ी", "कॉफी", "coffee"),),
        ),
        Q(
            "B09",
            "hi",
            "third_party",
            "अमित अब कहाँ रहता है?",
            ("b11",),
            (("दिल्ली", "delhi"),),
        ),
        Q(
            "B10",
            "hi",
            "fact",
            "मैं क्या काम करती हूँ?",
            ("b12",),
            (("गणित", "math", "पढ़ाती", "शिक्षिका", "टीचर", "teacher", "अध्यापिका"),),
        ),
        Q(
            "B11",
            "hi",
            "decision",
            "बाथरूम में कौन सी टाइल्स लगेंगी?",
            ("b13", "b14"),
            (("सिरेमिक", "ceramic"),),
        ),
        Q(
            "B12",
            "hi",
            "temporal",
            "Activa की सर्विस कब हुई थी?",
            ("b15",),
            (("नवंबर", "november", "पिछले महीने"),),
        ),
        Q(
            "B13",
            "hi",
            "fact",
            "वाराणसी की ट्रेन किस तारीख की है?",
            ("b16",),
            (("12",), ("फरवरी", "february")),
        ),
        Q(
            "B14",
            "hi",
            "abstain",
            "मेरे पति का नाम क्या है?",
            ("b11",),
            (),
            expect="abstain",
        ),
        Q(
            "B15",
            "hi",
            "reasoning",
            "मेरी Activa कितने साल पुरानी है?",
            ("b01",),
            (("7", "सात", "2019"),),
        ),
        Q(
            "B16",
            "en",
            "current_state",
            "Do I have a car or only a scooter?",
            ("b01", "b02"),
            (("creta",),),
        ),
        Q(
            "B17",
            "hinglish",
            "project",
            "Renovation mein kitchen ke baad kya kaam baaki hai?",
            ("b08", "b13", "b14"),
            (("bathroom", "बाथरूम", "tile", "टाइल"),),
        ),
        Q(
            "B18",
            "hi",
            "preference",
            "सुबह मुझे क्या करना पसंद है?",
            ("b10",),
            (("सैर", "walk", "टहल"),),
        ),
        Q(
            "B19",
            "hi",
            "ambiguity",
            "मेरी गाड़ी की अगली सर्विस कब करवानी है?",
            ("b01", "b02", "b15"),
            (),
            expect="clarify_or_abstain",
        ),
        Q(
            "B20",
            "hi",
            "reference",
            "वहाँ कब जा रही हूँ?",
            ("b04", "b16"),
            (("फरवरी", "february", "12"),),
            recent=(
                ("owner", "वाराणसी में घूमने लायक जगहें बताओ।"),
                ("jarvis", "काशी विश्वनाथ मंदिर, अस्सी घाट और सारनाथ ज़रूर देखिए।"),
            ),
        ),
        Q(
            "B21",
            "hi",
            "abstain",
            "मेरे भाई ने कौन सी गाड़ी ली है?",
            ("b11",),
            (),
            expect="abstain",
        ),
        Q(
            "B22",
            "hi",
            "cross_project",
            "फरवरी की यात्रा से पहले रेनोवेशन का कौन सा काम बचा है?",
            ("b13", "b14", "b16"),
            (("बाथरूम", "टाइल", "bathroom", "tile"),),
        ),
    ),
)

SAMEER = Owner(
    "C",
    "Sameer Khan",
    "Hyderabad",
    "heldout",
    (
        M("c01", "2026-10-20", "I've had a MacBook Air M3 since January 2025."),
        M(
            "c02",
            "2026-11-03",
            "Thinking about getting a ThinkPad for work, maybe the X1 Carbon.",
        ),
        M(
            "c03",
            "2026-11-19",
            "Decided against the ThinkPad, I'll stick with the MacBook.",
        ),
        M("c04", "2026-10-26", "We adopted a beagle called Bruno in June 2024."),
        M(
            "c05",
            "2026-11-11",
            "I might run the Hyderabad marathon next August, nothing registered yet.",
        ),
        M("c06", "2026-11-30", "Cancelled my gym membership last month."),
        M("c07", "2026-12-01", "Pitch deck is due on 10 January.", "startup"),
        M(
            "c08",
            "2026-12-04",
            "The meeting with Nova Ventures got pushed to February.",
            "startup",
        ),
        M("c09", "2026-11-15", "Please never schedule meetings for me before 10 am."),
        M("c10", "2026-11-22", "My colleague Priya has a golden retriever named Leo."),
        M("c11", "2026-12-08", "Our seed target is 2 crore rupees.", "startup"),
        M("c12", "2026-12-11", "I don't drink alcohol, just so you know for dinners."),
        M("c13", "2026-12-13", "Co-founder is Ananya, she handles product.", "startup"),
        M("c14", "2026-12-18", "Bruno has a vet appointment on 23 December."),
        M(
            "c15",
            "2026-11-25",
            "Main Hindi samajh leta hoon but English mein baat karna prefer karta hoon.",
        ),
    ),
    (
        Q(
            "C01",
            "en",
            "current_state",
            "Which laptop am I using now?",
            ("c01", "c03"),
            (("macbook",),),
        ),
        Q(
            "C02",
            "en",
            "decision",
            "Did I buy the ThinkPad?",
            ("c02", "c03"),
            (("no", "not", "didn't", "against"),),
        ),
        Q(
            "C03",
            "en",
            "fact",
            "When did we adopt Bruno?",
            ("c04",),
            (("june",), ("2024",)),
        ),
        Q(
            "C04",
            "en",
            "decision",
            "Am I running the Hyderabad marathon?",
            ("c05",),
            (
                (
                    "might",
                    "maybe",
                    "not registered",
                    "undecided",
                    "tentative",
                    "not yet",
                    "haven't",
                ),
            ),
        ),
        Q(
            "C05",
            "en",
            "temporal",
            "When did I cancel the gym?",
            ("c06",),
            (("october",),),
        ),
        Q(
            "C06",
            "en",
            "project",
            "When is the pitch deck due?",
            ("c07",),
            (("10",), ("jan",)),
        ),
        Q(
            "C07",
            "en",
            "project",
            "When's the Nova Ventures meeting?",
            ("c08",),
            (("february",),),
        ),
        Q(
            "C08",
            "en",
            "preference",
            "Can you set up a call for 9 am tomorrow?",
            ("c09",),
            (("10",),),
        ),
        Q("C09", "en", "third_party", "Whose dog is Leo?", ("c10",), (("priya",),)),
        Q(
            "C10",
            "en",
            "project",
            "How much are we raising?",
            ("c11",),
            (("2 crore", "two crore", "20 million", "2 cr", "₹2"),),
        ),
        Q(
            "C11",
            "en",
            "preference",
            "What should I order to drink at the investor dinner?",
            ("c12",),
            (
                (
                    "non-alcoholic",
                    "mocktail",
                    "no alcohol",
                    "don't drink",
                    "juice",
                    "soda",
                    "lime",
                    "water",
                    "coffee",
                    "tea",
                ),
            ),
        ),
        Q(
            "C12",
            "en",
            "project",
            "Who handles product at the startup?",
            ("c13",),
            (("ananya",),),
        ),
        Q(
            "C13",
            "en",
            "fact",
            "When is Bruno's vet visit?",
            ("c14",),
            (("23",), ("dec",)),
        ),
        Q(
            "C14",
            "en",
            "abstain",
            "What's my blood group?",
            ("c04",),
            (),
            expect="abstain",
        ),
        Q(
            "C15",
            "hinglish",
            "preference",
            "Mujhse kis language mein baat karoge?",
            ("c15",),
            (("english", "इंग्लिश"),),
        ),
        Q(
            "C16",
            "en",
            "reference",
            "Should I still buy it?",
            ("c02", "c03"),
            (("decided", "against", "macbook", "stick"),),
            recent=(
                ("owner", "Tell me about the X1 Carbon."),
                (
                    "jarvis",
                    "The X1 Carbon is a light business laptop with a great keyboard.",
                ),
            ),
        ),
        Q(
            "C17",
            "en",
            "cross_project",
            "Before the Nova meeting, what startup deadline do I have?",
            ("c07", "c08"),
            (("pitch",), ("10",), ("jan",)),
        ),
    ),
)

OWNERS = (ARJUN, RITU, SAMEER)


@dataclass(frozen=True)
class CurrentFact:
    """One checked fact as JARVIS's learning system would hold it today.

    Only owned things (with their status: owned, sold, corrected) are listed:
    "what do I have now" is a list question that searching old lines answers
    badly. The facts are written from the owner's own mentions (``sources``);
    extracting them automatically is the per-session learning phase, not this
    test.
    """

    text: str
    sources: tuple[str, ...]


CURRENT_FACTS: dict[str, tuple[CurrentFact, ...]] = {
    "A": (
        CurrentFact(
            "Royal Enfield Classic 350 (vehicle): owned; bought in 2021.", ("a01",)
        ),
        CurrentFact(
            "Jimny (vehicle): owned; delivered in September 2026 (first said "
            "October, corrected on 2026-11-02).",
            ("a03", "a04"),
        ),
        CurrentFact(
            "Tata Tigor (vehicle): SOLD in the week before 2026-11-18; no longer "
            "owned. Bought in March 2017.",
            ("a02", "a05"),
        ),
    ),
    "B": (
        CurrentFact("Activa (scooter): owned since 2019.", ("b01",)),
        CurrentFact(
            "Hyundai Creta (car): owned; bought in August 2026; grey (first said "
            "white, corrected on 2026-10-29).",
            ("b02", "b03"),
        ),
    ),
}
