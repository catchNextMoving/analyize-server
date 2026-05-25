# analyize-server

<details>
<summary>한국어</summary>

## 패턴 분석 & 검색용 FastAPI 서버

패턴 분석 및 검색을 위한 Python 기반 FastAPI 서버입니다.
</details>

<details>
<summary>English</summary>

## Pattern Analysis & Search FastAPI Server

This project is a Python-based FastAPI server designed for pattern analysis and search.
</details>

## Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
uvicorn app.main:app --reload
```

서버가 실행되면 아래 주소를 사용할 수 있습니다.

- API root: <http://127.0.0.1:8000/>
- Health check: <http://127.0.0.1:8000/api/v1/health>
- OpenAPI docs: <http://127.0.0.1:8000/docs>

## Tests

```powershell
pytest
```
