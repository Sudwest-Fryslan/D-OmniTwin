"""Unit tests voor externe WMS-lagen met serverstijl, legenda en instelbare opacity (#529)."""

from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from omnitwin import oidc, toegang
from omnitwin.database import get_db
from omnitwin.laden import beheer
from omnitwin.routers import externe_lagen as el_router
from omnitwin.routers.auth import vereis_admin
from omnitwin.routers.externe_lagen import ExterneKaartlaagCreate, ExterneKaartlaagUpdate

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MIGRATIE = ROOT / "db" / "migraties" / "V055__externe_kaartlagen_wms.sql"
ROLLEN_SQL = ROOT / "db" / "migraties" / "R__api_rollen.sql"
SCHEMA_JSON = ROOT / "usecases" / "swf-kaartlagen" / "externe-kaartlagen.schema.json"
APP_JS = ROOT / "static" / "js" / "app.js"
STYLES_CSS = ROOT / "static" / "css" / "styles.css"


class _NepWmsDb:
    """Minimale nep-sessie voor testen van WMS-proxy en features-fallback."""

    def __init__(self, rij: dict | None, toegang_waarde: str = "openbaar") -> None:
        self.rij = rij
        self.toegang_waarde = toegang_waarde
        self._scalar = None

    def execute(self, sql, params=None):
        s = " ".join(str(sql).split())
        self._result = None
        self._scalar = None
        if "public.toegang_kaartlaag" in s:
            self._scalar = self.toegang_waarde if self.rij is not None else None
        elif "FROM externe_kaartlagen" in s:
            self._result = SimpleNamespace(**self.rij) if self.rij is not None else None
        else:
            raise AssertionError(f"Onverwachte SQL: {s}")
        return self

    def fetchone(self):
        return self._result

    def scalar(self):
        return self._scalar


class _BeheerCursor:
    """Minimale nep-cursor voor testen van beheer.externe_kaartlagen met WMS."""

    def __init__(self) -> None:
        self.lagen: dict[str, dict] = {}
        self._rij = None

    def execute(self, sql: str, params=()) -> None:
        s = " ".join(sql.split())
        self._rij = None
        if s.startswith("SELECT 1 FROM information_schema.columns"):
            self._rij = (1,)
        elif s.startswith("SELECT 1 FROM public.externe_kaartlagen"):
            self._rij = (1,) if params[0] in self.lagen else None
        elif s.startswith("INSERT INTO public.externe_kaartlagen"):
            cols = re.search(r"\((.*?)\) VALUES", s).group(1).split(", ")
            laag = dict(zip(cols, params, strict=True))
            self.lagen[laag["naam"]] = laag
        else:
            raise AssertionError(f"Onverwachte SQL: {s}")

    def fetchone(self):
        return self._rij


@pytest.fixture(autouse=True)
def _reset_caches_en_stub_dns(monkeypatch):
    """Maak unit-tests offline en deterministisch voor bekende voorbeeldhosts (#574)."""
    el_router._wms_legend_cache.clear()
    el_router._wfs_cache.clear()
    el_router._redirect_log_tijden.clear()
    el_router._dns_cache.clear()

    def _fake_getaddrinfo(host, port, *args, **kwargs):
        if host in ("geo.example.org", "example.org", "service.pdok.nl"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]
        raise socket.gaierror(f"Onbekende test-host: {host}")

    monkeypatch.setattr(el_router.socket, "getaddrinfo", _fake_getaddrinfo)
    monkeypatch.setattr(el_router.AppLogger, "warning", lambda *a, **kw: None)


def _maak_client(db_obj, stand: str = toegang.ANONIEM) -> TestClient:
    app = FastAPI()
    oidc.registreer(app)
    app.include_router(el_router.router)

    def _override_db():
        yield db_obj

    app.dependency_overrides[get_db] = _override_db

    @app.middleware("http")
    async def _zet_toegang(request, call_next):
        tok = toegang.zet(stand)
        try:
            return await call_next(request)
        finally:
            toegang.herstel(tok)

    return TestClient(app)


def _maak_admin_client(db_obj) -> TestClient:
    app = FastAPI()
    oidc.registreer(app)
    app.include_router(el_router.admin_router)
    app.dependency_overrides[get_db] = lambda: db_obj
    app.dependency_overrides[vereis_admin] = lambda: None
    return TestClient(app)


