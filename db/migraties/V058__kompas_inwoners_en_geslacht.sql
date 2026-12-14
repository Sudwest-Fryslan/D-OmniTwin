-- ============================================================
-- Migratie v58: Inwoners & Bevolkingsdichtheid onder Samenstelling > Bevolking > Inwoners
-- en toevoegen van Mannen, Vrouwen, Mannen (%) en Vrouwen (%) (#608)
--
-- 1. Bestaande indicatoren 'Inwoners' (31f70dff-c116-4267-bef0-d15b0ff4c020) en
--    'Bevolkingsdichtheid' (f18b2c78-871b-48a7-b08f-fa743e589db8) op polariteit
--    'neutraal' zetten en CBS-omschrijving voor 'Inwoners' aanvullen indien leeg.
-- 2. Nieuwe indicatoren 'Mannen', 'Vrouwen', 'Mannen (%)' en 'Vrouwen (%)'
--    toevoegen met polariteit 'neutraal' (trigger trg_indicator_polariteit uit V046
--    synchroniseert score_type = '+/+' en interpretatie_logica = 'neutraal').
-- 3. In Volledig Kompas de koppeling van 'Inwoners' (uit Kwaliteit van leven >
--    Meedoen > Netwerk) en 'Bevolkingsdichtheid' (uit Samenstelling > Bevolking >
--    Huishoudens) verplaatsen naar Samenstelling > Bevolking > Inwoners en de
--    vier nieuwe indicatoren onder dat onderdeel koppelen (is_actueel = TRUE).
--
-- Idempotent en veilig op een lege database vóór load_sample.py (#137).
-- ============================================================

DO $$
DECLARE
    v_color_schema_id integer;
    v_config_id integer;
    v_titel_id integer;
    v_thema_id integer;
    v_onderdeel_id integer;
BEGIN
    SELECT id INTO v_color_schema_id
      FROM color_schemas
     WHERE id = 1
     LIMIT 1;
    IF v_color_schema_id IS NULL THEN
        SELECT id INTO v_color_schema_id
          FROM color_schemas
         ORDER BY id
         LIMIT 1;
    END IF;

    -- Op een verse installatie draaien migraties vóór load_sample.py (stuurdata_seed.sql);
    -- dan vult load_sample.py --stap definities daarna color_schemas, indicatoren en Kompas.
    IF v_color_schema_id IS NULL THEN
        RETURN;
    END IF;

    -- 1. Bestaande indicatoren bijwerken
    UPDATE indicatoren
       SET polariteit = 'neutraal',
           omschrijving = COALESCE(
               NULLIF(omschrijving, ''),
               'Totaal aantal inwoners op 1 januari volgens de Basisregistratie Personen (BRP), door het CBS om privacyredenen afgerond op veelvouden van 5 (CBS Kerncijfers wijken en buurten, kolom AantalInwoners_5).'
           ),
           bron = COALESCE(NULLIF(bron, ''), 'CBS Kerncijfers wijken en buurten'),
           is_actief = TRUE
     WHERE uuid = '31f70dff-c116-4267-bef0-d15b0ff4c020'::uuid;

    UPDATE indicatoren
       SET polariteit = 'neutraal',
           is_actief = TRUE
     WHERE uuid = 'f18b2c78-871b-48a7-b08f-fa743e589db8'::uuid;

    -- 2. Mannen en Vrouwen (aantal en %) toevoegen met deterministische uuid5 (#159 / #608)
    INSERT INTO indicatoren (
        uuid,
        naam,
        code,
        omschrijving,
        eenheid,
        polariteit,
        score_type,
        interpretatie_logica,
        color_schema_id,
        bron,
        status,
        ontologische_beschrijving,
        beschrijving_ai,
        is_actief
    )
    VALUES
    (
        '9c0a59ba-a18f-538b-9be2-09fdbfc7cfd3'::uuid,
        'Mannen',
        'CBS_MANNEN',
        'Aantal mannelijke inwoners op 1 januari volgens de Basisregistratie Personen (BRP), door het CBS om privacyredenen afgerond op veelvouden van 5 (CBS Kerncijfers wijken en buurten, kolom Mannen_6).',
        'aantal',
        'neutraal',
        '+/+',
        'neutraal',
        v_color_schema_id,
        'CBS Kerncijfers wijken en buurten',
        'O',
        'De indicator "Mannen" geeft het totaal aantal mannelijke inwoners op 1 januari per wijk en buurt weer volgens de Basisregistratie Personen (BRP), gebaseerd op CBS Kerncijfers wijken en buurten.',
        'De indicator "Mannen" geeft het aantal mannelijke inwoners per wijk en buurt op 1 januari (CBS Kerncijfers wijken en buurten).',
        TRUE
    ),
    (
        '5a45c6d8-e7b6-5e2d-b2f7-c4aeae99c76a'::uuid,
        'Vrouwen',
        'CBS_VROUWEN',
        'Aantal vrouwelijke inwoners op 1 januari volgens de Basisregistratie Personen (BRP), door het CBS om privacyredenen afgerond op veelvouden van 5 (CBS Kerncijfers wijken en buurten, kolom Vrouwen_7).',
        'aantal',
        'neutraal',
        '+/+',
        'neutraal',
        v_color_schema_id,
        'CBS Kerncijfers wijken en buurten',
        'O',
        'De indicator "Vrouwen" geeft het totaal aantal vrouwelijke inwoners op 1 januari per wijk en buurt weer volgens de Basisregistratie Personen (BRP), gebaseerd op CBS Kerncijfers wijken en buurten.',
        'De indicator "Vrouwen" geeft het aantal vrouwelijke inwoners per wijk en buurt op 1 januari (CBS Kerncijfers wijken en buurten).',
        TRUE
    ),
    (
        '13e5abb9-d62d-505b-9336-baa133d6cffd'::uuid,
        'Mannen (%)',
        'CBS_MANNEN_PCT',
        'Aandeel mannelijke inwoners op 1 januari als percentage van het totaal aantal inwoners (afgeleid uit Mannen / Inwoners * 100 op basis van CBS Kerncijfers wijken en buurten).',
        '%',
        'neutraal',
        '+/+',
        'neutraal',
        v_color_schema_id,
        'CBS Kerncijfers wijken en buurten',
        'O',
        'De indicator "Mannen (%)" geeft het percentage mannelijke inwoners ten opzichte van het totale inwoneraantal op 1 januari per wijk en buurt weer, berekend uit CBS Kerncijfers wijken en buurten.',
        'De indicator "Mannen (%)" geeft het percentage mannelijke inwoners ten opzichte van het totaal aantal inwoners per wijk en buurt.',
        TRUE
    ),
    (
        '634673a2-4d34-5dbd-bc68-f28832228c0c'::uuid,
        'Vrouwen (%)',
        'CBS_VROUWEN_PCT',
        'Aandeel vrouwelijke inwoners op 1 januari als percentage van het totaal aantal inwoners (afgeleid uit Vrouwen / Inwoners * 100 op basis van CBS Kerncijfers wijken en buurten).',
        '%',
        'neutraal',
        '+/+',
        'neutraal',
        v_color_schema_id,
        'CBS Kerncijfers wijken en buurten',
        'O',
        'De indicator "Vrouwen (%)" geeft het percentage vrouwelijke inwoners ten opzichte van het totale inwoneraantal op 1 januari per wijk en buurt weer, berekend uit CBS Kerncijfers wijken en buurten.',
        'De indicator "Vrouwen (%)" geeft het percentage vrouwelijke inwoners ten opzichte van het totaal aantal inwoners per wijk en buurt.',
        TRUE
    )
    ON CONFLICT (uuid) DO UPDATE SET
        naam = EXCLUDED.naam,
        eenheid = COALESCE(indicatoren.eenheid, EXCLUDED.eenheid),
        polariteit = EXCLUDED.polariteit,
        omschrijving = COALESCE(NULLIF(indicatoren.omschrijving, ''), EXCLUDED.omschrijving),
        ontologische_beschrijving = COALESCE(NULLIF(indicatoren.ontologische_beschrijving, ''), EXCLUDED.ontologische_beschrijving),
        beschrijving_ai = COALESCE(NULLIF(indicatoren.beschrijving_ai, ''), EXCLUDED.beschrijving_ai),
        bron = COALESCE(NULLIF(indicatoren.bron, ''), EXCLUDED.bron),
        is_actief = TRUE;

    -- 3. Kompas hiërarchie: Samenstelling > Bevolking > Inwoners
    SELECT id INTO v_config_id
      FROM kompas_configuraties
     WHERE naam = 'Volledig Kompas'
     LIMIT 1;
    IF v_config_id IS NULL THEN
        RETURN;
    END IF;

    SELECT id INTO v_titel_id
      FROM kompas_titels
     WHERE config_id = v_config_id AND naam = 'Samenstelling'
     LIMIT 1;
    IF v_titel_id IS NULL THEN
        INSERT INTO kompas_titels (config_id, naam)
        VALUES (v_config_id, 'Samenstelling')
        RETURNING id INTO v_titel_id;
    END IF;

    SELECT id INTO v_thema_id
      FROM kompas_themas
     WHERE titel_id = v_titel_id AND naam = 'Bevolking'
     LIMIT 1;
    IF v_thema_id IS NULL THEN
        INSERT INTO kompas_themas (titel_id, naam)
        VALUES (v_titel_id, 'Bevolking')
        RETURNING id INTO v_thema_id;
    END IF;

    SELECT id INTO v_onderdeel_id
      FROM kompas_onderdelen
     WHERE thema_id = v_thema_id AND naam = 'Inwoners'
     LIMIT 1;
    IF v_onderdeel_id IS NULL THEN
        INSERT INTO kompas_onderdelen (thema_id, naam)
        VALUES (v_thema_id, 'Inwoners')
        RETURNING id INTO v_onderdeel_id;
    END IF;

    -- Verwijder oude verkeerde koppelingen in Volledig Kompas (Netwerk voor Inwoners, Huishoudens voor Bevolkingsdichtheid)
    DELETE FROM kompas_indicator_mapping kim
     USING kompas_onderdelen ko, kompas_themas kth, kompas_titels kt
     WHERE kim.onderdeel_id = ko.id
       AND ko.thema_id = kth.id
       AND kth.titel_id = kt.id
       AND kim.config_id = v_config_id
       AND kim.onderdeel_id <> v_onderdeel_id
       AND (
           (kim.indicator_uuid = '31f70dff-c116-4267-bef0-d15b0ff4c020'::uuid
            AND kt.naam = 'Kwaliteit van leven' AND kth.naam = 'Meedoen' AND ko.naam = 'Netwerk')
           OR
           (kim.indicator_uuid = 'f18b2c78-871b-48a7-b08f-fa743e589db8'::uuid
            AND kt.naam = 'Samenstelling' AND kth.naam = 'Bevolking' AND ko.naam = 'Huishoudens')
       );

    INSERT INTO kompas_indicator_mapping (config_id, indicator_uuid, onderdeel_id, is_actueel)
    SELECT v_config_id, i.uuid, v_onderdeel_id, TRUE
      FROM indicatoren i
     WHERE i.uuid IN (
         '31f70dff-c116-4267-bef0-d15b0ff4c020'::uuid, -- Inwoners
         'f18b2c78-871b-48a7-b08f-fa743e589db8'::uuid, -- Bevolkingsdichtheid
         '9c0a59ba-a18f-538b-9be2-09fdbfc7cfd3'::uuid, -- Mannen
         '5a45c6d8-e7b6-5e2d-b2f7-c4aeae99c76a'::uuid, -- Vrouwen
         '13e5abb9-d62d-505b-9336-baa133d6cffd'::uuid, -- Mannen (%)
         '634673a2-4d34-5dbd-bc68-f28832228c0c'::uuid  -- Vrouwen (%)
     )
    ON CONFLICT (config_id, indicator_uuid, onderdeel_id) DO UPDATE SET
        is_actueel = TRUE;
END $$;
