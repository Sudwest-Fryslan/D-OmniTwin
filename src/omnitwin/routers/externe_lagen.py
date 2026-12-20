"""
Externe Kaartlagen API Router
==============================
Endpoints voor het beheren en serveren van externe geo-lagen (WFS/WMS/lokaal).
Bevat een WFS proxy met 24u cache en lokale GPKG/GeoJSON leesfunctie.

Sprint 18 Track B — Extern Lagen Beheersysteem

Endpoints (public):
- GET  /api/externe-lagen              → Actieve lagen (voor frontend toggles); interne alleen met rol (#254)
- GET  /api/externe-lagen/{id}/features → WFS proxy of lokaal bestand (GeoJSON, cached 24u)
- POST /api/externe-lagen/{id}/buurten  → CBS-buurten via ST_Contains(centroid)

Endpoints (admin):
- GET    /api/admin/externe-lagen              → Alle lagen (incl. inactief)
- POST   /api/admin/externe-lagen              → Nieuwe laag aanmaken
- PUT    /api/admin/externe-lagen/{id}         → Laag bijwerken
- DELETE /api/admin/externe-lagen/{id}         → Laag verwijderen
- GET    /api/admin/externe-lagen/lokale-bestanden → Beschikbare bestanden in data-upload/
- POST   /api/admin/externe-lagen/upload       → Bestand uploaden naar data-upload/
"""

import asyncio
import ipaddress
import json
import logging
import math
import os
import re
import shutil
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qsl, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from omnitwin import toegang
from omnitwin.database import get_db
from omnitwin.grenzen import beperk_feature_info
from omnitwin.routers.auth import vereis_admin
from omnitwin.services.logging_service import AppLogger

logger = logging.getLogger(__name__)

# ============================================================================
# Data-upload directory voor lokale bestanden
# ============================================================================
DATA_UPLOAD_DIR = Path("data-upload")

# ============================================================================
# Provincie bounding boxes (Rijksdriehoek / EPSG:28992)
# ============================================================================
PROVINCIE_BBOXEN = {
    "Fryslân": "90000,535000,250000,640000",
    "Groningen": "210000,575000,280000,620000",
    "Drenthe": "195000,520000,265000,580000",
    "Overijssel": "175000,470000,270000,540000",
    "Flevoland": "130000,475000,190000,530000",
    "Gelderland": "130000,415000,230000,490000",
    "Utrecht": "115000,440000,170000,475000",
    "Noord-Holland": "95000,465000,165000,560000",
    "Zuid-Holland": "50000,410000,130000,475000",
    "Zeeland": "10000,365000,80000,415000",
    "Noord-Brabant": "80000,370000,200000,420000",
    "Limburg": "160000,310000,210000,420000",
    "Nederland": "7000,289000,300000,629000",
}

# ============================================================================
# In-memory WFS & WMS cache
# ============================================================================
_wfs_cache: dict = {}
CACHE_TTL_SEC = 86400  # 24 uur

# {laag_id: (timestamp, content_type, png_bytes)}
_wms_legend_cache: dict[int, tuple[float, str, bytes]] = {}
WMS_LEGEND_TTL_SEC = 3600  # 1 uur

_VALID_WMS_CRS = frozenset({"EPSG:3857", "EPSG:28992", "EPSG:4326", "CRS:84"})
_VALID_WMS_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
_WMS_GETMAP_MAX_BYTES = 10 * 1024 * 1024  # 10 MB limiet (#574)
_WMS_LEGEND_MAX_BYTES = 1_048_576  # 1 MB limiet (#574)
_WMS_FEATURE_INFO_MAX_BYTES = 1_048_576  # 1 MB limiet (#530, #574)
_WFS_MAX_BYTES = 25 * 1024 * 1024  # 25 MB limiet (#574)
_WMS_FEATURE_INFO_TIMEOUT_SEC = 15.0
_TOEGESTANE_EXTERNE_POORTEN = frozenset({80, 443})
_EXTERNE_HTTP_BRONNEN = frozenset({"WFS", "WMS", "GeoJSON"})
_INTERNE_HOST_SUFFIXEN = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".svc")
_REDIRECT_LOG_INTERVAL_SEC = 300.0
_redirect_log_tijden: dict[tuple[str, int], float] = {}
_redirect_log_slot = threading.Lock()
_DNS_CACHE_TTL_SEC = 60.0  # Korte cache voor geverifieerde DNS-resolutie op kaarttegels (#574)
_dns_cache: dict[tuple[str, int], tuple[float, tuple[str, ...]]] = {}
_dns_cache_slot = threading.Lock()
# Gelijk houden met filterFeatureEigenschappen in static/js/app.js (#564)
_TECH_FEATURE_INFO_VELDEN = frozenset({"geom", "the_geom", "geometry", "bbox", "boundedby"})
_INFO_BRONTYPES = frozenset({"WMS", "WFS", "lokaal"})
_OGC_WFS_PARAMS = frozenset(
    {
        "service",
        "version",
        "request",
        "typename",
        "typenames",
        "outputformat",
        "srsname",
        "bbox",
    }
)
_OGC_WMS_PARAMS = frozenset(
    {
        "service",
        "version",
        "request",
        "layers",
        "layer",
        "query_layers",
        "styles",
        "style",
        "crs",
        "srs",
        "bbox",
        "width",
        "height",
        "i",
        "j",
        "x",
        "y",
        "format",
        "info_format",
        "feature_count",
        "transparent",
        "sld_version",
    }
)

# ============================================================================
# Pydantic models
# ============================================================================

_VALID_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _check_toegang(v: str) -> str:
    if v not in ("openbaar", "intern"):
        raise ValueError("toegang moet 'openbaar' of 'intern' zijn")
    return v


def _strip_optional_text(v: str | None, max_len: int, veld: str) -> str | None:
    if v is None:
        return None
    s = v.strip()
    if not s:
        return None
    if len(s) > max_len:
        raise ValueError(f"{veld} mag maximaal {max_len} tekens bevatten")
    return s


class ExterneKaartlaagCreate(BaseModel):
    naam: str
    beschrijving: str | None = None
    laag_type: str = "selectie"
    bron_type: str = "WFS"
    url: str
    typename: str | None = None
    srsname: str = "EPSG:28992"
    versie: str = "2.0.0"
    filter_type: str = "provincie"
    filter_waarde: str | None = None
    koppel_veld: str | None = None
    kleur_lijn: str = "#8B5CF6"
    kleur_fill: str = "#8B5CF6"
    opacity: float = 0.15
    actief: bool = True
    volgorde: int = 0
    groep_naam: str | None = None
    groep_volgorde: int = 0
    kompas_thema_naam: str | None = None
    gekoppelde_indicatoren: list[uuid.UUID] = Field(default_factory=list)
    wms_stijl: str | None = None
    info_actief: bool = False
    toegang: str = "openbaar"  # openbaar | intern (alleen met rol lezer of beheerder, #254)

    @model_validator(mode="before")
    @classmethod
    def pas_wms_standaarden_toe(cls, data):
        if isinstance(data, dict) and str(data.get("bron_type") or "").strip().upper() == "WMS":
            data = dict(data)
            if not data.get("laag_type"):
                data["laag_type"] = "overlay"
            if data.get("opacity") is None or data.get("opacity") == "":
                data["opacity"] = 0.8
            if not data.get("versie"):
                data["versie"] = "1.3.0"
            if not data.get("srsname"):
                data["srsname"] = "EPSG:3857"
            if not data.get("filter_type"):
                data["filter_type"] = "alles"
        return data

    @model_validator(mode="after")
    def normaliseer_info_actief(self):
        if self.bron_type not in _INFO_BRONTYPES:
            self.info_actief = False
        if self.bron_type in _EXTERNE_HTTP_BRONNEN:
            _controleer_externe_bron_url(self.url, resolve_dns=False)
        return self

    @field_validator("wms_stijl")
    @classmethod
    def check_wms_stijl(cls, v: str | None) -> str | None:
        return _strip_optional_text(v, 120, "wms_stijl")

    @field_validator("groep_naam")
    @classmethod
    def check_groep_naam(cls, v: str | None) -> str | None:
        return _strip_optional_text(v, 120, "groep_naam")

    @field_validator("kompas_thema_naam")
    @classmethod
    def check_kompas_thema_naam(cls, v: str | None) -> str | None:
        return _strip_optional_text(v, 150, "kompas_thema_naam")

    @field_validator("toegang")
    @classmethod
    def check_toegang(cls, v: str) -> str:
        return _check_toegang(v)

    @field_validator("laag_type")
    @classmethod
    def check_laag_type(cls, v: str) -> str:
        if v not in ("selectie", "data_koppel", "overlay"):
            raise ValueError("laag_type moet 'selectie', 'data_koppel' of 'overlay' zijn")
        return v

    @field_validator("bron_type")
    @classmethod
    def check_bron_type(cls, v: str) -> str:
        if v not in ("WFS", "WMS", "GeoJSON", "lokaal"):
            raise ValueError("bron_type moet 'WFS', 'WMS', 'GeoJSON' of 'lokaal' zijn")
        return v

    @field_validator("filter_type")
    @classmethod
    def check_filter_type(cls, v: str) -> str:
        if v not in ("bbox", "provincie", "alles"):
            raise ValueError("filter_type moet 'bbox', 'provincie' of 'alles' zijn")
        return v

    @field_validator("kleur_lijn", "kleur_fill")
    @classmethod
    def check_hex_color(cls, v: str) -> str:
        if not _VALID_HEX_RE.match(v):
            raise ValueError("Kleur moet hex-formaat zijn (#RRGGBB)")
        return v

    @field_validator("opacity")
    @classmethod
    def check_opacity(cls, v: float) -> float:
        if not 0 <= v <= 1:
            raise ValueError("Opacity moet tussen 0 en 1 liggen")
        return v


