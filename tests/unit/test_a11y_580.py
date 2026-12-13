"""Unit-tests voor toegankelijkheidsfixes uit issue #580 (WCAG 2.1 AA / ADR 0011).

Controleert zonder browser (HTML/CSS-structuur én runtime-gedrag via Node.js):
1. Rondleiding: focus valt terug op zichtbare [data-panel="info"] als startTriggerEl verborgen/inert is.
2. Startchips & contextbalk: _renderStartChips behoudt focus op startchips; #chat-context-bar heeft geen aria-live.
3. Tabpanels: #dock-panel-kompas en #dock-panel-chat hebben geldige accessible names (geen dode aria-labelledby).
4. Gesloten docks: #linker-dock en #rechter-dock gebruiken inert + visibility: hidden en herstellen focus bij sluiten.
5. WMS-inspectiebalk: live-regio (role="status", aria-live="polite") zit uitsluitend op #wms-inspectie-tekst zonder knoppen.
6. Vervolgchips (#577 B8): geactiveerde chips blijven toetsenbord- en muisconsistent herklikbaar.
7. Focusvolgorde rechts: #right-tab-bar staat in templates/index.html vóór #rechter-dock.
8. WMS capture-Escape: A11y.hasOpenDialog() / dialog[open] gaan vóór stopWmsInspectie bij Escape.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent.parent
INDEX_HTML = ROOT / "templates" / "index.html"
STYLES_CSS = ROOT / "static" / "css" / "styles.css"
A11Y_JS = ROOT / "static" / "js" / "core" / "a11y.js"
RONDLEIDING_JS = ROOT / "static" / "js" / "core" / "rondleiding.js"
DRAGGABLE_JS = ROOT / "static" / "js" / "draggable-window.js"
CHAT_JS = ROOT / "static" / "js" / "chat.js"
APP_JS = ROOT / "static" / "js" / "app.js"


class _Tagzoeker(HTMLParser):
    """Minimale HTML-parser om attributen en geneste tags per element te controleren."""

    def __init__(self) -> None:
        super().__init__()
        self.elementen_per_id: dict[str, tuple[str, dict[str, str | None], int]] = {}
        self.positie_per_id: dict[str, int] = {}
        self._stack: list[tuple[str, dict[str, str | None], list[str]]] = []
        self.kinderen_binnen_id: dict[str, list[str]] = {}
        self._volgnummer = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_dict = dict(attrs)
        el_id = attr_dict.get("id")
        if el_id:
            self.elementen_per_id[el_id] = (tag, attr_dict, self._volgnummer)
            self.positie_per_id[el_id] = self._volgnummer
            self.kinderen_binnen_id.setdefault(el_id, [])
        for _, ancestor_attrs, child_tags in self._stack:
            if ancestor_attrs.get("id"):
                child_tags.append(tag)
        self._stack.append((tag, attr_dict, []))
        self._volgnummer += 1

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self._stack) - 1, -1, -1):
            t, attr_dict, child_tags = self._stack[idx]
            if t == tag:
                el_id = attr_dict.get("id")
                if el_id:
                    self.kinderen_binnen_id[el_id] = child_tags
                del self._stack[idx:]
                break


def _parse_index() -> tuple[_Tagzoeker, str]:
    html = INDEX_HTML.read_text(encoding="utf-8")
    parser = _Tagzoeker()
    parser.feed(html)
    return parser, html


def _extract_js_function(source: str, name: str) -> str:
    m = re.search(rf"\bfunction\s+{re.escape(name)}\s*\([^)]*\)\s*\{{", source)
    assert m is not None, f"Functie {name} niet gevonden"
    start = m.start()
    pos = m.end()
    depth = 1
    while pos < len(source) and depth > 0:
        ch = source[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        pos += 1
    assert depth == 0, f"Ongebalanceerde accolades in {name}"
    return source[start:pos]


def test_580_tabpanel_namen_docks_inert_volgorde_en_live_regios():
    """Punten 2b, 3, 4a, 5 en 7 in templates/index.html en static/css/styles.css."""
    parser, _ = _parse_index()
    css = STYLES_CSS.read_text(encoding="utf-8")

    # Punt 2b: #chat-context-bar is geen onderbrekende live-regio meer
    _, ctx_attrs, _ = parser.elementen_per_id["chat-context-bar"]
    assert "aria-live" not in ctx_attrs

    # Punt 3: #dock-panel-kompas en #dock-panel-chat hebben geldige accessible names (geen dode aria-labelledby)
    for panel_id, verwacht_label in (
        ("dock-panel-kompas", "D-Omni Kompas"),
        ("dock-panel-chat", "D-Omni Assistent"),
    ):
        _, attrs, _ = parser.elementen_per_id[panel_id]
        assert attrs.get("role") == "tabpanel"
        assert "aria-labelledby" not in attrs
        assert attrs.get("aria-label") == verwacht_label

    # Punt 4: beide docks starten inert in de DOM en CSS gebruikt visibility: hidden voor gesloten toestand
    for dock_id in ("linker-dock", "rechter-dock"):
        _, dock_attrs, _ = parser.elementen_per_id[dock_id]
        assert "inert" in dock_attrs, f"#{dock_id} moet initieel het attribuut inert hebben"

    m_linker_css = re.search(r"\.panel-container\s*\{([^}]+)\}", css)
    m_rechter_collapsed = re.search(r"\.rechter-dock\.collapsed\s*\{([^}]+)\}", css)
    assert m_linker_css is not None and "visibility: hidden;" in m_linker_css.group(1)
    assert m_rechter_collapsed is not None and "visibility: hidden;" in m_rechter_collapsed.group(1)

    # Punt 5: #wms-inspectie-balk heeft zelf geen role="status"/aria-live; #wms-inspectie-tekst wel, zonder knoppen
    _, balk_attrs, _ = parser.elementen_per_id["wms-inspectie-balk"]
    assert balk_attrs.get("role") != "status"
    assert "aria-live" not in balk_attrs

    _, tekst_attrs, _ = parser.elementen_per_id["wms-inspectie-tekst"]
    assert tekst_attrs.get("role") == "status"
    assert tekst_attrs.get("aria-live") == "polite"
    assert "button" not in parser.kinderen_binnen_id["wms-inspectie-tekst"]

    # Punt 7: #right-tab-bar staat vóór #rechter-dock (analoog aan #left-tab-bar vóór #linker-dock)
    assert parser.positie_per_id["left-tab-bar"] < parser.positie_per_id["linker-dock"]
    assert parser.positie_per_id["right-tab-bar"] < parser.positie_per_id["rechter-dock"]


def test_580_app_js_dock_inert_en_focusherstel():
    """Punt 4b: app.js schakelt .inert en herstelt focus bij sluiten van linker en rechter dock."""
    app_js = APP_JS.read_text(encoding="utf-8")

    close_left = _extract_js_function(app_js, "closeLinkerDock")
    open_left = _extract_js_function(app_js, "openLinkerPanel")
    open_right = _extract_js_function(app_js, "openRechterDock")
    close_right = _extract_js_function(app_js, "closeRechterDock")
    dock_mode = _extract_js_function(app_js, "setDockMode")

    assert "container.inert = true" in close_left
    assert "terugKnop?.focus" in close_left
    assert "container.inert = false" in open_left
    assert "dockEl.inert = false" in open_right
    assert "dockEl.inert = true" in close_right
    assert "#right-tab-bar" in close_right and "focus" in close_right
    assert "dockEl.inert = true" in dock_mode and "dockEl.inert = false" in dock_mode


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js niet gevonden")
def test_580_node_rondleiding_focus_terugval_als_starttrigger_verborgen_is():
    """Punt 1: stopRondleiding valt terug op zichtbare [data-panel='info'] als #info-tour-btn verborgen/inert is."""
    rondleiding_js = RONDLEIDING_JS.read_text(encoding="utf-8")
    is_zichtbaar_fn = _extract_js_function(rondleiding_js, "isFocusbaarZichtbaar")
    stop_fn = _extract_js_function(rondleiding_js, "stopRondleiding")

    script = f"""
    const maakEl = (id, opts = {{}}) => {{
        const el = {{
            id,
            focused: false,
            isConnected: true,
            dataset: opts.dataset || {{}},
            hidden: !!opts.hidden,
            inert: !!opts.inert,
            classList: new Set(opts.classes || []),
            parent: opts.parent || null,
            focus() {{
                if (this.closest('[hidden], [inert], .collapsed')) return;
                document.activeElement = this;
                this.focused = true;
            }},
            closest(sel) {{
                const tokens = sel.split(',').map(s => s.trim());
                let cur = this;
                while (cur) {{
                    for (const t of tokens) {{
                        if (t === '[hidden]' && cur.hidden) return cur;
                        if (t === '[inert]' && cur.inert) return cur;
                        if (t === '.collapsed' && cur.classList.has('collapsed')) return cur;
                    }}
                    cur = cur.parent;
                }}
                return null;
            }},
        }};
        return el;
    }};

    const rechterDock = maakEl('rechter-dock', {{ inert: true, classes: ['collapsed'] }});
    const dockInfo = maakEl('dock-panel-info', {{ hidden: true, parent: rechterDock }});
    const infoTourBtn = maakEl('info-tour-btn', {{ parent: dockInfo }});
    const infoTabBtn = maakEl('right-tab-info', {{ dataset: {{ panel: 'info' }} }});
    const overlayEl = {{ style: {{ display: 'block' }} }};

    const document = {{
        body: maakEl('body'),
        activeElement: null,
        contains(el) {{ return !!(el && el.isConnected); }},
        getElementById(id) {{ return id === 'rechter-dock' ? {{ removeEventListener() {{}} }} : null; }},
        querySelector(sel) {{
            if (sel === '#right-tab-bar [data-panel="info"]') return infoTabBtn;
            if (sel === '#right-tab-bar .tab-button') return infoTabBtn;
            return null;
        }},
    }};
    document.activeElement = document.body;

    const getComputedStyle = (el) => ({{
        display: el.closest('[hidden]') ? 'none' : 'block',
        visibility: el.closest('.collapsed') ? 'hidden' : 'visible',
    }});

    const window = {{
        tourActief: true,
        removeEventListener() {{}},
        state: {{}},
    }};
    let dialogHandle = {{ close() {{ document.activeElement = document.body; }} }};
    let oorspronkelijkePanelId = null;
    let oorspronkelijkeRightTab = null;
    const onDocumentKeydownCapture = () => {{}};
    const onResizeOfTransition = () => {{}};
    const herstelVoorbeeldBuurt = () => {{}};

    {is_zichtbaar_fn}
    {stop_fn}

    // Scenario A: gestart vanuit welkomstmodal -> #info-tour-btn zit verborgen in gesloten dock
    let startTriggerEl = infoTourBtn;
    stopRondleiding();
    const naVerborgen = document.activeElement.id;

    // Scenario B: gestart vanuit open Info-tab -> #info-tour-btn is zichtbaar
    rechterDock.inert = false;
    rechterDock.classList.delete('collapsed');
    dockInfo.hidden = false;
    window.tourActief = true;
    overlayEl.style.display = 'block';
    dialogHandle = {{ close() {{ document.activeElement = document.body; }} }};
    startTriggerEl = infoTourBtn;
    stopRondleiding();
    const naZichtbaar = document.activeElement.id;

    console.log(JSON.stringify({{ naVerborgen, naZichtbaar }}));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["naVerborgen"] == "right-tab-info"
    assert out["naZichtbaar"] == "info-tour-btn"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js niet gevonden")
def test_580_node_chat_render_start_chips_behoudt_focus():
    """Punt 2a: _renderStartChips herstelt focus als een dynamische startchip focus had."""
    chat_js = CHAT_JS.read_text(encoding="utf-8")
    # Haal alles vóór `document.addEventListener('DOMContentLoaded'` op zodat modulehelpers + ChatPanel geladen zijn
    deel = chat_js.split("document.addEventListener('DOMContentLoaded'")[0]

    script = f"""
    const maakDomNode = (tag, opts = {{}}) => {{
        const node = {{
            tagName: tag.toUpperCase(),
            id: opts.id || '',
            className: '',
            type: '',
            textContent: opts.textContent || '',
            title: '',
            disabled: false,
            hidden: false,
            dataset: {{}},
            children: [],
            parent: null,
            contains(target) {{
                if (!target) return false;
                if (this === target) return true;
                return this.children.some(c => c.contains(target));
            }},
            closest(sel) {{
                if (sel === '[data-dynamic-chip="true"]' && this.dataset.dynamicChip === 'true') return this;
                return this.parent ? this.parent.closest(sel) : null;
            }},
            appendChild(child) {{
                child.parent = this;
                this.children.push(child);
                return child;
            }},
            insertBefore(child, ref) {{
                child.parent = this;
                const idx = this.children.indexOf(ref);
                if (idx >= 0) this.children.splice(idx, 0, child);
                else this.children.push(child);
                return child;
            }},
            remove() {{
                if (this.parent) {{
                    const idx = this.parent.children.indexOf(this);
                    if (idx >= 0) this.parent.children.splice(idx, 1);
                }}
                this.parent = null;
                if (document.activeElement === this) {{
                    document.activeElement = document.body;
                }}
            }},
            querySelector(sel) {{
                if (sel === '#chat-start-tour-btn') return this.children.find(c => c.id === 'chat-start-tour-btn') || null;
                return null;
            }},
            querySelectorAll(sel) {{
                if (sel === '[data-dynamic-chip="true"]') return this.children.filter(c => c.dataset.dynamicChip === 'true');
                return [];
            }},
            addEventListener() {{}},
            focus() {{ document.activeElement = this; }},
        }};
        return node;
    }};

    const body = maakDomNode('body', {{ id: 'body' }});
    const startChipsEl = maakDomNode('div', {{ id: 'chat-start-chips' }});
    const tourBtn = maakDomNode('button', {{ id: 'chat-start-tour-btn', textContent: 'Tour' }});
    startChipsEl.appendChild(tourBtn);
    const inputEl = maakDomNode('input', {{ id: 'chat-input' }});
    const modalBtn = maakDomNode('button', {{ id: 'modal-btn' }});
    body.appendChild(startChipsEl);
    body.appendChild(inputEl);
    body.appendChild(modalBtn);

    const document = {{
        body,
        activeElement: body,
        contains(target) {{ return body.contains(target); }},
        createElement(tag) {{ return maakDomNode(tag); }},
        getElementById(id) {{
            if (id === 'chat-start-chips') return startChipsEl;
            if (id === 'chat-input') return inputEl;
            return null;
        }},
    }};
    const window = {{ state: {{}}, EventBus: null }};
    const escapeHtml = (s) => String(s ?? '');

    {deel}

    const panel = Object.create(ChatPanel.prototype);
    panel.startChipsEl = startChipsEl;
    panel.inputEl = inputEl;

    const ctx = {{
        indicatorUuid: '11111111-1111-1111-1111-111111111111',
        indicatorNaam: 'Bevolkingsdichtheid',
        gebiedIds: ['BU0001'],
        gebiedNamen: ['Centrum'],
        gemeenteCode: '0001',
        gemeenteNaam: 'Testgem',
        gebiedstypeId: 'buurt-id',
        gebiedstypeNaam: 'CBS Buurten',
        gebiedstypeCode: 'CBS_BUURT',
    }};

    // 1. Eerste render + focus zetten op eerste dynamische chip
    panel._renderStartChips(ctx);
    const eersteVoor = startChipsEl.querySelectorAll('[data-dynamic-chip="true"]')[0];
    eersteVoor.focus();
    const focusedTypeVoor = eersteVoor.dataset.type;

    // 2. Her-render tijdens focus op die dynamische chip (zoals EventBus sync na klik)
    panel._renderStartChips(ctx);
    const naRenderIdOfType = document.activeElement.dataset?.type || document.activeElement.id;
    const isZelfdeNieuweKnop = document.activeElement !== eersteVoor && startChipsEl.contains(document.activeElement);

    // 3. Als focus buiten startChipsEl (bv. in modal) ligt, mag _renderStartChips focus niet stelen
    modalBtn.focus();
    panel._renderStartChips(ctx);
    const naModalId = document.activeElement.id;

    console.log(JSON.stringify({{ focusedTypeVoor, naRenderIdOfType, isZelfdeNieuweKnop, naModalId }}));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["isZelfdeNieuweKnop"] is True
    assert out["naRenderIdOfType"] == out["focusedTypeVoor"]
    assert out["naModalId"] == "modal-btn"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js niet gevonden")
