import re
from decimal import Decimal


METRICS = {
    'assets': '자산총계', 'equity': '자본총계', 'liabilities': '부채총계',
    'revenue': '매출액', 'operating': '당기영업이익', 'net': '당기순이익',
    'borrowings': '차입금의존도', 'debt': '부채비율', 'going_concern': '계속기업 불확실성 여부',
}
ALIASES = {
    'assets': ('자산총계', '총자산', '자산합계'),
    'equity': ('자본총계', '총자본', '자본합계'),
    'liabilities': ('부채총계', '총부채', '부채합계'),
    'revenue': ('매출액', '매출', '수익', '영업수익', '매출액영업수익', '수익매출액'),
    'operating': ('영업이익', '영업손실', '영업이익손실', '영업손실이익', '당기영업이익'),
    'net': ('당기순이익', '당기순손실', '당기순이익손실', '당기순손실이익', '연결당기순이익', '연결당기순손실', '연결당기순이익손실', '당기순손익', '당기순이익손실합계'),
}
BORROWING_PARTS = re.compile(
    r'(?:(?:단기|장기|유동|비유동|유동성|비유동성)*(?:차입금|사채|전환사채|신주인수권부사채|교환사채)'
    r'|유동성장기부채|기업어음|단기사채|단기금융차입금|장기금융차입금|차입부채|단기차입부채|장기차입부채)'
)
BORROWING_TOTALS = {'총차입금', '차입금합계', '차입금총계', '차입금및사채', '사채및차입금'}
STATEMENT = re.compile(r'^(?:\d+(?:-\d+)?\.\s*)?(연결\s*|별도\s*)?(재무상태표|(?:포괄)?손익계산서(?:\(포괄손익계산서\))?)$')
SECTION = re.compile(r'^(?:\d+(?:-\d+)?\.\s*)?(?:연결\s*|별도\s*)?(?:자본변동표|현금흐름표|재무제표(?:\s*주석)?)$')
DATE = re.compile(r'((?:19|20)\d{2})[./-]\s*(0?[1-9]|1[0-2])[./-]\s*\d{1,2}(?!\d)')
TERM = re.compile(r'제\s*(\d+)\s*기')
UNITS = {'원': 1, '천원': 1000, '백만원': 1000000, '억원': 100000000}


def compact(text):
    return re.sub(r'[^\w]', '', text).lower()


def amount(value):
    value = re.sub(r'[\s,]', '', value).replace('−', '-').replace('△', '-')
    if value in {'-', '–', '—'}:
        return Decimal(0)
    if re.fullmatch(r'\(\d+(?:\.\d+)?\)', value):
        return -Decimal(value[1:-1])
    if re.fullmatch(r'[+-]?\d+(?:\.\d+)?', value):
        return Decimal(value)
    return None