class ExterneKaartlaagUpdate(BaseModel):
    naam: str | None = None
    beschrijving: str | None = None
    laag_type: str | None = None
    bron_type: str | None = None
    url: str | None = None
    typename: str | None = None
    srsname: str | None = None
    versie: str | None = None
    filter_type: str | None = None
    filter_waarde: str | None = None
    koppel_veld: str | None = None
    kleur_lijn: str | None = None
    kleur_fill: str | None = None
    opacity: float | None = None
    actief: bool | None = None
    volgorde: int | None = None
    groep_naam: str | None = None
    groep_volgorde: int | None = None
    kompas_thema_naam: str | None = None
    gekoppelde_indicatoren: list[uuid.UUID] | None = None
    wms_stijl: str | None = None
    info_actief: bool | None = None
    toegang: str | None = None

    @field_validator("laag_type")
    @classmethod
    def check_laag_type(cls, v: str | None) -> str | None:
        if v is not None and v not in ("selectie", "data_koppel", "overlay"):
            raise ValueError("laag_type moet 'selectie', 'data_koppel' of 'overlay' zijn")
        return v

    @field_validator("wms_stijl")
    @classmethod
    def check_wms_stijl(cls, v: str | None) -> str | None:
        return _strip_optional_text(v, 120, "wms_stijl")

    @field_validator("groep_naam")
    @classmethod
    def check_groep_naam(cls, v: str | None) -> str | None:
        return _strip_optional_text(v, 120, "groep_naam")

    @field_validator("kompas_thema_naam")
    @classmethod
    def check_kompas_thema_naam(cls, v: str | None) -> str | None:
        return _strip_optional_text(v, 150, "kompas_thema_naam")

    @field_validator("toegang")
    @classmethod
    def check_toegang(cls, v: str | None) -> str | None:
        return None if v is None else _check_toegang(v)


class KaartlaagVolgordeItem(BaseModel):
    """Nieuwe positie van één kaartlaag binnen zijn groep (#527)."""

    id: int
    volgorde: int
    groep_volgorde: int


class KaartlaagVolgordeUpdate(BaseModel):
    """Bulk-update van groep- en laagvolgordes vanuit het beheerpaneel (#527)."""

    items: list[KaartlaagVolgordeItem]


class BuurtenRequest(BaseModel):
    """WKT geometry van een extern laag-feature voor ST_Intersects."""

    wkt: str

    @field_validator("wkt")
    @classmethod
    def check_wkt(cls, v: str) -> str:
        # Basis WKT validatie: moet beginnen met een geldig geometrie-type
        upper = v.strip().upper()
        valid_prefixes = ("POLYGON", "MULTIPOLYGON", "POINT", "LINESTRING")
        if not any(upper.startswith(p) for p in valid_prefixes):
            raise ValueError("WKT moet beginnen met POLYGON, MULTIPOLYGON, POINT of LINESTRING")
        return v


# ============================================================================
# Router definitie
# ============================================================================
router = APIRouter(tags=["Externe Kaartlagen"])

# Beheer-routes (/api/admin/externe-lagen/*): apart router met admin-check (#65)
admin_router = APIRouter(
    prefix="/api/admin/externe-lagen", tags=["Externe Kaartlagen"], dependencies=[Depends(vereis_admin)]
)


# ============================================================================
# Hulpfuncties: lokaal bestand lezen + WFS ophalen
# ============================================================================


def _load_local_file(filename: str, layer_name: str = None) -> dict:
    """
    Lees een lokaal GPKG/GeoJSON bestand uit data-upload/ en converteer naar
    GeoJSON FeatureCollection in WGS84 (EPSG:4326).
    """
    import fiona
    from shapely.geometry import mapping, shape

    filepath = DATA_UPLOAD_DIR / filename
    if not filepath.exists():
        raise HTTPException(404, f"Lokaal bestand niet gevonden: {filename}")

    # Veiligheidscheck: pad mag niet buiten data-upload/ vallen
    try:
        filepath.resolve().relative_to(DATA_UPLOAD_DIR.resolve())
    except ValueError:
        raise HTTPException(400, "Ongeldig bestandspad")

    allowed_extensions = {".gpkg", ".geojson", ".json"}
    if filepath.suffix.lower() not in allowed_extensions:
        raise HTTPException(400, f"Bestandstype '{filepath.suffix}' niet ondersteund")

    try:
        # Bepaal layer
        layers = fiona.listlayers(str(filepath))
        open_layer = layer_name if layer_name and layer_name in layers else layers[0]

        features = []
        with fiona.open(str(filepath), layer=open_layer) as src:
            src_crs = str(src.crs).upper() if src.crs else ""
            needs_transform = "28992" in src_crs or "RD" in src_crs

            for feat in src:
                geom = shape(feat["geometry"])
                props = dict(feat.get("properties", {}))

                if needs_transform:
                    # Gebruik bestaande _transform_rd_to_wgs84 logica
                    geom_geojson = mapping(geom)
                    # We transformeren de coords inline
                    features.append({"type": "Feature", "geometry": geom_geojson, "properties": props})
                else:
                    features.append({"type": "Feature", "geometry": mapping(geom), "properties": props})

        geojson = {"type": "FeatureCollection", "features": features}

        # RD → WGS84 transformatie als nodig
        if needs_transform:
            geojson = _transform_rd_to_wgs84(geojson)

        logger.info(
            "Lokaal bestand geladen: %s (layer=%s, %d features, transform=%s)",
            filename,
            open_layer,
            len(features),
            needs_transform,
        )
        return geojson

    except HTTPException:
        raise
    # Andere fouten: centrale foutafhandeling (500 met correlatie-id, details in de log; #203)


