"""Unit tests voor indicator actief/inactief beheer (#526)."""

import pathlib
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from omnitwin.routers.admin import IndicatorUpdate, get_indicator, get_indicatoren, update_indicator
from omnitwin.routers.bag3d import enrich_features_with_color, get_indicator_code
from omnitwin.routers.visualisatie import get_indicator_viz_config
from omnitwin.services.gebiedsmonitor_service import GebiedsmonitorService
from omnitwin.services.indicatorpaneel_service import _SQL_INDICATOR

pytestmark = pytest.mark.unit

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _mock_indicator_row(test_uuid: uuid.UUID, is_actief: bool = False, vervangen_door_id=None, profielen=None):
    return [
        str(test_uuid),
        "Test Indicator",
        "Omschrijving",
        "CBS",
        "%",
        "+/+",
        1,
        "Standaard",
        None,
        "draft",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        is_actief,
        vervangen_door_id,
        None,
        None,
        None,
        "hoger_is_beter",
        profielen if profielen is not None else ["Volledig Kompas"],
    ]


def test_indicator_update_schema_accepts_is_actief():
    """IndicatorUpdate pydantic model ondersteunt is_actief (#526)."""
    update_true = IndicatorUpdate(is_actief=True)
    assert update_true.is_actief is True

    update_false = IndicatorUpdate(is_actief=False)
    assert update_false.is_actief is False

    update_none = IndicatorUpdate()
    assert update_none.is_actief is None


def test_update_indicator_past_is_actief_toe():
    """update_indicator bouwt SQL UPDATE inclusief is_actief en commit (#526)."""
    test_uuid = uuid.uuid4()
    mock_db = MagicMock()
    mock_result = MagicMock()
    mock_result.rowcount = 1
    mock_result.fetchone.return_value = _mock_indicator_row(test_uuid, is_actief=False)
    mock_db.execute.return_value = mock_result

    data = IndicatorUpdate(is_actief=False)
    uit = update_indicator(uuid=test_uuid, data=data, db=mock_db)

    first_call_args = mock_db.execute.call_args_list[0]
    query_text = str(first_call_args[0][0].text)
    params = first_call_args[0][1]

    assert "is_actief = :is_actief" in query_text
    assert params["is_actief"] is False
    assert params["uuid"] == str(test_uuid)
    assert mock_db.commit.called
    assert uit["actieve_kompas_profielen"] == ["Volledig Kompas"]


def test_update_indicator_blokkeert_heractivatie_van_vervangen_indicator():
    """Een via deduplicatie vervangen indicator geeft 409 bij is_actief=True (#526)."""
    test_uuid = uuid.uuid4()
    mock_db = MagicMock()
    mock_db.execute.return_value.fetchone.return_value = (uuid.uuid4(),)

    with pytest.raises(HTTPException) as exc:
        update_indicator(uuid=test_uuid, data=IndicatorUpdate(is_actief=True), db=mock_db)

    assert exc.value.status_code == 409
    assert not mock_db.commit.called


def test_update_indicator_heractivatie_onbekende_uuid_geeft_404():
    """Heractiveren van een onbekende indicator geeft 404 (#526)."""
    mock_db = MagicMock()
    mock_db.execute.return_value.fetchone.return_value = None

    with pytest.raises(HTTPException) as exc:
        update_indicator(uuid=uuid.uuid4(), data=IndicatorUpdate(is_actief=True), db=mock_db)

    assert exc.value.status_code == 404
    assert not mock_db.commit.called


def test_update_indicator_heractivatie_zonder_vervangen_door_slaagt():
    """Een handmatig gedeactiveerde indicator kan weer geactiveerd worden (#526)."""
    test_uuid = uuid.uuid4()
    mock_db = MagicMock()
    select_result = MagicMock()
    select_result.fetchone.return_value = (None,)
    update_result = MagicMock()
    update_result.rowcount = 1
    get_result = MagicMock()
    get_result.fetchone.return_value = _mock_indicator_row(test_uuid, is_actief=True, profielen=["Klimaat Kompas"])
    mock_db.execute.side_effect = [select_result, update_result, get_result]

    uit = update_indicator(uuid=test_uuid, data=IndicatorUpdate(is_actief=True), db=mock_db)

    assert mock_db.commit.called
    assert uit["is_actief"] is True
    assert uit["actieve_kompas_profielen"] == ["Klimaat Kompas"]