def _extract_js_function(bron: str, naam: str) -> str:
    m = re.search(rf"function\s+{re.escape(naam)}\s*\(", bron)
    assert m, f"Functie {naam} niet gevonden"
    start = m.start()
    brace_start = bron.index("{", bron.index(")", m.end()))
    diepte = 0
    in_str: str | None = None
    escaped = False
    for idx in range(brace_start, len(bron)):
        ch = bron[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
        elif ch == "{":
            diepte += 1
        elif ch == "}":
            diepte -= 1
            if diepte == 0:
                return bron[start : idx + 1]
    raise AssertionError(f"Geen sluitende accolade voor {naam}")


def test_migratie_view_en_usecase_schema_bevatten_wms_velden():
    """V055, api.externe_kaartlagen en externe-kaartlagen.schema.json ondersteunen overlay en wms_stijl."""
    mig_sql = MIGRATIE.read_text(encoding="utf-8")
    assert "wms_stijl" in mig_sql
    assert "'overlay'" in mig_sql

    rollen_sql = ROLLEN_SQL.read_text(encoding="utf-8")
    view_match = re.search(
        r"CREATE VIEW api\.externe_kaartlagen AS\s*(SELECT .*?WHERE toegang = 'openbaar' OR public\.verzoek_mag_intern\(\));",
        rollen_sql,
        re.DOTALL,
    )
    assert view_match is not None
    assert "wms_stijl" in view_match.group(1)

    schema = json.loads(SCHEMA_JSON.read_text(encoding="utf-8"))
    veldnamen = {f["name"]: f for f in schema["fields"]}
    assert "overlay" in veldnamen["laag_type"]["constraints"]["enum"]
    assert veldnamen["wms_stijl"]["type"] == "string"


def test_pydantic_modellen_wms_standaarden_en_validatie():
    """WMS krijgt veilige overlay-defaults en valideert wms_stijl en laag_type."""
    laag = ExterneKaartlaagCreate(
        naam="Bomen WMS",
        bron_type="WMS",
        url="https://geo.example.org/geoserver/wms",
        typename="swf:gv_bomen",
        wms_stijl="  swf_bomen  ",
    )
    assert laag.laag_type == "overlay"
    assert laag.opacity == 0.8
    assert laag.versie == "1.3.0"
    assert laag.srsname == "EPSG:3857"
    assert laag.filter_type == "alles"
    assert laag.wms_stijl == "swf_bomen"

    with pytest.raises(ValidationError):
        ExterneKaartlaagCreate(
            naam="Te lange stijl",
            bron_type="WMS",
            url="https://geo.example.org/wms",
            wms_stijl="x" * 121,
        )

    upd = ExterneKaartlaagUpdate(laag_type="overlay", wms_stijl="")
    assert upd.laag_type == "overlay"
    assert "wms_stijl" in upd.model_fields_set
    assert upd.wms_stijl is None

    with pytest.raises(ValidationError):
        ExterneKaartlaagUpdate(laag_type="onbekend")


def test_beheer_loader_ondersteunt_wms_overlay_en_stijl():
    """beheer.externe_kaartlagen slaat overlay en wms_stijl op en laat lege wms_stijl weg."""
    cur = _BeheerCursor()
    regels = [
        {
            "naam": "Waterdiepte WMS",
            "laag_type": "overlay",
            "bron_type": "WMS",
            "url": "https://geo.example.org/wms",
            "typename": "kea:waterdiepte",
            "wms_stijl": "diepte_blauw",
            "opacity": "0.75",
            "actief": "true",
            "toegang": "openbaar",
        },
        {
            "naam": "WFS zonder wms_stijl",
            "laag_type": "selectie",
            "bron_type": "WFS",
            "url": "https://service.pdok.nl/kadaster/bag/wfs/v2_0",
            "typename": "bag:woonplaats",
            "actief": "true",
            "toegang": "openbaar",
        },
    ]
    uit = beheer.externe_kaartlagen(cur, regels)
    assert uit["toegevoegd"] == ["Waterdiepte WMS", "WFS zonder wms_stijl"]
    assert cur.lagen["Waterdiepte WMS"]["laag_type"] == "overlay"
    assert cur.lagen["Waterdiepte WMS"]["wms_stijl"] == "diepte_blauw"
    assert cur.lagen["Waterdiepte WMS"]["opacity"] == 0.75
    assert "wms_stijl" not in cur.lagen["WFS zonder wms_stijl"]


def test_wms_proxy_getmap_getlegend_cache_en_features_fallback(monkeypatch):
    """WMS-proxy verbindt via gepind IP met Host-header en SNI en cached de legenda."""
    el_router._wms_legend_cache.clear()
    aanroepen: list[tuple[str, dict[str, str], str | None, str | None]] = []
    client_kwargs: list[dict] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        p = dict(req.url.params)
        aanroepen.append(
            (str(req.url).split("?", 1)[0], p, req.headers.get("host"), req.extensions.get("sni_hostname"))
        )
        if p.get("REQUEST") == "GetLegendGraphic":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"PNG-LEGEND")
        return httpx.Response(200, headers={"content-type": "image/png; charset=utf-8"}, content=b"PNG-TILE")

    transport = httpx.MockTransport(_handler)
    orig_client = el_router.httpx.AsyncClient

    def _fake_client(**kw):
        client_kwargs.append(dict(kw))
        return orig_client(transport=transport, **{k: v for k, v in kw.items() if k != "transport"})

    monkeypatch.setattr(el_router.httpx, "AsyncClient", _fake_client)

    laag_rij = {
        "id": 42,
        "naam": "Bomenkaart",
        "bron_type": "WMS",
        "url": "https://geo.example.org/geoserver/wms?map=swf&REQUEST=Hack",
        "typename": "swf:gv_bomen",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": "groen",
        "toegang": "openbaar",
    }
    client = _maak_client(_NepWmsDb(laag_rij))

    # 1. GetMap
    r_map = client.get(
        "/api/externe-lagen/42/wms?request=GetMap&bbox=500000,6900000,520000,6920000&width=256&height=256"
    )
    assert r_map.status_code == 200
    assert r_map.content == b"PNG-TILE"
    assert r_map.headers["content-type"].startswith("image/png")
    assert client_kwargs[-1]["follow_redirects"] is False
    url, sent, host_header, sni_hostname = aanroepen[-1]
    assert url == "https://93.184.216.34/geoserver/wms"
    assert host_header == "geo.example.org"
    assert sni_hostname == "geo.example.org"
    assert sent["map"] == "swf"
    assert sent["REQUEST"] == "GetMap"
    assert sent["LAYERS"] == "swf:gv_bomen"
    assert sent["STYLES"] == "groen"
    assert sent["CRS"] == "EPSG:3857"

    # 2. GetLegendGraphic + cache hit
    r_leg1 = client.get("/api/externe-lagen/42/wms?request=GetLegendGraphic")
    r_leg2 = client.get("/api/externe-lagen/42/wms?request=GetLegendGraphic")
    assert r_leg1.status_code == 200 and r_leg1.content == b"PNG-LEGEND"
    assert r_leg2.status_code == 200 and r_leg2.content == b"PNG-LEGEND"
    assert len(aanroepen) == 2  # Tweede GetLegendGraphic komt uit _wms_legend_cache

    # 3. /features fallback geeft geen 501 meer
    r_feat = client.get("/api/externe-lagen/42/features")
    assert r_feat.status_code == 200
    body = r_feat.json()
    assert body["features"] == []
    assert body["metadata"]["wms_url"] == "/api/externe-lagen/42/wms"
    assert body["metadata"]["wms_stijl"] == "groen"


