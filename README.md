# DART 외감사 심사 대시보드

## Streamlit Community Cloud 배포

1. 이 폴더의 파일을 GitHub 저장소의 루트에 올립니다. 숨김 파일인 `.gitignore`도 포함합니다.
2. Streamlit Community Cloud의 **Create app**에서 저장소와 브랜치를 선택합니다.
3. **Main file path**에 `streamlit_app.py`를 입력하고, Advanced settings에서 Python 3.12를 선택한 뒤 배포합니다.
4. 앱에서 기업명과 사업자등록번호를 입력해 보고서를 수집합니다. **외감사 심사** 탭에서 본인의 OpenAI API 키를 입력하고 **심사 결과 보기**를 누릅니다.

현재 배포본은 입력한 키를 요청에만 사용합니다. 공용 API 키나 기존 PC의 SQLite 데이터는 배포 파일에 들어 있지 않습니다. 보고서 및 심사 결과는 브라우저 접속 세션에 연결된 임시 공간을 사용하므로, 세션이 종료되거나 앱이 재시작되면 다시 수집할 수 있습니다. 보관할 결과는 TXT 또는 HTML로 내려받으세요.

## 로컬 확인

```sh
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

DART 공시 검색·원문 수집에는 네트워크 연결이 필요합니다. 외감사 심사는 OpenAI Responses API와 `gpt-6-luna` 모델을 사용합니다. 결과는 억원 단위의 5개 항목 비교표, 상태별 색상 표시, 원문 TXT 행 번호와 발췌로 구성됩니다.

[Streamlit Community Cloud 배포 안내](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
