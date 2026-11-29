import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HierarchiePage } from './HierarchiePage';
import { hierarchyAPI, indicatorenAPI, kompasAdminAPI } from '../services/api';
import type { HierarchyResponse, KompasProfiel } from '../types';

const ok = <T,>(data: T) => Promise.resolve({ data } as never);

const PROFIELEN: KompasProfiel[] = [
    {
        id: 1,
        naam: 'Volledig Kompas',
        is_standaard: true,
        is_actief: true,
        icoon: '🌍',
        classificatie: 'zscore',
        aantal_titels: 4,
        aantal_themas: 12,
        aantal_onderdelen: 33,
        aantal_indicatoren: 211,
    },
    {
        id: 2,
        naam: 'Klimaat Kompas',
        is_standaard: false,
        is_actief: true,
        icoon: '🌡️',
        classificatie: 'label_ae',
        aantal_titels: 1,
        aantal_themas: 7,
        aantal_onderdelen: 5,
        aantal_indicatoren: 12,
    },
];

const KLIMAAT_BOOM: HierarchyResponse = {
    config_id: 2,
    stats: { themas: 7, onderdelen: 5, indicatoren: 12 },
    tree: [
        {
            id: 'titel-0',
            db_id: 10,
            naam: 'Klimaat',
            type: 'titel',
            children: [
                { id: 'thema-0', db_id: 20, naam: 'Biodiversiteit', type: 'thema', children: [] },
                { id: 'thema-1', db_id: 21, naam: 'Droogte', type: 'thema', children: [] },
                { id: 'thema-2', db_id: 22, naam: 'Hitte', type: 'thema', children: [] },
            ],
        },
    ],
};

function renderPage() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={qc}>
            <HierarchiePage />
        </QueryClientProvider>,
    );
}

describe('HierarchiePage (#501)', () => {
    beforeEach(() => {
        vi.spyOn(kompasAdminAPI, 'getProfielen').mockImplementation(() => ok({ configuraties: PROFIELEN }));
        vi.spyOn(hierarchyAPI, 'getTree').mockImplementation((id) =>
            ok(id === 2 ? KLIMAAT_BOOM : { config_id: 1, stats: { themas: 12, onderdelen: 33, indicatoren: 211 }, tree: [] }),
        );
        vi.spyOn(indicatorenAPI, 'getAll').mockImplementation(() => ok({ indicatoren: [] } as never));
    });

    afterEach(() => {
        cleanup();
        vi.restoreAllMocks();
    });

    it('laadt standaardprofiel en kan wisselen naar Klimaat Kompas (7 thema’s) en profiel aanmaken', async () => {
        const createSpy = vi.spyOn(kompasAdminAPI, 'createProfiel').mockImplementation(() =>
            ok({ id: 3, naam: 'Eigen Kompas', classificatie: 'label_ae', is_standaard: false, is_actief: true }),
        );

        renderPage();

        const select = (await screen.findByLabelText('Kompasprofiel')) as HTMLSelectElement;
        await waitFor(() => expect(select.value).toBe('1'));

        await userEvent.selectOptions(select, '2');
        await waitFor(() => expect(hierarchyAPI.getTree).toHaveBeenCalledWith(2));
        expect(await screen.findByText('Biodiversiteit')).toBeInTheDocument();

        await userEvent.click(screen.getByRole('button', { name: /Nieuw profiel/i }));
        await userEvent.type(screen.getByLabelText('Profielnaam'), 'Eigen Kompas');
        await userEvent.selectOptions(screen.getByLabelText('Classificatie'), 'label_ae');
        await userEvent.click(screen.getByRole('button', { name: 'Opslaan' }));

        await waitFor(() =>
            expect(createSpy).toHaveBeenCalledWith(
                expect.objectContaining({ naam: 'Eigen Kompas', classificatie: 'label_ae' }),
            ),
        );
    });
});