def test_wms_proxy_beveiliging_validatie_en_toegang(monkeypatch):
    """Weigert ongeldige bbox/requests, SSRF-URL's, XML-fouten van WMS en anonieme toegang op interne laag."""
    el_router._wms_legend_cache.clear()

    basis = {
        "id": 7,
        "naam": "Test WMS",
        "bron_type": "WMS",
        "url": "https://geo.example.org/wms",
        "typename": "swf:laag",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    client = _maak_client(_NepWmsDb(basis))

    # Ongeldige request en bbox
    assert client.get("/api/externe-lagen/7/wms?request=GetCapabilities").status_code == 400
    assert client.get("/api/externe-lagen/7/wms?request=GetMap&bbox=ongeldig").status_code == 400
    assert client.get("/api/externe-lagen/7/wms?request=GetMap&bbox=10,10,5,20").status_code == 400

    # Niet-WMS laag
    wfs_client = _maak_client(_NepWmsDb({**basis, "bron_type": "WFS"}))
    assert wfs_client.get("/api/externe-lagen/7/wms?request=GetLegendGraphic").status_code == 400

    # SSRF-bescherming: op de proxyroute 502 zonder details (#574)
    for slechte_url in (
        "http://127.0.0.1:8000/wms",
        "http://169.254.169.254/latest/meta-data",
        "http://localhost/wms",
        "http://backend.internal/wms",
    ):
        ssrf_client = _maak_client(_NepWmsDb({**basis, "url": slechte_url}))
        assert ssrf_client.get("/api/externe-lagen/7/wms?request=GetLegendGraphic").status_code == 502

    # Upstream XML ServiceExceptionReport wordt geweigerd met 502
    xml_transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"content-type": "application/vnd.ogc.se_xml"},
            content=b"<ServiceExceptionReport/>",
        )
    )
    orig_client = el_router.httpx.AsyncClient
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        lambda **kw: orig_client(transport=xml_transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )
    assert client.get("/api/externe-lagen/7/wms?request=GetLegendGraphic").status_code == 502

    # Interne WMS-laag zonder rol (#254) geeft 401
    intern_client = _maak_client(_NepWmsDb({**basis, "toegang": "intern"}, toegang_waarde="intern"), toegang.ANONIEM)
    assert intern_client.get("/api/externe-lagen/7/wms?request=GetLegendGraphic").status_code == 401


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js niet gevonden")
def test_viewer_wms_mercator_bbox_opacity_en_css():
    """Node-evaluatie van berekenWmsMercatorBbox, zetExterneLaagOpacity en syncExterneLaagCheckboxes + CSS-tokens."""
    js = APP_JS.read_text(encoding="utf-8")
    css = STYLES_CSS.read_text(encoding="utf-8")

    assert "TileLayer" in js and "BitmapLayer" in js
    assert ".externe-laag-actief-details" in css
    assert ".externe-laag-wms-legenda" in css
    assert ".externe-laag-opacity-slider" in css

    fn_lonlat = _extract_js_function(js, "lonLatNaarMercator")
    fn_bbox = _extract_js_function(js, "berekenWmsMercatorBbox")
    fn_op = _extract_js_function(js, "zetExterneLaagOpacity")
    fn_sync = _extract_js_function(js, "syncExterneLaagCheckboxes")

    script = f"""
const window = {{}};
const MERCATOR_MAX = 20037508.342789244;
let redrawCount = 0;
const state = {{
  externeKaartlagen: [{{ id: 12, opacity: 0.8 }}],
  externeKaartlaagData: {{ 12: {{ laag: {{ id: 12, opacity: 0.8 }}, isWms: true }} }},
  deckgl: {{}},
  currentData: {{ features: [] }},
}};
function displayOnMap() {{ redrawCount++; }}
function renderExterneLagenOnly() {{ redrawCount++; }}

const imgMock = {{
  src: '',
  dataset: {{ wmsLegendUrl: '/api/externe-lagen/12/wms?request=GetLegendGraphic' }},
  getAttribute(name) {{ return name === 'src' ? this.src : null; }},
}};
const cbs = [
  {{ id: 'toggle-externe-laag-12', dataset: {{ laagId: '12' }}, checked: false, disabled: false }},
  {{ id: 'toggle-aanbevolen-laag-12', dataset: {{ laagId: '12' }}, checked: false, disabled: false }},
];
const details = [
  {{ dataset: {{ laagDetailsId: '12' }}, hidden: true, querySelector: (s) => s.includes('legenda-img') ? imgMock : null }},
];
const sliders = [
  {{ dataset: {{ laagOpacityId: '12' }}, value: '80' }},
  {{ dataset: {{ laagOpacityId: '12' }}, value: '80' }},
];
const labels = [
  {{ dataset: {{ laagOpacityWaarde: '12' }}, textContent: '80%' }},
  {{ dataset: {{ laagOpacityWaarde: '12' }}, textContent: '80%' }},
];
const sectie = {{
  querySelectorAll(sel) {{
    if (sel.includes('data-laag-id')) return cbs;
    if (sel.includes('data-laag-details-id')) return details;
    if (sel.includes('data-laag-opacity-id')) return sliders;
    if (sel.includes('data-laag-opacity-waarde')) return labels;
    return [];
  }},
}};
const document = {{ getElementById: (id) => id === 'externe-lagen-sectie' ? sectie : null }};

{fn_lonlat}
{fn_bbox}
{fn_op}
{fn_sync}

const bbox = berekenWmsMercatorBbox({{ west: 5.0, south: 53.0, east: 6.0, north: 53.5 }});
syncExterneLaagCheckboxes(12, true, false);
const naActief = {{ checked: cbs.map(c => c.checked), hidden: details[0].hidden, legendSrc: imgMock.src }};
zetExterneLaagOpacity(12, 0.45);
const naOpacity = {{
  stateOp: state.externeKaartlagen[0].opacity,
  dataOp: state.externeKaartlaagData[12].laag.opacity,
  sliders: sliders.map(s => s.value),
  labels: labels.map(l => l.textContent),
  redrawCount,
}};
syncExterneLaagCheckboxes(12, false, false);
console.log(JSON.stringify({{ bbox, naActief, naOpacity, naUitHidden: details[0].hidden }}));
"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    res = json.loads(out.stdout)

    minx, miny, maxx, maxy = (float(x) for x in res["bbox"].split(","))
    assert 556000 < minx < 557000
    assert 6980000 < miny < 6985000
    assert 667000 < maxx < 668500
    assert 7075000 < maxy < 7077000
    assert res["naActief"] == {
        "checked": [True, True],
        "hidden": False,
        "legendSrc": "/api/externe-lagen/12/wms?request=GetLegendGraphic",
    }
    assert res["naOpacity"] == {
        "stateOp": 0.45,
        "dataOp": 0.45,
        "sliders": ["45", "45"],
        "labels": ["45%", "45%"],
        "redrawCount": 1,
    }
    assert res["naUitHidden"] is True


def test_ssrf_blokkeert_single_label_poort_en_userinfo():
    """Weigert interne hostnamen zonder domein, afwijkende poorten en userinfo in externe URL's (#574)."""
    afgewezen = (
        "http://keycloak/wms",
        "http://postgrest/wfs",
        "http://db/wms",
        "http://svc.cluster.svc/wms",
        "http://nas.lan/wms",
        "http://router.home.arpa/wms",
        "https://geo.example.org:8443/wms",
        "http://geo.example.org:8080/wms",
        "https://user:pass@geo.example.org/wms",
        "ftp://geo.example.org/wms",
    )
    for url in afgewezen:
        with pytest.raises(ValidationError):
            ExterneKaartlaagCreate(naam="Fout", bron_type="WMS", url=url, typename="x")

        wms_client = _maak_client(
            _NepWmsDb(
                {
                    "id": 91,
                    "naam": "Onveilige WMS",
                    "bron_type": "WMS",
                    "url": url,
                    "typename": "x",
                    "srsname": "EPSG:3857",
                    "versie": "1.3.0",
                    "wms_stijl": None,
                    "toegang": "openbaar",
                }
            )
        )
        assert wms_client.get("/api/externe-lagen/91/wms?request=GetLegendGraphic").status_code == 502

    # Expliciete standaardpoorten (80/443) en lokale bestandsnamen zijn wel toegestaan
    assert (
        ExterneKaartlaagCreate(naam="HTTPS 443", bron_type="WMS", url="https://geo.example.org:443/wms", typename="x")
        is not None
    )
    assert (
        ExterneKaartlaagCreate(naam="HTTP 80", bron_type="WFS", url="http://geo.example.org:80/wfs", typename="x")
        is not None
    )
    assert ExterneKaartlaagCreate(naam="Lokaal", bron_type="lokaal", url="Deelgebieden_omgevingsvisie.gpkg") is not None


