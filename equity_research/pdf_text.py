import re

import pymupdf

NEAR_EMPTY_CHARS = 100
LINE_GAP = 0.5
CELL_GAP = 0.5
GLUE_GAP = 0.15
OVERLAP = 0.25
# a line of a slide that is only a period, or only a number; "FY26*" is a period with a footnote
PERIOD = r"(?:(?:Q[1-4]|H[12]|9M)\s?)?FY\s?['’]?\s?\d{2}(?:\d{2})?[*#^]*"
QUARTER = r"Q[1-4]\s?FY\s?['’]?\s?\d{2}"
CHART_NUMBER = r"[(₹]?\s?-?\d[\d,]*(?:\.\d+)?[%xkK]?\)?"


def split_words(chars: list[dict]) -> list[tuple[pymupdf.Rect, str]]:
    words = []
    rect, text = None, ""
    for char in chars:
        if char["c"].isspace():
            if text:
                words.append((rect, text))
            rect, text = None, ""
            continue
        box = pymupdf.Rect(char["bbox"])
        if rect is None:
            rect = box
        else:
            rect = rect | box
        text += char["c"]
    if text:
        words.append((rect, text))
    return words


def page_lines(page: pymupdf.Page) -> list[dict]:
    lines = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            chars = []
            for span in line["spans"]:
                chars += span["chars"]
            direction = (round(line["dir"][0]), round(line["dir"][1]))
            lines.append({"direction": direction, "words": split_words(chars), "parts": []})
    return lines


def words_by_direction(lines: list[dict]) -> dict[tuple, list[tuple]]:
    groups = {}
    for line in lines:
        dx, dy = line["direction"]
        for rect, text in line["words"]:
            # rotate the coordinates so every line reads left to right
            along = [rect.x0 * dx + rect.y0 * dy, rect.x1 * dx + rect.y1 * dy]
            across = [rect.y0 * dx - rect.x0 * dy, rect.y1 * dx - rect.x1 * dy]
            word = (min(along), min(across), max(along), max(across), text)
            groups.setdefault((dx, dy), []).append(word)
    return groups


def bottom_then_left(word: tuple) -> tuple:
    return (word[3], word[0])


def group_lines(words: list[tuple]) -> list[list[tuple]]:
    lines = []
    for word in sorted(words, key=bottom_then_left):
        if lines:
            first = lines[-1][0]
            if abs(word[3] - first[3]) <= LINE_GAP * (first[3] - first[1]):
                lines[-1].append(word)
                continue
        lines.append([word])
    return lines


def is_number(text: str) -> bool:
    return re.fullmatch(r"\(?-?[\d,]*\d(\.\d+)?\)?%?", text) is not None


def line_to_cells(line: list[tuple]) -> str:
    words = sorted(line)
    cells = [words[0][4]]
    for i in range(1, len(words)):
        prev, word = words[i - 1], words[i]
        height = max(word[3] - word[1], prev[3] - prev[1])
        gap = word[0] - prev[2]
        joined = cells[-1] + word[4]
        both_numbers = is_number(prev[4]) and is_number(word[4])
        # a period written with its chart value has a cell of its own, however close the next period stands
        placed = ": " in prev[4] or ": " in word[4]
        if is_number(joined) and -OVERLAP * height < gap < GLUE_GAP * height:
            # the pdf split one number into touching pieces, like "1" "4.45"
            cells[-1] = joined
        elif gap < CELL_GAP * height and not both_numbers and not placed:
            cells[-1] += " " + word[4]
        else:
            cells.append(word[4])
    return " | ".join(cells)


def chart_parts(words: list[tuple]) -> list[dict]:
    # a line made only of periods and numbers is cut into them ("Q1FY27 Q2FY27"); any other line has no parts
    parts = []
    longest = 0
    box, text = None, ""
    for word_box, word in words:
        longest = max(longest, len(word))
        if text == "":
            box, text = word_box, word
        else:
            box, text = box | word_box, f"{text} {word}"
        is_period = re.fullmatch(PERIOD, text) is not None
        if is_period or re.fullmatch(CHART_NUMBER, text):
            parts.append({"text": text, "box": box, "is_period": is_period, "values": [], "moved": False})
            text = ""
    # "2 4 8" is the number 248 printed with spaces, not three values
    if text != "" or (longest == 1 and len(words) > 1):
        return []
    return parts


def chart_numbers(lines: list[dict]) -> list[dict]:
    # a chart's numbers and periods are drawn together, with no words between them; a table has its row names there
    numbers = []
    stretch = []
    periods = 0
    for line in lines + [{"parts": []}]:
        for part in line["parts"]:
            if part["is_period"]:
                periods += 1
            else:
                stretch.append(part)
        if not line["parts"]:
            if periods >= 2:
                numbers += stretch
            stretch = []
            periods = 0
    return numbers


