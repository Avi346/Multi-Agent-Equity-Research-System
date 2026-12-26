import re
from datetime import date, timedelta

MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]

MONTH_NAME = "(?:" + "|".join(MONTHS) + "|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)"
YEAR_NUMBER = r"(\d{4}|\d{2})\b"
PART = "(?:Q[1-4]|[1-4]Q|H[12]|[12]H|9M|M9)"
PERIOD_LABEL = (rf"\b({PART})?[\s-]*FY\s*['\u2019]?(\d{{4}}|\d{{2}})(?:\s*[-/]\s*(\d{{4}}|\d{{2}}))?"
                rf"[\s-]*({PART})?\b")
# the words that give the length of a period, in months. "Half year ended" also holds the words "year ended", so
# what one pattern finds is taken out of the text before the next pattern
LENGTHS = [
    (r"\bhalf[\s-]*year|\b(six|6)[\s-]*months", 6),
    (r"\b(nine|9)[\s-]*months", 9),
    (r"\bquarter|\b(three|3)[\s-]*months", 3),
    (r"\byear[\s-]*ended|\b(twelve|12)[\s-]*months", 12),
]

UNITS = [
    (r"\blakhs?\b|\blacs?\b", 0.01),
    (r"\bcrores?\b|\bcr\b", 1),
    (r"\bmillions?\b|\bmn\b", 0.1),
    (r"\bbillions?\b|\bbn\b", 100),
    (r"\bthousands?\b|'000", 0.0001),
]
MILLION_TONNES = r"\bmnt\b|\bmmt\b|\bm[nm]?tpa\b"
# "K units", "Nos. in '000", "units in 000s"
THOUSAND = r"\bk\b|(?<![\d,])['\u2018\u2019]?000(?:['\u2019]?s)?\b"
RUPEE_WORD = r"(?:\u20b9|\brs\b\.?|\binr\b|\brupees?\b)"


def month_number(name: str) -> int:
    for i, month in enumerate(MONTHS, start=1):
        if name.lower().startswith(month[:3]):
            return i
    raise ValueError(f"not a month: {name}")


def fiscal_year(day: date, fy_end: str) -> int:
    end_month = month_number(fy_end)
    if day.month > end_month:
        return day.year + 1
    return day.year


def months_into_year(day: date, fy_end: str) -> int:
    start_month = month_number(fy_end) % 12 + 1
    return (day.month - start_month) % 12 + 1


def real_date(year: str, month: int, day: str) -> date | None:
    full_year = int(year)
    if full_year < 100:
        full_year += 2000
    try:
        return date(full_year, month, int(day))
    except ValueError:
        return None


def find_dates(text: str) -> list[date]:
    days = []
    for day, month, year in re.findall(r"\b(\d{1,2})[./-](\d{1,2})[./-]" + YEAR_NUMBER, text):
        days.append(real_date(year, int(month), day))
    for day, month, year in re.findall(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s.-]+({MONTH_NAME})[\s.,'-]+" + YEAR_NUMBER,
                                       text, re.IGNORECASE):
        days.append(real_date(year, month_number(month), day))
    for month, day, year in re.findall(rf"\b({MONTH_NAME})[\s.-]+(\d{{1,2}})(?:st|nd|rd|th)?[\s.,'-]+" + YEAR_NUMBER,
                                       text, re.IGNORECASE):
        days.append(real_date(year, month_number(month), day))
    found = []
    for day in days:
        if day is not None:
            found.append(day)
    return found


def find_date(text: str) -> date | None:
    days = find_dates(text)
    if not days:
        return None
    return days[0]


def short_year(text: str) -> int:
    return int(text) % 100


def part_name(text: str) -> str:
    # "2Q" is Q2, "1H" is H1 and "9M" is M9
    if text[0].isdigit():
        text = text[1] + text[0]
    return text.upper()


def period_from_label(text: str) -> str | None:
    match = re.search(PERIOD_LABEL, text, re.IGNORECASE)
    if not match:
        return None
    before, first_year, second_year, after = match.groups()
    year_text = first_year
    if second_year:
        year_text = second_year
    year = short_year(year_text)
    part = ""
    if before:
        part = part_name(before)
    elif after:
        part = part_name(after)
    return f"FY{year:02d}{part}"


def months_named(text: str) -> int:
    # 0 if the text names no length, or more than one
    rest = text.lower()
    found = []
    for pattern, months in LENGTHS:
        if re.search(pattern, rest):
            found.append(months)
            rest = re.sub(pattern, " ", rest)
    if len(found) != 1:
        return 0
    return found[0]


def period_ending(day: date, months: int, fy_end: str) -> str | None:
    # None if no period of this length ends on this day
    into_year = months_into_year(day, fy_end)
    if (day + timedelta(days=1)).day != 1:
        return None
    year = f"FY{fiscal_year(day, fy_end) % 100:02d}"
    if months == 3 and into_year % 3 == 0:
        return f"{year}Q{into_year // 3}"
    if months == 6 and into_year % 6 == 0:
        return f"{year}H{into_year // 6}"
    if months == 9 and into_year == 9:
        return f"{year}M9"
    if months == 12 and into_year == 12:
        return year
    return None


def period_from_date(text: str, fy_end: str) -> str | None:
    day = find_date(text)
    if not day:
        return None
    period = period_ending(day, months_named(text), fy_end)
    if period:
        return period
    # a date alone is taken as the quarter it falls in
    quarter = (months_into_year(day, fy_end) + 2) // 3
    return f"FY{fiscal_year(day, fy_end) % 100:02d}Q{quarter}"


