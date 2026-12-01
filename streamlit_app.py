import os
import re
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st

from dart_data import Collector, Database, parse_input
from dart_financials import METRICS
from dart_notes import extract_notes
from dart_review import MODEL, ReviewError, call_model, prepare_review, render_review


st.set_page_config(page_title='DART 재무 대시보드', layout='wide')
st.title('DART 재무 대시보드')
st.caption('최근 3개년 재무정보와 보고서 주석을 확인하고 외감사 5개 항목을 검토합니다.')

if 'workspace' not in st.session_state:
    workspace = TemporaryDirectory(prefix='dart-session-')
    database = Database(Path(workspace.name))
    st.session_state.update(workspace=workspace, database=database, collector=Collector(database))
database = st.session_state.database
collector = st.session_state.collector

with st.expander('사업보고서 수집', expanded=not bool(database.state())):
    with st.form('collect'):
        targets = st.text_area('기업 목록', placeholder='현대건설, 101-81-16293', max_chars=7000,
                               help='기업명과 사업자등록번호를 한 줄에 한 기업씩 입력하세요.')
        collect = st.form_submit_button('수집 시작', type='primary')
    if collect:
        try:
            collector.start(parse_input(targets))
        except (ValueError, RuntimeError) as error:
            st.error(str(error))

    @st.fragment(run_every='2s' if (collector.snapshot() or {}).get('running') else None)
    def collection_status():
        job = collector.snapshot()
        if not job:
            return
        if st.session_state.get('collection_running') and not job['running']:
            st.session_state.collection_running = False
            st.rerun()
        st.session_state.collection_running = job['running']
        for item in job['items']:
            st.write(f'{item["name"]} · {item["detail"]}')
        if job['running']:
            st.progress(sum(item['status'] in {'done', 'partial', 'error'} for item in job['items']) / len(job['items']))

    collection_status()

companies = {item['number']: item for item in database.state()}
if not companies:
    st.info('기업을 수집하면 재무 현황과 심사 메뉴가 표시됩니다.')
    st.stop()

selected = st.selectbox('기업 선택', companies, format_func=lambda number: companies[number]['name'])
company = companies[selected]
st.caption(f'{company["basis"]} 재무제표 · 원화 재무정보는 원 단위')
overview, notes_tab, review_tab = st.tabs(['3개년 재무 현황', '보고서·주석', '외감사 심사'])

with overview:
    rows = []
    for metric, label in METRICS.items():
        values = company['metrics'].get(metric, {})
        rows.append({'재무 항목': label, **{period: values.get(period, {}).get('value', '미확인')
                                          for period in company['periods']}})
    st.dataframe(rows, hide_index=True, width='stretch')
    with st.expander('재무 수치의 추출 근거'):
        metric = st.selectbox('재무 항목', METRICS, format_func=METRICS.get)
        for period, value in company['metrics'].get(metric, {}).items():
            st.caption(f'{period} · 접수번호 {value["receipt"]}')
            st.text(value['evidence'])

with notes_tab:
    filings = {entry['receipt']: entry['period'] for entry in company['reports']}
    if filings:
        receipt = st.selectbox('보고서 결산기', filings, format_func=filings.get)
        report = database.download(selected, receipt)
        if report:
            filename, body = report
            st.download_button('사업보고서 TXT 다운로드', body, filename, 'text/plain', on_click='ignore')
            sections = extract_notes(body.decode('utf-8-sig'))
            if sections:
                scope = st.selectbox('주석 범위', sections)
                filter_text = st.text_input('주석 검색').strip().casefold()
                topics = [topic for topic in sections[scope]
                          if not filter_text or filter_text in '\n'.join([topic['title'], *topic['lines']]).casefold()]
                if topics:
                    topic_index = st.selectbox('주석 항목', range(len(topics)), format_func=lambda i: topics[i]['title'])
                    st.code('\n'.join(topics[topic_index]['lines']), language=None, wrap_lines=True)
                else:
                    st.info('검색 결과가 없습니다.')
            else:
                st.info('추출한 주석이 없습니다. 내려받은 원문에서 확인할 수 있습니다.')
        else:
            st.warning('선택한 보고서의 원문을 다시 수집해 주세요.')
    else:
        st.info('저장된 보고서가 없습니다.')

with review_tab:
    st.subheader('외감사 5개 항목 심사')
    st.caption(f'{MODEL} · 선택 기업의 재무정보와 보고서 발췌를 OpenAI에 전송합니다.')
    try:
        registered_key = st.secrets.get('OPENAI_API_KEY', '')
    except FileNotFoundError:
        registered_key = ''
    registered_key = str(registered_key or os.environ.get('OPENAI_API_KEY', '')).strip()
    with st.form('review', clear_on_submit=True):
        if registered_key:
            st.caption('등록된 API 키를 사용합니다. 다른 키를 입력하면 이번 요청에만 적용됩니다.')
        key = st.text_input('OpenAI API 키', type='password', max_chars=512)
        analyze = st.form_submit_button('심사 결과 보기', type='primary', disabled=not bool(company['reports']))
    if analyze:
        st.session_state.pop('review_result', None)
        key = key.strip() or registered_key
        if not re.fullmatch(r'sk-[!-~]+', key):
            st.error('유효한 OpenAI API 키를 입력하세요.')
        else:
            try:
                with st.spinner('보고서를 대조하고 심사 결과를 작성하는 중입니다…'):
                    input_text, reports, missing = prepare_review(company, database, METRICS)
                    result = call_model(key, input_text)
                    html = render_review(company, result, reports, missing)
                st.session_state.review_result = (selected, html)
            except ReviewError as error:
                st.error(str(error))
            except (OSError, ValueError, KeyError, TypeError):
                st.error('보고서 또는 응답 형식을 확인한 뒤 다시 시도해 주세요.')
    saved = st.session_state.get('review_result')
    if saved and saved[0] == selected:
        encoded_html = b64encode(saved[1].encode('utf-8')).decode('ascii')
        st.iframe('data:text/html;charset=utf-8;base64,' + encoded_html, height=850)
        st.download_button('심사 결과 HTML 다운로드', saved[1], 'dart-review.html', 'text/html', on_click='ignore')
