import json
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import quote, urlencode, urlsplit

from dart_financials import combine_reports
from dart_reports import SEARCH_PAGE, DartClient, DartError, save_report


REGISTRATION = re.compile(r'(.+?)[\s,;|]+([0-9]{3}-?[0-9]{2}-?[0-9]{5})\s*$')


class CorporateProfile(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cell = None
        self.label = ''
        self.number = None

    def handle_starttag(self, tag, attrs):
        if tag in {'th', 'td'}:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag not in {'th', 'td'} or self.cell is None:
            return
        value = re.sub(r'\s+', '', ''.join(self.cell))
        self.cell = None
        if tag == 'th':
            self.label = value
        elif self.label == '사업자등록번호':
            number = value.replace('-', '')
            if re.fullmatch(r'[0-9]{10}', number):
                self.number = number


def parse_input(text):
    companies = {}
    for line_no, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = REGISTRATION.fullmatch(line.strip())
        if not match or not match[1].strip(' ,;|\t') or len(match[1]) > 100:
            raise ValueError(f'{line_no}번째 줄에 기업명과 사업자등록번호 10자리를 입력해 주세요.')
        number = match[2].replace('-', '')
        companies.setdefault(number, match[1].strip(' ,;|\t'))
    if not 1 <= len(companies) <= 50:
        raise ValueError('한 번에 기업을 1개 이상 50개 이하로 입력해 주세요.')
    return list(companies.items())


def find_filings(client, name, number):
    candidates = {}
    for filing in client.search(name, 3):
        candidates.setdefault(filing.company_code, []).append(filing)
    if not candidates:
        raise DartError('최근 3년 안에 접수된 사업보고서가 없습니다.')
    for code, filings in candidates.items():
        profile = CorporateProfile()
        path = '/dsae001/selectPopup.ax?' + urlencode({'selectKey': code})
        profile.feed(client.fetch(path, referer=SEARCH_PAGE))
        if profile.number == number:
            periods = {}
            for filing in sorted(filings, key=lambda entry: entry.receipt, reverse=True):
                periods.setdefault(filing.period, filing)
            return sorted(periods.values(), key=lambda entry: entry.period, reverse=True)[:3]
    raise DartError('DART 기업개황과 일치하는 사업자등록번호를 찾지 못했습니다.')


class Database:
    def __init__(self, directory):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'dart.sqlite3'
        with closing(self.connect()) as db:
            db.executescript('''
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS companies (
                    number TEXT PRIMARY KEY, name TEXT NOT NULL, dart_code TEXT NOT NULL,
                    basis TEXT NOT NULL, periods TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reports (
                    number TEXT NOT NULL REFERENCES companies(number), period TEXT NOT NULL,
                    receipt TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (number, period)
                );
                CREATE TABLE IF NOT EXISTS metrics (
                    number TEXT NOT NULL REFERENCES companies(number), period TEXT NOT NULL,
                    metric TEXT NOT NULL, value TEXT NOT NULL, source TEXT NOT NULL, evidence TEXT NOT NULL,
                    PRIMARY KEY (number, period, metric)
                );
            ''')

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    def stored_report(self, number, filing):
        with closing(self.connect()) as db:
            row = db.execute('SELECT path FROM reports WHERE number=? AND period=? AND receipt=?',
                             (number, filing.period, filing.receipt)).fetchone()
        if row:
            path = self.directory / row['path']
            if path.is_file():
                return path
        return None

    def save(self, number, documents):
        latest = documents[0][0]
        basis, periods, metrics = combine_reports([(filing, body) for filing, body, path in documents])
        now = datetime.now(timezone.utc).isoformat(timespec='seconds')
        with closing(self.connect()) as db, db:
            db.execute('''INSERT INTO companies VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(number) DO UPDATE SET name=excluded.name, dart_code=excluded.dart_code,
                    basis=excluded.basis, periods=excluded.periods, updated_at=excluded.updated_at''',
                (number, latest.company, latest.company_code, basis, json.dumps(periods), now))
            db.executemany('''INSERT INTO reports VALUES (?, ?, ?, ?)
                ON CONFLICT(number, period) DO UPDATE SET receipt=excluded.receipt, path=excluded.path''',
                [(number, f.period, f.receipt, path.relative_to(self.directory).as_posix()) for f, _body, path in documents])
            db.execute('DELETE FROM metrics WHERE number=?', (number,))
            db.executemany('INSERT INTO metrics VALUES (?, ?, ?, ?, ?, ?)', [(number, *row) for row in metrics])

    def state(self):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN')
            companies = {}
            for row in db.execute('SELECT * FROM companies ORDER BY updated_at DESC, name'):
                company = dict(row)
                company.update(periods=json.loads(company['periods']), reports=[], metrics={})
                companies[row['number']] = company
            for row in db.execute('SELECT number, period, receipt FROM reports ORDER BY period DESC'):
                company = companies[row['number']]
                if row['period'] in company['periods']:
                    company['reports'].append(dict(row))
            for row in db.execute('SELECT * FROM metrics'):
                companies[row['number']]['metrics'].setdefault(row['metric'], {})[row['period']] = {
                    'value': row['value'], 'receipt': row['source'], 'evidence': row['evidence'],
                }
            return list(companies.values())

    def download(self, number, receipt):
        with closing(self.connect()) as db:
            row = db.execute('SELECT period, path FROM reports WHERE number=? AND receipt=?', (number, receipt)).fetchone()
        if row:
            path = self.directory / row['path']
            if path.is_file():
                return f"({row['period']})사업보고서.txt", path.read_bytes()
        return None


class Collector:
    def __init__(self, database):
        self.database = database
        self.lock = Lock()
        self.job = None

    def start(self, companies):
        with self.lock:
            if self.job and self.job['running']:
                raise RuntimeError('이미 보고서를 수집하고 있습니다.')
            self.job = {'running': True, 'items': [
                {'name': name, 'number': number, 'status': 'waiting', 'detail': '대기 중', 'count': 0}
                for number, name in companies
            ]}
        Thread(target=self.run, args=(companies,), daemon=True).start()

    def snapshot(self):
        with self.lock:
            if self.job:
                return {'running': self.job['running'], 'items': [dict(item) for item in self.job['items']]}
        return None

    def update(self, index, **changes):
        with self.lock:
            self.job['items'][index].update(changes)

    def run(self, companies):
        try:
            client = DartClient()
            for i, (number, name) in enumerate(companies):
                self.update(i, status='working', detail='DART 기업 및 공시 확인 중')
                try:
                    filings = find_filings(client, name, number)
                    errors, documents = [], []
                    for filing in filings:
                        self.update(i, detail=f'{filing.period} 사업보고서 확인 중')
                        try:
                            path = self.database.stored_report(number, filing)
                            if path:
                                body = path.read_text(encoding='utf-8-sig')
                            else:
                                body = client.download(filing)
                                company = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', filing.company).strip(' .') or number
                                if re.fullmatch(r'(?:CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³])(?:\..*)?', company, re.I):
                                    company = '_' + company
                                folder = self.database.directory / 'reports' / number / company
                                save_report(folder, filing.filename, body)
                                path = folder / filing.filename
                            documents.append((filing, body, path))
                        except (DartError, OSError, UnicodeError) as error:
                            errors.append(f'{filing.period} {error}')
                    if not documents:
                        raise DartError(' / '.join(errors))
                    self.database.save(number, documents)
                    detail = '세 사업연도 저장 완료' if len(documents) == 3 else f'사업보고서 {len(documents)}건 저장'
                    if errors:
                        detail += ' · ' + ' / '.join(errors)
                    elif len(filings) < 3:
                        detail += ' · 접수 기간 내 나머지 보고서 없음'
                    self.update(i, status='done' if len(documents) == 3 else 'partial', count=len(documents), detail=detail)
                except (DartError, OSError, sqlite3.Error) as error:
                    self.update(i, status='error', detail=str(error))
                except Exception:
                    logging.exception('Collection failed for %s', number)
                    self.update(i, status='error', detail='재무 데이터를 정리하는 중 오류가 발생했습니다.')
        finally:
            with self.lock:
                self.job['running'] = False
