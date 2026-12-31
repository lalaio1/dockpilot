"""Testes estáticos do frontend do gerenciador/editor de arquivos (itens 8 e 9)."""

from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_api_system_update_and_file_mutation_helpers():
    api_js = _read("static/js/api.js")

    assert "update: (force = false) => request(`/api/system/update${qs({ force })}`)," in api_js
    for fragment in (
        "createEntry: (name, payload) =>",
        "renameEntry: (name, payload) =>",
        "moveEntries: (name, payload) =>",
        "deleteEntries: (name, payload) =>",
        "/files/create`",
        "/files/rename`",
        "/files/move`",
        "/files/delete`",
        "uploadFileWithProgress: (",
        "api.containers.uploadFileWithProgress",
    ):
        if fragment == "api.containers.uploadFileWithProgress":
            assert fragment in _read("static/js/components/container-files.js")
        else:
            assert fragment in api_js, fragment

    # uploadFile original preservado
    assert "uploadFile: async (name, path, filename, file, { overwrite = false } = {}) => {" in api_js
    assert "/files/upload${qs({ path, filename, overwrite })}" in api_js
    assert "body: file," in api_js


def test_api_upload_progress_uses_xhr_abort_and_api_error():
    api_js = _read("static/js/api.js")
    start = api_js.index("uploadFileWithProgress:")
    end = api_js.index("createEntry:", start)
    block = api_js[start:end]

    for fragment in (
        "new XMLHttpRequest()",
        "xhr.open(",
        '"POST"',
        "/files/upload${qs({ path, filename, overwrite })}",
        'xhr.setRequestHeader("Content-Type", "application/octet-stream")',
        "xhr.upload.onprogress",
        "onProgress?.({ loaded, total, percent })",
        "new ApiError(",
        "status: xhr.status",
        "hint: data?.hint || \"\"",
        "details: data?.docker_error || \"\"",
        "data,",
        "redirectingToLogin",
        'window.location.assign("/login")',
        "AbortError",
        "xhr.abort()",
        "addEventListener(\"abort\"",
        "xhr.send(file)",
        "JSON.parse(text)",
    ):
        assert fragment in block, fragment


def test_component_required_legacy_markers_preserved():
    source = _read("static/js/components/container-files.js")
    assert "export function openContainerFilesModal" in source
    for fragment in (
        "modal-xl",
        'role="tree"',
        'role="treeitem"',
        "aria-expanded",
        'role="status" aria-live="polite"',
        "data-files-check",
        'data-files-action="toggle"',
        "autofocus",
        "captureTreeFocus",
        "restoreTreeFocus",
        "MAX_UPLOAD_BYTES = 64 * 1024 * 1024",
        "MAX_SELECTION = 100",
        "MAX_LIST_ENTRIES = 5000",
        "MAX_EDIT_BYTES = 2 * 1024 * 1024",
        "data-preview-edit",
        "data-preview-cancel-edit",
        "data-preview-save",
        "data-preview-editor",
        "api.containers.saveFile(",
        "Ctrl+S",
        "pre.textContent = data.content",
        "copyWithToast",
        "confirmDialog",
        "Substituir arquivo?",
        "substituí-lo",
        "overwrite: true",
        "api.containers.files(",
        "api.containers.previewFile(",
        "api.containers.downloadFile(",
        "api.containers.downloadArchive(",
        "api.containers.uploadFile(",
        "escapeHtml(node.path)",
        "Nenhum item selecionado",
        "Baixar selecionados",
        "Enviar arquivo",
        "Pré-visualizar",
        "Copiar caminho",
        "ilegível",
    ):
        assert fragment in source, fragment


def test_component_safe_rendering_and_no_inline_handlers():
    source = _read("static/js/components/container-files.js")
    assert "pre.innerHTML = data.content" not in source
    assert "innerHTML = data.content" not in source
    assert "innerHTML = draft" not in source
    assert "innerHTML = newContent" not in source
    assert "insertAdjacentHTML" not in source
    assert "onclick=" not in source.lower()
    assert "ondragstart=" not in source.lower()
    assert "ondrop=" not in source.lower()
    # O realce e os hits de busca são construídos com DOM/textContent.
    assert "document.createElement(\"mark\")" in source
    assert "mark.textContent" in source
    assert "span.textContent" in source


def test_component_item8_crud_move_delete_validation_and_dnd():
    source = _read("static/js/components/container-files.js")
    for fragment in (
        "api.containers.createEntry(",
        "api.containers.renameEntry(",
        "api.containers.moveEntries(",
        "api.containers.deleteEntries(",
        "function validateEntryName(",
        "function parseAbsolutePathInput(",
        "function validateMoveTarget(",
        'data-files-tool="create-file"',
        'data-files-tool="create-dir"',
        'data-files-tool="rename-selected"',
        'data-files-tool="move-selected"',
        'data-files-tool="delete-selected"',
        'data-files-action="rename"',
        'data-files-action="delete"',
        "Não é possível mover um item para dentro dele mesmo.",
        "tone: \"danger\"",
        "selected.clear()",
        "is-drag-over",
        "is-dragging",
        "dragstart",
        "dragover",
        "dragleave",
        "drop",
        "dataTransfer.setData(\"text/plain\"",
        "dataTransfer.effectAllowed = \"move\"",
        "files-dropzone",
    ):
        assert fragment in source, fragment


