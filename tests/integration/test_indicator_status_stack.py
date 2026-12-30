"""
Integratietest indicator actief/inactief beheer (#526) tegen een draaiende stack.

Controleert dat een gedeactiveerde indicator overal buiten beheer verdwijnt:
- /api/data/rpc/get_indicatoren_stats
- /api/data/indicatoren (PostgREST view api.indicatoren)
- /api/gebiedsmonitor/indicatorpaneel en .csv
- /api/visualisatie/config/{uuid}
- /api/gebiedsmonitor/kaart_data/{gebiedstype_id} (show_all=false en show_all=true)
- /api/kompas/gebied/{gebied_id}
- /api/ai/kompas/search
en daarna in `finally` weer geactiveerd wordt en overal terugkeert.
Toetst daarnaast dat heractiveren van een vervangen indicator (vervangen_door_id != null) HTTP 409 geeft.
"""

import os

import pytest
import requests

pytestmark = pytest.mark.integration

BASE_URL = os.environ.get("OMNITWIN_BASE_URL", "http://localhost").rstrip("/")
TIMEOUT = 30
VOORKEUR_INDICATOR = "Stedelijk hitte-eiland effect"
DICHT = os.environ.get("VIEWER_TOEGANG", "open").strip().lower() not in ("", "open")

try:
    _r = requests.get(f"{BASE_URL}/api/admin/auth/config", timeout=TIMEOUT)
    if _r.status_code != 200:
        pytest.skip(f"stack geeft {_r.status_code}", allow_module_level=True)
except requests.RequestException as e:  # pragma: no cover - geen stack
    pytest.skip(f"stack niet bereikbaar: {e}", allow_module_level=True)


def _bevat_uuid(obj, doel_uuid: str) -> bool:
    if isinstance(obj, dict):
        return any(v == doel_uuid or _bevat_uuid(v, doel_uuid) for v in obj.values())
    if isinstance(obj, list):
        return any(_bevat_uuid(item, doel_uuid) for item in obj)
    return obj == doel_uuid


@pytest.fixture(scope="module")
def beheer():
    key = os.environ.get("ADMIN_API_KEY", "")
    if len(key) < 32:
        pytest.skip("geen geldige ADMIN_API_KEY in de testomgeving")
    s = requests.Session()
    s.headers["X-Admin-Key"] = key
    r = s.get(f"{BASE_URL}/api/admin/indicatoren", params={"limit": 1}, timeout=TIMEOUT)
    if r.status_code in (401, 403):
        pytest.skip("ADMIN_API_KEY wordt niet geaccepteerd door de stack")
    assert r.status_code == 200, r.text[:300]
    return s


@pytest.fixture(scope="module")
def anoniem():
    if DICHT:
        pytest.skip("VIEWER_TOEGANG=inloggen: publieke endpoints vragen dan een login")
    return requests.Session()


def _kies_testindicator(beheer):
    r = beheer.get(
        f"{BASE_URL}/api/admin/indicatoren",
        params={"met_data": "true", "is_actief": "true", "limit": 100},
        timeout=TIMEOUT,
    )
    assert r.status_code == 200, r.text[:300]
    lijst = r.json().get("indicatoren", [])
    if not lijst:
        pytest.skip("geen actieve indicatoren met data geladen")
    voorkeur = next((i for i in lijst if i["naam"] == VOORKEUR_INDICATOR), None)
    if voorkeur:
        return voorkeur
    met_profiel = next((i for i in lijst if i.get("actieve_kompas_profielen")), None)
    return met_profiel or lijst[0]


def _kies_gebied_en_type(anoniem):
    r = anoniem.get(
        f"{BASE_URL}/api/data/gebieden",
        params={"select": "id,gebiedstype_id", "limit": 1},
        timeout=TIMEOUT,
    )
    assert r.status_code == 200 and r.json(), r.text[:300]
    rij = r.json()[0]
    return rij["id"], rij["gebiedstype_id"]