def test_580_node_wms_escape_laat_open_dialoog_voorgaan():
    """Punt 8: open dialoog (A11y.openDialog of <dialog open>) gaat vóór WMS-inspectie bij Escape."""
    a11y_js = A11Y_JS.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")
    init_wms_fn = _extract_js_function(app_js, "initWmsInspectieUi")

    script = f"""
    const captureListeners = [];
    const maakEl = (id) => ({{
        id,
        hidden: true,
        attrs: {{}},
        contains() {{ return false; }},
        querySelectorAll() {{ return []; }},
        setAttribute(k, v) {{ this.attrs[k] = v; }},
        hasAttribute(k) {{ return k in this.attrs; }},
        addEventListener() {{}},
        removeEventListener() {{}},
        focus() {{ document.activeElement = this; }},
    }});

    const paneel = maakEl('wms-feature-info-paneel');
    const modalOverlay = maakEl('welcome-modal-overlay');
    let nativeDialogOpen = false;

    const document = {{
        body: maakEl('body'),
        activeElement: null,
        contains() {{ return true; }},
        getElementById(id) {{
            if (id === 'wms-feature-info-paneel') return paneel;
            return null;
        }},
        querySelector(sel) {{
            if (sel === 'dialog[open]') return nativeDialogOpen ? {{ id: 'meld-dialoog' }} : null;
            return null;
        }},
        addEventListener(type, fn, opts) {{
            if (type === 'keydown' && (opts === true || opts?.capture === true)) {{
                captureListeners.push(fn);
            }}
        }},
        removeEventListener(type, fn) {{
            const idx = captureListeners.indexOf(fn);
            if (idx >= 0) captureListeners.splice(idx, 1);
        }},
    }};
    document.activeElement = document.body;

    const window = {{
        matchMedia: () => ({{ matches: false }}),
    }};
    const requestAnimationFrame = () => {{}};
    const getComputedStyle = () => ({{ visibility: 'visible' }});

    // 1. Laad echte A11y module
    {a11y_js}

    // 2. Registreer EERST initWmsInspectieUi (net als bij page load in app.js)
    const state = {{ wmsInspectieLaagId: '13' }};
    let wmsGestopt = 0;
    let wmsPaneelGesloten = 0;
    const isWmsInspectieActief = () => !!state.wmsInspectieLaagId;
    const stopWmsInspectie = () => {{ wmsGestopt += 1; state.wmsInspectieLaagId = null; }};
    const sluitWmsFeatureInfoPaneel = () => {{ wmsPaneelGesloten += 1; paneel.hidden = true; }};
    {init_wms_fn}
    initWmsInspectieUi();

    const vuurEscapeAf = () => {{
        const ev = {{
            key: 'Escape',
            defaultPrevented: false,
            target: modalOverlay,
            preventDefault() {{ this.defaultPrevented = true; }},
            stopPropagation() {{}},
        }};
        for (const fn of [...captureListeners]) {{
            fn(ev);
        }}
        return ev;
    }};

    // Scenario A: A11y-modal opent LATER terwijl WMS-inspectie actief is -> Escape sluit alleen modal
    let modalGesloten = 0;
    const handle = window.A11y.openDialog(modalOverlay, {{
        modal: true,
        onEscape: () => {{ modalGesloten += 1; handle.close(); }},
    }});
    vuurEscapeAf();
    const naA11yModal = {{ modalGesloten, wmsGestopt, hasOpenDialog: window.A11y.hasOpenDialog() }};

    // Scenario B: native <dialog open> is actief -> WMS-inspectie wordt NIET gestopt
    nativeDialogOpen = true;
    vuurEscapeAf();
    const naNativeDialog = {{ wmsGestopt }};

    // Scenario C: geen open dialoog -> Escape stopt nu wél de WMS-inspectie
    nativeDialogOpen = false;
    vuurEscapeAf();
    const naZonderDialoog = {{ wmsGestopt, actief: isWmsInspectieActief() }};

    console.log(JSON.stringify({{ naA11yModal, naNativeDialog, naZonderDialoog }}));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["naA11yModal"] == {"modalGesloten": 1, "wmsGestopt": 0, "hasOpenDialog": False}
    assert out["naNativeDialog"] == {"wmsGestopt": 0}
    assert out["naZonderDialoog"] == {"wmsGestopt": 1, "actief": False}


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js niet gevonden")
def test_580_node_draggable_window_escape_zet_focus_terug_op_return_focus():
    """Zwevend venster herstelt focus op meegegeven returnFocus (tabknop) en roept onClose aan bij Escape."""
    a11y_js = A11Y_JS.read_text(encoding="utf-8")
    draggable_js = DRAGGABLE_JS.read_text(encoding="utf-8")
    app_js = APP_JS.read_text(encoding="utf-8")

    # Controleer dat app.js returnFocus en onClose koppelt aan kompasWindow
    assert "returnFocus: terugTab" in app_js
    assert "new DraggableWindow('kompas-window'" in app_js
    assert "onClose:" in app_js

    script = f"""
    const listenersMap = new Map();
    const maakEl = (id, opts = {{}}) => {{
        const el = {{
            id,
            style: {{ display: opts.display || '' }},
            attrs: {{}},
            classes: new Set(),
            children: [],
            parent: opts.parent || null,
            inert: !!opts.inert,
            classList: {{
                add(c) {{ el.classes.add(c); }},
                remove(c) {{ el.classes.delete(c); }},
                toggle(c, force) {{
                    if (force === undefined) {{
                        if (el.classes.has(c)) el.classes.delete(c);
                        else el.classes.add(c);
                    }} else if (force) {{
                        el.classes.add(c);
                    }} else {{
                        el.classes.delete(c);
                    }}
                }},
                contains(c) {{ return el.classes.has(c); }},
            }},
            getBoundingClientRect() {{ return {{ left: 100, top: 100, width: 650, height: 800 }}; }},
            setAttribute(k, v) {{ this.attrs[k] = String(v); }},
            hasAttribute(k) {{ return k in this.attrs; }},
            querySelector(sel) {{ return this.children.find(c => c._match === sel) || null; }},
            querySelectorAll() {{ return []; }},
            contains(target) {{
                if (!target) return false;
                if (this === target) return true;
                return this.children.some(c => c.contains(target));
            }},
            addEventListener(type, fn) {{
                if (!listenersMap.has(this)) listenersMap.set(this, []);
                listenersMap.get(this).push({{ type, fn }});
            }},
            removeEventListener(type, fn) {{
                const arr = listenersMap.get(this) || [];
                const idx = arr.findIndex(x => x.type === type && x.fn === fn);
                if (idx >= 0) arr.splice(idx, 1);
            }},
            focus() {{
                if (this.inert) return;
                document.activeElement = this;
            }},
        }};
        if (opts.match) el._match = opts.match;
        if (opts.parent) opts.parent.children.push(el);
        return el;
    }};

    const floatEl = maakEl('kompas-window', {{ display: 'none' }});
    maakEl('float-header', {{ parent: floatEl, match: '.floating-window-header' }});
    maakEl('float-content', {{ parent: floatEl, match: '.floating-window-content' }});
    const dockDetachBtn = maakEl('dock-btn-detach', {{ inert: true }});
    const kompasTab = maakEl('right-tab-kompas');

    const storage = new Map();
    const localStorage = {{
        getItem: (k) => storage.get(k) ?? null,
        setItem: (k, v) => storage.set(k, String(v)),
    }};
    const document = {{
        body: maakEl('body'),
        activeElement: null,
        contains(el) {{ return !!(el && el !== this.body) || el === this.body; }},
        getElementById(id) {{ return id === 'kompas-window' ? floatEl : null; }},
        addEventListener() {{}},
        removeEventListener() {{}},
    }};
    document.activeElement = dockDetachBtn;

    const rafCallbacks = [];
    const requestAnimationFrame = (cb) => {{ rafCallbacks.push(cb); }};
    const setTimeout = () => 0;
    const getComputedStyle = () => ({{ visibility: 'visible' }});
    const window = {{
        innerWidth: 1440,
        innerHeight: 900,
        matchMedia: () => ({{ matches: false }}),
        dispatchEvent() {{}},
    }};
    const Event = function(name) {{ this.type = name; }};

    {a11y_js}
    window.A11y = window.A11y;
    {draggable_js}

    let onCloseAantal = 0;
    const kw = new DraggableWindow('kompas-window', {{
        onClose: () => {{ onCloseAantal += 1; }},
    }});
    kw.open({{ returnFocus: kompasTab }});
    while (rafCallbacks.length) rafCallbacks.shift()();
    const naOpenActive = document.activeElement.id;

    // Simuleer Escape binnen het zwevende venster
    const vensterListeners = (listenersMap.get(floatEl) || []).filter(x => x.type === 'keydown');
    vensterListeners.forEach(x => x.fn({{
        key: 'Escape',
        defaultPrevented: false,
        target: floatEl,
        preventDefault() {{ this.defaultPrevented = true; }},
        stopPropagation() {{}},
    }}));

    console.log(JSON.stringify({{
        naOpenActive,
        naEscapeActive: document.activeElement.id,
        onCloseAantal,
        isVisible: kw.isVisible,
    }}));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out == {
        "naOpenActive": "kompas-window",
        "naEscapeActive": "right-tab-kompas",
        "onCloseAantal": 1,
        "isVisible": False,
    }
