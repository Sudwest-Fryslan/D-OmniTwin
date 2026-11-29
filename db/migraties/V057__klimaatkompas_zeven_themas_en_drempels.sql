-- V057: Klimaat Kompas harmoniseren met 7 vaste thema's, 10 SWF-indicatoren + 2 RIVM-indicatoren en sluitende A-E drempels (#501).
-- Idempotent en veilig op een lege database vóór load_sample.py (zelfde guard als V051).

DO $$
DECLARE
    v_color_schema_id integer;
    v_config_id integer;
    v_titel_id integer;
    v_thema_id integer;
    v_onderdeel_id integer;
    v_themas text[] := ARRAY[
        'Biodiversiteit',
        'Bodemdaling',
        'Droogte',
        'Hitte',
        'Overstroming',
        'Waterkwaliteit',
        'Wateroverlast'
    ];
    v_thema text;
    v_idx integer;
    v_koppelingen record;
BEGIN
    SELECT id INTO v_color_schema_id
    FROM public.color_schemas
    WHERE id = 1
    LIMIT 1;

    IF v_color_schema_id IS NULL THEN
        SELECT id INTO v_color_schema_id
        FROM public.color_schemas
        ORDER BY id
        LIMIT 1;
    END IF;

    -- Op een verse installatie draaien migraties vóór load_sample.py (stuurdata_seed.sql);
    -- dan vult load_sample.py daarna color_schemas, indicatoren.csv, kompasprofiel_klimaat.json en indicator_labels_*.json.
    IF v_color_schema_id IS NULL THEN
        RETURN;
    END IF;

    -- 1. Vijf ontbrekende klimaat-indicatordefinities toevoegen (metadata, geen meetwaarden)
    INSERT INTO public.indicatoren (uuid, naam, eenheid, categorie, interpretatie_logica, polariteit, color_schema_id, bron, is_actief)
    VALUES
        ('c4e1b3bb-e4ce-4cd0-bd52-219f4a9f5df3', 'Waterdiepte op straat', 'cm', 'Klimaat', '-/+', 'lager_is_beter', v_color_schema_id, 'SWF-gebiedsmonitor (interne bron)', true),
        ('fdb4c11b-60ca-4ea1-86b8-6855a83344ee', 'Gevoelstemperatuur', '°C', 'Klimaat', '-/+', 'lager_is_beter', v_color_schema_id, 'SWF-gebiedsmonitor (interne bron)', true),
        ('66ee35d7-8046-470a-8e99-efce744cb97d', 'Aandeel bladerdek per buurt', '%', 'Klimaat', 'pos_is_pos', 'hoger_is_beter', v_color_schema_id, 'SWF-gebiedsmonitor (interne bron)', true),
        ('b334ce1d-3420-4863-9c10-af8f238dfd6c', 'GLG - kleiweide', 'cm-mv', 'Klimaat', '-/+', 'lager_is_beter', v_color_schema_id, 'SWF-gebiedsmonitor (interne bron)', true),
        ('8a921563-e6e3-45e4-a8e3-5c890c619956', 'GLG - veenweide', 'cm-mv', 'Klimaat', '-/+', 'lager_is_beter', v_color_schema_id, 'SWF-gebiedsmonitor (interne bron)', true)
    ON CONFLICT (uuid) DO NOTHING;

    -- 2. Drempelgaten dichten in public.indicator_labels (#501)
    UPDATE public.indicator_labels
    SET bovengrens = 25,
        opmerking = 'Gat 20-25 cm gedicht naar 15-25 cm voor aansluiting op E (#501)',
        bijgewerkt = now()
    WHERE indicator_uuid = '89b6274f-9372-4784-8ba3-924b6c7e4d7d'
      AND label = 'D'
      AND bovengrens = 20;

    UPDATE public.indicator_labels
    SET ondergrens = NULL,
        opmerking = 'A = comfortabel (< 23 °C, gat < 18 °C gedicht #501)',
        bijgewerkt = now()
    WHERE indicator_uuid = 'fdb4c11b-60ca-4ea1-86b8-6855a83344ee'
      AND label = 'A'
      AND ondergrens = 18;

    -- 3. Klimaat Kompas profiel harmoniseren (7 thema's onder kwadrant Klimaat, zonder lege weestakken)
    SELECT id INTO v_config_id
    FROM public.kompas_configuraties
    WHERE naam = 'Klimaat Kompas'
    LIMIT 1;

    IF v_config_id IS NULL THEN
        INSERT INTO public.kompas_configuraties (naam, beschrijving, is_standaard, is_actief, icoon, classificatie)
        VALUES (
            'Klimaat Kompas',
            'Klimaatadaptatiekompas met de 7 vaste klimaatthema''s en labels A-E.',
            false,
            true,
            '🌡️',
            'label_ae'
        )
        RETURNING id INTO v_config_id;
    ELSE
        UPDATE public.kompas_configuraties
        SET classificatie = 'label_ae',
            is_actief = true,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = v_config_id;
    END IF;

    -- Lege onderdelen, thema's en titels (zoals oude Fysieke Leefomgeving) zonder gekoppelde indicatoren opruimen
    DELETE FROM public.kompas_onderdelen ko
    USING public.kompas_themas kth, public.kompas_titels kt
    WHERE ko.thema_id = kth.id
      AND kth.titel_id = kt.id
      AND kt.config_id = v_config_id
      AND NOT EXISTS (
          SELECT 1 FROM public.kompas_indicator_mapping kim
          WHERE kim.onderdeel_id = ko.id AND kim.config_id = v_config_id
      );

    DELETE FROM public.kompas_themas kth
    USING public.kompas_titels kt
    WHERE kth.titel_id = kt.id
      AND kt.config_id = v_config_id
      AND NOT EXISTS (
          SELECT 1 FROM public.kompas_onderdelen ko WHERE ko.thema_id = kth.id
      );

    DELETE FROM public.kompas_titels kt
    WHERE kt.config_id = v_config_id
      AND kt.naam <> 'Klimaat'
      AND NOT EXISTS (
          SELECT 1 FROM public.kompas_themas kth WHERE kth.titel_id = kt.id
      );

    -- Hoofdtitel 'Klimaat' ophalen of aanmaken
    SELECT id INTO v_titel_id
    FROM public.kompas_titels
    WHERE config_id = v_config_id AND naam = 'Klimaat'
    LIMIT 1;

    IF v_titel_id IS NULL THEN
        INSERT INTO public.kompas_titels (naam, config_id, volgorde)
        VALUES ('Klimaat', v_config_id, 1)
        RETURNING id INTO v_titel_id;
    END IF;

    -- Bestaande namen harmoniseren (Hittestress -> Hitte, Hemelwateroverlast -> Wateroverlast)
    IF EXISTS (SELECT 1 FROM public.kompas_themas WHERE titel_id = v_titel_id AND naam = 'Hittestress')
       AND NOT EXISTS (SELECT 1 FROM public.kompas_themas WHERE titel_id = v_titel_id AND naam = 'Hitte') THEN
        UPDATE public.kompas_themas SET naam = 'Hitte'
        WHERE titel_id = v_titel_id AND naam = 'Hittestress';
    END IF;

    IF EXISTS (SELECT 1 FROM public.kompas_themas WHERE titel_id = v_titel_id AND naam = 'Hemelwateroverlast')
       AND NOT EXISTS (SELECT 1 FROM public.kompas_themas WHERE titel_id = v_titel_id AND naam = 'Wateroverlast') THEN
        UPDATE public.kompas_themas SET naam = 'Wateroverlast'
        WHERE titel_id = v_titel_id AND naam = 'Hemelwateroverlast';
    END IF;

    -- Alle 7 vaste klimaatthema's garanderen met volgorde 1..7
    FOR v_idx IN 1..array_length(v_themas, 1) LOOP
        v_thema := v_themas[v_idx];
        SELECT id INTO v_thema_id
        FROM public.kompas_themas
        WHERE titel_id = v_titel_id AND naam = v_thema
        LIMIT 1;

        IF v_thema_id IS NULL THEN
            INSERT INTO public.kompas_themas (naam, titel_id, volgorde)
            VALUES (v_thema, v_titel_id, v_idx);
        ELSE
            UPDATE public.kompas_themas SET volgorde = v_idx WHERE id = v_thema_id;
        END IF;
    END LOOP;

    -- Onderdelen en indicatorkoppelingen (10 SWF + 2 open RIVM) toevoegen indien nog niet gekoppeld
    FOR v_koppelingen IN
        SELECT * FROM (VALUES
            ('Droogte', 'Grondwater', 'b334ce1d-3420-4863-9c10-af8f238dfd6c'::uuid),
            ('Droogte', 'Grondwater', '8a921563-e6e3-45e4-a8e3-5c890c619956'::uuid),
            ('Droogte', 'Grondwater', '2d6bdaba-3832-40cc-acae-950883f1aa76'::uuid),
            ('Hitte', 'Hitte', 'dacb8005-ecc2-5014-a5c2-a07c119b43ae'::uuid),
            ('Hitte', 'Hitte', 'fdb4c11b-60ca-4ea1-86b8-6855a83344ee'::uuid),
            ('Hitte', 'Koelte en groen', 'bf4e5b8f-6b0a-4632-b9b4-8e29d025e68c'::uuid),
            ('Hitte', 'Koelte en groen', 'e4d53c01-ef30-56a3-9fc6-29e192462066'::uuid),
            ('Hitte', 'Koelte en groen', '66ee35d7-8046-470a-8e99-efce744cb97d'::uuid),
            ('Hitte', 'Koelte en groen', '97f53738-3439-4c28-8cac-046a52c65248'::uuid),
            ('Wateroverlast', 'Water en verharding', '0bbd30e5-08f5-4499-b6ca-cdda990720dc'::uuid),
            ('Wateroverlast', 'Waterdiepte', 'c4e1b3bb-e4ce-4cd0-bd52-219f4a9f5df3'::uuid),
            ('Wateroverlast', 'Waterdiepte', '89b6274f-9372-4784-8ba3-924b6c7e4d7d'::uuid)
        ) AS t(thema_naam, onderdeel_naam, ind_uuid)
    LOOP
        SELECT id INTO v_thema_id
        FROM public.kompas_themas
        WHERE titel_id = v_titel_id AND naam = v_koppelingen.thema_naam
        LIMIT 1;

        SELECT id INTO v_onderdeel_id
        FROM public.kompas_onderdelen
        WHERE thema_id = v_thema_id AND naam = v_koppelingen.onderdeel_naam
        LIMIT 1;

        IF v_onderdeel_id IS NULL THEN
            INSERT INTO public.kompas_onderdelen (naam, thema_id, volgorde)
            VALUES (v_koppelingen.onderdeel_naam, v_thema_id, 1)
            RETURNING id INTO v_onderdeel_id;
        END IF;

        IF EXISTS (SELECT 1 FROM public.indicatoren WHERE uuid = v_koppelingen.ind_uuid) THEN
            INSERT INTO public.kompas_indicator_mapping (config_id, indicator_uuid, onderdeel_id, weging, is_actueel)
            VALUES (v_config_id, v_koppelingen.ind_uuid, v_onderdeel_id, 1.0, true)
            ON CONFLICT (config_id, indicator_uuid, onderdeel_id) DO NOTHING;
        END IF;
    END LOOP;
END $$;