def test_ssrf_dns_resolutie_en_admin_validatie(monkeypatch):
    """DNS-resolutie naar niet-openbare IP's en DNS-fouten worden fail-closed geblokkeerd op proxy en admin (#574)."""
    wfs_rij = {
        "id": 81,
        "naam": "WFS Test",
        "bron_type": "WFS",
        "url": "https://evil.example.org/wfs",
        "typename": "test:laag",
        "srsname": "EPSG:4326",
        "versie": "2.0.0",
        "filter_type": "alles",
        "filter_waarde": None,
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    wms_rij = {
        **wfs_rij,
        "id": 82,
        "naam": "WMS Test",
        "bron_type": "WMS",
        "url": "https://evil.example.org/wms",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
    }

    class _AdminTestDb:
        def __init__(self, bestaand_type: str = "lokaal", bestaande_url: str = "Deelgebieden.gpkg"):
            self.bestaand_type = bestaand_type
            self.bestaande_url = bestaande_url
            self.inserts = 0
            self.updates = 0

        def execute(self, stmt, params=None):
            s = " ".join(str(stmt).split())
            if s.startswith("SELECT"):
                return SimpleNamespace(
                    fetchone=lambda: SimpleNamespace(id=1, bron_type=self.bestaand_type, url=self.bestaande_url)
                )
            if s.startswith("INSERT INTO externe_kaartlagen"):
                self.inserts += 1
                return SimpleNamespace(fetchone=lambda: (99,))
            if s.startswith("UPDATE externe_kaartlagen"):
                self.updates += 1
                return SimpleNamespace(fetchone=lambda: (1,))
            raise AssertionError(f"Onverwachte SQL: {s}")

        def commit(self):
            return None

    for slechte_ips in (
        ["127.0.0.1"],
        ["::1"],
        ["10.0.0.5"],
        ["172.16.0.2"],
        ["192.168.1.10"],
        ["169.254.169.254"],
        ["fe80::1"],
        ["100.64.0.1"],
        ["::ffff:127.0.0.1"],
        ["93.184.216.34", "10.0.0.5"],
    ):

        def _slechte_dns(_host, port, *args, _ips=slechte_ips, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 443)) for ip in _ips]

        monkeypatch.setattr(el_router.socket, "getaddrinfo", _slechte_dns)

        # Proxy WFS + WMS blokkeren zonder HTTP-verkeer, met 502 zonder hostnaam of reden (#574)
        r_wfs = _maak_client(_NepWmsDb(wfs_rij)).get("/api/externe-lagen/81/features")
        r_wms = _maak_client(_NepWmsDb(wms_rij)).get("/api/externe-lagen/82/wms?request=GetLegendGraphic")
        for r in (r_wfs, r_wms):
            assert r.status_code == 502
            assert "evil.example.org" not in r.text
            assert "niet-openbaar" not in r.text

        # Admin POST en PUT weigeren de host zonder DB-mutatie
        admin_db = _AdminTestDb("WMS", "https://geo.example.org/wms")
        admin_client = _maak_admin_client(admin_db)
        r_post = admin_client.post(
            "/api/admin/externe-lagen",
            json={"naam": "Evil", "bron_type": "WMS", "url": "https://evil.example.org/wms", "typename": "x"},
        )
        assert r_post.status_code == 400
        assert admin_db.inserts == 0

        r_put = admin_client.put("/api/admin/externe-lagen/1", json={"url": "https://evil.example.org/wms"})
        assert r_put.status_code == 400
        assert admin_db.updates == 0

    # DNS-fout (gaierror) -> 502 zonder hostnaam op proxy, 400 op admin
    def _dns_fout(_host, _port, *args, **kwargs):
        raise socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(el_router.socket, "getaddrinfo", _dns_fout)
    res_dns_wfs = _maak_client(_NepWmsDb(wfs_rij)).get("/api/externe-lagen/81/features")
    assert res_dns_wfs.status_code == 502
    assert "evil.example.org" not in res_dns_wfs.json()["detail"]
    res_dns_wms = _maak_client(_NepWmsDb(wms_rij)).get("/api/externe-lagen/82/wms?request=GetLegendGraphic")
    assert res_dns_wms.status_code == 502
    assert "evil.example.org" not in res_dns_wms.json()["detail"]
    assert (
        _maak_admin_client(_AdminTestDb("WMS", "https://geo.example.org/wms"))
        .post(
            "/api/admin/externe-lagen",
            json={"naam": "Evil", "bron_type": "WMS", "url": "https://evil.example.org/wms", "typename": "x"},
        )
        .status_code
        == 400
    )

    # Admin PUT van 'lokaal' naar 'WMS' zonder geldige HTTP-URL weigert; bestandsnaam op 'lokaal' blijft werken
    lokaal_db = _AdminTestDb("lokaal", "Deelgebieden.gpkg")
    lokaal_admin = _maak_admin_client(lokaal_db)
    assert lokaal_admin.put("/api/admin/externe-lagen/1", json={"bron_type": "WMS"}).status_code == 400
    assert lokaal_db.updates == 0
    assert lokaal_admin.put("/api/admin/externe-lagen/1", json={"url": "Andere_kaart.gpkg"}).status_code == 200
    assert lokaal_db.updates == 1


