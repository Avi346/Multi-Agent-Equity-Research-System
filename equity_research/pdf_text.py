import re

import pymupdf

NEAR_EMPTY_CHARS = 100
LINE_GAP = 0.5
CELL_GAP = 0.5
GLUE_GAP = 0.15
OVERLAP = 0.25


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


def words_by_direction(page: pymupdf.Page) -> dict[tuple, list[tuple]]:
    groups = {}
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            dx, dy = round(line["dir"][0]), round(line["dir"][1])
            chars = []
            for span in line["spans"]:
                chars += span["chars"]
            for rect, text in split_words(chars):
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
        if is_number(joined) and -OVERLAP * height < gap < GLUE_GAP * height:
            # the pdf split one number into touching pieces, like "1" "4.45"
            cells[-1] = joined
        elif gap < CELL_GAP * height and not both_numbers:
            cells[-1] += " " + word[4]
        else:
            cells.append(word[4])
    return " | ".join(cells)


def layout_rows(page: pymupdf.Page) -> str:
    groups = words_by_direction(page)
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
