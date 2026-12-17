"""
Toegankelijkheid (WCAG 2.1, #67): focusbeheer in dialogen en "minder beweging".

- Rapportkeuze-modal (representatieve modale dialoog): role="dialog" met naam,
  focus gaat erin en blijft erin (Tab/Shift+Tab), Escape sluit, focus terug naar
  de knop die de dialoog opende.
- Kompas-venster (niet-modaal): focus gaat erin, Escape sluit, focus terug.
- prefers-reduced-motion: reduce → de deck.gl-camera springt zonder overgang en
  het zonnediagram zoomt zonder D3-transitie. Een controletest zonder die
  instelling laat zien dat de overgang er normaal wel is.
- #580: focusvolgorde, gesloten docks, startchips, Escape bij laag-inspectie
  (zwevend venster en modale dialoog) en focus na de rondleiding.
"""

from e2e_helpers import (
    WORKUM,
    klik_kompas_segment,
    laad_buurtenkaart,
    open_kompas,
    open_paneel,
    selecteer_buurt_via_app,
    wacht_op_selectie,
)
from playwright.sync_api import expect

FOCUS_IN = "(sel) => { const d = document.querySelector(sel); return !!d && d.contains(document.activeElement); }"


def _focus_id(page):
    return page.evaluate("() => document.activeElement && document.activeElement.id")


def test_rapportdialoog_focus_vasthouden_escape_en_focus_terug(app_page):
    page = app_page
    laad_buurtenkaart(page)
    selecteer_buurt_via_app(page, WORKUM)
    wacht_op_selectie(page, [WORKUM])

    open_paneel(page, "Rapport & Export")
    knop = page.locator("#open-rapport-btn")
    expect(knop).to_be_enabled()
    knop.focus()
    page.keyboard.press("Enter")  # openen met het toetsenbord

    dialoog = page.locator("#rapport-type-modal [role='dialog']")
    expect(dialoog).to_be_visible()
    expect(dialoog).to_have_attribute("aria-modal", "true")
    expect(dialoog).to_have_accessible_name("Kies Rapport Type")
    sel = "#rapport-type-modal [role='dialog']"
    page.wait_for_function(FOCUS_IN, arg=sel)

    # Tab blijft binnen de dialoog, ook voorbij de laatste knop
    knoppen = dialoog.locator("button")
    aantal = knoppen.count()
    assert aantal >= 3
    for _ in range(aantal + 2):
        page.keyboard.press("Tab")
        assert page.evaluate(FOCUS_IN, sel), "focus verliet de modale dialoog bij Tab"

    # Shift+Tab vanaf de eerste knop gaat naar de laatste (Annuleren)
    knoppen.first.focus()
    page.keyboard.press("Shift+Tab")
    assert page.evaluate(FOCUS_IN, sel)
    expect(knoppen.last).to_be_focused()

    # Escape sluit en zet de focus terug op de knop
    page.keyboard.press("Escape")
    expect(page.locator("#rapport-type-modal")).to_have_count(0)
    expect(knop).to_be_focused()


def test_kompasvenster_escape_en_focus_terug(app_page):
    page = app_page
    open_paneel(page, "D-Omni Kompas")
    knop = page.locator("#dock-btn-detach")
    knop.focus()
    page.keyboard.press("Enter")

    venster = page.locator("#kompas-window")
    expect(venster).to_be_visible()
    expect(venster).to_have_attribute("role", "dialog")
    expect(venster).to_have_accessible_name("D-Omni Kompas")
    page.wait_for_function(FOCUS_IN, arg="#kompas-window")

    page.keyboard.press("Escape")
    expect(venster).to_be_hidden()
    # #580: #dock-btn-detach zit in het gesloten (inert) rechter dock; focus en aria-expanded
    # keren daarom terug naar de zichtbare tabknop in #right-tab-bar.
    kompas_tab = page.locator('#right-tab-bar .tab-button[data-panel="kompas"]')
    expect(kompas_tab).to_be_focused()
    expect(kompas_tab).to_have_attribute("aria-expanded", "false")


# ── prefers-reduced-motion ───────────────────────────────────────────────────

# Registreert de camera-overgangen die de app via setProps({viewState}) aanvraagt.
# (props.viewState achteraf lezen werkt niet: deck.gl overschrijft die na de overgang.)
_REGISTREER_CAMERA = """() => {
  const d = window.state.deckgl;
  window.__camera = [];
  if (d.__cameraGeregistreerd) return;
  const orig = d.setProps.bind(d);
  d.setProps = (p) => {
    if (p && p.viewState && 'transitionDuration' in p.viewState) {
      window.__camera.push({ duur: p.viewState.transitionDuration || 0,
                             interpolator: !!p.viewState.transitionInterpolator });
    }
    return orig(p);
  };
  d.__cameraGeregistreerd = true;
}"""


def _camera(page):
    return page.evaluate("() => window.__camera")