def periods_in_heading(text: str, fy_end: str) -> list[str]:
    # every period the heading can mean: 30.09.2026 ends a quarter and a half year. Empty when it is not clear
    label = re.sub(r"\b(un)?audited\b|\breviewed\b|\brestated\b", " ", text, flags=re.IGNORECASE)
    label = label.strip(" .,:|()*#")
    if re.fullmatch(PERIOD_LABEL, label, re.IGNORECASE):
        return [period_from_label(label)]
    dates = find_dates(text)
    if len(dates) != 1:
        return []
    named = period_ending(dates[0], months_named(text), fy_end)
    if named is not None:
        return [named]
    found = []
    for months in [3, 6, 9, 12]:
        period = period_ending(dates[0], months, fy_end)
        if period is not None:
            found.append(period)
    return found


def shift_quarter(period: str, quarters: int) -> str:
    year, quarter = int(period[2:4]), int(period[5])
    index = year * 4 + quarter - 1 + quarters
    return f"FY{index // 4:02d}Q{index % 4 + 1}"


def period_from_phrase(text: str, current: str) -> str | None:
    words = text.lower()
    if re.search(r"same quarter (of )?(last|previous|the previous) year|corresponding quarter|year[- ]ago quarter", words):
        return shift_quarter(current, -4)
    if re.search(r"(previous|preceding|last|sequential) quarter", words):
        return shift_quarter(current, -1)
    if re.search(r"(previous|preceding|last) (financial |fiscal )?year", words):
        return f"FY{int(current[2:4]) - 1:02d}"
    if re.search(r"(this|current) quarter", words):
        return current
    return None


def to_period(text: str, fy_end: str = "March", current: str | None = None) -> str | None:
    period = period_from_label(text)
    if period:
        return period
    period = period_from_date(text, fy_end)
    if period:
        return period
    if current:
        return period_from_phrase(text, current)
    return None


def to_crore(value: float, unit: str) -> float:
    unit = unit.lower()
    for pattern, factor in UNITS:
        if re.search(pattern, unit):
            return value * factor
    if re.search(r"₹|\brs\b|\brupees?\b|\binr\b", unit):
        return value / 10**7
    raise ValueError(f"unknown unit: {unit}")


def to_basis(text: str) -> str | None:
    words = text.lower()
    consolidated = "consolidated" in words
    standalone = re.search(r"stand[\s-]?alone", words) is not None
    if consolidated and not standalone:
        return "consolidated"
    if standalone and not consolidated:
        return "standalone"
    return None


def unit_words(unit: str | None, value: float) -> str:
    # "MT" is million tonnes or metric tonnes. No listed company sells under 1,000 tonnes in a quarter, so a
    # small number of them is in millions
    if unit is None:
        return ""
    words = unit.lower().strip()
    if words == "mt" and abs(value) < 1000:
        return "million tonnes"
    words = re.sub(MILLION_TONNES, "million tonnes", words)
    words = re.sub(THOUSAND, "thousand", words)
    return re.sub(r"\bmt\b", "tonnes", words)


def money_scale(unit: str) -> float | None:
    words = unit.lower()
    for pattern, factor in UNITS:
        if re.search(pattern, words):
            rest = re.sub(pattern, " ", words)
            rest = re.sub(r"₹|\brs\b|\brupees?\b|\binr\b|\bin\b", " ", rest)
            if re.sub(r"[^a-z]+", "", rest) == "":
                return factor
            return None
    return None


def stated_money_scales(text: str) -> dict[float, str]:
    # the scale a page gives its money in, as printed: {0.1: "₹ in million"}. "₹ 50 lakh" is one amount with its own
    # scale and says nothing about the others, so a number in between does not count
    found = {}
    for pattern, factor in UNITS:
        match = re.search(rf"{RUPEE_WORD}[\s(]*(?:in\s+)?(?:{pattern})", text.lower())
        if match:
            found[factor] = " ".join(match.group().split())
    return found


def names_scale(text: str, wanted: float) -> bool:
    for pattern, factor in UNITS:
        if factor == wanted and re.search(pattern, text.lower()):
            return True
    return False


# a metric label maps to one item: the first in this order whose words it contains, so "realisation per
# tonne" is a price (not a volume) and "occupied beds" or "revenue per occupied bed" are not census beds
ITEM_ORDER = [
    ("price", ["price", "realisation", "realization", "arpob", "revenue per", "per bed", "per patient", "per ton",
               "asp"]),
    ("occupied_beds", ["occupied"]),
    ("operational_beds", ["operational"]),
    ("occupancy", ["occupancy"]),
    ("beds", ["bed"]),
    ("one_off", ["one-off", "one off", "one-time", "one time", "exceptional"]),
    ("volume", ["volume", "units", "despatch", "dispatch", "tonne", "vehicle", "wheeler", "wholesale", "sold",
                "in numbers"]),
]


def item_of(metric_label: str) -> str | None:
    words = metric_label.lower()
    for item, item_words in ITEM_ORDER:
        for word in item_words:
            if word in words:
                return item
    return None


def input_of(metric_label: str) -> str | None:
    # the volume x price formula takes census beds or operational beds, whichever the occupancy is measured on
    item = item_of(metric_label)
    if item == "operational_beds":
        return "beds"
    return item
