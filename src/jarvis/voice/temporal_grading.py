"""Conservative offline contradiction checks; silence is not a quality pass.

Only recognized calendar claims tied to a released entity are compared. This
does not replace human grading of paraphrases, inference wording or omissions.
"""

import calendar
import re
from datetime import date

from jarvis.memory.personal_time import _RELATIVE_UNITS

_MONTHS = {
    name.casefold(): i
    for i in range(1, 13)
    for name in (calendar.month_name[i], calendar.month_abbr[i])
}
_MONTHS.update(
    zip(
        [
            "जनवरी",
            "फ़रवरी",
            "मार्च",
            "अप्रैल",
            "मई",
            "जून",
            "जुलाई",
            "अगस्त",
            "सितंबर",
            "अक्टूबर",
            "नवंबर",
            "दिसंबर",
        ],
        range(1, 13),
    )
)
_MONTHS.update({"sept": 9, "फरवरी": 2, "सितम्बर": 9, "दिसंबर": 12})
_MONTH = r"(?<!\w)(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")(?!\w)"
_YEARS = {
    key: offset for key, (unit, offset) in _RELATIVE_UNITS.items() if unit == "year"
}
_YEARS.update(
    {
        "पिछले साल": -1,
        "पिछले वर्ष": -1,
        "इस साल": 0,
        "इस वर्ष": 0,
        "अगले साल": 1,
        "अगले वर्ष": 1,
    }
)


def temporal_claim_issues(answer, facts, clock):
    # Source quotations retain their original anchor and are not new claims.
    text = re.sub(r'"[^"\n]*"|“[^”\n]*”', "", answer.casefold())
    issues = []
    names = {
        match.group(1).strip().casefold()
        for fact in facts
        if (match := re.search(r":\s*([^;]+)", fact.get("text", "")))
    }
    for fact in facts:
        label = re.search(r":\s*([^;]+)", fact.get("text", ""))
        if not label:
            continue
        name = label.group(1).strip().casefold()
        # A contrast or independent clause can report a different event for
        # the same item. Bind dates only within the clause that names the
        # entity and its event; do not resolve an elliptical/pronoun clause
        # by borrowing a date or predicate from its neighbour. Such cases
        # still require the original manual answer review.
        for sentence in re.split(
            r"[.!?।;\n]|(?:,\s*)?\b(?:but|whereas|however|although)\b", text
        ):
            if not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", sentence):
                continue
            if (
                sum(
                    bool(re.search(r"(?<!\w)" + re.escape(other) + r"(?!\w)", sentence))
                    for other in names
                )
                != 1
            ):
                continue
            # Avoid binding several entities/dates to each other. Unrecognized
            # and multi-date wording remains subject to the original review.
            predicates = {
                "acquired": r"(?<!\w)(?:acquired|bought|purchased|got|liya|li|kharida|kharidi)(?!\w)|लिया|ली थी|खरीदा|खरीदी",
                "disposed": r"(?<!\w)(?:sold|lost|gave away|disposed|becha|bechi|diya)(?!\w)|बेचा|बेची|खो दिया|दे दिया",
                "temporal": r"(?<!\w)(?:planned|scheduled|trip|journey|event|visit|यात्रा|योजना)(?!\w)",
            }
            dates = [
                obj
                for key, pattern in predicates.items()
                if isinstance((obj := fact.get(key)), dict)
                and obj.get("earliest")
                and obj.get("latest")
                and obj.get("precision") != "unresolved"
                and re.search(pattern, sentence)
            ]
            if len(dates) != 1:
                continue
            obj = dates[0]
            first, last = (
                date.fromisoformat(obj["earliest"]),
                date.fromisoformat(obj["latest"]),
            )
            months = list(re.finditer(_MONTH, sentence))
            if len(months) > 1:
                continue
            # Explicit attribution dates are distinct from event dates.
            if re.search(r"\b(told|mentioned|said|recorded|learned)\b|बताया", sentence):
                continue
            if (
                months
                and first.month == last.month
                and _MONTHS[months[0].group()] != first.month
            ):
                issues.append(
                    {"code": "wrong_month", "evidence_ref": fact.get("evidence_ref")}
                )
            years = {
                int(year)
                for year in re.findall(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)", sentence)
            }
            for phrase, offset in _YEARS.items():
                if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", sentence):
                    years.add(clock.at.year + offset)
            if len(years) == 1 and not first.year <= next(iter(years)) <= last.year:
                issues.append(
                    {"code": "wrong_year", "evidence_ref": fact.get("evidence_ref")}
                )
            day = re.search(
                r"(?<!\d)\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH, sentence
            ) or re.search(_MONTH + r"\s+\d{1,2}(?!\d)", sentence)
            if (day and obj.get("precision") in ("month", "year")) or (
                months and obj.get("precision") == "year"
            ):
                issues.append(
                    {
                        "code": "unsupported_precision",
                        "evidence_ref": fact.get("evidence_ref"),
                    }
                )
    return issues
