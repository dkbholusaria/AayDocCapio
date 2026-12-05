"""Fetch CESTAT case status / next hearing (https://cestat.gov.in/casestatus).

Verified against the live portal while this feature was built:

1. ``/casestatus`` is a CodeIgniter form (``#cauform``) posted back to the same
   URL with a hidden ``csrf_test_name``. The token is re-rendered on every
   response (page load, each dropdown change and each search), so it is read
   from the form afresh before every submit.
2. Two ``<select>``s decide what is asked for, and both auto-submit
   (``onChange="submitForm()"``) -- each change is a full page load that returns
   a fresh form and a fresh token. ``schema_type`` is the bench. ``app_type`` is
   the search key: ``dno`` (Diary No) or ``cno`` (Case No). The page always
   renders the **Diary No** variant first, so a Case-No search needs one extra
   post with ``app_type=cno`` (and its ``case_type``) before the number can be
   typed in.
3. The number goes into ``token_no`` with its year in ``token_year``. The search
   is sent with the portal's own Search button: the server tells the Diary No
   form from the Case No form by which submit button was pressed (``button1``
   or ``button2``), so ``form.submit()`` alone returns an empty page. The
   captcha block is hidden and pre-filled by the page's own script and the
   search is accepted with it; a code is read from ``/captcha?rand=...`` (a
   four-character mixed-case 100x35 JPEG) only when a search is refused, and a
   refusal is retried with a fresh image, bounded by ``max_attempts``. There is
   no audio endpoint and no separate check endpoint.
4. A match renders into the DataTables grid ``#example``: Applicant Name,
   Respondent Name, Diary No (concatenated, e.g. ``123452021``), Case No and an
   Action link to ``/casedetailreport/<opaque>/<bench>``. The opaque segment is
   not documented, so the fetcher follows the link (it opens in a new window,
   hence ``expect_popup``) instead of building the URL.
5. The detail page is server-rendered, GET and has no captcha: label/value
   rows (Diary no/Year, Case Type/Case No/Year, Date of Filing, Case Status,
   Impugn Type/Number/Date, Next Hearing Date, Bench type, Bench), a
   petitioner block, a respondent block and a CASE PROCEEDING DETAILS table
   (Bench Name/No., Hearing Date, Action on that day, Next Hearing date,
   Purpose). ``Next Hearing Date`` is often blank for a pending case and
   ``Bench`` is often blank; proceeding rows come back unordered, so they are
   sorted by hearing date; case numbers are zero-padded here but entered
   unpadded.

The captcha solver is :mod:`automation.gst.captcha` (ddddocr). Its ship-time
GST CNN is not used here (this portal draws a different glyph set, as on
GSTAT); only the OCR reads are taken, and a code is typed in only when
``should_submit`` is happy with a four-character read.

The parsing helpers are pure and run without Playwright, so they can be tested
against saved markup. No real case data appears in this file.
"""
from __future__ import annotations

import asyncio
import io
import re
import time
from html import unescape
from html.parser import HTMLParser
from typing import Callable

# Imported at module level like the ITAT fetcher does; the fetch degrades to a
# ``portal_error`` result when Playwright is not installed.
from playwright.async_api import async_playwright

CASE_STATUS_URL = "https://cestat.gov.in/casestatus"
CAPTCHA_URL = "https://cestat.gov.in/captcha"

# (label as shown on the portal, select value)
BENCH_OPTIONS = [
    ("Delhi", "delhi"), ("Chandigarh", "chandigarh"), ("Mumbai", "mumbai"),
    ("Ahmedabad", "ahmedabad"), ("Bangalore", "bangalore"), ("Allahabad", "allahabad"),
    ("Kolkata", "kolkata"), ("Chennai", "chennai"), ("Hyderabad", "hyderabad"),
]
SEARCH_OPTIONS = [
    ("Diary No", "dno"), ("Case No", "cno"), ("Party Name", "pno"),
    ("O-I-A/O-I-O", "ino"),
]
CASE_TYPE_OPTIONS = [
    ("Customs", "1"), ("Excise", "2"), ("Service Tax", "3"),
    ("Anti-dumping", "4"), ("Central Sale Tax", "5"),
]

