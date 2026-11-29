"""Unit tests voor Kompasbeheer en A–E drempelvalidatie (#501)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnitwin.database import get_db
from omnitwin.routers import admin_kompas
from omnitwin.routers.auth import vereis_admin

pytestmark = pytest.mark.unit


def _maak_client(db_stub):
    app = FastAPI()
    app.include_router(admin_kompas.router)
    app.dependency_overrides[get_db] = lambda: db_stub
    app.dependency_overrides[vereis_admin] = lambda: None
    return TestClient(app)


def test_valideer_labelbanden_sluitend_gat_en_overlap():
    """Sluitende banden geven 0 waarschuwingen, gaten geven advies en overlap geeft 422."""
    sluitend = [
        admin_kompas.LabelBand(label="A", ondergrens=None, bovengrens=5),
        admin_kompas.LabelBand(label="B", ondergrens=5, bovengrens=10),
        admin_kompas.LabelBand(label="C", ondergrens=10, bovengrens=15),
        admin_kompas.LabelBand(label="D", ondergrens=15, bovengrens=25),
        admin_kompas.LabelBand(label="E", ondergrens=25, bovengrens=None),
    ]
    assert admin_kompas.valideer_labelbanden(sluitend) == []

    met_gat = [
        admin_kompas.LabelBand(label="A", ondergrens=None, bovengrens=5),
        admin_kompas.LabelBand(label="B", ondergrens=5, bovengrens=10),
        admin_kompas.LabelBand(label="C", ondergrens=10, bovengrens=15),
        admin_kompas.LabelBand(label="D", ondergrens=15, bovengrens=20),
        admin_kompas.LabelBand(label="E", ondergrens=25, bovengrens=None),
    ]
    waarschuwingen = admin_kompas.valideer_labelbanden(met_gat)
    assert len(waarschuwingen) == 1
    assert "20" in waarschuwingen[0] and "25" in waarschuwingen[0]

    met_overlap = [
        admin_kompas.LabelBand(label="A", ondergrens=None, bovengrens=10),
        admin_kompas.LabelBand(label="B", ondergrens=5, bovengrens=12),
        admin_kompas.LabelBand(label="C", ondergrens=12, bovengrens=15),
        admin_kompas.LabelBand(label="D", ondergrens=15, bovengrens=25),
        admin_kompas.LabelBand(label="E", ondergrens=25, bovengrens=None),
    ]
    with pytest.raises(Exception) as exc_info:
        admin_kompas.valideer_labelbanden(met_overlap)
    assert getattr(exc_info.value, "status_code", None) == 422


def test_profiel_aanmaken_en_standaard_validatie():
    """Profiel aanmaken werkt; standaardprofiel moet actief zijn."""

    class _ProfielDb:
        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "WHERE LOWER(naam)" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if "INSERT INTO public.kompas_configuraties" in sql:
                return SimpleNamespace(
                    fetchone=lambda: SimpleNamespace(
                        id=3,
                        naam=params["naam"],
                        classificatie=params["classificatie"],
                        is_standaard=params["is_standaard"],
                        is_actief=params["is_actief"],
                    )
                )
            return SimpleNamespace(fetchone=lambda: None)

        def commit(self):
            return None

    client = _maak_client(_ProfielDb())
    res = client.post(
        "/api/admin/kompas/configuraties",
        json={"naam": "Test Kompas", "classificatie": "label_ae", "is_actief": True, "is_standaard": False},
    )
    assert res.status_code == 201
    assert res.json()["classificatie"] == "label_ae"

    fout = client.post(
        "/api/admin/kompas/configuraties",
        json={"naam": "Inactief Standaard", "classificatie": "zscore", "is_actief": False, "is_standaard": True},
    )
    assert fout.status_code == 422


def test_verwijder_knoop_weigert_als_niet_leeg():
    """Een thema met onderliggende onderdelen mag niet verwijderd worden (409)."""

    class _KnoopDb:
        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "SELECT id FROM public.kompas_themas" in sql:
                return SimpleNamespace(fetchone=lambda: (20,))
            if "SELECT COUNT(*)" in sql:
                return SimpleNamespace(scalar=lambda: 2)
            return SimpleNamespace(fetchone=lambda: None)

        def commit(self):
            return None

    res = _maak_client(_KnoopDb()).delete("/api/admin/kompas/knopen/thema/20")
    assert res.status_code == 409


def test_sla_indicator_labels_op_en_geef_waarschuwing_terug():
    """PUT /api/admin/kompas/indicatoren/{uuid}/labels valideert en bewaart A–E."""
    ind_uuid = str(uuid.uuid4())

    class _LabelDb:
        def __init__(self):
            self.opgeslagen = []

        def execute(self, stmt, params=None):
            sql = str(stmt)
            if "SELECT uuid FROM public.indicatoren" in sql:
                return SimpleNamespace(fetchone=lambda: (ind_uuid,))
            if "INSERT INTO public.indicator_labels" in sql:
                self.opgeslagen.append(params)
                return SimpleNamespace()
            return SimpleNamespace()

        def commit(self):
            return None

    db = _LabelDb()
    res = _maak_client(db).put(
        f"/api/admin/kompas/indicatoren/{ind_uuid}/labels",
        json={
            "labels": [
                {"label": "A", "ondergrens": None, "bovengrens": 5},
                {"label": "B", "ondergrens": 5, "bovengrens": 10},
                {"label": "C", "ondergrens": 10, "bovengrens": 15},
                {"label": "D", "ondergrens": 15, "bovengrens": 25},
                {"label": "E", "ondergrens": 25, "bovengrens": None},
            ],
            "bron": "Monitoring KA SWF",
        },
    )
    assert res.status_code == 200
    assert res.json()["waarschuwingen"] == []
    assert len(db.opgeslagen) == 5