def _uitpakken_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Pak een eventueel IPv4-mapped IPv6-adres uit voor uniforme IP-controle (#574)."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_publiek_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Controleer dat een IP-adres echt publiek routeerbaar is (blokkeert privé, loopback, link-local, CGNAT, ...)."""
    echt_ip = _uitpakken_ip(ip)
    return bool(
        echt_ip.is_global
        and not (
            echt_ip.is_loopback
            or echt_ip.is_private
            or echt_ip.is_link_local
            or echt_ip.is_multicast
            or echt_ip.is_reserved
            or echt_ip.is_unspecified
            # fec0::/10 (verouderd site-local) telt in ipaddress als is_global
            or (isinstance(echt_ip, ipaddress.IPv6Address) and echt_ip.is_site_local)
        )
    )


class _DnsResolutieFout(ValueError):
    """DNS-resolutiefout voor een externe bron; leidt op proxyroutes tot 502 zonder hostnaam."""


class _GevalideerdeExterneBron(NamedTuple):
    verbind_url: str
    basis_params: list[tuple[str, str]]
    headers: dict[str, str]
    extensions: dict[str, Any]


def _resolve_externe_host(host: str, port: int, *, gebruik_cache: bool = True) -> tuple[str, ...]:
    """Los en valideer een externe hostnaam naar publieke IP-adressen; fail-closed bij fouten (#574)."""
    sleutel = (host, port)
    if gebruik_cache:
        nu = time.monotonic()
        with _dns_cache_slot:
            gecached = _dns_cache.get(sleutel)
            if gecached is not None and (nu - gecached[0]) < _DNS_CACHE_TTL_SEC:
                return gecached[1]

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise _DnsResolutieFout(f"Hostnaam '{host}' van externe bron kan niet worden opgelost") from exc

    opgeloste_ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    gezien: set[str] = set()
    for info in infos:
        if not info[4] or not info[4][0]:
            continue
        ip_str = info[4][0].split("%", 1)[0]
        if ip_str in gezien:
            continue
        gezien.add(ip_str)
        try:
            opgelost_ip = ipaddress.ip_address(ip_str)
        except ValueError as exc:
            raise ValueError(f"Ongeldig IP-adres uit DNS-resolutie voor '{host}'") from exc
        if not _is_publiek_ip(opgelost_ip):
            raise ValueError(f"Hostnaam '{host}' verwijst naar een niet-openbaar IP-adres")
        opgeloste_ips.append(_uitpakken_ip(opgelost_ip))

    if not opgeloste_ips:
        raise _DnsResolutieFout(f"Hostnaam '{host}' van externe bron leverde geen IP-adres op")

    # Preferentie voor IPv4 voorkomt verbindingsfouten op hosts zonder IPv6-egress, binnen één familie in DNS-volgorde
    geordend = tuple(str(ip) for ip in sorted(opgeloste_ips, key=lambda a: a.version != 4))
    if gebruik_cache:
        nu = time.monotonic()
        with _dns_cache_slot:
            if len(_dns_cache) > 1000:
                verlopen = [k for k, (t, _) in _dns_cache.items() if (nu - t) >= _DNS_CACHE_TTL_SEC]
                for k in verlopen:
                    _dns_cache.pop(k, None)
            _dns_cache[sleutel] = (nu, geordend)
    return geordend


def _ip_netloc(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, poort: int, standaard_poort: int) -> str:
    ip_tekst = f"[{ip}]" if ip.version == 6 else str(ip)
    return ip_tekst if poort == standaard_poort else f"{ip_tekst}:{poort}"


def _controleer_externe_bron_url(
    url: str,
    *,
    strip_ogc_params: frozenset[str] = frozenset(),
    resolve_dns: bool = True,
    gebruik_dns_cache: bool = True,
) -> _GevalideerdeExterneBron:
    """Valideer een externe HTTP(S)-bron op SSRF en pin DNS-verbinding op geverifieerd IP (#574)."""
    parts = urlsplit((url or "").strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Ongeldige externe bron URL")

    if parts.username is not None or parts.password is not None:
        raise ValueError("Gebruikersnaam of wachtwoord in externe bron URL is niet toegestaan")

    try:
        poort = parts.port
    except ValueError as exc:
        raise ValueError("Ongeldige poort in externe bron URL") from exc

    standaard_poort = 443 if scheme == "https" else 80
    effectieve_poort = poort if poort is not None else standaard_poort
    if effectieve_poort not in _TOEGESTANE_EXTERNE_POORTEN:
        raise ValueError("Alleen standaard webpoorten (80/443) zijn toegestaan voor externe bronnen")

    host = parts.hostname.lower().rstrip(".")
    if not host or "%" in host or host == "localhost" or host.endswith(_INTERNE_HOST_SUFFIXEN):
        raise ValueError("Interne externe bron-host is niet toegestaan")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    headers: dict[str, str] = {}
    extensions: dict[str, Any] = {}
    verbind_netloc = parts.netloc

    if ip is not None:
        if not _is_publiek_ip(ip):
            raise ValueError("Interne externe bron-host is niet toegestaan")
        if resolve_dns:
            verbind_netloc = _ip_netloc(_uitpakken_ip(ip), effectieve_poort, standaard_poort)
    else:
        if "." not in host:
            raise ValueError("Interne hostnaam zonder domein is niet toegestaan")
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("Ongeldige externe bron URL") from exc
        if resolve_dns:
            gevalideerde_ips = _resolve_externe_host(ascii_host, effectieve_poort, gebruik_cache=gebruik_dns_cache)
            doel_ip = ipaddress.ip_address(gevalideerde_ips[0])
            verbind_netloc = _ip_netloc(doel_ip, effectieve_poort, standaard_poort)
            host_header = ascii_host if effectieve_poort == standaard_poort else f"{ascii_host}:{effectieve_poort}"
            headers = {"Host": host_header}
            if scheme == "https":
                extensions = {"sni_hostname": ascii_host}

    verbind_url = urlunsplit((scheme, verbind_netloc, parts.path, "", ""))
    basis_params = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in strip_ogc_params
    ]
    return _GevalideerdeExterneBron(
        verbind_url=verbind_url,
        basis_params=basis_params,
        headers=headers,
        extensions=extensions,
    )


def _valideer_externe_bron_url(
    url: str,
    *,
    strip_ogc_params: frozenset[str] = frozenset(),
    resolve_dns: bool = True,
    gebruik_dns_cache: bool = True,
    laag_id: int | None = None,
    laag_naam: str | None = None,
    operatie: str | None = None,
) -> _GevalideerdeExterneBron:
    """HTTP-wrapper rond _controleer_externe_bron_url; 502 zonder details op proxyroutes, 400 met uitleg in beheer."""
    try:
        return _controleer_externe_bron_url(
            url,
            strip_ogc_params=strip_ogc_params,
            resolve_dns=resolve_dns,
            gebruik_dns_cache=gebruik_dns_cache,
        )
    except ValueError as exc:
        # Proxyroute: geen fout van de bezoeker en geen hostnaam naar buiten; details staan in de KAART-log
        if laag_naam is not None and operatie is not None:
            _log_geweigerde_bron_url(laag_id, laag_naam, operatie, url, str(exc))
            raise HTTPException(502, f"Externe bron voor {laag_naam} is niet bereikbaar") from exc
        raise HTTPException(400, str(exc)) from exc


async def _fetch_wfs(row) -> dict:
    """WFS request uitvoeren zonder redirects, met SSRF/DNS-pinning en RD→WGS84 transformatie (#574)."""
    bron = await run_in_threadpool(
        lambda: _valideer_externe_bron_url(
            row.url,
            strip_ogc_params=_OGC_WFS_PARAMS,
            resolve_dns=True,
            laag_id=getattr(row, "id", None),
            laag_naam=row.naam,
            operatie="WFS",
        )
    )
    wfs_params: list[tuple[str, str]] = [
        ("service", "WFS"),
        ("version", row.versie or "2.0.0"),
        ("request", "GetFeature"),
        ("typeName", row.typename),
        ("outputFormat", "application/json"),
        ("srsName", row.srsname or "EPSG:28992"),
    ]

    # Filter toevoegen
    if row.filter_type == "provincie":
        bbox_str = PROVINCIE_BBOXEN.get(row.filter_waarde)
        if bbox_str:
            wfs_params.append(("bbox", f"{bbox_str},{row.srsname or 'EPSG:28992'}"))
    elif row.filter_type == "bbox" and row.filter_waarde:
        wfs_params.append(("bbox", f"{row.filter_waarde},{row.srsname or 'EPSG:28992'}"))
    # 'alles' → geen bbox filter

    async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
        _raw_ct, raw_bytes = await _lees_externe_respons(
            client,
            bron.verbind_url,
            [*bron.basis_params, *wfs_params],
            headers=bron.headers,
            extensions=bron.extensions,
            laag_id=getattr(row, "id", None),
            laag_naam=row.naam,
            max_bytes=_WFS_MAX_BYTES,
            totale_timeout_sec=60.0,
            operatie="WFS",
        )

    try:
        geojson = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(502, f"Ongeldige GeoJSON van externe bron voor {row.naam}")

    # Transformeer naar WGS84 als srsname = EPSG:28992
    if (row.srsname or "EPSG:28992") == "EPSG:28992":
        geojson = await run_in_threadpool(_transform_rd_to_wgs84, geojson)  # CPU-werk buiten de event loop

    return geojson


def _valideer_bbox(bbox: str | None) -> str:
    """Controleer dat bbox exact 4 eindige getallen (minx,miny,maxx,maxy) bevat."""
    if not bbox:
        raise HTTPException(400, "Ontbrekende bbox parameter")
    delen = [d.strip() for d in bbox.split(",")]
    if len(delen) != 4:
        raise HTTPException(400, "Ongeldige bbox parameter")
    try:
        minx, miny, maxx, maxy = (float(d) for d in delen)
    except ValueError:
        raise HTTPException(400, "Ongeldige bbox parameter")
    if not all(math.isfinite(c) for c in (minx, miny, maxx, maxy)) or minx >= maxx or miny >= maxy:
        raise HTTPException(400, "Ongeldige bbox parameter")
    return f"{minx},{miny},{maxx},{maxy}"


def _bouw_wms_params(
    row,
    req_op: str,
    bbox: str | None,
    width: int,
    height: int,
    crs: str,
) -> list[tuple[str, str]]:
    """Bouw OGC WMS-parameters voor GetMap of GetLegendGraphic op basis van laagconfiguratie."""
    versie = "1.1.1" if (row.versie or "").strip() == "1.1.1" else "1.3.0"
    layers = (row.typename or "").strip()
    stijl = (getattr(row, "wms_stijl", None) or "").strip()

    if req_op == "getmap":
        bbox_norm = _valideer_bbox(bbox)
        if not (64 <= width <= 2048) or not (64 <= height <= 2048):
            raise HTTPException(400, "Width en height moeten tussen 64 en 2048 liggen")
        crs_norm = (crs or "EPSG:3857").strip().upper()
        if crs_norm not in _VALID_WMS_CRS:
            raise HTTPException(400, f"Niet-ondersteund CRS '{crs}'")
        crs_sleutel = "CRS" if versie == "1.3.0" else "SRS"
        return [
            ("SERVICE", "WMS"),
            ("VERSION", versie),
            ("REQUEST", "GetMap"),
            ("LAYERS", layers),
            ("STYLES", stijl),
            ("FORMAT", "image/png"),
            ("TRANSPARENT", "TRUE"),
            (crs_sleutel, crs_norm),
            ("BBOX", bbox_norm),
            ("WIDTH", str(width)),
            ("HEIGHT", str(height)),
        ]

    if req_op == "getlegendgraphic":
        eerste_laag = layers.split(",")[0].strip()
        params = [
            ("SERVICE", "WMS"),
            ("VERSION", versie),
            ("REQUEST", "GetLegendGraphic"),
            ("LAYER", eerste_laag),
            ("FORMAT", "image/png"),
            ("TRANSPARENT", "TRUE"),
        ]
        if stijl:
            params.append(("STYLE", stijl))
        return params

    raise HTTPException(400, "Alleen GetMap en GetLegendGraphic worden ondersteund")


def _bouw_wms_feature_info_params(
    row,
    bbox_norm: str,
    width: int,
    height: int,
    i: int,
    j: int,
    crs_norm: str,
    info_format: str,
) -> list[tuple[str, str]]:
    """Bouw OGC WMS GetFeatureInfo-parameters voor WMS 1.3.0 of 1.1.1 (#530)."""
    versie = "1.1.1" if (row.versie or "").strip() == "1.1.1" else "1.3.0"
    layers = (row.typename or "").strip()
    stijl = (getattr(row, "wms_stijl", None) or "").strip()
    crs_sleutel = "CRS" if versie == "1.3.0" else "SRS"
    x_sleutel, y_sleutel = ("I", "J") if versie == "1.3.0" else ("X", "Y")
    return [
        ("SERVICE", "WMS"),
        ("VERSION", versie),
        ("REQUEST", "GetFeatureInfo"),
        ("LAYERS", layers),
        ("QUERY_LAYERS", layers),
        ("STYLES", stijl),
        ("INFO_FORMAT", info_format),
        ("FEATURE_COUNT", "10"),
        (crs_sleutel, crs_norm),
        ("BBOX", bbox_norm),
        ("WIDTH", str(width)),
        ("HEIGHT", str(height)),
        (x_sleutel, str(i)),
        (y_sleutel, str(j)),
    ]


def _normaliseer_feature_waarde(waarde: Any) -> str | None:
    """Zet een JSON-eigenschap om naar veilige weergavetekst; sla lege waarden over."""
    if waarde is None:
        return None
    if isinstance(waarde, bool):
        return "Ja" if waarde else "Nee"
    if isinstance(waarde, (dict, list)):
        tekst = json.dumps(waarde, ensure_ascii=False)
        return tekst if tekst not in ("{}", "[]") else None
    tekst = str(waarde).strip()
    return tekst or None


def _filter_wms_eigenschappen(props: dict[str, Any] | None) -> list[dict[str, str]]:
    """Filter technische/geometrievelden en lege waarden uit GetFeatureInfo-properties (#530)."""
    if not isinstance(props, dict):
        return []
    uit = []
    for sleutel, waarde in props.items():
        sleutel_tekst = str(sleutel).strip()
        if not sleutel_tekst or sleutel_tekst.lower() in _TECH_FEATURE_INFO_VELDEN:
            continue
        waarde_tekst = _normaliseer_feature_waarde(waarde)
        if waarde_tekst is None:
            continue
        uit.append({"sleutel": sleutel_tekst, "waarde": waarde_tekst})
    return uit


def _opschonen_redirect_doel(location: str | None) -> str:
    """Strip userinfo, queryparameters en fragment uit redirect-Location voor veilige logging (#574)."""
    ruw = (location or "").strip()
    if not ruw:
        return "<onbekend>"
    try:
        parts = urlsplit(ruw)
    except ValueError:
        return "<ongeldige url>"

    host_deel = ""
    if parts.hostname:
        host_deel = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        if parts.port is not None:
            host_deel = f"{host_deel}:{parts.port}"

    pad = parts.path or "/"
    if parts.scheme and host_deel:
        doel = f"{parts.scheme.lower()}://{host_deel}{pad}"
    elif host_deel:
        doel = f"//{host_deel}{pad}"
    else:
        doel = pad
    return doel[:200]


def _mag_laag_waarschuwing_loggen(soort: str, laag_id: int | None) -> bool:
    """Bewaak logfrequentie per laag en meldingstype (max 1x per 300s) (#574)."""
    nu = time.monotonic()
    sleutel = (soort, laag_id if laag_id is not None else -1)
    with _redirect_log_slot:
        vorige = _redirect_log_tijden.get(sleutel)
        if vorige is not None and (nu - vorige) < _REDIRECT_LOG_INTERVAL_SEC:
            return False
        if len(_redirect_log_tijden) > 1000:
            verlopen = [k for k, t in _redirect_log_tijden.items() if (nu - t) >= _REDIRECT_LOG_INTERVAL_SEC]
            for k in verlopen:
                _redirect_log_tijden.pop(k, None)
        _redirect_log_tijden[sleutel] = nu
    return True


def _log_geweigerde_bron_url(
    laag_id: int | None,
    laag_naam: str,
    operatie: str,
    url: str,
    reden: str,
) -> None:
    """Log een geweigerde opgeslagen bron-URL eenmalig per interval naar AppLogger (KAART) (#574)."""
    if not _mag_laag_waarschuwing_loggen("url", laag_id):
        return
    schone_url = _opschonen_redirect_doel(url)
    AppLogger.warning(
        f"Bron-URL geblokkeerd voor {operatie}-laag '{laag_naam}' (id={laag_id}, url='{schone_url}'): "
        f"{reden}. Controleer de bron-URL van deze kaartlaag in het beheerpaneel.",
        category="KAART",
        extra={
            "laag_id": laag_id,
            "laag_naam": laag_naam,
            "operatie": operatie,
            "bron_url": schone_url,
            "reden": reden,
        },
    )


def _log_geweigerde_redirect(
    laag_id: int | None,
    laag_naam: str,
    operatie: str,
    status_code: int,
    location: str | None,
) -> None:
    """Log een geblokkeerde 3xx-redirect eenmalig per interval naar AppLogger (KAART) (#574)."""
    if not _mag_laag_waarschuwing_loggen("redirect", laag_id):
        return

    doel = _opschonen_redirect_doel(location)
    AppLogger.warning(
        f"Doorverwijzing (HTTP {status_code}) geblokkeerd voor {operatie}-laag '{laag_naam}' "
        f"(id={laag_id}) richting '{doel}'. Controleer of de bron-URL in het beheerpaneel is gewijzigd.",
        category="KAART",
        extra={
            "laag_id": laag_id,
            "laag_naam": laag_naam,
            "operatie": operatie,
            "status_code": status_code,
            "redirect_doel": doel,
        },
    )


async def _lees_externe_respons(
    client: httpx.AsyncClient,
    url: str,
    params: list[tuple[str, str]],
    *,
    headers: dict[str, str] | None = None,
    extensions: dict[str, Any] | None = None,
    laag_id: int | None,
    laag_naam: str,
    max_bytes: int,
    totale_timeout_sec: float,
    operatie: str,
) -> tuple[str, bytes]:
    """Voer streaming GET-request uit zonder redirects, zonder compressie, met limiet op grootte en totale duur (#530, #574)."""
    try:
        # Totale tijdslimiet: de httpx-timeout geldt per lees- of verbindstap, niet voor het hele antwoord
        async with (
            asyncio.timeout(totale_timeout_sec),
            client.stream(
                "GET",
                url,
                params=params,
                # Geen compressie: de groottelimiet telt dan de bytes op de draad (geen gzip-bom)
                headers={**(headers or {}), "Accept-Encoding": "identity"},
                extensions=extensions or None,
            ) as resp,
        ):
            if 300 <= resp.status_code < 400:
                _log_geweigerde_redirect(
                    laag_id,
                    laag_naam,
                    operatie,
                    resp.status_code,
                    resp.headers.get("location"),
                )
                raise HTTPException(
                    502,
                    f"Externe bron voor {laag_naam} stuurde een niet-toegestane doorverwijzing (HTTP {resp.status_code})",
                )
            resp.raise_for_status()
            if (resp.headers.get("content-encoding") or "identity").strip().lower() != "identity":
                raise HTTPException(
                    502,
                    f"Externe bron voor {laag_naam} stuurde een gecomprimeerd antwoord, dat wordt niet ondersteund",
                )
            content_len = resp.headers.get("content-length")
            if content_len is not None:
                try:
                    if int(content_len) > max_bytes:
                        raise HTTPException(
                            502,
                            f"Respons van externe bron voor {laag_naam} overschrijdt de maximale grootte",
                        )
                except ValueError:
                    pass
            chunks = []
            totaal = 0
            async for chunk in resp.aiter_bytes():
                totaal += len(chunk)
                if totaal > max_bytes:
                    raise HTTPException(
                        502,
                        f"Respons van externe bron voor {laag_naam} overschrijdt de maximale grootte",
                    )
                chunks.append(chunk)
            raw_ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
            return raw_ct, b"".join(chunks)
    except HTTPException:
        raise
    except (httpx.TimeoutException, TimeoutError):
        raise HTTPException(504, f"Timeout bij ophalen van {laag_naam}")
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"{operatie} fout bij {laag_naam}: HTTP {e.response.status_code}")
    except Exception as e:
        logger.error("%s fout voor laag %s: %s", operatie, laag_naam, e)
        raise HTTPException(502, f"Fout bij ophalen van {laag_naam}")