# Party-name and O-I-A/O-I-O searches return a paged list; out of scope (F-59).
_SUPPORTED_SEARCH = ("dno", "cno")

_CAPTCHA_RE = re.compile(r"^[A-Za-z0-9]{4}$")
# A number cell that is empty apart from dashes/dots reads as blank.
_BLANK_RE = re.compile(r"^[\s\-.$]*$")
# Messages a wrong captcha renders (the portal has no status code for it).
_CAPTCHA_ERROR_RE = re.compile(
    r"(?:invalid|incorrect|wrong|not\s+valid)[^.]{0,40}?"
    r"(?:captcha|security\s+code|verification\s+code)"
    r"|(?:captcha|security\s+code|verification\s+code)[^.]{0,40}?"
    r"(?:invalid|incorrect|wrong|not\s+valid)", re.I)
_NO_RECORD_RE = re.compile(
    r"no\s+(?:records?|data|match(?:es)?|results?)|record\s+not\s+found"
    r"|not\s+found", re.I)
# The form's number input is maxlength=6; longer input is a bad case number.
_MAX_NUMBER = 6

_SKIP_TAGS = {"script", "style"}


def _match_option(options: list[tuple[str, str]], value) -> str:
    """Map a label (case/punctuation-insensitive) or a raw select value to its value.

    Returns ``""`` when nothing matches, so callers can tell a hit from a miss.
    """
    v = str(value or "").strip()
    if not v:
        return ""
    for _label, val in options:
        if val == v:
            return val
    norm = re.sub(r"[^a-z0-9]", "", v.lower())
    for label, val in options:
        if re.sub(r"[^a-z0-9]", "", label.lower()) == norm:
            return val
    for label, val in options:
        if norm and norm in re.sub(r"[^a-z0-9]", "", label.lower()):
            return val
    return ""


def _clean(value) -> str:
    """Collapse whitespace (``&nbsp;`` included) and trim."""
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def _blank(value) -> bool:
    return bool(_BLANK_RE.match(str(value or "")))


def parse_dmy(value) -> str:
    """Normalise a portal date to ``YYYY-MM-DD``; ``""`` when it is not a date.

    The detail page writes ``DD/MM/YYYY`` (the stage block sometimes
    ``DD-MM-YYYY``); ``YYYY-MM-DD`` is passed through unchanged so a date that
    has already been normalised survives a re-read.
    """
    text = _clean(value)
    if not text or _blank(text):
        return ""
    match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", text)
    if match:
        y, m, d = (int(x) for x in match.groups())
        return f"{y:04d}-{m:02d}-{d:02d}"
    match = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})$", text)
    if not match:
        return ""
    d, m, y = (int(x) for x in match.groups())
    if y < 100:
        y += 2000
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return ""
    return f"{y:04d}-{m:02d}-{d:02d}"


def _norm_case_no(value) -> dict:
    """Split ``TYPE/NUMBER/YEAR`` into ``type`` / ``no`` / ``year``.

    The detail page pads the number (``SERVICE TAX/0004321/2021``) while the
    form takes it unpadded, so ``no`` drops the leading zeros (kept as text)
    and ``year`` is the four-digit year. ``case_no`` keeps the portal's text
    with single spaces and the padding as shown, so it still reads like the
    portal; ``type`` is normalised for the ``case_type_label`` key.
    """
    text = _clean(value).upper().replace("_", " ")
    text = re.sub(r"\s*/\s*", "/", text)
    if not text:
        return {"type": "", "no": "", "year": "", "case_no": ""}
    parts = text.split("/")
    if len(parts) < 3:
        return {"type": "", "no": "", "year": "", "case_no": text}
    year, number = parts[-1], parts[-2]
    type_label = " ".join(parts[:-2])
    if not (year.isdigit() and len(year) == 4):
        return {"type": "", "no": "", "year": "", "case_no": text}
    return {
        "type": type_label,
        "no": str(int(number)) if number.isdigit() else number,
        "year": year,
        "case_no": f"{type_label}/{number}/{year}",
    }