def test_redirect_geblokkeerd_met_kaart_log_en_deduplicatie(monkeypatch):
    """3xx-redirects worden op WMS en WFS geblokkeerd (502), nooit gevolgd en ontdubbeld gelogd (#574)."""
    wms_rij = {
        "id": 71,
        "naam": "Redirect WMS",
        "bron_type": "WMS",
        "url": "https://geo.example.org/wms",
        "typename": "swf:redirect",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    wfs_rij = {
        "id": 72,
        "naam": "Redirect WFS",
        "bron_type": "WFS",
        "url": "https://geo.example.org/wfs",
        "typename": "swf:redirect",
        "srsname": "EPSG:4326",
        "versie": "2.0.0",
        "filter_type": "alles",
        "filter_waarde": None,
        "wms_stijl": None,
        "toegang": "openbaar",
    }

    log_oproepen: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        el_router.AppLogger,
        "warning",
        lambda msg, **kw: log_oproepen.append((msg, kw)),
    )

    verzoeken: list[str] = []

    def _redirect_handler(req: httpx.Request) -> httpx.Response:
        verzoeken.append(str(req.url))
        return httpx.Response(
            302,
            headers={"location": "http://user:geheim@169.254.169.254/latest/meta-data?token=geheim123#frag"},
        )

    transport = httpx.MockTransport(_redirect_handler)
    orig_client = el_router.httpx.AsyncClient
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        lambda **kw: orig_client(transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )

    # WMS redirect -> 502 + 1 KAART-warning (tweede verzoek direct erna wordt gededupliceerd)
    wms_client = _maak_client(_NepWmsDb(wms_rij))
    assert wms_client.get("/api/externe-lagen/71/wms?request=GetLegendGraphic").status_code == 502
    assert wms_client.get("/api/externe-lagen/71/wms?request=GetLegendGraphic").status_code == 502
    assert len(verzoeken) == 2
    assert len(log_oproepen) == 1

    msg, kw = log_oproepen[0]
    assert kw["category"] == "KAART"
    assert "http://169.254.169.254/latest/meta-data" in msg
    assert "geheim" not in msg
    assert "geheim123" not in msg
    assert kw["extra"]["redirect_doel"] == "http://169.254.169.254/latest/meta-data"
    assert kw["extra"]["status_code"] == 302

    # WFS redirect -> 502 + KAART-warning
    wfs_client = _maak_client(_NepWmsDb(wfs_rij))
    assert wfs_client.get("/api/externe-lagen/72/features").status_code == 502
    assert len(log_oproepen) == 2
    assert log_oproepen[1][1]["extra"]["operatie"] == "WFS"


