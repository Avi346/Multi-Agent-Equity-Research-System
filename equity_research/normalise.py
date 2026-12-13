import re
from datetime import date

MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]

UNITS = [
    (r"\blakhs?\b|\blacs?\b", 0.01),
    (r"\bcrores?\b|\bcr\b", 1),
    (r"\bmillions?\b|\bmn\b", 0.1),
    (r"\bbillions?\b|\bbn\b", 100),
    (r"\bthousands?\b|'000", 0.0001),
]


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


def find_date(text: str) -> date | None:
    match = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", text)
    if match:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    match = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9}),?\s+(\d{4})", text)
    if match:
        return date(int(match.group(3)), month_number(match.group(2)), int(match.group(1)))
    match = re.search(r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})", text)
    if match:
        return date(int(match.group(3)), month_number(match.group(1)), int(match.group(2)))
    return None


def short_year(text: str) -> int:
    return int(text) % 100


def period_from_label(text: str) -> str | None:
    match = re.search(r"\b(Q[1-4]|H[12]|9M)?\s*FY\s*'?(\d{4}|\d{2})(?:\s*[-/]\s*(\d{4}|\d{2}))?\s*(Q[1-4]|H[12]|9M)?\b",
                      text, re.IGNORECASE)
    if not match:
        return None
    before, first_year, second_year, after = match.groups()
    year_text = first_year
    if second_year:
        year_text = second_year
    year = short_year(year_text)
    part = ""
    if before:
        part = before.upper()
    elif after:
        part = after.upper()
    if part == "9M":
        part = "M9"
    return f"FY{year:02d}{part}"


def period_from_date(text: str, fy_end: str) -> str | None:
    day = find_date(text)
    if not day:
        return None
    year = fiscal_year(day, fy_end)
    months = months_into_year(day, fy_end)
    words = text.lower()
    if "nine months" in words or "9 months" in words:
        return f"FY{year % 100:02d}M9"
    if "half year" in words or "six months" in words or "6 months" in words:
        return f"FY{year % 100:02d}H{months // 6}"
    if "year ended" in words and "quarter" not in words:
        return f"FY{year % 100:02d}"
    return f"FY{year % 100:02d}Q{(months + 2) // 3}"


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
