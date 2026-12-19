#!/usr/bin/env python3
"""Capture the README screenshots of the studio from a running server, in a real Chromium engine.

Needs PyQt6 + PyQt6-WebEngine and an X server (no Playwright download):

    python3 -m venv .shots && .shots/bin/pip install PyQt6 PyQt6-WebEngine
    architekt demo --data /tmp/arch-shots/data --out /tmp/arch-shots/out
    architekt serve --data /tmp/arch-shots/data --port 8750 &
    QTWEBENGINE_CHROMIUM_FLAGS="--no-sandbox --disable-gpu" \
      xvfb-run -a -s "-screen 0 1600x1000x24" .shots/bin/python scripts/screenshots.py http://127.0.0.1:8750

Writes docs/images/*.png. Fails (exit 1) if the page logs a JavaScript error or a CSP violation,
so it doubles as a smoke test of the built UI.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8750").rstrip("/")
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "docs/images")
OUT.mkdir(parents=True, exist_ok=True)
errors: list[str] = []


class Page(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):  # noqa: N802 - Qt API
        text = f"{level.name}: {message} ({source}:{line})"
        print("console", text)
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel or "Content Security Policy" in message:
            errors.append(text)


q = json.dumps
CLICK = """(() => { const b = [...document.querySelectorAll(%s)].find(b => b.textContent.trim().startsWith(%s) && !b.disabled);
  if (!b) return "missing " + %s; b.click(); return "ok"; })()"""
SELECT = """(() => { const s = document.querySelector(%s); const o = [...s.options].find(o => o.textContent.startsWith(%s));
  if (!o) return "missing option"; const set = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set;
  set.call(s, o.value); s.dispatchEvent(new Event("change", {bubbles: true})); return "ok"; })()"""
CLICK_NODE = """(() => { const el = [...document.querySelectorAll(".rnode-name")].find(e => e.textContent.trim() === %s);
  if (!el) return "missing node"; el.closest(".react-flow__node").dispatchEvent(new MouseEvent("click", {bubbles: true})); return "ok"; })()"""

app = QApplication(sys.argv)
view = QWebEngineView()
view.setPage(Page(view))
view.resize(1520, 940)
view.show()
log: list[str] = []


def js(code):
    view.page().runJavaScript(code, lambda r: log.append(str(r)))


def shot(name):
    def go():
        view.grab().save(str(OUT / name))
        print("saved", OUT / name)
    return go


steps = [
    (lambda: view.load(QUrl(BASE + "/")), 3000),
    (lambda: js(SELECT % (q("#project-select"), q("Demo: redundant"))), 2500),
    (lambda: js(CLICK % (q(".tabs button"), q("Diagnostics"), q("diag"))), 800),
    (shot("studio-concept-diagnostics.png"), 200),
    (lambda: js(CLICK % (q(".tabs button"), q("Sweep"), q("sweep"))), 500),
    (lambda: js(CLICK % (q(".tray-body button"), q("Sweep single"), q("run sweep"))), 1500),
    (shot("studio-failure-sweep.png"), 200),
    (lambda: js(CLICK % (q(".tabs button"), q("Cost"), q("cost"))), 600),
    (lambda: js(CLICK % (q(".tray-body button"), q("Estimate"), q("estimate"))), 1500),
    (shot("studio-cost.png"), 200),
    (lambda: js(SELECT % (q("#project-select"), q("Demo: AWS"))), 2500),
    (lambda: js(CLICK_NODE % q("app-a")), 800),
    (lambda: js(CLICK % (q(".tabs button"), q("Export"), q("export"))), 500),
    (lambda: js(CLICK % (q(".tray-body button"), q("Export OpenTofu"), q("export job"))), 2500),
    (shot("studio-network-export.png"), 200),
    (lambda: js(CLICK % (q(".tabs button"), q("Revisions"), q("revisions"))), 1200),
    (lambda: js(CLICK % (q("header button"), q("Ivory"), q("theme"))), 800),
    (shot("studio-ivory-revisions.png"), 200),
    (lambda: js(CLICK % (q("header button"), q("Graphite"), q("theme"))), 300),
]


def run_next():
    if not steps:
        QTimer.singleShot(300, app.quit)
        return
    fn, wait = steps.pop(0)
    fn()
    QTimer.singleShot(wait, run_next)


QTimer.singleShot(200, run_next)
app.exec()
print("script results:", log)
bad = [r for r in log if r.startswith("missing")]
if errors or bad:
    print("FAILED:", errors, bad)
    sys.exit(1)
print("ok")