def test_component_item8_drag_and_drop_file_upload_from_os():
    source = _read("static/js/components/container-files.js")
    for fragment in (
        "files-drop-hint-upload",
        "data-files-drop-upload-hint",
        "data-files-drop-dest",
        "function eventHasFiles(",
        "Array.from(types).includes(\"Files\")",
        "is-file-drag-over",
        "event.dataTransfer?.files",
        "handleFilesPicked(files)",
        "event.dataTransfer.dropEffect = state.uploadBusy ? \"none\" : \"copy\"",
        "Aguarde a operação atual terminar antes de enviar arquivos.",
    ):
        assert fragment in source, fragment
    css = _read("static/css/app.css")
    assert ".files-tree-wrap.files-dropzone.is-file-drag-over" in css
    assert ".files-drop-hint-upload" in css


def test_component_item8_upload_progress_abort_validation():
    source = _read("static/js/components/container-files.js")
    for fragment in (
        "api.containers.uploadFileWithProgress(",
        "new AbortController()",
        "uploadController.abort()",
        "signal: controller.signal",
        "Cancelar envio",
        "data-files-upload-cancel",
        "data-files-upload-panel",
        "data-files-upload-bar",
        "data-files-upload-progress",
        "role=\"progressbar\"",
        "aria-valuenow",
        "files-progress-bar",
        "onProgress",
        "percent",
        "formatBytes(loaded)",
        "file.size > MAX_UPLOAD_BYTES",
        "files.length > MAX_SELECTION",
        "error?.name === \"AbortError\"",
        "overwrite: false",
        "overwrite: true",
        "Substituir arquivo?",
        "toast(\"Envio cancelado.\"",
    ):
        assert fragment in source, fragment
    # Cancelamento não deve acionar toast de erro.
    cancel_section = source[source.index("function updateUploadPanel"):source.index("function openMutationForm")]
    assert "AbortError" in cancel_section
    assert "if (!first.canceled) toastApiError" in cancel_section


def test_component_item9_syntax_highlight_line_numbers_search_and_diff():
    source = _read("static/js/components/container-files.js")
    for fragment in (
        "function detectSyntaxLanguage(",
        "function tokenizeCodeLine(",
        "function renderHighlightedElement(",
        "function findTextMatches(",
        "function buildLineNumbersText(",
        "function buildLineDiff(",
        "const FIND_DEBOUNCE_MS = 120;",
        "const MAX_RENDERED_SEARCH_MATCHES = 5000;",
        "let findTimer = null;",
        "function cancelFindTimer()",
        "function scheduleFind()",
        "function flushPendingFind()",
        "}, FIND_DEBOUNCE_MS);",
        "files-code-shell",
        "files-code-gutter",
        "buildLineNumbersText(content)",
        "const highlight = hasHighlight ? document.createElement(\"pre\") : null;",
        "if (highlight) {",
        "renderHighlightedElement(highlight, draft, language, {",
        "if (dest === (parentPath(source) || \"/\")) {",
        "O item já está nessa pasta. Escolha outro destino.",
        "tok-key",
        "tok-string",
        "tok-comment",
        "tok-number",
        "tok-keyword",
        "tok-tag",
        "json", "mjs", "cjs", "yaml", "yml", "dockerfile", "sql", "ini", "toml", "env",
        "files-line-numbers",
        "files-code-shell",
        "files-edit-highlight",
        "files-edit-shell",
        "files-edit-gutter",
        "data-preview-find",
        "data-preview-find-input",
        "data-preview-find-count",
        "data-preview-find-prev",
        "data-preview-find-next",
        "data-preview-find-close",
        "data-preview-find-case",
        "Ctrl+F",
        "files-search-hit",
        "setSelectionRange",
        "files-diff",
        "files-diff-line",
        "is-add",
        "is-remove",
        "is-same",
        "linha adicionada",
        "linha removida",
        "diff.truncated",
        "confirmingSave",
        "Salvar alterações?",
        "makeDiffNode(original, draft)",
        "confirmDialog({",
    ):
        assert fragment in source, fragment
    # Atalhos de busca/salvamento ficam restritos ao overlay do modal de prévia.
    assert "previewModal.overlay.addEventListener(\"keydown\"" in source
    assert "key === \"f\"" in source
    assert "key === \"s\"" in source


def test_files_css_new_sections_and_offline_safety():
    css = _read("static/css/app.css")
    assert css.count("{") == css.count("}")

    for selector in (
        ".files-modal",
        ".files-toolbar",
        ".files-search",
        ".files-status",
        ".files-tree",
        ".files-row",
        ".files-name",
        ".files-check",
        ".files-chevron",
        ".files-actions",
        ".files-row-status",
        ".files-preview-pre",
        ".files-editor",
        ".files-edit-area",
        ".files-edit-foot",
        "@media (max-width: 640px)",
        ":focus-visible",
        ".files-dropzone",
        ".is-drag-over",
        ".files-progress",
        ".files-progress-bar",
        ".files-line-numbers",
        ".files-code-shell",
        ".files-edit-shell",
        ".files-edit-highlight",
        ".files-find",
        ".files-search-hit",
        ".tok-key",
        ".tok-string",
        ".tok-comment",
        ".tok-number",
        ".tok-keyword",
        ".tok-tag",
        ".files-diff",
        ".files-diff-line",
        ".files-diff-summary",
        ".files-diff-warning",
        ".files-form",
        ".files-form-input",
    ):
        assert selector in css, selector

    marker = "/* Ferramentas de arquivos: CRUD, DnD, progresso, realce, busca e diff */"
    assert marker in css
    new_section = css.split(marker, 1)[1].split("/* Registro de auditoria */", 1)[0].lower()
    assert "url(" not in new_section
    assert "http://" not in new_section
    assert "https://" not in new_section
    assert "@import" not in new_section