def test_get_indicatoren_filtert_op_is_actief_en_bevat_kompasprofielen():
    """get_indicatoren filtert op i.is_actief en geeft actieve Kompasprofielen terug (#526)."""
    test_uuid = uuid.uuid4()
    mock_db = MagicMock()
    mock_db.execute.return_value.fetchall.return_value = [
        (
            str(test_uuid),
            "Test Indicator",
            "Omschrijving",
            "CBS",
            "%",
            "+/+",
            1,
            "Standaard",
            None,
            "draft",
            None,
            None,
            None,
            True,
            None,
            "hoger_is_beter",
            ["Klimaat Kompas", "Volledig Kompas"],
        )
    ]
    mock_db.execute.return_value.scalar.return_value = 1

    res = get_indicatoren(is_actief=True, db=mock_db)
    query_calls = mock_db.execute.call_args_list

    main_query = str(query_calls[0][0][0].text)
    main_params = query_calls[0][0][1]
    count_query = str(query_calls[1][0][0].text)
    count_params = query_calls[1][0][1]

    assert "AND i.is_actief = :is_actief" in main_query
    assert "kompas_configuraties kc ON kc.id = kim.config_id AND kc.is_actief = true" in main_query
    assert main_params["is_actief"] is True
    assert "AND i.is_actief = :is_actief" in count_query
    assert count_params["is_actief"] is True
    assert res["indicatoren"][0]["actieve_kompas_profielen"] == ["Klimaat Kompas", "Volledig Kompas"]

    # Zonder filter: geen is_actief in query
    mock_db.reset_mock()
    mock_db.execute.return_value.fetchall.return_value = []
    mock_db.execute.return_value.scalar.return_value = 0
    get_indicatoren(is_actief=None, db=mock_db)
    main_query_none = str(mock_db.execute.call_args_list[0][0][0].text)
    assert "AND i.is_actief = :is_actief" not in main_query_none


def test_get_indicator_bevat_actieve_kompasprofielen():
    """get_indicator vraagt actieve Kompasprofielen op en geeft ze terug (#526)."""
    test_uuid = uuid.uuid4()
    mock_db = MagicMock()
    mock_db.execute.return_value.fetchone.return_value = _mock_indicator_row(
        test_uuid, is_actief=True, profielen=["Volledig Kompas"]
    )

    uit = get_indicator(uuid=test_uuid, db=mock_db)

    query_text = str(mock_db.execute.call_args[0][0].text)
    assert "kompas_configuraties kc ON kc.id = kim.config_id AND kc.is_actief = true" in query_text
    assert uit["actieve_kompas_profielen"] == ["Volledig Kompas"]


@pytest.mark.parametrize("jaar", [None, 2024])
def test_gebiedsmonitor_kaart_data_filtert_inactieve_indicator(jaar):
    """get_kaart_attributes filtert indicatoren.is_actief = true en koppelt via ind.uuid (#526)."""
    mock_db = MagicMock()
    mock_result = MagicMock()
    mock_result.__iter__.return_value = iter([])
    mock_result.scalar.return_value = 0
    mock_db.execute.return_value = mock_result

    GebiedsmonitorService(mock_db).get_kaart_attributes(
        gebiedstype_id=str(uuid.uuid4()),
        indicator_uuid=str(uuid.uuid4()),
        jaar=jaar,
    )

    sql = str(mock_db.execute.call_args_list[0][0][0].text)
    assert "LEFT JOIN indicatoren ind ON ind.uuid = CAST(:indicator_uuid AS uuid) AND ind.is_actief = true" in sql
    assert "i.indicator_uuid = ind.uuid" in sql


def test_directe_viewer_queries_filteren_op_is_actief():
    """Indicatorpaneel, 3DBAG, visualisatie, report_service en api.indicatoren filteren actief (#526)."""
    assert "AND is_actief = true" in str(_SQL_INDICATOR.text)

    mock_db = MagicMock()
    mock_db.execute.return_value.fetchone.return_value = None
    get_indicator_code(mock_db, str(uuid.uuid4()))
    assert "AND is_actief = true" in str(mock_db.execute.call_args[0][0].text)

    mock_db.reset_mock()
    mock_db.execute.return_value.fetchone.return_value = None
    mock_db.execute.return_value.fetchall.return_value = []
    enrich_features_with_color([], mock_db, str(uuid.uuid4()), ["BU19000001"])
    buurt_sql = str(mock_db.execute.call_args_list[1][0][0].text)
    assert "JOIN indicatoren ind ON ind.uuid = gd.indicator_uuid AND ind.is_actief = true" in buurt_sql

    mock_db.reset_mock()
    mock_db.execute.return_value.mappings.return_value.first.return_value = None
    with pytest.raises(HTTPException) as exc:
        get_indicator_viz_config(uuid.uuid4(), mock_db)
    assert exc.value.status_code == 404
    assert "AND i.is_actief = true" in str(mock_db.execute.call_args[0][0].text)

    rollen_sql = (ROOT / "db/migraties/R__api_rollen.sql").read_text(encoding="utf-8")
    blok = rollen_sql[rollen_sql.index("CREATE VIEW api.indicatoren AS") :]
    blok = blok[: blok.index(";")]
    assert "WHERE is_actief = true" in blok
    assert "public.verzoek_mag_intern()" in blok

    report_sql = (ROOT / "src/omnitwin/services/report_service.py").read_text(encoding="utf-8")
    inwoners_blok = report_sql[report_sql.index("AND i.naam = 'Inwoners'") :]
    assert "AND i.is_actief = true" in inwoners_blok[:200]


def test_migratie_v052_bevat_is_actief_filter():
    """Migratie V052 bevat het filter i.is_actief = true in beide branches (#526)."""
    with open("db/migraties/V052__filter_inactieve_indicatoren_stats.sql") as f:
        inhoud = f.read()

    assert "WHERE i.status IN ('O', 'C') AND i.is_actief = true" in inhoud
    # Moet in beide branches voorkomen (met en zonder p_gebiedstype_id)
    assert inhoud.count("WHERE i.status IN ('O', 'C') AND i.is_actief = true") == 2
