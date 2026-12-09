ifeq ($(OS),Windows_NT)
PYTHON ?= .venv/Scripts/python.exe
else
PYTHON ?= .venv/bin/python
endif

.PHONY: dev frontend test

dev:
	"$(PYTHON)" -m uvicorn user.app.main:app --host 127.0.0.1 --port 8002

frontend:
	npm --prefix ../frontend run dev

test:
	"$(PYTHON)" -m pytest ../ -q
