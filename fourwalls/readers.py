"""Turns an uploaded file into text and tables. Nothing is written to disk."""
import csv
import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

import openpyxl
import pdfplumber
import xlrd

from .parse import CURRENCIES, header_roles, parse_date, to_paise

MAX_BYTES = 25 * 1024 * 1024


class NeedPassword(Exception):
    pass


class Unreadable(Exception):
    pass


@dataclass
class Doc:
    name: str
    text: str
    # Different ways of reading the same file; the parser keeps whichever passes its checks.
    candidates: list = field(default_factory=list)
    ocr: bool = False
    pages: list = field(default_factory=list)  # PDFs only: (width, height, words with positions)
    heading: tuple = ()  # the first table heading found by position: (its cells, {role: cell number})


def read(data: bytes, name: str, password: str | None = None) -> Doc:
    if len(data) > MAX_BYTES:
        raise Unreadable("This file is larger than 25 MB.")
    if not data.strip():
        raise Unreadable("This file is empty.")
    try:
        if data[:1024].lstrip().startswith(b"%PDF"):
            return _pdf(data, name, password)
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            return _ole(data, name, password)
        if data[:2] == b"PK":
            return _xlsx(data, name)
        if data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG" or data[4:8] == b"ftyp":
            return _from_words(name, [_ocr(data)], ocr=True)
        return _text(data, name)
    except (NeedPassword, Unreadable):
        raise
    except Exception as e:
        raise Unreadable(f"This file could not be read ({type(e).__name__}). It may be damaged or a type that is not supported.") from e


def _doc(name, grid):
    return Doc(name, "\n".join(" ".join(c for c in r if c) for r in grid), [grid])


def _cell(v):
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%d/%m/%Y")
    if isinstance(v, float):
        return f"{v:.6f}".rstrip("0").rstrip(".")  # fund units and prices need more than 2 decimals
    return str(v).strip()


def _xlsx(data, name):
    book = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    grids = [[[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)] for ws in book.worksheets]
    doc = _doc(name, max(grids, key=len))
    doc.candidates = sorted(grids, key=len, reverse=True)
    return doc


