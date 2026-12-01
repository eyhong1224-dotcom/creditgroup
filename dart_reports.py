import os
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener


DART = "https://dart.fss.or.kr"
SEARCH_PAGE = "/dsab001/main.do"
VIEWER_PAGE = "/report/viewer.do"
OUTPUT_ROOT = Path(__file__).resolve().parent
ANNUAL_REPORT = re.compile(r"^(?:\[[^\]]+\]\s*)*사업보고서\s*\((\d{4}\.(?:0[1-9]|1[0-2]))\)$")
RECEIPT = re.compile(r"[0-9]{14}")
COMPANY_LINK = re.compile(r"openCorpInfo(?:New)?\(\s*['\"]([0-9]+)['\"]")
FRAME_CALL = re.compile(
    r"\bviewDoc\(\s*['\"](\d{14})['\"]\s*,\s*['\"](\d+)['\"]\s*,\s*"
    r"['\"](\d+)['\"]\s*,\s*['\"]\d+['\"]\s*,\s*['\"]\d+['\"]\s*,\s*"
    r"['\"]([\w.-]+)['\"]\s*(?=[,)])"
)


class DartError(Exception):
    pass


@dataclass(frozen=True)
class Filing:
    company: str
    company_code: str
    period: str
    receipt: str

    @property
    def filename(self):
        return f"({self.period})사업보고서.txt"


