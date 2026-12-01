import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st
from streamlit.components.v1 import declare_component

from dart_data import Collector, Database, parse_input
from dart_financials import METRICS
from dart_notes import extract_notes
from dart_review import ReviewError, call_model, prepare_review, render_review


ROOT = Path(__file__).resolve().parent
REPORT_ROUTE = re.compile(r'/api/reports/(\d{10})/(\d{14})(/notes)?')


@st.cache_resource
def mount_dashboard():
    directory = TemporaryDirectory(prefix='dart-dashboard-')
    (Path(directory.name) / 'index.html').write_bytes((ROOT / 'DART_Dashboard.html').read_bytes())
    return directory, declare_component('dart_dashboard_original', path=directory.name)


def handle_request(message, database, collector, registered_key):
    path = message['path']
    if path == '/api/state':
        return {'companies': database.state(), 'job': collector.snapshot(), 'metrics': METRICS}

    if match := REPORT_ROUTE.fullmatch(path):
        report = database.download(match[1], match[2])
        if not report:
            raise ValueError('저장된 보고서를 찾지 못했습니다.')
        filename, content = report
        decoded = content.decode('utf-8-sig')
        return {'sections': extract_notes(decoded)} if match[3] else {'name': filename, 'text': decoded}

    if path not in {'/api/collect', '/review'}:
        raise ValueError('지원하지 않는 요청입니다.')
    body = message.get('body', '')
    if not isinstance(body, str) or len(body) > 65536:
        raise ValueError('입력 내용을 확인해 주세요.')
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError('입력 내용을 확인해 주세요.')
    if path == '/api/collect':
        companies = data.get('companies')
        if not isinstance(companies, str):
            raise ValueError('기업 목록을 입력해 주세요.')
        collector.start(parse_input(companies))
        return {'accepted': True}

    key = str(data.get('api_key') or '').strip() or registered_key
    if not re.fullmatch(r'sk-[!-~]{1,509}', key):
        raise ValueError('유효한 OpenAI API 키를 입력하세요.')
    company = next((item for item in database.state() if item['number'] == data.get('number')), None)
    if not company:
        raise ValueError('검토할 기업을 선택하세요.')
    input_text, reports, missing = prepare_review(company, database, METRICS)
    result = call_model(key, input_text)
    return {'html': render_review(company, result, reports, missing)}


def main():
    st.set_page_config(page_title='DART 재무 대시보드', layout='wide', initial_sidebar_state='collapsed')
    st.html('<style>.stMainBlockContainer{max-width:none;padding:0}header[data-testid=stHeader]{background:transparent;height:32px}</style>')
    if 'workspace' not in st.session_state:
        workspace = TemporaryDirectory(prefix='dart-session-')
        database = Database(Path(workspace.name))
        st.session_state.update(workspace=workspace, database=database, collector=Collector(database))

    try:
        registered_key = st.secrets.get('OPENAI_API_KEY', '')
    except FileNotFoundError:
        registered_key = ''
    registered_key = str(registered_key or os.environ.get('OPENAI_API_KEY', '')).strip()
    _, dashboard = mount_dashboard()
    reply = st.session_state.get('dashboard_reply')
    message = dashboard(reply=reply, registeredKey=bool(registered_key), key='dashboard')
    if not isinstance(message, dict) or not isinstance(message.get('id'), str) or len(message['id']) > 80:
        return
    if reply and reply['id'] == message['id']:
        return
    response = {'id': message['id']}
    try:
        response['data'] = handle_request(message, st.session_state.database, st.session_state.collector, registered_key)
    except (ReviewError, ValueError, RuntimeError) as error:
        response['error'] = '입력을 다시 확인해 주세요.' if isinstance(error, (json.JSONDecodeError, UnicodeError)) else str(error)
    except (OSError, KeyError, TypeError):
        response['error'] = '보고서 또는 응답 형식을 확인한 뒤 다시 시도해 주세요.'
    st.session_state.dashboard_reply = response
    st.rerun()


if __name__ == '__main__':
    main()