def percentage(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return format((numerator * 100 / denominator).quantize(Decimal('0.01')), 'f')


def statement_blocks(lines):
    start, scope, kind = None, '', ''
    for index, line in enumerate(lines):
        match = STATEMENT.fullmatch(line)
        if match or SECTION.fullmatch(line):
            if start is not None and index > start + 1:
                yield scope, kind, lines[start:index]
            start = None
            if match:
                start = index
                scope = '연결' if (match[1] or '').strip() == '연결' else '별도'
                kind = 'balance' if match[2] == '재무상태표' else 'income'
    if start is not None:
        yield scope, kind, lines[start:]


def read_statement(lines, report_period):
    multiplier = None
    terms, dates, columns = {}, [], {}
    accounts = {}
    heading = []
    for line in lines[1:]:
        cells = line.split('\t')
        if not columns:
            unit = re.search(r'단위\s*[:：]\s*(백만\s*원|억\s*원|천\s*원|원)(?![가-힣])', line)
            if unit:
                multiplier = UNITS[compact(unit[1])]
            for cell in cells:
                found = DATE.findall(cell)
                if found:
                    year, month = found[-1]
                    period = f'{year}.{int(month):02}'
                    dates.append(period)
                    term = TERM.search(cell)
                    if term:
                        terms[term[1]] = period
            if len(cells) >= 2:
                indexes = [(i, TERM.search(cell)) for i, cell in enumerate(cells) if TERM.search(cell)]
                if indexes and (len(indexes) > 1 or not cells[0] or compact(cells[0]) in {'과목', '구분'}):
                    heading = cells
                    for position, (i, term) in enumerate(indexes):
                        period = terms.get(term[1])
                        if not period and len(dates) >= len(indexes):
                            period = dates[position]
                        if not period and position == 0:
                            period = report_period
                        if period:
                            columns[i] = period
                    if columns and min(columns) == 0:
                        columns = {i + 1: period for i, period in columns.items()}
                        heading = ['', *heading]
                elif len([cell for cell in cells if DATE.search(cell)]) >= 2:
                    heading = cells
                    shift = 1 if DATE.search(cells[0]) else 0
                    for i, cell in enumerate(cells):
                        found = DATE.findall(cell)
                        if found:
                            year, month = found[-1]
                            columns[i + shift] = f'{year}.{int(month):02}'
                    if shift:
                        heading = ['', *heading]
            continue
        if len(cells) < 2:
            continue
        label = compact(re.sub(r'\s*\((?:주석?\s*[\d, .~\-]+|\*\d*|[0-9, .]+)\)\s*$', '', cells[0]))
        if not label:
            continue
        # A separate note column is occasionally omitted on subtotal rows.
        if len(cells) == len(heading) - 1 and len(heading) > 1 and compact(heading[1]) in {'주석', '주석번호'}:
            cells.insert(1, '')
        if len(cells) != len(heading):
            continue
        for i, period in columns.items():
            value = amount(cells[i])
            if value is not None:
                accounts.setdefault(period, []).append((label, value, line))
    if multiplier is None:
        return {}, terms
    return {
        period: [(label, value * multiplier, evidence) for label, value, evidence in records]
        for period, records in accounts.items()
    }, terms


def financial_rows(accounts, kind):
    rows = {}
    keys = ('assets', 'equity', 'liabilities') if kind == 'balance' else ('revenue', 'operating', 'net')
    for key in keys:
        for label, value, evidence in accounts:
            if label in ALIASES[key]:
                rows[key] = (value, evidence)
                break
    if kind != 'balance':
        return rows

    # Limit borrowing accounts to the liabilities section of the statement.
    labels = [record[0] for record in accounts]
    liability_end = next((i for i, label in enumerate(labels) if label in ALIASES['liabilities']), None)
    if liability_end is None:
        return rows
    liability_start = next((i + 1 for i, label in enumerate(labels[:liability_end]) if label in ALIASES['assets']), 0)
    liabilities = accounts[liability_start:liability_end]
    totals = [record for record in liabilities if record[0] in BORROWING_TOTALS]
    components = [record for record in liabilities if BORROWING_PARTS.fullmatch(record[0])]
    if len(totals) == 1 and totals[0][0] not in {'차입금및사채', '사채및차입금'}:
        components = totals
    elif totals:
        # Combined lines can appear separately under current and non-current liabilities.
        components = totals + [record for record in components if record[0] not in {'차입금', '사채'}]
        if len(totals) == 1 and any(record[0] in {'단기차입금', '장기차입금', '유동성장기차입금'} for record in components):
            return rows
    if components:
        rows['borrowings'] = (sum(record[1] for record in components), '\n'.join(record[2] for record in components))
    return rows


def audit_status(evidence):
    value = compact(evidence)
    if not evidence:
        return None
    if evidence in {'-', '–', '—'} or value in {'없음', '해당없음', '해당사항없음', '해당사항이없습니다', '해당사항이없음', '무'}:
        return '없음'
    if re.search(r'불확실성(?:이|은|는)?(?:없|존재하지않)', value):
        return '없음'
    if value in {'있음', '해당', '유', '해당사항있음'} or re.search(r'불확실성(?:이|은|가)?(?:있|존재(?:함|합|하|한|한다))', value):
        return '있음'
    return '확인 필요'


def audit_rows(lines, periods, terms):
    audits = {}
    for index, line in enumerate(lines):
        header = [compact(cell) for cell in line.split('\t')]
        if '감사의견' not in header:
            continue
        column = next((i for i, cell in enumerate(header) if '계속기업' in cell and '불확실성' in cell), None)
        if column is None:
            continue
        current_period = None
        for row in lines[index + 1:index + 18]:
            cells = row.split('\t')
            if len(cells) == len(header) - 1 and '감사' in cells[0]:
                cells.insert(0, '')
            if len(cells) != len(header):
                break
            if cells[0]:
                term = TERM.search(cells[0])
                current_period = terms.get(term[1]) if term else None
                match = re.search(r'(전전기|전기|당기)', cells[0])
                if not current_period and match:
                    offset = ('당기', '전기', '전전기').index(match[1])
                    if offset < len(periods):
                        current_period = periods[offset]
            if not current_period or len(cells) < 2:
                continue
            scope = '연결' if '연결' in cells[1] else '별도'
            evidence = cells[column].strip()
            status = audit_status(evidence)
            if not status:
                continue
            key = (scope, current_period)
            if key not in audits or status == '있음':
                audits[key] = (status, evidence)
    return audits


def extract_report(text, report_period):
    lines = text.splitlines()
    statements, observed_terms = {}, {}
    for scope, kind, block in statement_blocks(lines):
        accounts, terms = read_statement(block, report_period)
        if report_period not in accounts:
            continue
        required = ('assets', 'equity', 'liabilities') if kind == 'balance' else ('revenue', 'operating', 'net')
        parsed = {period: financial_rows(values, kind) for period, values in accounts.items()}
        if not any(key in parsed[report_period] for key in required):
            continue
        observed_terms.update(terms)
        for period, rows in parsed.items():
            items = statements.setdefault((scope, period), {})
            for key, value in rows.items():
                items.setdefault(key, value)
    periods = sorted({period for _, period in statements} | {report_period}, reverse=True)
    audits = audit_rows(lines, periods, observed_terms)
    for key, status in audits.items():
        statements.setdefault(key, {})['going_concern'] = status
    return statements


def combine_reports(documents):
    if not documents:
        return '', [], []
    parsed = [(filing, extract_report(body, filing.period)) for filing, body in documents]
    latest, comparisons = parsed[0]
    balance_keys = {'assets', 'equity', 'liabilities', 'revenue', 'operating', 'net'}
    if balance_keys.intersection(comparisons.get(('연결', latest.period), {})):
        scope = '연결'
    elif balance_keys.intersection(comparisons.get(('별도', latest.period), {})):
        scope = '별도'
    else:
        scope = '연결' if any(s == '연결' and balance_keys.intersection(values) for _, data in parsed for (s, _), values in data.items()) else '별도'
    periods = sorted({f.period for f, _ in parsed} | {p for s, p in comparisons if s == scope and p <= latest.period}, reverse=True)[:3]
    metrics = []
    for period in periods:
        values = {}
        for filing, reports in parsed:
            rows = reports.get((scope, period), {})
            for key, (value, evidence) in rows.items():
                values.setdefault(key, (value, evidence, filing.receipt))
            for key, numerator, denominator, formula in (
                ('borrowings', 'borrowings', 'assets', '차입금·사채 합계 ÷ 자산총계 × 100'),
                ('debt', 'liabilities', 'equity', '부채총계 ÷ 자본총계 × 100'),
            ):
                if all(name in rows for name in (numerator, denominator)):
                    number = percentage(rows[numerator][0], rows[denominator][0])
                    if number is not None:
                        values.setdefault(key + '_ratio', (number, '\n'.join((formula, rows[numerator][1], rows[denominator][1])), filing.receipt))
        values.pop('borrowings', None)
        for key in ('borrowings', 'debt'):
            if key + '_ratio' in values:
                values[key] = values.pop(key + '_ratio')
        for key, (value, evidence, receipt) in values.items():
            metrics.append((period, key, format(value, 'f') if isinstance(value, Decimal) else value, receipt, evidence))
    return scope, periods, metrics