class _Cell:
    __slots__ = ("text", "bold", "links")

    def __init__(self):
        self.text = ""
        self.bold = 0
        self.links: list[str] = []


class _Table:
    __slots__ = ("rows",)

    def __init__(self):
        self.rows: list[list[_Cell]] = []


class _PageParser(HTMLParser):
    """Collapse a portal page into its tables, tags dropped, entities undone.

    Each table is a list of rows, each row a list of cells carrying plain text,
    how often bold was opened in the cell (the portal wraps every label in
    ``<b>``) and any ``<a href>``. Text outside a table is dropped.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[_Table] = []
        self._stack: list[tuple[_Table, list[_Cell]]] = []
        self._cell: _Cell | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if tag == "table":
            table = _Table()
            self.tables.append(table)
            self._stack.append((table, []))
            self._cell = None
            return
        if not self._stack:
            return
        table, row = self._stack[-1]
        if tag == "tr":
            row = []
            self._stack[-1] = (table, row)
            table.rows.append(row)
            self._cell = None
            return
        if tag in ("td", "th"):
            self._cell = _Cell()
            row.append(self._cell)
            if tag == "th":
                self._cell.bold += 1
            return
        if self._cell is None:
            return
        if tag in ("b", "strong"):
            self._cell.bold += 1
        elif tag == "a":
            for name, value in attrs:
                if name == "href" and value:
                    self._cell.links.append(value.strip())
        elif tag == "br":
            self._cell.text += " "

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag in ("td", "th"):
            self._cell = None
        elif tag == "table" and self._stack:
            self._stack.pop()
            self._cell = None

    def handle_data(self, data):
        if self._skip or self._cell is None:
            return
        self._cell.text += data


def _parse_page(html_text: str) -> list[_Table]:
    parser = _PageParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    return parser.tables


def _is_bold(cell: _Cell) -> bool:
    return cell.bold > 0


def _label_pairs(tables: list[_Table]) -> list[tuple[str, _Cell]]:
    """``(label, value cell)`` pairs from two-column label rows on the page.

    Bold text marks the label; the next cell that is not bold is its value.
    Extra cells in the row (the stage block pads some rows) are ignored.
    """
    out: list[tuple[str, _Cell]] = []
    for table in tables:
        for row in table.rows:
            if len(row) < 2:
                continue
            label = _clean(row[0].text)
            if not label or not _is_bold(row[0]):
                continue
            value = next((c for c in row[1:] if not _is_bold(c)), None)
            out.append((label, value))
    return out


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]", "", _clean(text).lower())


def _find_label(pairs: list[tuple[str, _Cell]], *needles: str) -> str:
    """Value cell whose label matches a needle (punctuation-blind, exact)."""
    wanted = {_key(n) for n in needles}
    for label, cell in pairs:
        if _key(label) in wanted:
            return _clean(cell.text) if cell is not None else ""
    return ""


def _section(tables: list[_Table], needle: str) -> _Table | None:
    """First table whose first row is the section title containing ``needle``."""
    for table in tables:
        if not table.rows:
            continue
        head = _clean(" ".join(c.text for c in table.rows[0])).upper()
        if needle in head:
            return table
    return None


def _section_value(table: _Table | None, *needles: str) -> str:
    if table is None:
        return ""
    pairs = [
        (_clean(row[0].text), row[1])
        for row in table.rows
        if len(row) >= 2 and not _is_bold(row[1])
    ]
    return _find_label(pairs, *needles)


def parse_proceedings(table_or_rows) -> list[dict]:
    """Rows of the CASE PROCEEDING DETAILS table, ordered by hearing date.

    Accepts the parsed table, a list of its rows or the detail page's HTML.
    A header row is skipped, empty rows dropped; rows that stop early (no
    purpose) are padded. Dates are normalised; a cell that is blank apart from
    ``&nbsp;`` stays empty. Ties keep the benign fields so the order is stable.
    """
    if isinstance(table_or_rows, str):
        tables = _parse_page(table_or_rows)
        found = _section(tables, "PROCEEDING")
        if found is None:
            # No section title (a synthetic or partial page): pick the table
            # whose header names the proceeding columns.
            found = next(
                (t for t in tables
                 if any("hearingdate" in "".join(_key(c.text) for c in row)
                        for row in t.rows[:3])),
                tables[0] if tables else None)
        table_or_rows = found
    if isinstance(table_or_rows, _Table):
        rows = table_or_rows.rows
    elif table_or_rows:
        rows = table_or_rows
    else:
        return []
    out: list[dict] = []
    for row in rows:
        if not row or len(row) < 2:
            continue
        texts = [_clean(c.text) for c in row]
        if not any(texts):
            continue
        if _key(texts[0]) == "benchnameno" or _key("".join(texts[:5])) == \
                "benchnamenohearingdateactiononthatdaynexthearingdatepurpose":
            continue
        texts += [""] * (5 - len(texts))
        out.append({
            "bench": texts[0],
            "hearing_date": parse_dmy(texts[1]),
            "action": texts[2],
            "next_date": parse_dmy(texts[3]),
            "purpose": texts[4],
        })
    return sorted(out, key=lambda r: (r["hearing_date"] or "", r["bench"], r["purpose"]))


def _parse_detail_html(html_text: str) -> dict:
    """Parse a ``/casedetailreport/...`` page into one row.

    Returns the row shape with ``details_url`` left empty (the fetcher fills it
    with the page it opened). A page without the case-status label rows -- an
    error page, the bare search form -- gives an empty dict.
    """
    tables = _parse_page(html_text or "")
    if not tables:
        return {}
    pairs = _label_pairs(tables)
    diary_raw = _find_label(pairs, "Diary no/Year", "Diary no", "Diary Number")
    case_raw = _find_label(pairs, "Case Type/Case No/Year", "Case Type/Case No")
    status = _find_label(pairs, "Case Status")
    if not diary_raw and not case_raw and not status:
        return {}

    case = _norm_case_no(case_raw)
    diary_no, diary_year = diary_raw, ""
    match = re.match(r"^([0-9A-Za-z]+)\s*/\s*(\d{4})$", diary_raw)
    if match:
        diary_no, diary_year = match.group(1), match.group(2)

    petitioner = _section_value(_section(tables, "PETITIONER"), "Petitioner Name")
    respondent = _section_value(_section(tables, "RESPONDENT"), "Respondent Name")
    proceedings = parse_proceedings(_section(tables, "PROCEEDING"))
    bench = _find_label(pairs, "Bench")
    bench_type = _find_label(pairs, "Bench type")
    if not bench and proceedings:
        # The stage block's Bench is often blank; the latest sitting's bench
        # in the proceedings is then the useful name.
        bench = proceedings[-1]["bench"]
    if not bench_type and bench:
        bench_type = ""

    return {
        "name": petitioner or respondent,
        "respondent": respondent,
        "petitioner": petitioner,
        "petitioner_advocate": _section_value(_section(tables, "PETITIONER"),
                                              "Petitioner Advocate"),
        "respondent_advocate": _section_value(_section(tables, "RESPONDENT"),
                                              "Respondent Advocate"),
        "diary_no": diary_no,
        "case_no": case["case_no"],
        "case_year": case["year"],
        "case_type_label": case["type"],
        "case_status": status,
        "bench_type": bench_type,
        "bench": bench,
        "court": _find_label(pairs, "Court", "Court Room", "Court No."),
        "filed_on": parse_dmy(_find_label(pairs, "Date of Filing")),
        "impugned_type": _find_label(pairs, "Impugn Type"),
        "impugned_no": _find_label(pairs, "Impugn Number", "Impugn Number."),
        "impugned_date": parse_dmy(_find_label(pairs, "Impugn Date")),
        "next_hearing": parse_dmy(_find_label(pairs, "Next Hearing Date")),
        "proceedings": proceedings,
        "details_url": "",
    }


_SEARCH_COLUMNS = ("applicantname", "respondentname", "diaryno", "caseno", "action")


def _parse_search_rows(html_text: str) -> list[dict]:
    """Rows of the result grid ``#example``.

    Returns ``{name, respondent, diary_no, case_no, details_url}`` per row,
    with the column cells matched by the grid's own header (the DataTables
    render wraps it in spans) and ``details_url`` the raw Action ``href`` for
    the fetcher to follow. ``No data available`` is not a row.
    """
    for table in _parse_page(html_text or ""):
        if not table.rows:
            continue
        head = [_key(c.text) for c in table.rows[0]]
        if "applicantname" not in head:
            continue
        index = {}
        for i, name in enumerate(head):
            if name in _SEARCH_COLUMNS and name not in index:
                index[name] = i
        out: list[dict] = []
        for row in table.rows[1:]:
            texts = [_clean(c.text) for c in row]
            if not any(texts):
                continue
            if texts[0].lower().startswith("no data"):
                continue

            def cell(name):
                i = index.get(name, -1)
                return texts[i] if 0 <= i < len(texts) else ""

            action = index.get("action", -1)
            href = ""
            if 0 <= action < len(row) and row[action].links:
                href = row[action].links[0]
            if not href:
                href = next((link for c in row for link in c.links), "")
            out.append({
                "name": cell("applicantname"),
                "respondent": cell("respondentname"),
                "diary_no": cell("diaryno"),
                "case_no": cell("caseno"),
                "details_url": href,
            })
        return out
    return []


def _read_captcha(jpg: bytes) -> dict:
    """Read the four-character captcha; a code only when the reads agree.

    ``automation.gst.captcha`` ships a CNN trained on the GST portal's own
    captchas, so only its ddddocr reads are consulted here and the code is
    taken only when the reads agree and ``should_submit`` allows it.
    """
    from automation.gst import captcha as gst_captcha

    try:
        from PIL import Image
        image = Image.open(io.BytesIO(jpg))
    except Exception as exc:  # pragma: no cover - defensive
        return {"code": "", "reason": f"image-error:{exc.__class__.__name__}"}

    reads: list[str] = []
    try:
        for thr in (100, 128, 150, 180):
            data = gst_captcha.render_thr(image, thr, 4)
            reads.append(gst_captcha._ocr_read(data))
        reads.append(gst_captcha._ocr_read(gst_captcha.render_thr(image, 200, 3, crop=False)))
    except Exception as exc:
        return {"code": "", "reason": f"solver-error:{exc.__class__.__name__}"}

    good = [r for r in reads if _CAPTCHA_RE.match(r or "")]
    if not good:
        return {"code": "", "reason": "unreadable"}
    counts: dict[str, int] = {}
    for r in good:
        counts[r] = counts.get(r, 0) + 1
    code, n = max(counts.items(), key=lambda kv: kv[1])
    if n * 2 <= len(reads) or n < 3:
        return {"code": "", "reason": "no-consensus"}
    result = {"code": code, "confidence": "high",
              "reason": f"consensus:{n}/{len(reads)}"}
    if not gst_captcha.should_submit(result):
        return {"code": "", "reason": f"not-confident:{result.get('confidence')}"}
    return result


def _strip_tags(fragment: str) -> str:
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", str(fragment or ""),
                  flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return _clean(unescape(text))


def _classify(html_text: str) -> str:
    """What a search response means: ``ok``, ``error``, ``no_record`` or ``unknown``.

    A wrong captcha is not told apart by a status code, only by the message it
    renders, so the page text outside the form's own wording is scanned. A
    rendered result row wins over every message.
    """
    rows = _parse_search_rows(html_text)
    if rows:
        return "ok"
    text = _strip_tags(html_text)
    # The form's own labels (e.g. "SEARCH BY O-I-A/O-I-O") are not messages.
    text = re.sub(r"search by [^-]{0,40}", " ", text, flags=re.I)
    if _CAPTCHA_ERROR_RE.search(text):
        return "error"
    if _NO_RECORD_RE.search(text):
        return "no_record"
    return "unknown"


async def _read_form(page) -> dict:
    """Bench, search key and CSRF token of the current form (after re-render)."""
    return await page.evaluate("""() => {
        const pick = n => {
            const el = document.querySelector(`select[name=${n}]`);
            return el ? String(el.value || '') : '';
        };
        const token = document.querySelector('#cauform input[name=csrf_test_name]')
            || document.querySelector('input[name=csrf_test_name]');
        return {bench: pick('schema_type'), search_by: pick('app_type'),
                case_type: pick('case_type'), csrf: token ? token.value : ''};
    }""")


async def _select_and_wait(page, name: str, value: str) -> None:
    """Change an auto-submitting select, then wait for the re-rendered form.

    The select's own ``onChange`` posts the form; when it does not (no
    navigation) the form is submitted here instead.
    """
    selector = f"select[name={name}]"
    current = await page.evaluate(
        "n => { const el = document.querySelector(`select[name=${n}]`);"
        " return el ? String(el.value || '') : ''; }", name)
    if current == value:
        return
    try:
        async with page.expect_navigation(wait_until="domcontentloaded"):
            await page.select_option(selector, value=value)
    except Exception:
        async with page.expect_navigation(wait_until="domcontentloaded"):
            await page.evaluate("""([n, v]) => {
                const form = document.querySelector('#cauform');
                const el = document.querySelector(`select[name=${n}]`);
                if (el) el.value = v;
                if (form) form.submit();
            }""", [name, value])
    await page.wait_for_selector("#cauform", timeout=30000)


async def _fill(page, selector: str, value: str) -> None:
    """Set an input's value without requiring the field to be visible.

    The portal's own script hides the captcha block and pre-fills it after
    every render, so a visibility-checked ``page.fill`` would time out; the
    solved code is written straight into the field instead.
    """
    await page.evaluate("""([sel, value]) => {
        const el = document.querySelector(sel);
        if (!el) throw new Error('missing ' + sel);
        el.value = value;
    }""", [selector, value])


async def _submit_search(page, search_value: str) -> None:
    """Submit the form with the portal's own Search button.

    The server tells the two searches apart by which submit button was pressed
    (``button1`` on the Diary No form, ``button2`` on the Case No form), so the
    button is clicked rather than calling ``form.submit()``.
    """
    name = "button2" if search_value == "cno" else "button1"
    try:
        async with page.expect_navigation(wait_until="domcontentloaded",
                                          timeout=60000):
            await page.click(f"input[name={name}]")
    except Exception:
        async with page.expect_navigation(wait_until="domcontentloaded",
                                          timeout=60000):
            await page.evaluate("() => document.querySelector('#cauform').submit()")
    try:
        await page.wait_for_selector("#cauform", timeout=30000)
    except Exception:
        pass


async def _read_captcha_code(context, log, attempt: int, pace_ms: int) -> str:
    """Download the portal captcha and read it; empty string when unsure."""
    try:
        resp = await context.request.get(f"{CAPTCHA_URL}?rand={time.time()}")
        jpg = await resp.body()
    except Exception as exc:
        log(f"[CESTAT] attempt {attempt}: captcha fetch failed "
            f"({exc.__class__.__name__})")
        return ""
    read = _read_captcha(jpg)
    code = read.get("code") or ""
    log(f"[CESTAT] attempt {attempt}: captcha={code or '-'} "
        f"({read.get('reason')})")
    return code


async def _open_detail(page, index: int,
                       log: Callable[[str], None] | None = None) -> tuple[str, str]:
    """Open the Action cell of result row ``index`` (1-based); return (html, url).

    The Action cell is not a plain link: its ``onclick`` runs the page's own
    ``validate()``, which posts the form to ``casedetailreport`` and opens the
    report in a new window. So the cell is clicked and a popup is expected;
    the row index is used rather than a URL because the report address holds an
    opaque segment that cannot be built.
    """
    log = log or (lambda _: None)
    cell = f"#example tbody tr:nth-of-type({index}) td:last-of-type"

    async def click_cell():
        link = page.locator(cell).locator("a, input[type=button]").first
        if await link.count() == 0:
            link = page.locator(cell).first
        await link.click()

    target = None
    try:
        async with page.expect_popup(timeout=20000) as popup:
            await click_cell()
        target = await popup.value
    except Exception:
        target = None

    if target is not None:
        try:
            await target.wait_for_load_state("domcontentloaded", timeout=60000)
            html = await target.content()
            url = str(target.url or "")
        except Exception as exc:
            log(f"[CESTAT] detail read failed ({exc.__class__.__name__})")
            html, url = "", ""
        try:
            await target.close()
        except Exception:
            pass
        return html, url

    # Some rows navigate in the same tab instead of opening a window.
    try:
        async with page.expect_navigation(timeout=30000):
            await click_cell()
        html = await page.content()
        url = str(page.url or "")
    except Exception as exc:
        log(f"[CESTAT] detail open failed ({exc.__class__.__name__})")
        return "", ""
    try:
        await page.go_back(wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_selector("#cauform", timeout=30000)
    except Exception:
        pass
    return html, url


async def fetch_cestat_case_status(*, bench, search_by, number, year, case_type=None,
                                   max_attempts: int = 6, pace_ms: int = 3500,
                                   wall_limit_s: int = 240, headless: bool = True,
                                   log: Callable[[str], None] | None = None) -> dict:
    """Search CESTAT case status and return the case with its proceedings.

    ``bench`` is the bench label or value; ``search_by`` is ``"dno"`` (Diary
    No) or ``"cno"`` (Case No); ``number`` is the diary/case number as entered
    (unpadded) and ``year`` its four-digit year. ``case_type`` is required only
    for ``"cno"`` (case-type label or value). Inputs are checked before the
    browser starts, so a bad case costs no captcha attempt.

    Returns ``{"ok", "reason", "rows", "dialogs"}``. ``reason`` is ``result``
    or ``no_record`` (ok), else ``bad_input``, ``captcha_failed``,
    ``portal_error`` or ``detail_missing``. Each row is the detail-page shape
    (see :func:`_parse_detail_html`) with ``details_url`` filled in. The
    function never raises.

    The captcha attempt budget is ``max_attempts`` (<= 6), paced by ``pace_ms``
    (>= 3000), under a wall-clock guard of ``wall_limit_s``. The portal accepts
    the search with the hidden, pre-filled captcha it renders itself, so no
    image is read on the first try; a refused search is retried with a freshly
    downloaded image, and a code is typed in only when the OCR reads agree. The
    CSRF token is re-read from the form before each submit.
    """
    log = log or (lambda _: None)
    dialogs: list[str] = []

    def result(ok: bool, reason: str, rows: list[dict] | None = None, extra=None) -> dict:
        out = {"ok": ok, "reason": reason, "rows": rows or [],
               "dialogs": list(dialogs)}
        if extra:
            out.update(extra)
        return out

    bench_value = _match_option(BENCH_OPTIONS, bench)
    search_value = _match_option(SEARCH_OPTIONS, search_by)
    digits = re.sub(r"\D", "", str(number or ""))
    year_value = re.sub(r"\D", "", str(year or ""))
    type_value = ""
    if search_value == "cno":
        type_value = _match_option(CASE_TYPE_OPTIONS, case_type)
    if (not bench_value or search_value not in _SUPPORTED_SEARCH or not digits
            or len(digits) > _MAX_NUMBER or len(year_value) != 4
            or (search_value == "cno" and not type_value)):
        log(f"[CESTAT] bad input: bench={bench!r} search_by={search_by!r} "
            f"number={number!r} year={year!r} case_type={case_type!r}")
        return result(False, "bad_input")

    max_attempts = max(1, min(int(max_attempts or 1), 6))
    pace_ms = max(int(pace_ms or 0), 3000)

    def on_dialog(dialog):
        dialogs.append(dialog.message)
        log(f"[CESTAT] dialog: {dialog.message}")
        asyncio.create_task(dialog.accept())

    t0 = time.monotonic()

    async def search(p) -> dict:
        browser = await p.chromium.launch(headless=headless)
        try:
            context = await browser.new_context(ignore_https_errors=True,
                                                viewport={"width": 1600, "height": 900})
            page = await context.new_page()
            page.on("dialog", on_dialog)
            await page.goto(CASE_STATUS_URL, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_selector("#cauform", timeout=30000)

            # Bench first; each change is a full post that re-renders the token.
            await _select_and_wait(page, "schema_type", bench_value)
            # The page opens on the Diary No form. A Case No search needs the
            # Case No variant posted once before the type can be chosen; the
            # type select does not auto-submit, so it stays for the search.
            await _select_and_wait(page, "app_type", search_value)
            if search_value == "cno":
                await page.select_option("select[name=case_type]", value=type_value)

            for attempt in range(1, max_attempts + 1):
                if time.monotonic() - t0 > wall_limit_s:
                    log("[CESTAT] wall limit reached")
                    return result(False, "portal_error")
                dialogs.clear()
                form = await _read_form(page)
                if (form.get("bench") != bench_value
                        or form.get("search_by") != search_value
                        or (search_value == "cno"
                            and form.get("case_type") != type_value)):
                    log(f"[CESTAT] form drifted: {form}")
                    return result(False, "portal_error")
                if not form.get("csrf"):
                    log("[CESTAT] csrf token missing")
                    return result(False, "portal_error")

                await _fill(page, "input[name=token_no]", digits)
                await _fill(page, "input[name=token_year]", year_value)

                # The portal pre-fills the (hidden) captcha field itself and
                # accepts the built-in search button, so the first try needs no
                # code. A refused search -- the only way a captcha is ever
                # enforced here -- is retried with a freshly read code.
                if attempt > 1:
                    code = await _read_captcha_code(context, log, attempt, pace_ms)
                    if not code:
                        await page.wait_for_timeout(pace_ms)
                        continue
                    await _fill(page, "input[name=captcha_code]", code)

                await _submit_search(page, search_value)
                html = await page.content()

                messages = " ".join(dialogs)
                verdict = _classify(html)
                if verdict == "unknown" and messages:
                    if _NO_RECORD_RE.search(messages):
                        verdict = "no_record"
                    elif _CAPTCHA_ERROR_RE.search(messages):
                        verdict = "error"
                log(f"[CESTAT] attempt {attempt}: response={verdict}")
                if verdict == "error":
                    # Wrong or unreadable code: the next loop downloads a fresh
                    # image and re-reads the token this response carried.
                    await page.wait_for_timeout(pace_ms)
                    continue
                if verdict == "no_record":
                    return result(True, "no_record")
                if verdict != "ok":
                    return result(False, "portal_error")

                found = _parse_search_rows(html)
                if not found:
                    return result(False, "detail_missing")
                rows: list[dict] = []
                for index in range(1, min(len(found), 5) + 1):
                    detail_html, detail_url = await _open_detail(page, index, log=log)
                    row = _parse_detail_html(detail_html)
                    if not row:
                        continue
                    row["details_url"] = detail_url
                    rows.append(row)
                if not rows:
                    return result(False, "detail_missing")
                return result(True, "result", rows)

            return result(False, "captcha_failed")
        finally:
            await browser.close()

    try:
        async with async_playwright() as p:
            return await search(p)
    except Exception as exc:
        log(f"[CESTAT] stopped ({exc.__class__.__name__}: {exc})")
        return result(False, "portal_error")
