from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _terminal_js() -> str:
    return (PROJECT_ROOT / "static/js/terminal.js").read_text(encoding="utf-8")


def test_terminal_paste_has_no_browser_permission_warning():
    source = _terminal_js()
    assert "Permissão para colar negada pelo navegador." not in source
    assert "clipboard.readText" not in source
    assert "ctrlKey && event.shiftKey" in source


def test_terminal_copy_shortcut_still_uses_selection():
    source = _terminal_js()
    assert 'event.code === "KeyC"' in source
    assert "terminal.getSelection()" in source
    assert 'toast("Seleção copiada.", "success", { duration: 1600 })' in source


def test_terminal_fit_addon_is_optional():
    source = _terminal_js()
    assert 'typeof window.FitAddon?.FitAddon === "function"' in source
    assert "new window.FitAddon.FitAddon()" in source
    assert "terminal.loadAddon(fitAddon)" in source


def test_terminal_init_failure_cleans_overlay_and_scroll_lock():
    source = _terminal_js()
    assert "terminal?.dispose()" in source
    assert "resizeObserver?.disconnect()" in source
    assert "overlay.remove();" in source
    assert "unlockScroll();" in source
    assert 'toast("Não foi possível iniciar o terminal.", "error")' in source


def test_terminal_fit_still_uses_addon_when_present():
    source = _terminal_js()
    assert "if (closed || !fitAddon) return;" in source
    assert "fitAddon.fit();" in source
