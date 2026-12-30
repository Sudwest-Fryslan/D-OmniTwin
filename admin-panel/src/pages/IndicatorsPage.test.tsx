import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IndicatorsPage } from './IndicatorsPage';
import { colorSchemasAPI, indicatorenAPI, kompasAdminAPI, polariteitenAPI } from '../services/api';
import { useAdminStore } from '../hooks/useAdminStore';
import type { Indicator } from '../types';

const ok = <T,>(data: T) => Promise.resolve({ data } as never);

const GEKOPPELDE_INDICATOR: Indicator = {
    uuid: '11111111-1111-1111-1111-111111111111',
    naam: 'Groenpercentage',
    omschrijving: 'Aandeel groen',
    bron: 'RIVM',
    eenheid: '%',
    score_type: '+/+',
    polariteit: 'hoger_is_beter',
    color_schema_id: 1,
    color_schema_naam: 'Standaard',
    admin_notes: null,
    is_actief: true,
    vervangen_door_id: null,
    actieve_kompas_profielen: ['Volledig Kompas', 'Klimaat Kompas'],
    ontologie_status: 'draft',
};

const VERVANGEN_INDICATOR: Indicator = {
    uuid: '22222222-2222-2222-2222-222222222222',
    naam: 'Oud Groenpercentage',
    omschrijving: 'Vervangen door nieuw',
    bron: 'RIVM',
    eenheid: '%',
    score_type: '+/+',
    polariteit: 'hoger_is_beter',
    color_schema_id: 1,
    color_schema_naam: 'Standaard',
    admin_notes: null,
    is_actief: false,
    vervangen_door_id: '11111111-1111-1111-1111-111111111111',
    actieve_kompas_profielen: [],
    ontologie_status: 'draft',
};