def test_camera_met_overgang_zonder_reduced_motion(app_page):
    """Controle: zonder de instelling vliegt de camera (FlyToInterpolator, duur > 0)."""
    page = app_page
    assert page.evaluate("() => window.A11y.prefersReducedMotion()") is False
    page.evaluate(_REGISTREER_CAMERA)
    laad_buurtenkaart(page)
    camera = _camera(page)
    assert any(c["duur"] > 0 and c["interpolator"] for c in camera), camera


def test_reduced_motion_camera_springt_en_kompas_zonder_transitie(app_page_reduced_motion):
    page = app_page_reduced_motion
    assert page.evaluate("() => window.A11y.prefersReducedMotion()") is True

    # fitBounds na het laden van de kaart
    page.evaluate(_REGISTREER_CAMERA)
    laad_buurtenkaart(page)
    camera = _camera(page)
    assert camera and all(c["duur"] == 0 and not c["interpolator"] for c in camera), camera

    # flyToGebied na het kiezen van een buurt
    page.evaluate(_REGISTREER_CAMERA)
    selecteer_buurt_via_app(page, WORKUM)
    wacht_op_selectie(page, [WORKUM])
    page.wait_for_function("() => window.__camera.length > 0")
    camera = _camera(page)
    assert all(c["duur"] == 0 and not c["interpolator"] for c in camera), camera

    # Kompas: inzoomen op een thema zonder D3-transitie
    open_kompas(page, "Workum")
    thema = page.evaluate("() => window.kompasViz.root.children.find(c => c.children && c.children.length).data.name")
    klik_kompas_segment(page, thema)
    expect(page.locator("#kompas-breadcrumb")).to_contain_text(thema)
    # Niet op de klok toetsen: in CI rendert de kaart in software (SwiftShader) en kan één
    # animatieframe honderden ms duren. Toets daarom de ingestelde duur: elke zichtbare boog
    # staat al op de eindstand, of heeft een lopende d3-transitie met duur 0 (normaal 750 ms).
    status = page.evaluate(
        """() => [...document.querySelectorAll('#kompas-container path.kompas-arc-path')]
              .filter(p => p.__data__ && p.__data__.target && window.kompasViz.arcVisible(p.__data__.target))
              .map(p => {
                  const d = p.__data__;
                  const klaar = ['x0', 'x1', 'y0', 'y1'].every(k => Math.abs(d.current[k] - d.target[k]) < 1e-9);
                  const duren = Object.values(p.__transition || {}).map(t => t.duration);
                  return {naam: d.data.name, klaar, duren};
              })"""
    )
    assert status, "geen zichtbare bogen met een doelstand na de klik"
    afwijkend = [s for s in status if not s["klaar"] and (not s["duren"] or any(d > 0 for d in s["duren"]))]
    assert not afwijkend, f"zonnediagram animeert ondanks reduced motion (thema {thema!r}): {afwijkend[:3]}"


# ── #580: focusbeheer, toetsenbord en Escape (aanvulling op de NVDA-controle) ──
#
# Wat een schermlezer voorleest, hangt af van waar de focus staat. Deze tests leggen
# het focus- en Escape-gedrag vast; de aankondigingen zelf zijn met NVDA nagelopen.
# Laag-inspectie zetten we aan via de state (zonder externe WMS-bron): voor de
# Escape-afhandeling telt alleen die toestand.


def _maak_zwevend(page):
    open_paneel(page, "D-Omni Kompas")
    page.locator("#dock-btn-detach").click()
    expect(page.locator("#kompas-window")).to_be_visible()


def _inspectie_aan(page):
    page.evaluate("() => { window.state.wmsInspectieLaagId = 999999; }")


def test_580_tab_na_rechter_tabbalk_gaat_het_dock_in(app_page):
    """Focusvolgorde rechts: na de laatste tabknop gaat Tab het geopende dock in."""
    page = app_page
    open_paneel(page, "D-Omni Kompas")
    page.locator("#right-tab-bar .tab-button").last.focus()
    page.keyboard.press("Tab")
    assert page.evaluate(FOCUS_IN, "#rechter-dock")


def test_580_gesloten_docks_niet_bereikbaar_en_focus_terug_op_tabknop(app_page):
    page = app_page
    open_paneel(page, "D-Omni Kompas")
    page.locator("#rechter-dock button:visible").first.focus()
    page.evaluate("() => window.closeRechterDock()")
    expect(page.locator('#right-tab-bar .tab-button[data-panel="kompas"]')).to_be_focused()

    open_paneel(page, "Legenda & Kaartlagen")
    page.locator(".panel-container button:visible").first.focus()
    page.evaluate("() => window.closeLinkerDock()")
    expect(page.locator('#left-tab-bar .tab-button[data-panel="legenda"]')).to_be_focused()

    page.locator("body").focus()
    for _ in range(60):
        page.keyboard.press("Tab")
        assert not page.evaluate(FOCUS_IN, "#rechter-dock"), "focus in gesloten rechter dock"
        assert not page.evaluate(FOCUS_IN, ".panel-container"), "focus in gesloten linker dock"


def test_580_tabpaneel_assistent_heeft_naam(app_page):
    page = app_page
    open_paneel(page, "D-Omni Assistent")
    paneel = page.locator("#dock-panel-chat")
    expect(paneel).to_have_attribute("role", "tabpanel")
    expect(paneel).to_have_accessible_name("D-Omni Assistent")