def test_streaming_groottelimieten_wms_en_wfs(monkeypatch):
    """Streaming-limieten blokkeren te grote antwoorden voor GetLegendGraphic, GetMap en WFS (502) (#574)."""

    class _GroteStream(httpx.AsyncByteStream):
        def __init__(self, chunk_size: int, count: int) -> None:
            self._chunk = b"x" * chunk_size
            self._count = count

        async def __aiter__(self):
            for _ in range(self._count):
                yield self._chunk

    orig_client = el_router.httpx.AsyncClient

    def _stream_client(totaal_bytes: int, content_type: str):
        chunk_size = 65_536
        count = (totaal_bytes // chunk_size) + 1
        transport = httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"content-type": content_type},
                stream=_GroteStream(chunk_size, count),
            )
        )
        return lambda **kw: orig_client(transport=transport, **{k: v for k, v in kw.items() if k != "transport"})

    wms_rij = {
        "id": 75,
        "naam": "Grote WMS",
        "bron_type": "WMS",
        "url": "https://geo.example.org/wms",
        "typename": "swf:groot",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    wfs_rij = {
        "id": 76,
        "naam": "Grote WFS",
        "bron_type": "WFS",
        "url": "https://geo.example.org/wfs",
        "typename": "swf:groot",
        "srsname": "EPSG:4326",
        "versie": "2.0.0",
        "filter_type": "alles",
        "filter_waarde": None,
        "wms_stijl": None,
        "toegang": "openbaar",
    }

    # GetLegendGraphic > 1 MB -> 502
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        _stream_client(el_router._WMS_LEGEND_MAX_BYTES + 128_000, "image/png"),
    )
    assert _maak_client(_NepWmsDb(wms_rij)).get("/api/externe-lagen/75/wms?request=GetLegendGraphic").status_code == 502

    # GetMap > 10 MB -> 502
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        _stream_client(el_router._WMS_GETMAP_MAX_BYTES + 128_000, "image/png"),
    )
    assert (
        _maak_client(_NepWmsDb(wms_rij))
        .get("/api/externe-lagen/75/wms?request=GetMap&bbox=500000,6900000,520000,6920000")
        .status_code
        == 502
    )

    # WFS > 25 MB -> 502
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        _stream_client(el_router._WFS_MAX_BYTES + 128_000, "application/json"),
    )
    assert _maak_client(_NepWmsDb(wfs_rij)).get("/api/externe-lagen/76/features").status_code == 502


