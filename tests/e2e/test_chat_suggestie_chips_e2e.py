"""
E2E (#577): klikpad van AI-suggestie- en vervolgchips tot kaart en rapportmodal.

Toetst in de browser tegen een draaiende stack:
1. Startchip '5 laagste buurten' met actieve indicator & gemeente geeft max. 5 gebied_ids (geen hele gemeente);
2. Klik op 'Kies rapport' (MAAK_RAPPORT) met afwijkende kaartselectie opent de rapportmodal maar laat de
   kaartselectie (incl. geselecteerde groepen/buurten) volledig ongemoeid, en de knop blijft na annuleren klikbaar;
3. Vervolgchip 'Toon op kaart' draagt gebiedstypeId en gemeenteCode mee en schakelt na een wissel terug;
4. Klik op een gevonden indicator in een chatantwoord werkt de kaart bij zonder gedwongen tabwissel naar Kompas.
"""

import os
import re

import pytest

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

from e2e_helpers import (  # noqa: E402
    BOLSWARD_ZUIDOOST,
    WORKUM,
    geschaald,
    klik,
    laad_buurtenkaart,
    open_paneel,
    selecteer_buurt_via_app,
    selectie,
    traag_ms,
    wacht_op_selectie,
)

pytestmark = pytest.mark.e2e


def _open_assistent(page):
    knop = page.locator("#chat-toggle-btn")
    if "active" not in (knop.get_attribute("class") or ""):
        klik(page, knop)
    expect(page.locator("#dock-panel-chat")).to_be_visible()


def test_577_ai_chips_rapport_context_en_top5(app_page):
    page = app_page
    laad_buurtenkaart(page)

    # Kies eerste actieve indicator uit de dropdown zodat de startchips voor indicator verschijnen
    ind_uuid = page.evaluate(
        """() => {
            const sel = document.getElementById('indicator-select');
            const opt = sel && Array.from(sel.options).find(o => o.value && !o.disabled);
            if (!opt) return null;
            sel.value = opt.value;
            sel.dispatchEvent(new Event('change'));
            return opt.value;
        }"""
    )
    assert ind_uuid, "Geen actieve indicator met data gevonden"
    page.wait_for_function(
        "(u) => window.state.currentIndicator === u && window.state.currentData?.features?.length > 0",
        arg=ind_uuid,
        timeout=geschaald(30_000),
    )

    _open_assistent(page)

    # 1. Startchip '5 laagste ...' bij actief gemeentefilter mag max. 5 gebieden selecteren (B5)
    top5_chip = page.locator("#chat-start-chips .chat-suggestie-chip", has_text=re.compile(r"5 laagste")).first
    expect(top5_chip).to_be_visible()
    with page.expect_response(
        lambda r: r.url.endswith("/api/chat") and r.request.method == "POST",
        timeout=int(os.environ.get("E2E_LLM_TIMEOUT", "120")) * 1000,
    ) as resp:
        klik(page, top5_chip)
    data = resp.value.json()
    assert data["intent"] == "DATAVRAAG", data
    ka_ids = data["kaart_actie"]["gebied_ids"]
    assert 1 <= len(ka_ids) <= 5, f"Verwacht 1..5 gebied_ids bij top-5 chip, kreeg {len(ka_ids)}: {ka_ids}"
    wacht_op_selectie(page, ka_ids)
    page.wait_for_function("() => window.state?.currentData?.features?.length > 0", timeout=traag_ms())

    bericht = page.locator(".chat-message-assistant").last
    toon_knop = bericht.locator('.chat-actie-btn[data-type="TOON_OP_KAART"]').first
    rapport_knop = bericht.locator('.chat-actie-btn[data-type="MAAK_RAPPORT"]').first
    expect(toon_knop).to_be_visible()
    expect(rapport_knop).to_be_visible()
    assert toon_knop.get_attribute("data-gebiedstype-id")
    assert rapport_knop.get_attribute("data-gebiedstype-id")

    # 2. Selecteer handmatig een andere buurt dan ka_ids, klik MAAK_RAPPORT -> modal opent, kaart blijft intact (K1 + B8)
    doel_buurt = WORKUM if WORKUM not in ka_ids else BOLSWARD_ZUIDOOST
    selecteer_buurt_via_app(page, doel_buurt)
    wacht_op_selectie(page, [doel_buurt])
    page.evaluate("() => { window.state.selectedDeelgebiedNaam = 'Testgroepering'; }")

    _open_assistent(page)
    klik(page, rapport_knop)
    modal = page.locator("#rapport-type-modal")
    expect(modal).to_be_visible()
    expect(modal.locator(".rapport-dialoog-noot")).to_contain_text("kaartselectie blijft ongewijzigd")
    assert selectie(page) == [doel_buurt]
    assert page.evaluate("() => window.state.selectedDeelgebiedNaam") == "Testgroepering"

    # Annuleer modal en verifieer dat selectie én herklikbaarheid behouden blijven (B8)
    klik(page, modal.locator("#rapport-modal-sluiten, #rapport-modal-sluiten-multi").first)
    expect(modal).to_be_hidden()
    assert selectie(page) == [doel_buurt]
    klik(page, rapport_knop)
    expect(page.locator("#rapport-type-modal")).to_be_visible()
    klik(page, page.locator("#rapport-modal-sluiten, #rapport-modal-sluiten-multi").first)

    # 3. Vervolgchip / actie draagt gebiedstypeId mee na wissel naar wijken (K2)
    wijk_type_id = page.evaluate(
        """() => {
            const sel = document.getElementById('gebiedstype-select');
            const opt = sel && Array.from(sel.options).find(o => /wijk/i.test(o.textContent) && o.value !== sel.value);
            return opt ? opt.value : null;
        }"""
    )
    assert wijk_type_id, "Geen wijk-gebiedstype gevonden in #gebiedstype-select (verwacht CBS wijken uit V026)"
    open_paneel(page, "Kaartconfiguratie")
    page.locator("#gebiedstype-select").select_option(value=wijk_type_id)
    page.wait_for_function("(id) => window.state.currentGebiedstype === id", arg=wijk_type_id)
    klik(page, toon_knop)
    wacht_op_selectie(page, ka_ids)
    assert page.evaluate("() => window.state.currentGebiedstype") == data["kaart_actie"]["gebiedstype_id"]

    # 4. Klik op gevonden indicator in een chatantwoord blijft in de Assistent (B7)
    ind_item = bericht.locator(".chat-indicator-item").first
    expect(ind_item).to_be_visible()
    klik(page, ind_item)
    expect(page.locator("#dock-panel-chat")).to_be_visible()
    expect(page.locator("#dock-panel-kompas")).to_be_hidden()

    assert page.console_fouten == [], "\n".join(page.console_fouten)
