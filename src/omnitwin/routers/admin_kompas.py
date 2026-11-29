"""Beheer-API voor Kompasprofielen, hiërarchieboom, indicatorkoppelingen en A–E labeldrempels (#501)."""

from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from omnitwin.database import get_db
from omnitwin.routers.auth import vereis_admin

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/admin/kompas",
    tags=["Admin - Kompas"],
    dependencies=[Depends(vereis_admin)],
)

_CLASSIFICATIES = frozenset({"zscore", "percentiel_8", "label_ae"})
_LABELS_VOLGORDE = ("A", "B", "C", "D", "E")
_NIVEAU_CONFIG = {
    "titel": ("kompas_titels", "kompas_themas", "titel_id"),
    "thema": ("kompas_themas", "kompas_onderdelen", "thema_id"),
    "onderdeel": ("kompas_onderdelen", "kompas_indicator_mapping", "onderdeel_id"),
}


# ─── Pydantic Modellen ──────────────────────────────────────────────────────


class KompasProfielCreate(BaseModel):
    naam: str = Field(..., min_length=1, max_length=150)
    beschrijving: str | None = Field(None, max_length=1000)
    icoon: str = Field("🌍", min_length=1, max_length=50)
    classificatie: Literal["zscore", "percentiel_8", "label_ae"] = "zscore"
    is_actief: bool = True
    is_standaard: bool = False

    @field_validator("naam", "icoon")
    @classmethod
    def strip_verplicht(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Waarde mag niet leeg zijn")
        return s


class KompasProfielUpdate(BaseModel):
    naam: str | None = Field(None, min_length=1, max_length=150)
    beschrijving: str | None = Field(None, max_length=1000)
    icoon: str | None = Field(None, min_length=1, max_length=50)
    classificatie: Literal["zscore", "percentiel_8", "label_ae"] | None = None
    is_actief: bool | None = None
    is_standaard: bool | None = None

    @field_validator("naam", "icoon")
    @classmethod
    def strip_optioneel(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Waarde mag niet leeg zijn")
        return s


class KnoopCreate(BaseModel):
    naam: str = Field(..., min_length=1, max_length=150)
    kleur: str | None = Field(None, max_length=7)
    volgorde: int = 0

    @field_validator("naam")
    @classmethod
    def strip_naam(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Naam mag niet leeg zijn")
        return s


class KnoopUpdate(BaseModel):
    naam: str | None = Field(None, min_length=1, max_length=150)
    kleur: str | None = Field(None, max_length=7)
    volgorde: int | None = None

    @field_validator("naam")
    @classmethod
    def strip_naam(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("Naam mag niet leeg zijn")
        return s


class IndicatorKoppelingCreate(BaseModel):
    indicator_uuid: UUID
    weging: float = Field(1.0, ge=0.0, le=100.0)
    is_actueel: bool = True


class IndicatorKoppelingUpdate(BaseModel):
    weging: float | None = Field(None, ge=0.0, le=100.0)
    is_actueel: bool | None = None


class LabelBand(BaseModel):
    label: Literal["A", "B", "C", "D", "E"]
    ondergrens: float | None = None
    bovengrens: float | None = None


class IndicatorLabelsUpdate(BaseModel):
    labels: list[LabelBand] = Field(..., min_length=5, max_length=5)
    bron: str | None = Field(None, max_length=300)
    opmerking: str | None = Field(None, max_length=500)


def valideer_labelbanden(banden: list[LabelBand]) -> list[str]:
    """Valideer A–E labelbanden (geen overlap) en geef eventuele gat-waarschuwingen terug."""
    labels_gezien = [b.label for b in banden]
    if set(labels_gezien) != set(_LABELS_VOLGORDE) or len(labels_gezien) != 5:
        raise HTTPException(422, "Exact de vijf labels A, B, C, D en E zijn vereist")

    geordend = []
    for b in banden:
        if b.ondergrens is not None and b.bovengrens is not None and b.ondergrens >= b.bovengrens:
            raise HTTPException(422, f"Label {b.label}: ondergrens moet kleiner zijn dan bovengrens")
        o = b.ondergrens if b.ondergrens is not None else float("-inf")
        bv = b.bovengrens if b.bovengrens is not None else float("inf")
        geordend.append((o, bv, b.label))

    geordend.sort(key=lambda item: (item[0], item[1]))
    waarschuwingen: list[str] = []
    for (_o1, b1, l1), (o2, _b2, l2) in zip(geordend[:-1], geordend[1:], strict=True):
        if b1 > o2:
            raise HTTPException(422, f"Banden van label {l1} en {l2} overlappen elkaar")
        if b1 < o2:
            waarschuwingen.append(f"Gat tussen {l1} ({b1}) en {l2} ({o2})")
    return waarschuwingen


# ─── Profielbeheer ──────────────────────────────────────────────────────────


@router.get("/configuraties")
def lijst_profielen(db: Session = Depends(get_db)):
    """Alle Kompasprofielen (inclusief inactieve) met statistieken voor Beheer."""
    rows = db.execute(
        text(
            """
            SELECT
                kc.id,
                kc.naam,
                kc.beschrijving,
                kc.is_standaard,
                kc.is_actief,
                kc.icoon,
                kc.classificatie,
                COUNT(DISTINCT kt.id) AS aantal_titels,
                COUNT(DISTINCT kth.id) AS aantal_themas,
                COUNT(DISTINCT ko.id) AS aantal_onderdelen,
                COUNT(DISTINCT kim.indicator_uuid) AS aantal_indicatoren
            FROM public.kompas_configuraties kc
            LEFT JOIN public.kompas_titels kt ON kt.config_id = kc.id
            LEFT JOIN public.kompas_themas kth ON kth.titel_id = kt.id
            LEFT JOIN public.kompas_onderdelen ko ON ko.thema_id = kth.id
            LEFT JOIN public.kompas_indicator_mapping kim ON kim.config_id = kc.id
            GROUP BY kc.id, kc.naam, kc.beschrijving, kc.is_standaard, kc.is_actief, kc.icoon, kc.classificatie
            ORDER BY kc.is_standaard DESC, kc.id ASC
            """
        )
    ).fetchall()

    return {
        "configuraties": [
            {
                "id": r.id,
                "naam": r.naam,
                "beschrijving": r.beschrijving,
                "is_standaard": bool(r.is_standaard),
                "is_actief": bool(r.is_actief),
                "icoon": r.icoon or "🌍",
                "classificatie": r.classificatie or "zscore",
                "aantal_titels": r.aantal_titels,
                "aantal_themas": r.aantal_themas,
                "aantal_onderdelen": r.aantal_onderdelen,
                "aantal_indicatoren": r.aantal_indicatoren,
            }
            for r in rows
        ]
    }


@router.post("/configuraties", status_code=201)
def maak_profiel(data: KompasProfielCreate, db: Session = Depends(get_db)):
    """Nieuw Kompasprofiel aanmaken."""
    bestaat = db.execute(
        text("SELECT id FROM public.kompas_configuraties WHERE LOWER(naam) = LOWER(:naam)"),
        {"naam": data.naam},
    ).fetchone()
    if bestaat:
        raise HTTPException(409, f"Er bestaat al een profiel met naam '{data.naam}'")

    if data.is_standaard:
        if not data.is_actief:
            raise HTTPException(422, "Het standaardprofiel moet actief zijn")
        db.execute(text("UPDATE public.kompas_configuraties SET is_standaard = false"))

    row = db.execute(
        text(
            """
            INSERT INTO public.kompas_configuraties (naam, beschrijving, icoon, classificatie, is_actief, is_standaard)
            VALUES (:naam, :beschrijving, :icoon, :classificatie, :is_actief, :is_standaard)
            RETURNING id, naam, classificatie, is_standaard, is_actief
            """
        ),
        {
            "naam": data.naam,
            "beschrijving": data.beschrijving,
            "icoon": data.icoon,
            "classificatie": data.classificatie,
            "is_actief": data.is_actief,
            "is_standaard": data.is_standaard,
        },
    ).fetchone()
    db.commit()
    return {
        "id": row.id,
        "naam": row.naam,
        "classificatie": row.classificatie,
        "is_standaard": bool(row.is_standaard),
        "is_actief": bool(row.is_actief),
    }


@router.put("/configuraties/{config_id}")
def werk_profiel_bij(config_id: int, data: KompasProfielUpdate, db: Session = Depends(get_db)):
    """Bestaand Kompasprofiel bijwerken."""
    huidig = db.execute(
        text("SELECT id, naam, is_standaard, is_actief FROM public.kompas_configuraties WHERE id = :id"),
        {"id": config_id},
    ).fetchone()
    if not huidig:
        raise HTTPException(404, f"Kompasprofiel {config_id} niet gevonden")

    if data.naam and data.naam.lower() != huidig.naam.lower():
        dubbel = db.execute(
            text("SELECT id FROM public.kompas_configuraties WHERE LOWER(naam) = LOWER(:naam) AND id <> :id"),
            {"naam": data.naam, "id": config_id},
        ).fetchone()
        if dubbel:
            raise HTTPException(409, f"Er bestaat al een profiel met naam '{data.naam}'")

    nieuw_actief = data.is_actief if data.is_actief is not None else bool(huidig.is_actief)
    nieuw_standaard = data.is_standaard if data.is_standaard is not None else bool(huidig.is_standaard)

    if huidig.is_standaard and data.is_standaard is False:
        raise HTTPException(422, "Kies eerst een ander standaardprofiel voordat je deze uitvinkt")
    if nieuw_standaard and not nieuw_actief:
        raise HTTPException(422, "Het standaardprofiel moet actief zijn")

    if data.is_standaard is True:
        db.execute(
            text("UPDATE public.kompas_configuraties SET is_standaard = false WHERE id <> :id"),
            {"id": config_id},
        )

    updates = ["updated_at = CURRENT_TIMESTAMP"]
    params: dict[str, object] = {"id": config_id}
    for veld in ("naam", "icoon", "classificatie", "is_actief", "is_standaard"):
        val = getattr(data, veld)
        if val is not None:
            updates.append(f"{veld} = :{veld}")
            params[veld] = val
    if "beschrijving" in data.model_fields_set:
        updates.append("beschrijving = :beschrijving")
        params["beschrijving"] = data.beschrijving

    db.execute(text(f"UPDATE public.kompas_configuraties SET {', '.join(updates)} WHERE id = :id"), params)
    db.commit()
    return {"id": config_id, "status": "bijgewerkt"}


# ─── Hiërarchie-knopen & indicatorkoppelingen ───────────────────────────────


@router.post("/configuraties/{config_id}/titels", status_code=201)
def voeg_titel_toe(config_id: int, data: KnoopCreate, db: Session = Depends(get_db)):
    """Voeg een hoofdtitel/kwadrant toe aan een Kompasprofiel."""
    profiel = db.execute(
        text("SELECT id FROM public.kompas_configuraties WHERE id = :id"), {"id": config_id}
    ).fetchone()
    if not profiel:
        raise HTTPException(404, f"Kompasprofiel {config_id} niet gevonden")

    bestaat = db.execute(
        text("SELECT id FROM public.kompas_titels WHERE config_id = :cid AND LOWER(naam) = LOWER(:naam)"),
        {"cid": config_id, "naam": data.naam},
    ).fetchone()
    if bestaat:
        raise HTTPException(409, f"Titel '{data.naam}' bestaat al in dit profiel")

    row = db.execute(
        text(
            "INSERT INTO public.kompas_titels (naam, kleur, volgorde, config_id) "
            "VALUES (:naam, COALESCE(:kleur, '#3B82F6'), :volgorde, :cid) RETURNING id, naam"
        ),
        {"naam": data.naam, "kleur": data.kleur, "volgorde": data.volgorde, "cid": config_id},
    ).fetchone()
    db.commit()
    return {"id": row.id, "naam": row.naam, "type": "titel"}


@router.post("/titels/{titel_id}/themas", status_code=201)
def voeg_thema_toe(titel_id: int, data: KnoopCreate, db: Session = Depends(get_db)):
    """Voeg een thema toe onder een titel."""
    titel = db.execute(text("SELECT id FROM public.kompas_titels WHERE id = :id"), {"id": titel_id}).fetchone()
    if not titel:
        raise HTTPException(404, f"Titel {titel_id} niet gevonden")

    bestaat = db.execute(
        text("SELECT id FROM public.kompas_themas WHERE titel_id = :tid AND LOWER(naam) = LOWER(:naam)"),
        {"tid": titel_id, "naam": data.naam},
    ).fetchone()
    if bestaat:
        raise HTTPException(409, f"Thema '{data.naam}' bestaat al onder deze titel")

    row = db.execute(
        text(
            "INSERT INTO public.kompas_themas (naam, volgorde, titel_id) "
            "VALUES (:naam, :volgorde, :tid) RETURNING id, naam"
        ),
        {"naam": data.naam, "volgorde": data.volgorde, "tid": titel_id},
    ).fetchone()
    db.commit()
    return {"id": row.id, "naam": row.naam, "type": "thema"}


@router.post("/themas/{thema_id}/onderdelen", status_code=201)
def voeg_onderdeel_toe(thema_id: int, data: KnoopCreate, db: Session = Depends(get_db)):
    """Voeg een onderdeel toe onder een thema."""
    thema = db.execute(text("SELECT id FROM public.kompas_themas WHERE id = :id"), {"id": thema_id}).fetchone()
    if not thema:
        raise HTTPException(404, f"Thema {thema_id} niet gevonden")

    bestaat = db.execute(
        text("SELECT id FROM public.kompas_onderdelen WHERE thema_id = :tid AND LOWER(naam) = LOWER(:naam)"),
        {"tid": thema_id, "naam": data.naam},
    ).fetchone()
    if bestaat:
        raise HTTPException(409, f"Onderdeel '{data.naam}' bestaat al onder dit thema")

    row = db.execute(
        text(
            "INSERT INTO public.kompas_onderdelen (naam, volgorde, thema_id) "
            "VALUES (:naam, :volgorde, :tid) RETURNING id, naam"
        ),
        {"naam": data.naam, "volgorde": data.volgorde, "tid": thema_id},
    ).fetchone()
    db.commit()
    return {"id": row.id, "naam": row.naam, "type": "onderdeel"}


@router.put("/knopen/{niveau}/{knoop_id}")
def werk_knoop_bij(
    niveau: Literal["titel", "thema", "onderdeel"],
    knoop_id: int,
    data: KnoopUpdate,
    db: Session = Depends(get_db),
):
    """Hernoem of herorden een titel, thema of onderdeel."""
    tabel, _, _ = _NIVEAU_CONFIG[niveau]
    huidig = db.execute(text(f"SELECT id FROM public.{tabel} WHERE id = :id"), {"id": knoop_id}).fetchone()
    if not huidig:
        raise HTTPException(404, f"{niveau.capitalize()} {knoop_id} niet gevonden")

    updates = []
    params: dict[str, object] = {"id": knoop_id}
    if data.naam is not None:
        updates.append("naam = :naam")
        params["naam"] = data.naam
    if data.volgorde is not None:
        updates.append("volgorde = :volgorde")
        params["volgorde"] = data.volgorde
    if niveau == "titel" and data.kleur is not None:
        updates.append("kleur = :kleur")
        params["kleur"] = data.kleur

    if not updates:
        raise HTTPException(400, "Geen velden om bij te werken")

    db.execute(text(f"UPDATE public.{tabel} SET {', '.join(updates)} WHERE id = :id"), params)
    db.commit()
    return {"id": knoop_id, "niveau": niveau, "status": "bijgewerkt"}


@router.delete("/knopen/{niveau}/{knoop_id}")
def verwijder_knoop(
    niveau: Literal["titel", "thema", "onderdeel"],
    knoop_id: int,
    db: Session = Depends(get_db),
):
    """Verwijder een lege titel, thema of onderdeel."""
    tabel, kind_tabel, ouder_kolom = _NIVEAU_CONFIG[niveau]
    huidig = db.execute(text(f"SELECT id FROM public.{tabel} WHERE id = :id"), {"id": knoop_id}).fetchone()
    if not huidig:
        raise HTTPException(404, f"{niveau.capitalize()} {knoop_id} niet gevonden")

    kinderen = db.execute(
        text(f"SELECT COUNT(*) FROM public.{kind_tabel} WHERE {ouder_kolom} = :id"),
        {"id": knoop_id},
    ).scalar()
    if kinderen and kinderen > 0:
        raise HTTPException(409, f"Verwijder eerst de onderliggende items van dit {niveau}")

    db.execute(text(f"DELETE FROM public.{tabel} WHERE id = :id"), {"id": knoop_id})
    db.commit()
    return {"id": knoop_id, "niveau": niveau, "status": "verwijderd"}


@router.post("/onderdelen/{onderdeel_id}/indicatoren", status_code=201)
def koppel_indicator(onderdeel_id: int, data: IndicatorKoppelingCreate, db: Session = Depends(get_db)):
    """Koppel een indicator aan een onderdeel binnen hetzelfde Kompasprofiel."""
    pad = db.execute(
        text(
            """
            SELECT ko.id, kt.config_id
            FROM public.kompas_onderdelen ko
            JOIN public.kompas_themas kth ON ko.thema_id = kth.id
            JOIN public.kompas_titels kt ON kth.titel_id = kt.id
            WHERE ko.id = :oid
            """
        ),
        {"oid": onderdeel_id},
    ).fetchone()
    if not pad:
        raise HTTPException(404, f"Onderdeel {onderdeel_id} niet gevonden")

    ind = db.execute(
        text("SELECT uuid, naam FROM public.indicatoren WHERE uuid = :u"),
        {"u": str(data.indicator_uuid)},
    ).fetchone()
    if not ind:
        raise HTTPException(404, "Indicator niet gevonden")

    bestaat = db.execute(
        text(
            "SELECT id FROM public.kompas_indicator_mapping "
            "WHERE config_id = :cid AND onderdeel_id = :oid AND indicator_uuid = :u"
        ),
        {"cid": pad.config_id, "oid": onderdeel_id, "u": str(data.indicator_uuid)},
    ).fetchone()
    if bestaat:
        raise HTTPException(409, "Deze indicator is al gekoppeld aan dit onderdeel")

    db.execute(
        text(
            "INSERT INTO public.kompas_indicator_mapping (config_id, indicator_uuid, onderdeel_id, weging, is_actueel) "
            "VALUES (:cid, :u, :oid, :weging, :is_actueel)"
        ),
        {
            "cid": pad.config_id,
            "u": str(data.indicator_uuid),
            "oid": onderdeel_id,
            "weging": data.weging,
            "is_actueel": data.is_actueel,
        },
    )
    db.commit()
    return {
        "config_id": pad.config_id,
        "onderdeel_id": onderdeel_id,
        "indicator_uuid": str(data.indicator_uuid),
        "naam": ind.naam,
        "status": "gekoppeld",
    }


@router.put("/koppelingen/{onderdeel_id}/{indicator_uuid}")
def werk_koppeling_bij(
    onderdeel_id: int,
    indicator_uuid: UUID,
    data: IndicatorKoppelingUpdate,
    db: Session = Depends(get_db),
):
    """Weging of actueel-status van een gekoppelde indicator aanpassen."""
    updates = []
    params: dict[str, object] = {"oid": onderdeel_id, "u": str(indicator_uuid)}
    if data.weging is not None:
        updates.append("weging = :weging")
        params["weging"] = data.weging
    if data.is_actueel is not None:
        updates.append("is_actueel = :is_actueel")
        params["is_actueel"] = data.is_actueel
    if not updates:
        raise HTTPException(400, "Geen velden om bij te werken")

    res = db.execute(
        text(
            f"UPDATE public.kompas_indicator_mapping SET {', '.join(updates)} "
            "WHERE onderdeel_id = :oid AND indicator_uuid = :u RETURNING id"
        ),
        params,
    ).fetchone()
    if not res:
        raise HTTPException(404, "Koppeling niet gevonden")
    db.commit()
    return {"onderdeel_id": onderdeel_id, "indicator_uuid": str(indicator_uuid), "status": "bijgewerkt"}


@router.delete("/koppelingen/{onderdeel_id}/{indicator_uuid}")
def ontkoppel_indicator(onderdeel_id: int, indicator_uuid: UUID, db: Session = Depends(get_db)):
    """Ontkoppel een indicator van een onderdeel."""
    res = db.execute(
        text(
            "DELETE FROM public.kompas_indicator_mapping WHERE onderdeel_id = :oid AND indicator_uuid = :u RETURNING id"
        ),
        {"oid": onderdeel_id, "u": str(indicator_uuid)},
    ).fetchone()
    if not res:
        raise HTTPException(404, "Koppeling niet gevonden")
    db.commit()
    return {"onderdeel_id": onderdeel_id, "indicator_uuid": str(indicator_uuid), "status": "ontkoppeld"}


# ─── A–E Labeldrempels ──────────────────────────────────────────────────────


@router.get("/indicatoren/{indicator_uuid}/labels")
def haal_indicator_labels_op(indicator_uuid: UUID, db: Session = Depends(get_db)):
    """Haal opgeslagen A–E labeldrempels voor een indicator op."""
    ind = db.execute(
        text("SELECT uuid::text AS uuid, naam, eenheid FROM public.indicatoren WHERE uuid = :u"),
        {"u": str(indicator_uuid)},
    ).fetchone()
    if not ind:
        raise HTTPException(404, "Indicator niet gevonden")

    rows = db.execute(
        text(
            "SELECT label, ondergrens, bovengrens, bron, opmerking "
            "FROM public.indicator_labels WHERE indicator_uuid = :u ORDER BY label ASC"
        ),
        {"u": str(indicator_uuid)},
    ).fetchall()

    return {
        "indicator_uuid": ind.uuid,
        "naam": ind.naam,
        "eenheid": ind.eenheid,
        "heeft_drempels": len(rows) > 0,
        "bron": rows[0].bron if rows else None,
        "opmerking": rows[0].opmerking if rows else None,
        "labels": [
            {
                "label": r.label,
                "ondergrens": float(r.ondergrens) if r.ondergrens is not None else None,
                "bovengrens": float(r.bovengrens) if r.bovengrens is not None else None,
            }
            for r in rows
        ],
    }


@router.put("/indicatoren/{indicator_uuid}/labels")
def sla_indicator_labels_op(indicator_uuid: UUID, data: IndicatorLabelsUpdate, db: Session = Depends(get_db)):
    """Sla A–E labeldrempels op voor een indicator (overschrijft bestaande drempels)."""
    ind = db.execute(
        text("SELECT uuid FROM public.indicatoren WHERE uuid = :u"),
        {"u": str(indicator_uuid)},
    ).fetchone()
    if not ind:
        raise HTTPException(404, "Indicator niet gevonden")

    waarschuwingen = valideer_labelbanden(data.labels)
    bron_tekst = (data.bron or "").strip() or "Handmatig in Beheer"
    opmerking_tekst = (data.opmerking or "").strip() or None

    for b in data.labels:
        db.execute(
            text(
                """
                INSERT INTO public.indicator_labels (indicator_uuid, label, ondergrens, bovengrens, bron, opmerking)
                VALUES (:u, :label, :ondergrens, :bovengrens, :bron, :opmerking)
                ON CONFLICT (indicator_uuid, label) DO UPDATE
                SET ondergrens = EXCLUDED.ondergrens,
                    bovengrens = EXCLUDED.bovengrens,
                    bron = EXCLUDED.bron,
                    opmerking = EXCLUDED.opmerking,
                    bijgewerkt = now()
                """
            ),
            {
                "u": str(indicator_uuid),
                "label": b.label,
                "ondergrens": b.ondergrens,
                "bovengrens": b.bovengrens,
                "bron": bron_tekst,
                "opmerking": opmerking_tekst,
            },
        )
    db.commit()
    return {
        "indicator_uuid": str(indicator_uuid),
        "status": "opgeslagen",
        "waarschuwingen": waarschuwingen,
    }


@router.delete("/indicatoren/{indicator_uuid}/labels")
def verwijder_indicator_labels(indicator_uuid: UUID, db: Session = Depends(get_db)):
    """Verwijder handmatige drempels zodat voorlopige kwintielen weer worden gebruikt."""
    db.execute(
        text("DELETE FROM public.indicator_labels WHERE indicator_uuid = :u"),
        {"u": str(indicator_uuid)},
    )
    db.commit()
    return {"indicator_uuid": str(indicator_uuid), "status": "verwijderd"}