class SearchResults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.filings = []
        self.pages = set()
        self.links = None
        self.link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr":
            self.links = []
        if tag != "a":
            return
        for attribute in ("href", "onclick"):
            match = re.search(r"\bsearch\(\s*['\"]?(\d+)", attrs.get(attribute) or "")
            if match:
                self.pages.add(int(match[1]))
        if self.links is not None:
            self.link = [attrs, []]

    def handle_data(self, data):
        if self.link is not None:
            self.link[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.link is not None:
            self.links.append(self.link)
            self.link = None
        if tag != "tr" or self.links is None:
            return
        company = ""
        company_code = ""
        for attrs, parts in self.links:
            label = " ".join("".join(parts).split())
            match = COMPANY_LINK.search(attrs.get("onclick") or "")
            if match:
                company, company_code = label, match[1]
            report = ANNUAL_REPORT.fullmatch(label)
            href = urlsplit(attrs.get("href") or "")
            if company and report and href.path == "/dsaf001/main.do":
                receipt = parse_qs(href.query).get("rcpNo", [""])[0]
                if RECEIPT.fullmatch(receipt):
                    self.filings.append(Filing(company, company_code, report[1], receipt))
        self.links = None
        self.link = None


class ViewerFrame(HTMLParser):
    def __init__(self):
        super().__init__()
        self.source = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "iframe" and attrs.get("id") == "ifrm":
            self.source = attrs.get("src") or ""


def full_report_path(html, receipt):
    frame = ViewerFrame()
    frame.feed(html)
    source = urlsplit(frame.source.removeprefix("view-source:"))
    params = {key: values[0] for key, values in parse_qs(source.query).items()}
    if source.path != VIEWER_PAGE or params.get("rcpNo") != receipt:
        for match in FRAME_CALL.finditer(html):
            if match[1] == receipt:
                params = dict(zip(("rcpNo", "dcmNo", "eleId", "dtd"), match.groups()))
                break
        else:
            raise DartError("공시 뷰어에서 보고서 본문 프레임을 찾지 못했습니다.")
    try:
        return VIEWER_PAGE + "?" + urlencode({
            "rcpNo": params["rcpNo"], "dcmNo": params["dcmNo"], "eleId": params["eleId"],
            "offset": 0, "length": 0, "dtd": params["dtd"],
        })
    except KeyError as error:
        raise DartError("보고서 본문 프레임 주소에 필요한 값이 없습니다.") from error


class ReportText(HTMLParser):
    BLOCKS = {"div", "p", "li", "section", "caption", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"}
    SKIPPED = {"head", "script", "style", "noscript", "template"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.in_body = False
        self.skipped = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.in_body = True
        if not self.in_body or self.skipped:
            return
        if tag in self.SKIPPED:
            self.skipped = tag
        elif tag == "tr":
            self.parts.append("\n")
            self.rows.append(0)
        elif tag in {"td", "th"} and self.rows:
            if self.rows[-1]:
                self.parts.append("\t")
            self.rows[-1] += 1
        elif self.rows and tag == "br":
            self.parts.append(" / ")
        elif tag in self.BLOCKS or tag in {"br", "hr"}:
            self.parts.append(" " if self.rows else "\n")

    def handle_endtag(self, tag):
        if self.skipped:
            if tag == self.skipped:
                self.skipped = None
        elif tag == "body":
            self.in_body = False
        elif tag == "tr" and self.rows:
            self.rows.pop()
            self.parts.append("\n")
        elif self.in_body and tag in self.BLOCKS:
            self.parts.append(" " if self.rows else "\n")

    def handle_data(self, data):
        if self.in_body and not self.skipped:
            self.parts.append(re.sub(r"\s+", " ", data))

    def text(self):
        lines = []
        for line in "".join(self.parts).split("\n"):
            cells = [re.sub(r" +", " ", cell).strip() for cell in line.split("\t")]
            if any(cells):
                lines.append("\t".join(cells))
        return "\n".join(lines)


def report_text(html):
    parser = ReportText()
    parser.feed(html)
    parser.close()
    text = parser.text()
    if len(text) < 500 or "사업보고서" not in re.sub(r"\s+", "", text):
        raise DartError("DART 응답에서 사업보고서 본문을 확인하지 못했습니다.")
    return text


class DartClient:
    def __init__(self):
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))

    def fetch(self, path, form=None, referer=None):
        headers = {"User-Agent": "Mozilla/5.0 DartReports/1.0", "Accept": "text/html,*/*;q=0.8"}
        if referer:
            headers["Referer"] = DART + referer
        if form is not None:
            headers.update({"X-Requested-With": "XMLHttpRequest", "Origin": DART})
        request = Request(DART + path, data=None if form is None else urlencode(form).encode("ascii"), headers=headers)
        try:
            with self.opener.open(request, timeout=45) as response:
                raw = response.read()
                charset = response.headers.get_content_charset()
        except HTTPError as error:
            raise DartError(f"DART 요청이 실패했습니다 (HTTP {error.code}).") from error
        except (URLError, OSError, HTTPException) as error:
            reason = getattr(error, "reason", error)
            raise DartError(f"DART에 접속하지 못했습니다. 인터넷 연결을 확인해 주세요.\n{reason}") from error

        for encoding in (charset, "utf-8-sig", "cp949"):
            if encoding:
                try:
                    return raw.decode(encoding)
                except (UnicodeError, LookupError):
                    continue
        raise DartError("DART 응답의 한글 인코딩을 읽지 못했습니다.")

    def search(self, company, years):
        self.fetch(SEARCH_PAGE)
        today = datetime.now(timezone(timedelta(hours=9))).date()
        try:
            start = today.replace(year=today.year - years)
        except ValueError:
            start = today.replace(year=today.year - years, day=28)
        form = {
            "textCrpNm": company, "textCrpCik": "", "pageGubun": "corp", "autoSearchCorp": "Y",
            "startDate": f"{start:%Y%m%d}", "endDate": f"{today:%Y%m%d}",
            "finalReport": "recent", "publicType": "A001", "sort": "date", "series": "desc",
            "maxResults": 100, "maxLinks": 10,
        }
        results = {}
        pages = {1}
        visited = set()
        while pages - visited:
            page = min(pages - visited)
            form["currentPage"] = page
            html = self.fetch("/dsab001/searchCorp.ax", form, SEARCH_PAGE)
            parser = SearchResults()
            parser.feed(html)
            parser.close()
            if not parser.filings and not re.search(r"(?:조회|검색)\s*(?:결과|된\s*데이터)가?\s*없", html):
                raise DartError("DART 검색 결과를 읽지 못했습니다. 회사명을 확인한 뒤 다시 시도해 주세요.")
            visited.add(page)
            pages.update(parser.pages)
            for filing in parser.filings:
                results[filing.receipt] = filing
        return list(results.values())

    def download(self, filing):
        path = "/dsaf001/main.do?" + urlencode({"rcpNo": filing.receipt})
        frame_path = full_report_path(self.fetch(path, referer=SEARCH_PAGE), filing.receipt)
        return report_text(self.fetch(frame_path, referer=path))


def company_groups(filings, query):
    companies = defaultdict(list)
    for filing in filings:
        companies[filing.company, filing.company_code].append(filing)
    normalized_query = re.sub(r"\s+", "", query).casefold()
    exact = [key for key in companies if re.sub(r"\s+", "", key[0]).casefold() == normalized_query]
    return {key: companies[key] for key in exact} if exact else dict(companies)


def save_report(folder, filename, text):
    folder.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=folder, delete=False, suffix=".tmp") as output:
        temp_path = Path(output.name)
    try:
        temp_path.write_text(text + "\n", encoding="utf-8-sig")
        temp_path.replace(folder / filename)
    finally:
        temp_path.unlink(missing_ok=True)