# ============================================================================
# Public endpoints
# ============================================================================


@router.get("/api/externe-lagen")
def get_actieve_lagen(db: Session = Depends(get_db)):
    """
    Haal alle actieve externe kaartlagen op (voor frontend toggle-rendering).
    Geen authenticatie nodig — alleen actieve lagen, geen connectie-details. Interne lagen alleen
    met de rol lezer of beheerder (#254: row level security, zie omnitwin.toegang).
    """
    rows = db.execute(
        text("""
        SELECT id, naam, beschrijving, laag_type, bron_type,
               kleur_lijn, kleur_fill, opacity, volgorde,
               groep_naam, groep_volgorde, kompas_thema_naam,
               gekoppelde_indicatoren, wms_stijl, info_actief, toegang
        FROM externe_kaartlagen
        WHERE actief = true
        ORDER BY groep_volgorde, volgorde, naam
    """)
    ).fetchall()

    return {
        "lagen": [
            {
                "id": r.id,
                "naam": r.naam,
                "beschrijving": r.beschrijving,
                "laag_type": r.laag_type,
                "bron_type": r.bron_type,
                "kleur_lijn": r.kleur_lijn,
                "kleur_fill": r.kleur_fill,
                "opacity": r.opacity,
                "volgorde": r.volgorde,
                "groep_naam": r.groep_naam,
                "groep_volgorde": r.groep_volgorde,
                "kompas_thema_naam": r.kompas_thema_naam,
                "gekoppelde_indicatoren": [str(u) for u in (r.gekoppelde_indicatoren or [])],
                "wms_stijl": r.wms_stijl,
                "info_actief": bool(getattr(r, "info_actief", False)),
                "toegang": r.toegang,
            }
            for r in rows
        ],
        "totaal": len(rows),
    }


