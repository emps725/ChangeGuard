# ChangeGuard

ChangeGuard is a software change impact analysis prototype.

## Backend setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Run the API

```powershell
python -m uvicorn backend.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the API documentation.

When the server is already running, stop it with `Ctrl+C`, then run the
command above again to apply code changes. The `--reload` option restarts
the server automatically when Python files change.

## Run tests

```powershell
python -m pytest
```