def middle(box: pymupdf.Rect) -> float:
    return (box.x0 + box.x1) / 2


def period_under(number: dict, periods: list[dict]) -> dict | None:
    closest = None
    smallest = 0.0
    for period in periods:
        aside = abs(middle(period["box"]) - middle(number["box"]))
        if aside > max(period["box"].width, number["box"].width) / 2:
            continue
        below = period["box"].y0 - number["box"].y0
        if below < 0 and number["box"].y0 - period["box"].y1 < period["box"].height:
            # printed less than a line under a period, like an occupancy under its quarter: it belongs there
            return None
        if below >= 0 and (closest is None or below + aside < smallest):
            closest = period
            smallest = below + aside
    return closest


def something_between(number: dict, period: dict, others: list[pymupdf.Rect]) -> bool:
    # a name or another period between the two means the number belongs to something else on the slide
    column = number["box"] | period["box"]
    bottom = (period["box"].y0 + period["box"].y1) / 2
    for box in others:
        if box.x1 > column.x0 and box.x0 < column.x1 and box.y0 > number["box"].y0 and box.y1 < bottom:
            return True
    return False


def top(part: dict) -> float:
    return part["box"].y0


def words_with_values(parts: list[dict]) -> list[tuple]:
    words = []
    for part in parts:
        text = part["text"]
        if part["values"]:
            written = []
            for value in sorted(part["values"], key=top):
                written.append(value["text"])
            text += ": " + " / ".join(written)
        if not part["moved"]:
            words.append((part["box"], text))
    return words


def place_chart_values(lines: list[dict]) -> None:
    # a chart prints each number at the height of its bar, so rows of text would sort the numbers by size and
    # lose their periods. Each number is written beside the period under it instead: "Q1FY27: 73,500"
    periods = []
    others = []
    for line in lines:
        if line["direction"] == (1, 0):
            line["parts"] = chart_parts(line["words"])
        for part in line["parts"]:
            if part["is_period"]:
                periods.append(part)
                others.append(part["box"])
        if not line["parts"]:
            for box, text in line["words"]:
                if re.search(r"\w", text):
                    others.append(box)
    for number in chart_numbers(lines):
        period = period_under(number, periods)
        if period is not None and not something_between(number, period, others):
            period["values"].append(number)
            number["moved"] = True
    for line in lines:
        if line["parts"]:
            line["words"] = words_with_values(line["parts"])


def pair_scanned_charts(text: str) -> str:
    # a scanned slide has no positions, but its text gives a chart as its numbers and then the quarters under them,
    # in the same order. Unsure cases are left alone: a quarter named twice, or not one number for each quarter
    lines = text.splitlines()
    numbers = []
    quarters = []
    for place, line in enumerate(text.splitlines() + ["end"]):
        line = line.strip()
        if line == "":
            continue
        if re.fullmatch(QUARTER, line):
            quarters.append(place)
            continue
        names = set()
        for quarter in quarters:
            names.add(lines[quarter].strip())
        # a half year or full year right after the quarters means two charts side by side
        if len(quarters) >= 2 and len(names) == len(quarters) == len(numbers) and not re.fullmatch(PERIOD, line):
            for quarter, number in zip(quarters, numbers, strict=True):
                lines[quarter] = f"{lines[quarter].strip()}: {lines[number].strip()}"
                lines[number] = ""
        is_number = re.fullmatch(CHART_NUMBER, line) is not None
        # growth rates printed beside the values are not part of the same list
        new_kind = len(numbers) > 0 and line.endswith("%") != lines[numbers[-1]].strip().endswith("%")
        if quarters or new_kind or not is_number:
            numbers = []
        quarters = []
        if is_number:
            numbers.append(place)
    return "\n".join(lines)


def layout_rows(page: pymupdf.Page, is_slide: bool = False) -> str:
    lines = page_lines(page)
    if is_slide:
        place_chart_values(lines)
    groups = words_by_direction(lines)
    rows = []
    for words in sorted(groups.values(), key=len, reverse=True):
        for line in group_lines(words):
            rows.append(line_to_cells(line))
    return "\n".join(rows)


def open_pdf(path) -> pymupdf.Document:
    pdf = pymupdf.open(path)
    # a pdf portfolio is a cover page with the real report attached
    biggest, biggest_size = None, 0
    for i in range(pdf.embfile_count()):
        info = pdf.embfile_info(i)
        if info["filename"].lower().endswith(".pdf") and info["size"] > biggest_size:
            biggest, biggest_size = i, info["size"]
    if biggest is not None:
        inner = pymupdf.open(stream=pdf.embfile_get(biggest), filetype="pdf")
        if len(inner) > len(pdf):
            pdf.close()
            return inner
    return pdf