@router.get("/api/externe-lagen/{laag_id}/features")
async def get_laag_features(laag_id: int, db: Session = Depends(get_db)):
    """
    WFS proxy: haal features op voor een externe laag.
    Response wordt 24u gecached per laag_id. Voor WMS-lagen wordt verwezen naar /wms.
    """
    # Interne laag zonder rol: 401/403 (#254), vóór de cache
    await run_in_threadpool(toegang.vereis_kaartlaag, db, laag_id)
    # Laag ophalen (alleen actieve). Synchrone database en fiona in de threadpool,
    # zodat ze de event loop niet blokkeren (#68); de WFS-aanroep is async.
    row = await run_in_threadpool(
        lambda: db.execute(
            text("""
        SELECT id, naam, bron_type, url, typename, srsname, versie,
               filter_type, filter_waarde, wms_stijl
        FROM externe_kaartlagen
        WHERE id = :id AND actief = true
    """),
            {"id": laag_id},
        ).fetchone()
    )

    if not row:
        raise HTTPException(404, f"Kaartlaag {laag_id} niet gevonden of niet actief")

    if row.bron_type == "WMS":
        return {
            "type": "FeatureCollection",
            "features": [],
            "metadata": {
                "laag_id": laag_id,
                "laag_naam": row.naam,
                "bron": _opschonen_redirect_doel(row.url),  # zonder querystring of inloggegevens
                "bron_type": row.bron_type,
                "typename": row.typename,
                "wms_url": f"/api/externe-lagen/{laag_id}/wms",
                "wms_stijl": row.wms_stijl,
                "features_count": 0,
            },
        }

    # Cache check
    cached = _wfs_cache.get(laag_id)
    if cached and (time.time() - cached[0]) < CACHE_TTL_SEC:
        logger.info("Cache hit voor externe laag %d (%s)", laag_id, row.naam)
        return cached[1]

    # Routing op bron_type
    if row.bron_type == "lokaal":
        geojson = await run_in_threadpool(_load_local_file, row.url, row.typename)
    elif row.bron_type == "WFS":
        geojson = await _fetch_wfs(row)
    else:
        raise HTTPException(501, f"Bron type '{row.bron_type}' wordt nog niet ondersteund")

    # Metadata toevoegen
    feature_count = len(geojson.get("features", []))
    geojson["metadata"] = {
        "laag_id": laag_id,
        "laag_naam": row.naam,
        "bron": _opschonen_redirect_doel(row.url),  # zonder querystring of inloggegevens
        "bron_type": row.bron_type,
        "typename": row.typename,
        "filter": f"{row.filter_type}={row.filter_waarde}" if row.filter_type else None,
        "features_count": feature_count,
        "crs": "EPSG:4326",
    }

    # Cache opslaan
    _wfs_cache[laag_id] = (time.time(), geojson)
    logger.info("%s features opgehaald voor laag %d (%s): %d features", row.bron_type, laag_id, row.naam, feature_count)

    return geojson


@router.get("/api/externe-lagen/{laag_id}/wms")
async def proxy_wms_laag(
    laag_id: int,
    request: str = Query("GetMap"),
    bbox: str | None = Query(None),
    width: int = Query(256),
    height: int = Query(256),
    crs: str = Query("EPSG:3857"),
    db: Session = Depends(get_db),
):
    """Gecontroleerde WMS-proxy voor GetMap en GetLegendGraphic (#529)."""
    await run_in_threadpool(toegang.vereis_kaartlaag, db, laag_id)
    row = await run_in_threadpool(
        lambda: db.execute(
            text("""
        SELECT id, naam, bron_type, url, typename, srsname, versie, wms_stijl, toegang
        FROM externe_kaartlagen
        WHERE id = :id AND actief = true
    """),
            {"id": laag_id},
        ).fetchone()
    )

    if not row:
        raise HTTPException(404, f"Kaartlaag {laag_id} niet gevonden of niet actief")
    if row.bron_type != "WMS":
        raise HTTPException(400, "Kaartlaag is geen WMS-laag")
    if not (row.typename or "").strip():
        raise HTTPException(400, "WMS-laag mist typename (LAYERS)")

    req_op = (request or "").strip().lower()
    if req_op not in ("getmap", "getlegendgraphic"):
        raise HTTPException(400, "Alleen GetMap en GetLegendGraphic worden ondersteund")

    bron = await run_in_threadpool(
        lambda: _valideer_externe_bron_url(
            row.url,
            strip_ogc_params=_OGC_WMS_PARAMS,
            resolve_dns=True,
            laag_id=laag_id,
            laag_naam=row.naam,
            operatie="WMS",
        )
    )
    wms_params = _bouw_wms_params(row, req_op, bbox, width, height, crs)

    if req_op == "getlegendgraphic":
        cached = _wms_legend_cache.get(laag_id)
        if cached and (time.time() - cached[0]) < WMS_LEGEND_TTL_SEC:
            return Response(
                content=cached[2],
                media_type=cached[1],
                headers={"Cache-Control": "private, max-age=600"},
            )

    max_bytes = _WMS_LEGEND_MAX_BYTES if req_op == "getlegendgraphic" else _WMS_GETMAP_MAX_BYTES
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as client:
        raw_ct, content = await _lees_externe_respons(
            client,
            bron.verbind_url,
            [*bron.basis_params, *wms_params],
            headers=bron.headers,
            extensions=bron.extensions,
            laag_id=laag_id,
            laag_naam=row.naam,
            max_bytes=max_bytes,
            totale_timeout_sec=30.0,
            operatie="WMS",
        )

    if not any(raw_ct.startswith(t) for t in _VALID_WMS_IMAGE_TYPES):
        logger.warning("WMS %s gaf ongeldig content-type '%s' terug", row.naam, raw_ct)
        raise HTTPException(502, f"WMS-server gaf geen geldige afbeelding terug voor {row.naam}")

    if req_op == "getlegendgraphic":
        _wms_legend_cache[laag_id] = (time.time(), raw_ct, content)

    return Response(
        content=content,
        media_type=raw_ct,
        headers={"Cache-Control": "private, max-age=600"},
    )