def test_geweigerde_opgeslagen_url_logt_eenmalig_naar_kaart(monkeypatch):
    """Afgewezen opgeslagen bron-URL's op proxyroutes loggen gededupliceerd naar KAART; admin POST doet dat niet (#574)."""
    log_oproepen: list[tuple[str, dict]] = []
    monkeypatch.setattr(el_router.AppLogger, "warning", lambda msg, **kw: log_oproepen.append((msg, kw)))

    wms_rij = {
        "id": 95,
        "naam": "Verouderde Poort WMS",
        "bron_type": "WMS",
        "url": "https://user:geheim@geo.example.org:8443/wms?token=geheim123",
        "typename": "swf:poort",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    wms_client = _maak_client(_NepWmsDb(wms_rij))
    assert wms_client.get("/api/externe-lagen/95/wms?request=GetLegendGraphic").status_code == 502
    assert wms_client.get("/api/externe-lagen/95/wms?request=GetLegendGraphic").status_code == 502
    assert len(log_oproepen) == 1

    msg, kw = log_oproepen[0]
    assert kw["category"] == "KAART"
    assert "Verouderde Poort WMS" in msg
    assert "https://geo.example.org:8443/wms" in msg
    assert "geheim" not in msg
    assert "geheim123" not in msg
    assert kw["extra"]["bron_url"] == "https://geo.example.org:8443/wms"
    assert kw["extra"]["operatie"] == "WMS"

    # WFS met niet-openbaar DNS-resultaat op andere laag logt ook 1x naar KAART
    monkeypatch.setattr(
        el_router.socket,
        "getaddrinfo",
        lambda _h, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port or 443))],
    )
    wfs_rij = {
        "id": 96,
        "naam": "Interne WFS",
        "bron_type": "WFS",
        "url": "https://evil.example.org/wfs?api_key=geheim123",
        "typename": "swf:intern",
        "srsname": "EPSG:4326",
        "versie": "2.0.0",
        "filter_type": "alles",
        "filter_waarde": None,
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    assert _maak_client(_NepWmsDb(wfs_rij)).get("/api/externe-lagen/96/features").status_code == 502
    assert len(log_oproepen) == 2
    assert log_oproepen[1][1]["extra"]["operatie"] == "WFS"
    assert "geheim123" not in log_oproepen[1][0]

    # Admin POST mag niet naar KAART-logs schrijven bij een ongeldige URL
    class _NoopDb:
        def execute(self, *args, **kwargs):
            raise AssertionError("DB mag niet geraakt worden")

    r_admin = _maak_admin_client(_NoopDb()).post(
        "/api/admin/externe-lagen",
        json={"naam": "Evil", "bron_type": "WMS", "url": "https://evil.example.org/wms", "typename": "x"},
    )
    assert r_admin.status_code == 400
    assert len(log_oproepen) == 2


def test_dns_pinning_sni_host_header_en_rebinding_bescherming(monkeypatch):
    """Uitgaand verkeer verbindt met het gevalideerde IP, zet Host + TLS SNI en volgt geen DNS-rebinding (#574)."""
    import httpcore

    class _NepStream(httpcore.AsyncNetworkStream):
        def __init__(self, respons_bytes: bytes) -> None:
            self._respons = respons_bytes
            self._gelezen = False
            self.verzoeken: list[bytes] = []

        async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            if self._gelezen:
                return b""
            self._gelezen = True
            return self._respons

        async def write(self, buffer: bytes, timeout: float | None = None) -> None:
            self.verzoeken.append(buffer)

        async def aclose(self) -> None:
            return None

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            tls_oproepen.append(server_hostname)
            return self

        def get_extra_info(self, info: str):
            return None

    tcp_oproepen: list[tuple[str, int]] = []
    tls_oproepen: list[str | None] = []
    verzonden_raw_ref: list[list[bytes]] = []

    class _NepBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            tcp_oproepen.append((host, port))
            stream = _NepStream(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 3\r\n\r\nPNG")
            verzonden_raw_ref.append(stream.verzoeken)
            return stream

        async def connect_unix_socket(self, path, timeout=None, socket_options=None):
            raise NotImplementedError

        async def sleep(self, seconds: float) -> None:
            return None

    orig_client = el_router.httpx.AsyncClient

    def _pinned_client(**kw):
        client = orig_client(**kw)
        client._transport._pool._network_backend = _NepBackend()
        return client

    monkeypatch.setattr(el_router.httpx, "AsyncClient", _pinned_client)

    # DNS geeft eerst IPv6 + IPv4 publiek; voorkeur voor IPv4, geen DNS binnen httpcore
    dns_antwoorden = iter(
        [
            [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:4860:4860::8888", 443, 0, 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            ],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))],
        ]
    )
    monkeypatch.setattr(el_router.socket, "getaddrinfo", lambda *_a, **_kw: next(dns_antwoorden))

    tijd = [100.0]
    monkeypatch.setattr(el_router.time, "monotonic", lambda: tijd[0])

    wms_rij = {
        "id": 97,
        "naam": "Rebind WMS",
        "bron_type": "WMS",
        "url": "https://rebind.example.org/wms",
        "typename": "swf:laag",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    client = _maak_client(_NepWmsDb(wms_rij))

    res = client.get("/api/externe-lagen/97/wms?request=GetMap&bbox=0,0,100,100&width=64&height=64")
    assert res.status_code == 200
    assert tcp_oproepen == [("93.184.216.34", 443)]
    assert tls_oproepen == ["rebind.example.org"]
    wire = b"".join(verzonden_raw_ref[0]).decode("ascii")
    assert "\r\nhost: rebind.example.org\r\n" in wire.lower()

    # Binnen TTL blijft hetzelfde gevalideerde IP gebruikt zonder nieuwe DNS-opzoeking
    res2 = client.get("/api/externe-lagen/97/wms?request=GetMap&bbox=0,0,50,50&width=64&height=64")
    assert res2.status_code == 200
    assert tcp_oproepen == [("93.184.216.34", 443), ("93.184.216.34", 443)]

    # Na TTL-verloop levert rebind 10.0.0.5 op -> geblokkeerd (502) zonder TCP-verbinding
    tijd[0] += el_router._DNS_CACHE_TTL_SEC + 1.0
    res_rebind = client.get("/api/externe-lagen/97/wms?request=GetMap&bbox=0,0,25,25&width=64&height=64")
    assert res_rebind.status_code == 502
    assert len(tcp_oproepen) == 2

    # IPv6-only + HTTP (poort 80, zonder TLS SNI)
    el_router._dns_cache.clear()
    tcp_oproepen.clear()
    tls_oproepen.clear()
    verzonden_raw_ref.clear()
    monkeypatch.setattr(
        el_router.socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:4860:4860::8844", 80, 0, 0))],
    )
    http_rij = {**wms_rij, "id": 98, "url": "http://ipv6.example.org/wms"}
    res_http = _maak_client(_NepWmsDb(http_rij)).get(
        "/api/externe-lagen/98/wms?request=GetMap&bbox=0,0,100,100&width=64&height=64"
    )
    assert res_http.status_code == 200
    assert tcp_oproepen == [("2001:4860:4860::8844", 80)]
    assert tls_oproepen == []
    assert "\r\nhost: ipv6.example.org\r\n" in b"".join(verzonden_raw_ref[0]).decode("ascii").lower()


def test_dns_cache_en_502_zonder_hostnaam_bij_dns_uitval(monkeypatch):
    """Kaarttegels hergebruiken korte DNS-cache; DNS-uitval geeft 502 zonder hostnaam en logt wel naar KAART (#574)."""
    dns_oproepen: list[str] = []

    def _tel_dns(host, port, *args, **kwargs):
        dns_oproepen.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]

    monkeypatch.setattr(el_router.socket, "getaddrinfo", _tel_dns)
    tijd = [1000.0]
    monkeypatch.setattr(el_router.time, "monotonic", lambda: tijd[0])

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=b"PNG")
    )
    orig_client = el_router.httpx.AsyncClient
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        lambda **kw: orig_client(transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )

    wms_rij = {
        "id": 99,
        "naam": "Tegel WMS",
        "bron_type": "WMS",
        "url": "https://tiles.example.org/wms",
        "typename": "swf:tegels",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "info_actief": True,
        "toegang": "openbaar",
    }
    client = _maak_client(_NepWmsDb(wms_rij))

    # 5 kaarttegels binnen TTL -> slechts 1 DNS-opzoeking
    for x in range(5):
        r = client.get(f"/api/externe-lagen/99/wms?request=GetMap&bbox={x},0,{x + 10},10&width=64&height=64")
        assert r.status_code == 200
    assert len(dns_oproepen) == 1

    # Na verstrijken van TTL -> verse DNS-opzoeking
    tijd[0] += el_router._DNS_CACHE_TTL_SEC + 1.0
    assert client.get("/api/externe-lagen/99/wms?request=GetMap&bbox=0,0,10,10&width=64&height=64").status_code == 200
    assert len(dns_oproepen) == 2

    # Admin POST slaat cache over (altijd verse DNS-validatie bij opslaan)
    class _CreateDb:
        def execute(self, *_a, **_kw):
            return SimpleNamespace(fetchone=lambda: (101,))

        def commit(self):
            return None

    assert (
        _maak_admin_client(_CreateDb())
        .post(
            "/api/admin/externe-lagen",
            json={"naam": "Vers", "bron_type": "WMS", "url": "https://tiles.example.org/wms", "typename": "x"},
        )
        .status_code
        == 200
    )
    assert len(dns_oproepen) == 3

    # DNS-uitval op WMS, WFS en feature-info -> 502 zonder hostnaam; KAART-log bevat wel hostnaam
    el_router._dns_cache.clear()
    log_oproepen: list[tuple[str, dict]] = []
    monkeypatch.setattr(el_router.AppLogger, "warning", lambda msg, **kw: log_oproepen.append((msg, kw)))
    monkeypatch.setattr(
        el_router.socket,
        "getaddrinfo",
        lambda *_a, **_kw: (_ for _ in ()).throw(socket.gaierror("Temporary failure in name resolution")),
    )

    r_wms = client.get("/api/externe-lagen/99/wms?request=GetMap&bbox=0,0,10,10&width=64&height=64")
    assert r_wms.status_code == 502
    assert "tiles.example.org" not in r_wms.json()["detail"]

    r_fi = client.get("/api/externe-lagen/99/feature-info?bbox=0,0,10,10")
    assert r_fi.status_code == 502
    assert "tiles.example.org" not in r_fi.json()["detail"]

    wfs_rij = {
        **wms_rij,
        "id": 100,
        "naam": "Tegel WFS",
        "bron_type": "WFS",
        "filter_type": "alles",
        "filter_waarde": None,
    }
    r_wfs = _maak_client(_NepWmsDb(wfs_rij)).get("/api/externe-lagen/100/features")
    assert r_wfs.status_code == 502
    assert "tiles.example.org" not in r_wfs.json()["detail"]

    assert len(log_oproepen) == 2
    assert "tiles.example.org" in log_oproepen[0][0]
    assert log_oproepen[0][1]["category"] == "KAART"


def test_ipv6_site_local_en_overgangsadressen_niet_publiek():
    """fec0::/10 telt in ipaddress als is_global; NAT64, 6to4, Teredo en IPv4-compatible blijven geweigerd (#574)."""
    import ipaddress

    for adres in (
        "fec0::1",  # verouderd site-local
        "feff::1",
        "64:ff9b::a00:1",  # NAT64 naar 10.0.0.1
        "64:ff9b:1::a00:1",  # lokale NAT64 (RFC 8215)
        "2002:a00:1::1",  # 6to4 naar 10.0.0.1
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo
        "::127.0.0.1",  # IPv4-compatible
        "::a00:1",
    ):
        assert el_router._is_publiek_ip(ipaddress.ip_address(adres)) is False, adres

    for adres in ("93.184.216.34", "2001:4860:4860::8888"):
        assert el_router._is_publiek_ip(ipaddress.ip_address(adres)) is True, adres


def test_geen_compressie_en_gecomprimeerd_antwoord_geweigerd(monkeypatch):
    """Verzoek vraagt om ongecomprimeerde inhoud; een gecomprimeerd antwoord wordt niet uitgepakt maar geweigerd (#574)."""
    import gzip

    verzonden: list[str | None] = []
    bom = gzip.compress(b"\0" * (5 * 1024 * 1024))  # klein op de draad, 5 MB uitgepakt

    def _handler(req: httpx.Request) -> httpx.Response:
        verzonden.append(req.headers.get("accept-encoding"))
        return httpx.Response(200, headers={"content-type": "image/png", "content-encoding": "gzip"}, content=bom)

    orig_client = el_router.httpx.AsyncClient
    transport = httpx.MockTransport(_handler)
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        lambda **kw: orig_client(transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )
    wms_rij = {
        "id": 120,
        "naam": "Gzip WMS",
        "bron_type": "WMS",
        "url": "https://geo.example.org/wms",
        "typename": "swf:gzip",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "toegang": "openbaar",
    }
    res = _maak_client(_NepWmsDb(wms_rij)).get("/api/externe-lagen/120/wms?request=GetLegendGraphic")
    assert res.status_code == 502
    assert verzonden == ["identity"]


def test_totale_tijdslimiet_geeft_504():
    """Een bron die druppelsgewijs blijft sturen, wordt na de totale tijdslimiet afgebroken (#574)."""
    import asyncio

    from fastapi import HTTPException

    class _Druppel(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.02)
                yield b"x"

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, stream=_Druppel())
    )

    async def _lees():
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            return await el_router._lees_externe_respons(
                client,
                "https://93.184.216.34/wms",
                [],
                laag_id=1,
                laag_naam="Druppel WMS",
                max_bytes=10_000_000,
                totale_timeout_sec=0.2,
                operatie="WMS",
            )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(_lees())
    assert exc.value.status_code == 504


