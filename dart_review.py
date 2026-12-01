import json
import re
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


MODEL = 'gpt-6-luna'
PROMPT = Path(__file__).with_name('review_prompt.txt')
ITEMS = (
    '기업 존속 가능성', '재무정보 신뢰성 및 자산가치', '지급·유동성 및 자금조달',
    '보증·우발부담 및 관계사 지원', '핵심 사업 지속 가능성',
)
STATUS_MARKERS = {
    '해당 경고 없음': '🟢',
    '추가 확인 필요': '🟠',
    '중요한 위험 확인': '🔴',
    '자료 부족': '🔴',
}
STATES = list(STATUS_MARKERS)
HEADERS = ('점검 항목', '재무제표 본문에서 확인한 사실', '주석에서 추가 확인한 사실과 의미', '심사역이 확인할 자료와 판단사항')
KEYWORD_GROUPS = tuple(re.compile(pattern) for pattern in (
    r'계속기업|자본잠식|영업활동.*현금|중요한 불확실성',
    r'핵심감사|감사의견|영업권|손상차손|회수가능|현금창출',
    r'유동성위험|기타지급채무|만기분석|조기.{0,8}(?:상환|이행)|재무약정|인수대금|잔여지분|단기차입|사용.?제한',
    r'지급보증|금융보증|소송|충당부채|프로젝트.?파이낸싱|책임준공|자금보충|특수관계자|우발.*약정|PF.{0,6}(?:보증|약정)',
    r'종속기업.{0,15}재무정보|영업부문|사업부문|주요 고객|인허가|내부거래 상계',
))
REPORT_BUDGET = 75_000
COMPARATIVE_REPORT_BUDGET = 27_500
REFERENCE = re.compile(r'\[([FNBC]\d{2,})\]')
WON_UNITS = {'조': 10**12, '억': 10**8, '천만': 10**7, '백만': 10**6, '십만': 10**5, '만': 10**4, '천': 10**3, '백': 100, '십': 10, '': 1}
AMOUNT = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
WON_PART = re.compile(rf'({AMOUNT})\s*(조|억|천만|백만|십만|만|천|백|십)?')
WON_AMOUNT = re.compile(
    rf'(?<![\d,.])(?P<sign>[+−-]\s*)?(?P<amount>(?:{AMOUNT}\s*(?:조|억|천만|백만|십만|만|천|백|십)\s*)*'
    rf'{AMOUNT}\s*(?:조|억|천만|백만|십만|만|천|백|십)?)\s*원'
)


def format_won_amounts(value):
    def convert(match):
        amount = sum(Decimal(number.replace(',', '')) * WON_UNITS[unit]
                     for number, unit in WON_PART.findall(match['amount'])) / 10**8
        rounded = amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        sign = (match['sign'] or '').strip()
        if amount and not rounded:
            return ('−' if sign in {'-', '−'} else '') + '0.01억원 미만'
        whole, fraction = format(rounded, ',.2f').split('.')
        fraction = fraction.rstrip('0')
        return sign + whole + ('.' + fraction if fraction else '') + '억원'

    return WON_AMOUNT.sub(convert, value)