def test_deactiveren_verbergt_indicator_overal_buiten_beheer(beheer, anoniem):
    indicator = _kies_testindicator(beheer)
    ind_uuid = indicator["uuid"]
    ind_naam = indicator["naam"]
    gebied_id, gebiedstype_id = _kies_gebied_en_type(anoniem)

    # Vooraf zichtbaar en actieve_kompas_profielen aanwezig in admin detail
    detail_r = beheer.get(f"{BASE_URL}/api/admin/indicatoren/{ind_uuid}", timeout=TIMEOUT)
    assert detail_r.status_code == 200, detail_r.text[:300]
    assert isinstance(detail_r.json().get("actieve_kompas_profielen"), list)

    stats_voor = anoniem.get(f"{BASE_URL}/api/data/rpc/get_indicatoren_stats", timeout=TIMEOUT)
    assert stats_voor.status_code == 200
    assert any(r["uuid"] == ind_uuid for r in stats_voor.json())

    view_voor = anoniem.get(
        f"{BASE_URL}/api/data/indicatoren", params={"select": "uuid", "uuid": f"eq.{ind_uuid}"}, timeout=TIMEOUT
    )
    assert view_voor.status_code == 200 and len(view_voor.json()) == 1

    paneel_voor = anoniem.get(
        f"{BASE_URL}/api/gebiedsmonitor/indicatorpaneel",
        params={"indicator_uuid": ind_uuid, "gebied_ids": gebied_id},
        timeout=TIMEOUT,
    )
    assert paneel_voor.status_code == 200, paneel_voor.text[:300]

    viz_voor = anoniem.get(f"{BASE_URL}/api/visualisatie/config/{ind_uuid}", timeout=TIMEOUT)
    assert viz_voor.status_code == 200, viz_voor.text[:300]

    try:
        zet_uit = beheer.put(
            f"{BASE_URL}/api/admin/indicatoren/{ind_uuid}",
            json={"is_actief": False},
            timeout=TIMEOUT,
        )
        assert zet_uit.status_code == 200 and zet_uit.json()["is_actief"] is False, zet_uit.text[:300]

        # 1. PostgREST RPC + view api.indicatoren
        stats_na = anoniem.get(f"{BASE_URL}/api/data/rpc/get_indicatoren_stats", timeout=TIMEOUT)
        assert stats_na.status_code == 200
        assert not any(r["uuid"] == ind_uuid for r in stats_na.json())

        view_na = anoniem.get(
            f"{BASE_URL}/api/data/indicatoren", params={"select": "uuid", "uuid": f"eq.{ind_uuid}"}, timeout=TIMEOUT
        )
        assert view_na.status_code == 200 and view_na.json() == []

        # 2. Indicatorpaneel + CSV
        paneel_na = anoniem.get(
            f"{BASE_URL}/api/gebiedsmonitor/indicatorpaneel",
            params={"indicator_uuid": ind_uuid, "gebied_ids": gebied_id},
            timeout=TIMEOUT,
        )
        assert paneel_na.status_code == 400, paneel_na.text[:300]

        csv_na = anoniem.get(
            f"{BASE_URL}/api/gebiedsmonitor/indicatorpaneel.csv",
            params={"indicator_uuid": ind_uuid, "gebied_ids": gebied_id},
            timeout=TIMEOUT,
        )
        assert csv_na.status_code == 400, csv_na.text[:300]

        # 3. Visualisatie-config
        viz_na = anoniem.get(f"{BASE_URL}/api/visualisatie/config/{ind_uuid}", timeout=TIMEOUT)
        assert viz_na.status_code == 404, viz_na.text[:300]

        # 4. Kaartdata (show_all=false en show_all=true)
        kaart_uit = anoniem.get(
            f"{BASE_URL}/api/gebiedsmonitor/kaart_data/{gebiedstype_id}",
            params={"indicator_uuid": ind_uuid, "show_all": "false"},
            timeout=TIMEOUT,
        )
        assert kaart_uit.status_code == 200 and kaart_uit.json()["data"] == {}, kaart_uit.text[:300]

        kaart_alle = anoniem.get(
            f"{BASE_URL}/api/gebiedsmonitor/kaart_data/{gebiedstype_id}",
            params={"indicator_uuid": ind_uuid, "show_all": "true"},
            timeout=TIMEOUT,
        )
        assert kaart_alle.status_code == 200
        for item in kaart_alle.json()["data"].values():
            assert item.get("waarde") is None
            assert item.get("indicator_naam") is None

        # 5. Kompas-boom (standaard + alle actieve profielen voor gebied)
        configs_r = anoniem.get(f"{BASE_URL}/api/kompas/configuraties", timeout=TIMEOUT)
        assert configs_r.status_code == 200
        configs = configs_r.json().get("configuraties", [])
        assert configs, "geen actieve kompasconfiguraties gevonden"
        config_id = configs[0]["id"]
        kompas_na = anoniem.get(f"{BASE_URL}/api/kompas/{config_id}/gebied/{gebied_id}", timeout=TIMEOUT)
        assert kompas_na.status_code == 200, kompas_na.text[:300]
        assert not _bevat_uuid(kompas_na.json(), ind_uuid)

        tree_na = anoniem.get(f"{BASE_URL}/api/kompas/standaard/hierarchie/tree", timeout=TIMEOUT)
        assert tree_na.status_code == 200, tree_na.text[:300]
        assert not _bevat_uuid(tree_na.json(), ind_uuid)

        # 6. AI Kompas-zoeken
        zoek_na = anoniem.get(
            f"{BASE_URL}/api/ai/kompas/search",
            params={"q": ind_naam, "limit": 20},
            timeout=TIMEOUT,
        )
        assert zoek_na.status_code == 200
        assert not any(r.get("uuid") == ind_uuid for r in zoek_na.json())

        # 7. Nog wel zichtbaar in beheer onder Alleen inactief
        admin_na = beheer.get(
            f"{BASE_URL}/api/admin/indicatoren",
            params={"is_actief": "false", "search": ind_naam, "limit": 20},
            timeout=TIMEOUT,
        )
        assert admin_na.status_code == 200
        assert any(r["uuid"] == ind_uuid for r in admin_na.json()["indicatoren"])
    finally:
        herstel = beheer.put(
            f"{BASE_URL}/api/admin/indicatoren/{ind_uuid}",
            json={"is_actief": True},
            timeout=TIMEOUT,
        )
        assert herstel.status_code == 200 and herstel.json()["is_actief"] is True, herstel.text[:300]

    # Na herstel weer terug in alle publieke endpoints
    assert any(
        r["uuid"] == ind_uuid
        for r in anoniem.get(f"{BASE_URL}/api/data/rpc/get_indicatoren_stats", timeout=TIMEOUT).json()
    )
    assert (
        len(
            anoniem.get(
                f"{BASE_URL}/api/data/indicatoren", params={"select": "uuid", "uuid": f"eq.{ind_uuid}"}, timeout=TIMEOUT
            ).json()
        )
        == 1
    )
    assert (
        anoniem.get(
            f"{BASE_URL}/api/gebiedsmonitor/indicatorpaneel",
            params={"indicator_uuid": ind_uuid, "gebied_ids": gebied_id},
            timeout=TIMEOUT,
        ).status_code
        == 200
    )
    assert anoniem.get(f"{BASE_URL}/api/visualisatie/config/{ind_uuid}", timeout=TIMEOUT).status_code == 200


def test_vervangen_indicator_heractiveren_geeft_409(beheer):
    r = beheer.get(
        f"{BASE_URL}/api/admin/indicatoren",
        params={"is_actief": "false", "limit": 100},
        timeout=TIMEOUT,
    )
    assert r.status_code == 200, r.text[:300]
    vervangen = next((i for i in r.json().get("indicatoren", []) if i.get("vervangen_door_id")), None)
    if not vervangen:
        pytest.skip("geen vervangen (deduplicatie) indicator aanwezig in deze database")

    resp = beheer.put(
        f"{BASE_URL}/api/admin/indicatoren/{vervangen['uuid']}",
        json={"is_actief": True},
        timeout=TIMEOUT,
    )
    assert resp.status_code == 409, resp.text[:300]