def _ole(data, name, password):
    import msoffcrypto
    try:
        office = msoffcrypto.OfficeFile(io.BytesIO(data))
        locked = office.is_encrypted()
    except Exception:
        locked = False
    if locked:
        if not password:
            raise NeedPassword
        out = io.BytesIO()
        try:
            office.load_key(password=password)
            office.decrypt(out)
        except Exception as e:
            raise NeedPassword from e
        data = out.getvalue()
        if data[:2] == b"PK":
            return _xlsx(data, name)
    book = xlrd.open_workbook(file_contents=data)
    sheet = max(book.sheets(), key=lambda s: s.nrows)
    grid = [[_cell(xlrd.xldate_as_datetime(c.value, book.datemode) if c.ctype == xlrd.XL_CELL_DATE else c.value)
             for c in sheet.row(i)] for i in range(sheet.nrows)]
    return _doc(name, grid)


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.cell = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            if not self.rows:
                self.rows.append([])
            self.rows[-1].append(" ".join("".join(self.cell).split()))
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def _text(data, name):
    """CSV and friends. Several banks give text or HTML files an .xls name."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
    if "\x00" in text:
        raise Unreadable("This type of file is not supported. Use PDF, Excel, CSV or a photo.")
    if re.search(r"<t(able|r)\b", text[:20000], re.I):
        table = _Table()
        table.feed(text)
        return _doc(name, table.rows)
    delim = max("\t,;|", key=text.count)
    return _doc(name, [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)])


def _once():
    """Page filter that drops repeats of a letter in the same spot: some banks print bold by drawing text twice."""
    seen = {}

    def keep(o):
        if o["object_type"] != "char":
            return True
        x = int(o["x0"])
        if any(abs(o["x0"] - x0) < 1 and abs(o["top"] - top) < 3 for k in (x - 1, x, x + 1) for x0, top in seen.get((o["text"], k), ())):
            return False
        seen.setdefault((o["text"], x), []).append((o["x0"], o["top"]))
        return True
    return keep


def _rupees(words):
    """Joins "+", "₹" and "1,250.00" printed apart into one amount, so its sign is not read as part of the column before."""
    out = []
    for w in words:
        p = out[-1] if out else None
        if p and p["text"] in ("₹", "+₹", "+") and abs(p["top"] - w["top"]) < 4 and 0 <= w["x0"] - p["x1"] < 10 and (w["text"].startswith("₹") if p["text"] == "+" else re.match(r"[\d,]+\.\d{2}", w["text"])):
            out[-1] = {**w, "text": p["text"] + w["text"], "x0": p["x0"], "top": min(p["top"], w["top"]), "bottom": max(p["bottom"], w["bottom"])}
        else:
            out.append(w)
    return out


def _pdf(data, name, password):
    try:
        pdf = pdfplumber.open(io.BytesIO(data), password=password or "")
    except Exception as e:
        if "PasswordIncorrect" in repr(e) + repr(e.__cause__) + repr(e.__context__):
            raise NeedPassword from e
        raise
    with pdf:
        pages, sizes, tables, ruled, ocr = [], [], [], [], False
        for page in pdf.pages:
            for c in page.chars:
                if "rupee" in c["fontname"].lower() and re.match(r"[A-Za-z`]", c["text"]):  # these fonts draw the rupee sign in place of a letter
                    c["text"] = "₹"
            clean = page.filter(_once())
            words = _rupees(clean.extract_words(keep_blank_chars=False, x_tolerance=1.5))
            if len(words) < 5 and page.images:
                buf = io.BytesIO()
                page.to_image(resolution=200).original.save(buf, "PNG")
                words, ocr = _ocr(buf.getvalue()), True
                sizes.append((600, 600 * page.height / page.width))
            else:
                x, y = page.bbox[:2]
                words = [{**w, "x0": w["x0"] - x, "x1": w["x1"] - x, "top": w["top"] - y, "bottom": w["bottom"] - y} for w in words]
                sizes.append((page.width, page.height))
                for t in clean.find_tables():
                    grid = t.extract(x_tolerance=1.5)
                    if any(sum(bool(AMOUNT.match(l.strip())) for l in (c or "").split("\n")) > 1 for r in grid for c in r):
                        # No lines between the rows, so each cell holds many: only the columns can be used
                        ruled += [[(b[0] - x, b[2] - x) for b in r.cells if b] for r in t.rows]
                    else:
                        tables += [[" ".join((c or "").split()) for c in r] for r in grid] + [[]]
            pages.append(words)
    doc = _from_words(name, pages, ocr, ruled)
    doc.pages = [(*size, words) for size, words in zip(sizes, pages)]
    if tables:
        doc.candidates.insert(0, tables)
    return doc


def picture(data, password, number):
    """One PDF page as a PNG for the screen."""
    with pdfplumber.open(io.BytesIO(data), password=password or "") as pdf:
        out = io.BytesIO()
        pdf.pages[number].to_image(resolution=130).original.save(out, "PNG")
        return out.getvalue()


def _ocr(image: bytes):
    """Words with positions, using the text recognition built into macOS."""
    import sys
    if sys.platform != "darwin":
        raise Unreadable("Scanned statements can only be read on a Mac.")
    import Quartz
    import Vision
    src = Quartz.CGImageSourceCreateWithData(image, None)
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if img is None:
        raise Unreadable("This picture could not be opened.")
    width, height = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    scale = 600 / width
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None).performRequests_error_([req], None)
    words = []
    for o in req.results() or []:
        b, text = o.boundingBox(), o.topCandidates_(1)[0].string()
        x0, w = b.origin.x * width * scale, b.size.width * width * scale
        top = (1 - b.origin.y - b.size.height) * height * scale
        pos = 0
        for word in text.split():
            at = text.index(word, pos)
            pos = at + len(word)
            words.append({"text": word, "x0": x0 + w * at / len(text), "x1": x0 + w * pos / len(text),
                          "top": top, "bottom": top + b.size.height * height * scale})
    return words


def _lines(words):
    lines = []
    for w in sorted(words, key=lambda w: (w["top"] + w["bottom"]) / 2):
        mid = (w["top"] + w["bottom"]) / 2
        if lines and mid - lines[-1][0] <= 3.5:  # large print is often a little off its row
            lines[-1][1].append(w)
        else:
            lines.append([mid, [w]])
    out = []
    for mid, ws in lines:  # large print is often half a line off its row: join it where the words fit side by side
        if out and mid - out[-1][0] <= 0.5 * max(w["bottom"] - w["top"] for w in ws + out[-1][1]) and not any(a["x0"] < b["x1"] and b["x0"] < a["x1"] for a in ws for b in out[-1][1]):
            out[-1][1].extend(ws)
        else:
            out.append((mid, ws))
    return [(mid, sorted(ws, key=lambda w: w["x0"])) for mid, ws in out]


def _cells(line):
    cells = []
    for w in line:
        gap = 0.6 * (w["bottom"] - w["top"])
        if cells and w["x0"] - cells[-1]["x1"] < gap:
            cells[-1] = {**cells[-1], "x1": w["x1"], "text": cells[-1]["text"] + " " + w["text"]}
        else:
            cells.append(dict(w))
    return cells


AMOUNT = re.compile(r"[+-]?(?:₹|Rs\.?)?[\d,]+\.\d{2}(?:cr|dr|c|d)?$", re.I)


def _from_words(name, pages, ocr=False, ruled=()):
    """Rebuilds columns from word positions, for PDFs without ruled lines and for scans."""
    text, columns, fallback = [], [], [["Date", "Description", "Amount", "Balance"]]
    cols, roles, first = None, {}, ()
    for words in pages:
        last = None
        for mid, line in _lines(words):
            joined = " ".join(w["text"] for w in line)
            text.append(joined)
            cells = _cells(line)
            if last is not None and mid - last > 2.2 * (line[0]["bottom"] - line[0]["top"]) + 6:
                columns.append([])
            last = mid
            found = header_roles([c["text"] for c in cells])
            if found:
                for edges in ruled:  # headings are often centred, so the drawn columns say better where the entries below begin
                    if len(edges) == len(cells) and all(a <= (c["x0"] + c["x1"]) / 2 <= b for c, (a, b) in zip(cells, edges)):
                        cells = [{**c, "x0": a, "x1": b} for c, (a, b) in zip(cells, edges)]
                        break
                cols, roles = cells, found
                first = first or (cells, found)
                columns.append([c["text"] for c in cells])
            elif not cols:
                columns.append([c["text"] for c in cells])
            else:
                row = [""] * len(cols)
                money = [i for r, i in roles.items() if r in ("debit", "credit", "amount", "balance")]
                for w in line:
                    at = max((i for i, c in enumerate(cols) if c["x0"] <= w["x0"] + 2), default=0)
                    if AMOUNT.match(w["text"]):
                        near = min(money, key=lambda i: min(abs(cols[i]["x0"] - w["x0"]), abs(cols[i]["x1"] - w["x1"])))
                        if w["x1"] > cols[near]["x0"] - 5 and w["x0"] < cols[near]["x1"] + 30:
                            at = near
                    row[at] = (row[at] + " " + w["text"]).strip()
                columns.append(row)
            # Plain "date, words, amount(s)" lines, for layouts with unusual headings
            day, rest = parse_date(joined)
            tail = re.search(r"((?:\s+[+-]?(?:₹|Rs\.?)?\s?[\d,]+\.\d{2}(?:\s?(?:cr|dr|c|d)\b)?){1,3})\s*$", rest or "", re.I)
            if day and tail:
                nums = [n for n in re.findall(r"[+-]?(?:₹|Rs\.?)?\s?[\d,]+\.\d{2}(?:\s?(?:cr|dr|c|d)\b)?", tail[1], re.I) if to_paise(n)[0] is not None]
                words_before = rest[:tail.start()].strip()
                if len(nums) > 1 and words_before[-3:] in CURRENCIES:  # "USD 20.00  1,808.00": the first is not rupees
                    words_before += " " + nums.pop(0).strip()
                fallback.append([day.strftime("%d/%m/%Y"), words_before, nums[-2] if len(nums) > 1 else nums[-1],
                                 nums[-1] if len(nums) > 1 else ""])
    return Doc(name, "\n".join(text), [columns, fallback], ocr, heading=first)