class ReviewError(Exception):
    pass


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def object_schema(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


STRING = {'type': 'string'}
REVIEW_SCHEMA = object_schema({
    'rows': {'type': 'array', 'items': object_schema({
        'status': {'type': 'string', 'enum': STATES}, 'statement': STRING, 'notes': STRING, 'action': STRING,
    })},
    'evidence': {'type': 'array', 'items': object_schema({
        'id': STRING, 'source': STRING, 'scope': STRING, 'section': STRING, 'line': {'type': 'integer'},
        'quote': STRING, 'basis': STRING,
    })},
})


def report_excerpt(lines, budget):
    def around(index, before, after):
        return range(max(0, index - before), min(index + after + 1, len(lines)))

    selected = {}

    def add(indices, allowance):
        remaining = allowance
        for index in indices:
            original = lines[index]
            cost = len(original) + 15
            if index + 1 not in selected and original.strip() and cost <= remaining:
                selected[index + 1] = original
                remaining -= cost
        return remaining

    anchors = [i for i, line in enumerate(lines) if re.match(
        r'^(?:III\.|IV\.|V\.|XI\.|[1-5]\.\s*(?:연결재무제표|재무제표|외부감사)|'
        r'[24]-[1-4]\.\s*(?:연결\s*)?(?:재무상태표|(?:포괄)?손익계산서|현금흐름표))', line)]
    essentials = [*range(min(25, len(lines))), *anchors]
    for index in anchors:
        essentials.extend(around(index, 0, 14))
    reserved = budget // 5
    remaining = budget - reserved + add(essentials, reserved)
    quota = remaining // len(KEYWORD_GROUPS)
    for pattern in KEYWORD_GROUPS:
        matches = [index for index, line in enumerate(lines) if pattern.search(line)]
        # Sample from both ends so early boilerplate cannot crowd out later disclosures.
        spread = [matches[j // 2] if j % 2 == 0 else matches[-1 - j // 2] for j in range(len(matches))]
        nearby = (neighbor for index in spread for neighbor in
                  (index, *around(index, 3, 6)))
        remaining -= quota - add(nearby, quota)
    add(range(len(lines)), remaining)
    return dict(sorted(selected.items()))


def prepare_review(company, database, metrics):
    reports, missing, inputs = {}, [], []
    for entry in company['reports']:
        period = entry['period']
        report = database.download(company['number'], entry['receipt'])
        if not report:
            missing.append(period)
            continue
        filename, payload = report
        try:
            lines = payload.decode('utf-8-sig').splitlines()
        except UnicodeDecodeError:
            missing.append(period)
            continue
        if not any(line.strip() for line in lines):
            missing.append(period)
            continue
        source_id = entry['receipt']
        sampled = report_excerpt(lines, REPORT_BUDGET if not reports else COMPARATIVE_REPORT_BUDGET)
        reports[source_id] = {'filename': filename, 'period': period, 'lines': sampled,
                              'excerpted': len(sampled) < sum(bool(line.strip()) for line in lines)}
        inputs.append(f"보고서 ID {source_id}, 파일명 {filename}, 기간 {period}, 원문 TXT 행 번호 포함\n"
                      + '\n'.join(f'{number}\t{line}' for number, line in sampled.items()))

    if not reports:
        raise ReviewError('선택한 기업의 사업보고서 원문을 열 수 없습니다. 메인 화면에서 해당 기업의 보고서를 다시 수집해 주세요.')

    summary_metrics = {
        metrics.get(name, name): {
            period: {'value': data['value'], 'receipt': data['receipt']}
            for period, data in periods.items()
        }
        for name, periods in company['metrics'].items()
    }
    summary = {'기업': company['name'], '재무정보 기준': company['basis'], '표시 기간': company['periods'],
               '메인 화면 재무정보': summary_metrics, '원문 파일 누락': missing}
    return json.dumps(summary, ensure_ascii=False) + '\n\n' + '\n\n'.join(inputs), reports, missing


def call_model(key, input_text):
    payload = {
        'model': MODEL, 'instructions': PROMPT.read_text(encoding='utf-8'), 'input': input_text,
        'reasoning': {'effort': 'low'}, 'store': False, 'max_output_tokens': 6500,
        'text': {'format': {'type': 'json_schema', 'name': 'dart_review', 'strict': True, 'schema': REVIEW_SCHEMA}},
    }
    request = Request('https://api.openai.com/v1/responses', data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                      headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    try:
        with build_opener(NoRedirects()).open(request, timeout=240) as reply:
            response = json.load(reply)
    except HTTPError as error:
        message = {
            401: 'API 키가 유효한지 확인하세요.', 403: 'OpenAI 프로젝트의 API 권한을 확인하세요.',
            404: f'프로젝트에서 {MODEL} 모델을 사용할 수 있는지 확인하세요.',
            429: 'OpenAI 프로젝트의 사용 한도와 결제 상태를 확인하세요.',
        }.get(error.code, '시간을 두고 다시 시도하세요.')
        raise ReviewError(f'OpenAI 요청 실패 (HTTP {error.code}). {message}') from None
    except (URLError, TimeoutError, ValueError):
        raise ReviewError('OpenAI 연결 또는 응답을 확인할 수 없습니다. 잠시 후 다시 시도하세요.') from None
    if response.get('status') != 'completed':
        raise ReviewError('OpenAI가 검토를 끝내지 못했습니다. 잠시 후 다시 시도하세요.')
    output = ''.join(part['text'] for item in response.get('output', []) if item.get('type') == 'message'
                     for part in item.get('content', []) if part.get('type') == 'output_text')
    try:
        return json.loads(output)
    except ValueError:
        raise ReviewError('비교표 형식의 응답을 받지 못했습니다. 다시 시도하세요.') from None


def render_review(company, result, reports, missing):
    if len(result['rows']) != len(ITEMS):
        raise ReviewError('5개 항목이 모두 포함된 응답을 받지 못했습니다. 다시 시도하세요.')

    def normalize(value):
        return ' '.join(value.split())

    evidence = {}
    citations = []
    for entry in result['evidence']:
        identifier = entry['id']
        if not REFERENCE.fullmatch(f'[{identifier}]') or identifier in evidence:
            continue
        if identifier.startswith('C') and entry['basis'].strip():
            evidence[identifier] = False
            citations.append(f'<li><strong>{escape(identifier)}</strong> 계산 · {escape(entry["scope"])} · {escape(entry["basis"])}</li>')
            continue
        report = reports.get(entry['source'])
        quote = normalize(entry['quote'])
        if not report or not quote or quote not in normalize(report['lines'].get(entry['line'], '')):
            continue
        evidence[identifier] = True
        citations.append(
            f'<li><strong>{escape(identifier)}</strong> {escape(report["filename"])}'
            f' · {escape(report["period"])} · {escape(entry["scope"])} · {escape(entry["section"])}'
            f' · TXT {entry["line"]}행<p>{escape(quote)}</p></li>'
        )

    def cell(value):
        return REFERENCE.sub(lambda match: match[0] if match[1] in evidence else f'{match[0]} (원문 대조 필요)',
                             escape(format_won_amounts(value)))

    rows = []
    for label, row in zip(ITEMS, result['rows']):
        status = row['status']
        references = set(REFERENCE.findall(row['statement'] + row['notes']))
        if references - evidence.keys() or (status != '자료 부족' and not any(evidence.get(ref) for ref in references)):
            status = '자료 부족'
        fields = ''.join(f'<td data-label="{header}">{cell(row[name])}</td>'
                         for name, header in zip(('statement', 'notes', 'action'), HEADERS[1:]))
        marker = STATUS_MARKERS[status]
        rows.append(f'<tr><th scope="row">{escape(label)}<small><span class="status-marker" aria-hidden="true">'
                    f'{marker}</span>{escape(status)}</small></th>{fields}</tr>')
    scope = ', '.join(escape(report['filename']) for report in reports.values())
    limits = []
    if any(report['excerpted'] for report in reports.values()):
        limits.append('보고서의 관련 구간을 발췌해 분석했습니다.')
    if missing:
        limits.append('원문 미확보 기간 ' + ', '.join(escape(period) for period in missing) + '.')
    header = ''.join(f'<th scope="col">{name}</th>' for name in HEADERS)
    citation_list = '<ol>' + ''.join(citations) + '</ol>' if citations else '<p>원문과 일치하는 발췌를 확인하지 못했습니다.</p>'
    return review_page(f'<h1>{escape(company["name"])} 외감사 심사 비교표</h1><p>검토 자료 {scope} · 원화 금액은 억원</p>'
                       f'<p>{" ".join(limits)} 근거목록의 원문 발췌와 TXT 행 번호를 대조했습니다. 수치 해석은 원문에서 확인할 수 있습니다.</p>'
                       f'<div class="table"><table><thead><tr>{header}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
                       f'<h2>근거목록</h2>{citation_list}')


def review_page(content):
    return f'''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>외감사 심사 결과</title>
<style>body{{margin:0;background:#f0f4f7;font:16px/1.65 "Malgun Gothic",system-ui,sans-serif;color:#172637}}
main{{max-width:1328px;margin:auto;padding:clamp(16px,3vw,32px)}}a{{color:#1449ad}}h1{{font-size:clamp(23px,3vw,32px);letter-spacing:-.035em}}
.table{{overflow:auto;background:white;border:1px solid #dbe4ec;border-radius:12px}}
table{{border-collapse:collapse;width:100%;table-layout:fixed}}th,td{{padding:14px 16px;border-bottom:1px solid #dbe4ec;text-align:left;vertical-align:top;word-break:keep-all;overflow-wrap:anywhere}}
thead{{color:white;background:#14263e;font-size:15px}}thead th:first-child{{width:17%}}tbody th{{background:#edf3fa}}
td{{white-space:pre-line}}tbody tr:nth-child(even) td{{background:#f8faff}}
small{{display:block;margin-top:4px;color:#1449ad;font-size:14px}}
.status-marker{{font-family:"Segoe UI Emoji","Apple Color Emoji",sans-serif;margin-inline-end:6px}}
li{{margin-bottom:12px;overflow-wrap:anywhere}}li p{{margin:0;color:#4e6275}}
@media(max-width:760px){{table,tbody,tr,th,td{{display:block}}thead{{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}}
td::before{{content:attr(data-label);display:block;color:#1449ad;font-size:14px;font-weight:700;margin-bottom:3px}}}}</style>
</head><body><main>{content}</main></body></html>'''