describe('IndicatorsPage (#526)', () => {
    beforeEach(() => {
        useAdminStore.setState({
            selectedIndicator: null,
            colorSchemas: [],
            polariteiten: [],
        });
        vi.spyOn(colorSchemasAPI, 'getAll').mockImplementation(() =>
            ok([{ id: 1, naam: 'Standaard', beschrijving: null, colors: { min: '#000', mid: '#888', max: '#fff' }, is_actief: true }]),
        );
        vi.spyOn(polariteitenAPI, 'getAll').mockImplementation(() =>
            ok([{ code: 'hoger_is_beter', naam: 'Hoger is beter', beschrijving: 'Hoger is gunstiger', voorbeelden: '' }]),
        );
        vi.spyOn(kompasAdminAPI, 'getIndicatorLabels').mockImplementation(() =>
            ok({ eenheid: '%', bron: '', heeft_drempels: false, labels: [] }),
        );
        vi.spyOn(indicatorenAPI, 'getAll').mockImplementation(() =>
            ok({ indicatoren: [GEKOPPELDE_INDICATOR, VERVANGEN_INDICATOR], total: 2, limit: 20, offset: 0 }),
        );
        vi.spyOn(indicatorenAPI, 'getOne').mockImplementation((uuid) =>
            ok(uuid === VERVANGEN_INDICATOR.uuid ? VERVANGEN_INDICATOR : GEKOPPELDE_INDICATOR),
        );
    });

    afterEach(() => {
        cleanup();
        vi.restoreAllMocks();
    });

    it('vraagt bevestiging met profielnamen bij deactiveren via tabelknop', async () => {
        const updateSpy = vi.spyOn(indicatorenAPI, 'update').mockImplementation(() =>
            ok({ ...GEKOPPELDE_INDICATOR, is_actief: false }),
        );

        render(<IndicatorsPage />);
        await screen.findByText('Groenpercentage');

        await userEvent.click(screen.getByRole('button', { name: 'Groenpercentage deactiveren' }));

        const dialoog = await screen.findByRole('alertdialog');
        expect(dialoog).toHaveTextContent('Volledig Kompas, Klimaat Kompas');
        expect(updateSpy).not.toHaveBeenCalled();

        await userEvent.click(screen.getByRole('button', { name: 'Annuleren' }));
        expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
        expect(updateSpy).not.toHaveBeenCalled();

        await userEvent.click(screen.getByRole('button', { name: 'Groenpercentage deactiveren' }));
        await userEvent.click(await screen.findByRole('button', { name: 'Toch deactiveren' }));

        await waitFor(() =>
            expect(updateSpy).toHaveBeenCalledWith(GEKOPPELDE_INDICATOR.uuid, { is_actief: false }),
        );
    });

    it('vraagt bevestiging met profielnamen bij deactiveren via editorformulier', async () => {
        const updateSpy = vi.spyOn(indicatorenAPI, 'update').mockImplementation(() =>
            ok({ ...GEKOPPELDE_INDICATOR, is_actief: false }),
        );

        render(<IndicatorsPage />);
        await userEvent.click(await screen.findByText('Groenpercentage'));

        await userEvent.click(await screen.findByRole('button', { name: 'Indicator deactiveren' }));
        await userEvent.click(screen.getByRole('button', { name: 'Opslaan' }));

        const dialoog = await screen.findByRole('alertdialog');
        expect(dialoog).toHaveTextContent('Volledig Kompas, Klimaat Kompas');
        expect(updateSpy).not.toHaveBeenCalled();

        await userEvent.click(screen.getByRole('button', { name: 'Toch deactiveren' }));

        await waitFor(() =>
            expect(updateSpy).toHaveBeenCalledWith(
                GEKOPPELDE_INDICATOR.uuid,
                expect.objectContaining({ is_actief: false }),
            ),
        );
    });

    it('toont badge zonder activeerknop voor vervangen indicatoren in tabel en editor', async () => {
        render(<IndicatorsPage />);
        await screen.findByText('Oud Groenpercentage');

        expect(screen.getByText('Vervangen (deduplicatie)')).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Oud Groenpercentage (de)?activeren/i })).not.toBeInTheDocument();

        await userEvent.click(screen.getByText('Oud Groenpercentage'));
        await waitFor(() =>
            expect(
                screen.getByText(/samengevoegd via deduplicatie en kan niet opnieuw worden geactiveerd/i),
            ).toBeInTheDocument(),
        );
        expect(screen.queryByRole('button', { name: /Indicator (de)?activeren/i })).not.toBeInTheDocument();
    });

    it('toont zichtbare foutmelding bij mislukte statuswijziging', async () => {
        vi.spyOn(indicatorenAPI, 'update').mockRejectedValueOnce({
            response: { data: { detail: 'Deze indicator kan niet worden bijgewerkt.' } },
        });

        render(<IndicatorsPage />);
        await screen.findByText('Groenpercentage');

        await userEvent.click(screen.getByRole('button', { name: 'Groenpercentage deactiveren' }));
        await userEvent.click(await screen.findByRole('button', { name: 'Toch deactiveren' }));

        const alert = await screen.findByRole('alert');
        expect(alert).toHaveTextContent('Deze indicator kan niet worden bijgewerkt.');
    });

    it('verwijdert gedeactiveerde indicator uit de lijst bij filter Alleen actief', async () => {
        vi.spyOn(indicatorenAPI, 'getAll').mockImplementation((params) =>
            ok({
                indicatoren: params?.is_actief === true ? [GEKOPPELDE_INDICATOR] : [GEKOPPELDE_INDICATOR, VERVANGEN_INDICATOR],
                total: params?.is_actief === true ? 1 : 2,
                limit: 20,
                offset: 0,
            }),
        );
        vi.spyOn(indicatorenAPI, 'update').mockImplementation(() =>
            ok({ ...GEKOPPELDE_INDICATOR, is_actief: false }),
        );

        render(<IndicatorsPage />);
        await screen.findByText('Groenpercentage');

        await userEvent.selectOptions(screen.getByLabelText('Status:'), 'actief');
        await waitFor(() =>
            expect(screen.queryByText('Oud Groenpercentage')).not.toBeInTheDocument(),
        );

        await userEvent.click(screen.getByRole('button', { name: 'Groenpercentage deactiveren' }));
        await userEvent.click(await screen.findByRole('button', { name: 'Toch deactiveren' }));

        await waitFor(() =>
            expect(screen.queryByText('Groenpercentage')).not.toBeInTheDocument(),
        );
    });
});