@router.get("/api/externe-lagen/{laag_id}/feature-info")
async def get_wms_feature_info(
    laag_id: int,
    bbox: str | None = Query(None),
    width: int = Query(101),
    height: int = Query(101),
    i: int = Query(50),
    j: int = Query(50),
    crs: str = Query("EPSG:3857"),
    db: Session = Depends(get_db),
    _limiet: None = Depends(beperk_feature_info),
):
    """Gecontroleerde WMS GetFeatureInfo-proxy: eerst JSON, fallback naar text/plain (#530)."""
    await run_in_threadpool(toegang.vereis_kaartlaag, db, laag_id)
    row = await run_in_threadpool(
        lambda: db.execute(
            text("""
        SELECT id, naam, bron_type, url, typename, srsname, versie, wms_stijl, info_actief, toegang
        FROM externe_kaartlagen
        WHERE id = :id AND actief = true
    """),
            {"id": laag_id},
        ).fetchone()
    )

    if not row:
        raise HTTPException(404, f"Kaartlaag {laag_id} niet gevonden of niet actief")
    if row.bron_type != "WMS":
        raise HTTPException(400, "Kaartlaag is geen WMS-laag")
    if not bool(getattr(row, "info_actief", False)):
        raise HTTPException(400, "Objectinformatie (GetFeatureInfo) is voor deze kaartlaag niet ingeschakeld")
    if not (row.typename or "").strip():
        raise HTTPException(400, "WMS-laag mist typename (LAYERS)")

    bbox_norm = _valideer_bbox(bbox)
    if not (64 <= width <= 2048) or not (64 <= height <= 2048):
        raise HTTPException(400, "Width en height moeten tussen 64 en 2048 liggen")
    if not (0 <= i < width) or not (0 <= j < height):
        raise HTTPException(400, "Klikcoördinaten i en j moeten binnen width en height liggen")
    crs_norm = (crs or "EPSG:3857").strip().upper()
    if crs_norm not in _VALID_WMS_CRS:
        raise HTTPException(400, f"Niet-ondersteund CRS '{crs}'")

    bron = await run_in_threadpool(
        lambda: _valideer_externe_bron_url(
            row.url,
            strip_ogc_params=_OGC_WMS_PARAMS,
            resolve_dns=True,
            laag_id=laag_id,
            laag_naam=row.naam,
            operatie="WMS GetFeatureInfo",
        )
    )

    async with httpx.AsyncClient(timeout=_WMS_FEATURE_INFO_TIMEOUT_SEC, follow_redirects=False) as client:
        json_params = _bouw_wms_feature_info_params(row, bbox_norm, width, height, i, j, crs_norm, "application/json")
        raw_ct, raw_bytes = await _lees_externe_respons(
            client,
            bron.verbind_url,
            [*bron.basis_params, *json_params],
            headers=bron.headers,
            extensions=bron.extensions,
            laag_id=laag_id,
            laag_naam=row.naam,
            max_bytes=_WMS_FEATURE_INFO_MAX_BYTES,
            totale_timeout_sec=_WMS_FEATURE_INFO_TIMEOUT_SEC,
            operatie="WMS GetFeatureInfo",
        )

        if "json" in raw_ct:
            try:
                payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            except ValueError:
                payload = None
            if isinstance(payload, dict) and "exceptions" not in payload and isinstance(payload.get("features"), list):
                features = []
                for idx, feat in enumerate(payload["features"][:10]):
                    if not isinstance(feat, dict):
                        continue
                    props = _filter_wms_eigenschappen(feat.get("properties"))
                    if props:
                        features.append(
                            {
                                "id": str(feat.get("id") or f"object-{idx + 1}"),
                                "eigenschappen": props,
                            }
                        )
                return {
                    "laag_id": laag_id,
                    "laag_naam": row.naam,
                    "formaat": "json",
                    "features": features,
                    "tekst": None,
                }

        # Terugval op text/plain als de WMS-server geen geldige GeoJSON geeft
        text_params = _bouw_wms_feature_info_params(row, bbox_norm, width, height, i, j, crs_norm, "text/plain")
        text_ct, text_bytes = await _lees_externe_respons(
            client,
            bron.verbind_url,
            [*bron.basis_params, *text_params],
            headers=bron.headers,
            extensions=bron.extensions,
            laag_id=laag_id,
            laag_naam=row.naam,
            max_bytes=_WMS_FEATURE_INFO_MAX_BYTES,
            totale_timeout_sec=_WMS_FEATURE_INFO_TIMEOUT_SEC,
            operatie="WMS GetFeatureInfo",
        )

    if "html" in text_ct:
        raise HTTPException(502, f"WMS-server gaf niet-ondersteunde HTML terug voor {row.naam}")

    tekst = text_bytes.decode("utf-8", errors="replace").strip()
    if "ServiceExceptionReport" in tekst or "<ServiceException" in tekst:
        raise HTTPException(502, f"WMS-server meldde een fout bij GetFeatureInfo voor {row.naam}")

    genormaliseerd = tekst.lower()
    if not tekst or "no features were found" in genormaliseerd or genormaliseerd == "search returned no results.":
        schone_tekst = None
    else:
        schone_tekst = tekst[:16000]

    return {
        "laag_id": laag_id,
        "laag_naam": row.naam,
        "formaat": "text",
        "features": [],
        "tekst": schone_tekst,
    }


@router.post("/api/externe-lagen/{laag_id}/buurten")
def get_buurten_voor_feature(laag_id: int, body: BuurtenRequest, db: Session = Depends(get_db)):
    """
    Selecteer CBS-buurten waarvan het zwaartepunt (centroid) binnen de
    gegeven geometrie valt. Dit is preciezer dan ST_Intersects+buffer
    voor kleinere selectie-polygonen zoals woonplaatsen.

    Body: { "wkt": "POLYGON((...))"}  — geometrie in EPSG:4326 (WGS84)
    Backend transformeert naar EPSG:28992 (RD) voor de spatial query.
    """
    # Verifieer dat de laag bestaat en actief is (interne laag zonder rol: 401/403, #254)
    toegang.vereis_kaartlaag(db, laag_id)
    laag = db.execute(
        text("SELECT id, naam FROM externe_kaartlagen WHERE id = :id AND actief = true"), {"id": laag_id}
    ).fetchone()

    if not laag:
        raise HTTPException(404, f"Kaartlaag {laag_id} niet gevonden of niet actief")

    # Centroid-based selectie: een buurt wordt geselecteerd als zijn
    # zwaartepunt binnen de woonplaats-geometrie valt.
    # Dit voorkomt randoverlap-selectie bij kleinere polygonen.
    # WKT komt in WGS84 (4326) vanuit de frontend, transformeer naar RD (28992)
    try:
        rows = db.execute(
            text("""
            SELECT g.id, g.naam
            FROM gebieden g
            JOIN gebiedstypes gt ON g.gebiedstype_id = gt.id
            WHERE gt.code = 'CBS_BUURT'
              AND g.actief = true
              AND ST_Contains(
                    ST_Transform(ST_GeomFromText(:wkt, 4326), 28992),
                    ST_Centroid(g.geom)
              )
            ORDER BY g.naam
        """),
            {"wkt": body.wkt},
        ).fetchall()
    except Exception as e:
        logger.error("Spatial query fout voor laag %d: %s", laag_id, e)
        raise HTTPException(500, "Fout bij uitvoeren van ruimtelijke query")

    buurten = [{"id": r.id, "naam": r.naam} for r in rows]

    return {
        "laag_id": laag_id,
        "laag_naam": laag.naam,
        "buurten": buurten,
        "totaal": len(buurten),
        "methode": "centroid",
    }


# ============================================================================
# Admin CRUD endpoints
# ============================================================================