def test_metadata_bron_zonder_querystring_en_inloggegevens(monkeypatch):
    """`metadata.bron` op /features geeft alleen schema, host en pad; geen sleutels uit de querystring (#574)."""
    wms_rij = {
        "id": 121,
        "naam": "Sleutel WMS",
        "bron_type": "WMS",
        "url": "https://geo.example.org/wms?api_key=geheim123#x",
        "typename": "swf:sleutel",
        "srsname": "EPSG:3857",
        "versie": "1.3.0",
        "wms_stijl": None,
        "filter_type": None,
        "filter_waarde": None,
        "toegang": "openbaar",
    }
    r_wms = _maak_client(_NepWmsDb(wms_rij)).get("/api/externe-lagen/121/features")
    assert r_wms.status_code == 200
    assert r_wms.json()["metadata"]["bron"] == "https://geo.example.org/wms"
    assert "geheim123" not in r_wms.text

    transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200, headers={"content-type": "application/json"}, json={"type": "FeatureCollection", "features": []}
        )
    )
    orig_client = el_router.httpx.AsyncClient
    monkeypatch.setattr(
        el_router.httpx,
        "AsyncClient",
        lambda **kw: orig_client(transport=transport, **{k: v for k, v in kw.items() if k != "transport"}),
    )
    wfs_rij = {
        **wms_rij,
        "id": 122,
        "naam": "Sleutel WFS",
        "bron_type": "WFS",
        "url": "https://geo.example.org/wfs?api_key=geheim123",
        "srsname": "EPSG:4326",
        "versie": "2.0.0",
        "filter_type": "alles",
    }
    r_wfs = _maak_client(_NepWmsDb(wfs_rij)).get("/api/externe-lagen/122/features")
    assert r_wfs.status_code == 200
    assert r_wfs.json()["metadata"]["bron"] == "https://geo.example.org/wfs"
    assert "geheim123" not in r_wfs.text