def test_580_startchips_niet_herbouwd_bij_gelijke_context(app_page):
    """Gelijke context: dezelfde knop houdt de focus. Andere selectie: focus blijft in de chiplijst."""
    page = app_page
    laad_buurtenkaart(page)
    open_paneel(page, "D-Omni Assistent")
    chip = page.locator('#chat-start-chips [data-dynamic-chip="true"]').first
    expect(chip).to_be_visible()
    chip.focus()
    page.evaluate("() => { window.__chip = document.activeElement; }")

    page.evaluate("() => { for (let i = 0; i < 3; i++) window.chatPanel.refreshContext(); }")
    assert page.evaluate("() => document.activeElement === window.__chip && window.__chip.isConnected")

    page.evaluate(
        """(id) => { window.state.selectedGebiedIds = new Set([id]); window.state.selectedGebiedId = id;
                     window.chatPanel.refreshContext(); }""",
        WORKUM,
    )
    assert page.evaluate(FOCUS_IN, "#chat-start-chips")


def test_580_geactiveerde_chip_blijft_bedienbaar(app_page):
    page = app_page
    staat = page.evaluate(
        """() => {
            const knop = window.chatPanel._maakChipKnop({ type: 'OPEN_KOMPAS', label: 'Test' }, {});
            knop.classList.add('actie-activated');
            document.getElementById('chat-start-chips').appendChild(knop);
            const uit = { disabled: knop.disabled, pointerEvents: getComputedStyle(knop).pointerEvents };
            knop.remove();
            return uit;
        }"""
    )
    assert staat == {"disabled": False, "pointerEvents": "auto"}


def test_580_escape_bij_inspectie_en_zwevend_venster(app_page):
    """Niet-modaal venster blokkeert Escape niet; de indicator blijft staan (review #607, punt 1)."""
    page = app_page
    laad_buurtenkaart(page)
    indicator = page.evaluate("() => window.state.currentIndicator")
    assert indicator, "voorwaarde: actieve indicator"
    _maak_zwevend(page)
    venster = page.locator("#kompas-window")

    # Focus op de kaart: Escape stopt de inspectie, venster blijft open
    # Klik vóór inspectie-aan, anders opent DeckGL.onClick #wms-feature-info-paneel en sluit Escape eerst dat paneel
    page.locator("#map").click(position={"x": 400, "y": 400})
    assert not page.evaluate(FOCUS_IN, "#kompas-window")
    _inspectie_aan(page)
    page.keyboard.press("Escape")
    assert page.evaluate("() => window.isWmsInspectieActief()") is False
    expect(venster).to_be_visible()

    # Focus in het venster: 1e Escape stopt de inspectie, 2e sluit het venster
    _inspectie_aan(page)
    page.locator("#kompas-window .btn-close").focus()
    page.keyboard.press("Escape")
    assert page.evaluate("() => window.isWmsInspectieActief()") is False
    expect(venster).to_be_visible()
    page.keyboard.press("Escape")
    expect(venster).to_be_hidden()

    assert page.evaluate("() => window.state.currentIndicator") == indicator


def test_580_escape_bij_modale_dialoog_tijdens_inspectie(app_page):
    page = app_page
    laad_buurtenkaart(page)
    selecteer_buurt_via_app(page, WORKUM)
    wacht_op_selectie(page, [WORKUM])
    _inspectie_aan(page)
    open_paneel(page, "Rapport & Export")
    knop = page.locator("#open-rapport-btn")
    knop.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#rapport-type-modal [role='dialog']")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#rapport-type-modal")).to_have_count(0)
    assert page.evaluate("() => window.isWmsInspectieActief()") is True
    expect(knop).to_be_focused()


def test_580_rondleiding_vanuit_welkomstscherm_focus_op_info_tab(app_page_fresh):
    page = app_page_fresh
    page.locator("#welcome-btn-tour").click()
    page.wait_for_function("() => window.tourActief === true")
    page.keyboard.press("Escape")
    page.wait_for_function("() => window.tourActief === false")
    expect(page.locator('#right-tab-bar .tab-button[data-panel="info"]')).to_be_focused()


def test_580_rondleiding_bij_gesloten_zwevend_venster_focus_op_info_tab(app_page):
    """Tourknop in een gesloten zwevend venster is niet focusbaar (review #607, punt 3)."""
    page = app_page
    _maak_zwevend(page)
    page.evaluate("() => window.openRechterDock('info', false, false)")
    page.locator("#kompas-window .btn-close").focus()
    page.keyboard.press("Escape")
    expect(page.locator("#kompas-window")).to_be_hidden()
    # Zelfde codepad als 'Start rondleiding' in het welkomstscherm
    page.evaluate("() => document.getElementById('welcome-btn-tour').click()")
    page.wait_for_function("() => window.tourActief === true")
    page.keyboard.press("Escape")
    page.wait_for_function("() => window.tourActief === false")
    expect(page.locator('#right-tab-bar .tab-button[data-panel="info"]')).to_be_focused()
