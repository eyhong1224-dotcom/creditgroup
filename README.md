# DART 외감사 심사 대시보드

## Streamlit Community Cloud 배포

1. 이 폴더의 파일을 GitHub 저장소의 루트에 올립니다. 숨김 파일인 `.gitignore`도 포함합니다.
2. Streamlit Community Cloud의 **Create app**에서 저장소와 브랜치를 선택합니다.
3. **Main file path**에 `streamlit_app.py`를 입력하고, Advanced settings에서 Python 3.12를 선택한 뒤 배포합니다.
4. 앱에서 기업명과 사업자등록번호를 입력해 보고서를 수집합니다. 메인 화면의 **외감사 5개 항목 심사**에서 **심사 결과 새 탭에서 보기**를 누릅니다.

Cloud 화면은 Windows에서 `Run_DART_OpenAI_Test.bat`가 실행하던 `DART_Dashboard.html`을 바탕으로 합니다. Cloud에서는 배치 파일 없이 `streamlit_app.py`가 같은 화면의 조회·수집·심사 요청을 처리합니다.

보고서 및 심사 결과는 브라우저 접속 세션에 연결된 임시 공간을 사용하므로, 세션이 종료되거나 앱이 재시작되면 다시 수집할 수 있습니다. 보관할 결과는 TXT 또는 HTML로 내려받으세요.

## OpenAI API 키 등록

앱을 비공개로 설정한 뒤 Streamlit Cloud의 **App settings → Secrets**에 다음 형식으로 등록합니다. 최초 배포 중에는 **Advanced settings → Secrets**에서 같은 값을 등록할 수 있습니다.

```toml
OPENAI_API_KEY = "여기에 실제 OpenAI API 키 입력"
```

저장한 뒤에는 심사 화면의 키 입력란을 비워 두면 등록된 키를 사용합니다. 직접 입력한 키는 그 요청에서 우선합니다. 앱에 접근할 수 있는 사용자는 등록된 키로 요청할 수 있으므로, 공개 앱에서는 Secrets에 공용 키를 등록하지 않고 각자 입력하도록 사용하세요. 로컬에서는 `.streamlit/secrets.toml` 또는 `OPENAI_API_KEY` 환경 변수로 설정할 수 있습니다. 실제 키나 `secrets.toml`을 GitHub에 올리지 마세요.

## 로컬 확인

```sh
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

DART 공시 검색·원문 수집에는 네트워크 연결이 필요합니다. 외감사 심사는 OpenAI Responses API와 `gpt-6-luna` 모델을 사용합니다. 결과는 억원 단위의 5개 항목 비교표, 상태별 색상 표시, 원문 TXT 행 번호와 발췌로 구성됩니다.

[Streamlit Community Cloud 배포 안내](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