def _serialiseer_admin_laag(r) -> dict:
    """Zet een database-rij van externe_kaartlagen om naar JSON voor het beheerpaneel."""
    return {
        "id": r.id,
        "naam": r.naam,
        "beschrijving": r.beschrijving,
        "laag_type": r.laag_type,
        "bron_type": r.bron_type,
        "url": r.url,
        "typename": r.typename,
        "srsname": r.srsname,
        "versie": r.versie,
        "filter_type": r.filter_type,
        "filter_waarde": r.filter_waarde,
        "koppel_veld": r.koppel_veld,
        "kleur_lijn": r.kleur_lijn,
        "kleur_fill": r.kleur_fill,
        "opacity": r.opacity,
        "actief": r.actief,
        "volgorde": r.volgorde,
        "groep_naam": r.groep_naam,
        "groep_volgorde": r.groep_volgorde,
        "kompas_thema_naam": r.kompas_thema_naam,
        "gekoppelde_indicatoren": [str(u) for u in (r.gekoppelde_indicatoren or [])],
        "wms_stijl": getattr(r, "wms_stijl", None),
        "info_actief": bool(getattr(r, "info_actief", False)),
        "toegang": r.toegang,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


@admin_router.get("")
def admin_get_alle_lagen(
    db: Session = Depends(get_db),
):
    """Alle externe kaartlagen ophalen (inclusief inactieve) voor admin beheer."""
    rows = db.execute(
        text("""
        SELECT id, naam, beschrijving, laag_type, bron_type,
               url, typename, srsname, versie,
               filter_type, filter_waarde, koppel_veld,
               kleur_lijn, kleur_fill, opacity, actief, volgorde,
               groep_naam, groep_volgorde, kompas_thema_naam,
               gekoppelde_indicatoren, wms_stijl, info_actief, toegang, created_at, updated_at
        FROM externe_kaartlagen
        ORDER BY groep_volgorde, volgorde, naam
    """)
    ).fetchall()

    return {
        "lagen": [_serialiseer_admin_laag(r) for r in rows],
        "totaal": len(rows),
    }


@admin_router.get("/koppelopties")
def admin_get_koppelopties(
    db: Session = Depends(get_db),
):
    """Beschikbare Kompasthema's, bestaande groepsnamen en actieve indicatoren voor kaartlaagkoppeling (#527)."""
    themas = [r[0] for r in db.execute(text("SELECT DISTINCT naam FROM public.kompas_themas ORDER BY naam")).fetchall()]
    groepen = [
        r[0]
        for r in db.execute(
            text(
                "SELECT DISTINCT groep_naam FROM public.externe_kaartlagen "
                "WHERE groep_naam IS NOT NULL AND BTRIM(groep_naam) <> '' ORDER BY groep_naam"
            )
        ).fetchall()
    ]
    ind_rows = db.execute(
        text("""
        SELECT i.uuid::text AS uuid, i.naam, MIN(kt.naam) AS thema
        FROM public.indicatoren i
        LEFT JOIN public.kompas_indicator_mapping kim ON kim.indicator_uuid = i.uuid
        LEFT JOIN public.kompas_onderdelen ko ON ko.id = kim.onderdeel_id
        LEFT JOIN public.kompas_themas kt ON kt.id = ko.thema_id
        WHERE i.is_actief = true
        GROUP BY i.uuid, i.naam
        ORDER BY i.naam
    """)
    ).fetchall()

    return {
        "themas": themas,
        "groepen": groepen,
        "indicatoren": [{"uuid": r.uuid, "naam": r.naam, "thema": r.thema} for r in ind_rows],
    }


@admin_router.put("/volgorde")
def admin_update_volgorde(
    data: KaartlaagVolgordeUpdate,
    db: Session = Depends(get_db),
):
    """Werk groep- en laagvolgordes van externe kaartlagen in één transactie bij (#527)."""
    if not data.items:
        raise HTTPException(400, "Geen volgorde-items opgegeven")

    bijgewerkt = 0
    for item in data.items:
        res = db.execute(
            text("""
                UPDATE externe_kaartlagen
                SET volgorde = :volgorde,
                    groep_volgorde = :groep_volgorde,
                    updated_at = NOW()
                WHERE id = :id
            """),
            {"id": item.id, "volgorde": item.volgorde, "groep_volgorde": item.groep_volgorde},
        )
        bijgewerkt += res.rowcount or 0
    db.commit()

    logger.info("Volgorde externe kaartlagen bijgewerkt (%d rijen)", bijgewerkt)
    return {"bijgewerkt": bijgewerkt, "status": "bijgewerkt"}


@admin_router.post("")
def admin_create_laag(
    data: ExterneKaartlaagCreate,
    db: Session = Depends(get_db),
):
    """Nieuwe externe kaartlaag aanmaken."""
    if data.bron_type in _EXTERNE_HTTP_BRONNEN:
        _valideer_externe_bron_url(data.url, resolve_dns=True, gebruik_dns_cache=False)

    result = db.execute(
        text("""
        INSERT INTO externe_kaartlagen
            (naam, beschrijving, laag_type, bron_type, url, typename,
             srsname, versie, filter_type, filter_waarde, koppel_veld,
             kleur_lijn, kleur_fill, opacity, actief, volgorde,
             groep_naam, groep_volgorde, kompas_thema_naam, gekoppelde_indicatoren, wms_stijl, info_actief, toegang)
        VALUES
            (:naam, :beschrijving, :laag_type, :bron_type, :url, :typename,
             :srsname, :versie, :filter_type, :filter_waarde, :koppel_veld,
             :kleur_lijn, :kleur_fill, :opacity, :actief, :volgorde,
             :groep_naam, :groep_volgorde, :kompas_thema_naam, CAST(:gekoppelde_indicatoren AS uuid[]), :wms_stijl, :info_actief, :toegang)
        RETURNING id
    """),
        {
            "naam": data.naam,
            "beschrijving": data.beschrijving,
            "laag_type": data.laag_type,
            "bron_type": data.bron_type,
            "url": data.url,
            "typename": data.typename,
            "srsname": data.srsname,
            "versie": data.versie,
            "filter_type": data.filter_type,
            "filter_waarde": data.filter_waarde,
            "koppel_veld": data.koppel_veld,
            "kleur_lijn": data.kleur_lijn,
            "kleur_fill": data.kleur_fill,
            "opacity": data.opacity,
            "actief": data.actief,
            "volgorde": data.volgorde,
            "groep_naam": data.groep_naam,
            "groep_volgorde": data.groep_volgorde,
            "kompas_thema_naam": data.kompas_thema_naam,
            "gekoppelde_indicatoren": [str(u) for u in data.gekoppelde_indicatoren],
            "wms_stijl": data.wms_stijl,
            "info_actief": bool(data.info_actief),
            "toegang": data.toegang,
        },
    )
    new_id = result.fetchone()[0]
    db.commit()

    # Invalideer cache voor nieuwe laag
    _wfs_cache.pop(new_id, None)
    _wms_legend_cache.pop(new_id, None)

    logger.info("Nieuwe externe laag aangemaakt: [%d] %s", new_id, data.naam)
    return {"id": new_id, "naam": data.naam, "status": "aangemaakt"}


@admin_router.put("/{laag_id}")
def admin_update_laag(
    laag_id: int,
    data: ExterneKaartlaagUpdate,
    db: Session = Depends(get_db),
):
    """Bestaande externe kaartlaag bijwerken."""
    # Verifieer dat laag bestaat
    existing = db.execute(
        text("SELECT id, bron_type, url FROM externe_kaartlagen WHERE id = :id"), {"id": laag_id}
    ).fetchone()
    if not existing:
        raise HTTPException(404, f"Kaartlaag {laag_id} niet gevonden")

    effectief_bron_type = data.bron_type or existing.bron_type
    moet_url_valideren = effectief_bron_type in _EXTERNE_HTTP_BRONNEN and (
        data.url is not None or data.bron_type is not None
    )
    if moet_url_valideren:
        te_valideren_url = data.url if data.url is not None else (existing.url or "")
        _valideer_externe_bron_url(te_valideren_url, resolve_dns=True, gebruik_dns_cache=False)

    # Dynamische update query opbouwen
    updates = ["updated_at = NOW()"]
    params = {"id": laag_id}

    # Veilig: alleen expliciete velden, geen string-concatenatie met user input
    allowed_fields = {
        "naam",
        "beschrijving",
        "laag_type",
        "bron_type",
        "url",
        "typename",
        "srsname",
        "versie",
        "filter_type",
        "filter_waarde",
        "koppel_veld",
        "kleur_lijn",
        "kleur_fill",
        "opacity",
        "actief",
        "volgorde",
        "groep_volgorde",
        "info_actief",
        "toegang",
    }
    for field_name in allowed_fields:
        value = getattr(data, field_name, None)
        if value is not None:
            updates.append(f"{field_name} = :{field_name}")
            params[field_name] = value

    if effectief_bron_type and effectief_bron_type not in _INFO_BRONTYPES:
        if "info_actief" in params:
            params["info_actief"] = False
        elif data.bron_type is not None:
            updates.append("info_actief = :info_actief")
            params["info_actief"] = False

    # Nullable velden die expliciet gewist mogen worden (null of lege lijst via model_fields_set)
    for nullable_text_field in ("groep_naam", "kompas_thema_naam", "wms_stijl"):
        if nullable_text_field in data.model_fields_set:
            updates.append(f"{nullable_text_field} = :{nullable_text_field}")
            params[nullable_text_field] = getattr(data, nullable_text_field)

    if "gekoppelde_indicatoren" in data.model_fields_set:
        updates.append("gekoppelde_indicatoren = CAST(:gekoppelde_indicatoren AS uuid[])")
        params["gekoppelde_indicatoren"] = [str(u) for u in (data.gekoppelde_indicatoren or [])]

    if len(updates) <= 1:
        raise HTTPException(400, "Geen velden om bij te werken")

    query = f"UPDATE externe_kaartlagen SET {', '.join(updates)} WHERE id = :id RETURNING id"
    db.execute(text(query), params)
    db.commit()

    # Invalideer cache voor deze laag
    _wfs_cache.pop(laag_id, None)
    _wms_legend_cache.pop(laag_id, None)

    logger.info("Externe laag %d bijgewerkt", laag_id)
    return {"id": laag_id, "status": "bijgewerkt"}


@admin_router.delete("/{laag_id}")
def admin_delete_laag(
    laag_id: int,
    db: Session = Depends(get_db),
):
    """Externe kaartlaag verwijderen."""
    result = db.execute(text("DELETE FROM externe_kaartlagen WHERE id = :id RETURNING id, naam"), {"id": laag_id})
    row = result.fetchone()
    db.commit()

    if not row:
        raise HTTPException(404, f"Kaartlaag {laag_id} niet gevonden")

    # Cache opruimen
    _wfs_cache.pop(laag_id, None)
    _wms_legend_cache.pop(laag_id, None)

    logger.info("Externe laag verwijderd: [%d] %s", row.id, row.naam)
    return {"id": row.id, "naam": row.naam, "status": "verwijderd"}


# ============================================================================
# Admin: Lokale bestanden beheer
# ============================================================================


@admin_router.get("/lokale-bestanden")
def admin_lokale_bestanden():
    """Lijst beschikbare bestanden in data-upload/ met metadata."""
    import fiona

    if not DATA_UPLOAD_DIR.exists():
        return {"bestanden": [], "totaal": 0}

    bestanden = []
    for f in sorted(DATA_UPLOAD_DIR.iterdir()):
        if f.suffix.lower() in (".gpkg", ".geojson", ".json") and f.is_file():
            try:
                layers = fiona.listlayers(str(f))
                # Haal metadata van eerste layer
                with fiona.open(str(f), layer=layers[0]) as src:
                    bestanden.append(
                        {
                            "bestandsnaam": f.name,
                            "grootte_kb": round(f.stat().st_size / 1024, 1),
                            "layers": layers,
                            "features": len(src),
                            "crs": str(src.crs) if src.crs else None,
                            "geometry_type": src.schema.get("geometry", "onbekend"),
                        }
                    )
            except Exception as e:
                logger.warning("Kan bestand %s niet lezen: %s", f.name, e)
                bestanden.append(
                    {
                        "bestandsnaam": f.name,
                        "grootte_kb": round(f.stat().st_size / 1024, 1),
                        "fout": "Niet leesbaar als geo-bestand (details in de serverlog)",
                    }
                )

    return {"bestanden": bestanden, "totaal": len(bestanden)}


@admin_router.post("/upload")
def admin_upload_bestand(  # def: fiona en schrijven blokkeren, dus in de threadpool (#68)
    bestand: UploadFile = File(...),
):
    """Upload een GPKG of GeoJSON bestand naar data-upload/."""
    import fiona

    # Valideer bestandstype
    allowed = {".gpkg", ".geojson", ".json"}
    suffix = Path(bestand.filename).suffix.lower()
    if suffix not in allowed:
        raise HTTPException(400, f"Bestandstype '{suffix}' niet toegestaan. Gebruik: {', '.join(allowed)}")

    # Veilige bestandsnaam (geen pad-traversal)
    safe_name = Path(bestand.filename).name
    if not safe_name or safe_name.startswith("."):
        raise HTTPException(400, "Ongeldige bestandsnaam")

    filepath = DATA_UPLOAD_DIR / safe_name
    # Geen stille overschrijving (#201): een kaartlaag kan naar dit bestand verwijzen
    if filepath.exists():
        raise HTTPException(409, f"Er staat al een bestand '{safe_name}'. Kies een andere naam of verwijder het eerst.")

    # In stukken naar een tijdelijk bestand schrijven, afbreken boven 50 MB (#201):
    # niet het hele bestand in het geheugen
    MAX_SIZE = 50 * 1024 * 1024
    DATA_UPLOAD_DIR.mkdir(exist_ok=True)
    # Eigen tijdelijke map met de echte naam: GeoJSON ontleent de laagnaam aan de bestandsnaam
    tijdelijke_map = DATA_UPLOAD_DIR / f".upload-{uuid.uuid4().hex}"
    tijdelijke_map.mkdir()
    tijdelijk = tijdelijke_map / safe_name
    grootte = 0
    try:
        with tijdelijk.open("wb") as uit:
            while blok := bestand.file.read(1024 * 1024):
                grootte += len(blok)
                if grootte > MAX_SIZE:
                    raise HTTPException(413, f"Bestand te groot (max {MAX_SIZE // (1024 * 1024)}MB)")
                uit.write(blok)

        # Valideer dat fiona het kan lezen
        try:
            layers = fiona.listlayers(str(tijdelijk))
            with fiona.open(str(tijdelijk), layer=layers[0]) as src:
                meta = {
                    "bestandsnaam": safe_name,
                    "grootte_kb": round(grootte / 1024, 1),
                    "layers": layers,
                    "features": len(src),
                    "crs": str(src.crs) if src.crs else None,
                    "geometry_type": src.schema.get("geometry", "onbekend"),
                }
        except Exception as e:
            logger.warning("Upload %s niet leesbaar als geo-bestand: %s", safe_name, e)
            raise HTTPException(400, "Bestand kon niet geopend worden als geo-bestand (GPKG of GeoJSON).")

        # os.link faalt als de naam intussen bestaat: ook dan niet overschrijven
        try:
            os.link(tijdelijk, filepath)
        except FileExistsError:
            raise HTTPException(
                409, f"Er staat al een bestand '{safe_name}'. Kies een andere naam of verwijder het eerst."
            )
    finally:
        shutil.rmtree(tijdelijke_map, ignore_errors=True)  # ook eventuele hulpbestanden van GDAL

    logger.info("Bestand geüpload: %s (%d features, %s)", safe_name, meta["features"], meta["crs"])
    return {"status": "geüpload", **meta}


# ============================================================================
# RD → WGS84 transformatie (EPSG:28992 → EPSG:4326)
# ============================================================================


def _transform_rd_to_wgs84(geojson: dict) -> dict:
    """
    Transformeer GeoJSON coördinaten van Rijksdriehoek (EPSG:28992) naar WGS84 (EPSG:4326).
    Gebruikt de benaderingsformules van Schreutelkamp & Strang (2009).
    Nauwkeurigheid: ~1m (voldoende voor visualisatie).
    """
    # Referentiepunt Amersfoort
    X0 = 155000.0
    Y0 = 463000.0
    PHI0 = 52.15517440
    LAM0 = 5.38720621

    # Coëfficiënten latitude (Kp)
    Kp = [
        (0, 1, 3235.65389),
        (2, 0, -32.58297),
        (0, 2, -0.24750),
        (2, 1, -0.84978),
        (0, 3, -0.06550),
        (2, 2, -0.01709),
        (1, 0, -0.00738),
        (4, 0, 0.00530),
        (2, 3, -0.00039),
        (4, 1, 0.00033),
        (1, 1, -0.00012),
    ]

    # Coëfficiënten longitude (Kq)
    Kq = [
        (1, 0, 5260.52916),
        (1, 1, 105.94684),
        (1, 2, 2.45656),
        (3, 0, -0.81885),
        (1, 3, 0.05594),
        (3, 1, -0.05607),
        (0, 1, 0.01199),
        (3, 2, -0.00256),
        (1, 4, 0.00128),
        (0, 2, 0.00022),
        (2, 0, -0.00022),
        (5, 0, 0.00026),
    ]

    def rd_to_wgs84(x: float, y: float):
        dx = 1e-5 * (x - X0)
        dy = 1e-5 * (y - Y0)

        phi = PHI0
        for p, q, k in Kp:
            phi += k * (dx**p) * (dy**q) / 3600.0

        lam = LAM0
        for p, q, k in Kq:
            lam += k * (dx**p) * (dy**q) / 3600.0

        return [round(lam, 7), round(phi, 7)]

    def transform_coords(coords):
        """Recursief coördinaten transformeren."""
        if not coords:
            return coords
        # Diepste niveau: [x, y]
        if isinstance(coords[0], (int, float)):
            return rd_to_wgs84(coords[0], coords[1])
        return [transform_coords(c) for c in coords]

    # Features transformeren
    features = geojson.get("features", [])
    for feature in features:
        geom = feature.get("geometry")
        if geom and "coordinates" in geom:
            geom["coordinates"] = transform_coords(geom["coordinates"])

    return geojson
