import React, { useEffect, useMemo, useState } from 'react';
import { kompasAdminAPI } from '../services/api';
import type { LabelBand } from '../types';

const LABEL_NAMEN: Record<LabelBand['label'], string> = {
    A: 'Robuust',
    B: 'Acceptabel',
    C: 'Risicovol',
    D: 'Onacceptabel',
    E: 'Ontwrichting',
};

const LEEG_BANDEN: LabelBand[] = [
    { label: 'A', ondergrens: null, bovengrens: null },
    { label: 'B', ondergrens: null, bovengrens: null },
    { label: 'C', ondergrens: null, bovengrens: null },
    { label: 'D', ondergrens: null, bovengrens: null },
    { label: 'E', ondergrens: null, bovengrens: null },
];

function parseGrens(raw: string): number | null {
    const s = raw.trim();
    if (!s) return null;
    const n = Number(s.replace(',', '.'));
    return Number.isFinite(n) ? n : null;
}

export const LabelDrempelEditor: React.FC<{ indicatorUuid: string }> = ({ indicatorUuid }) => {
    const [banden, setBanden] = useState<LabelBand[]>(LEEG_BANDEN);
    const [bron, setBron] = useState<string>('');
    const [eenheid, setEenheid] = useState<string | null>(null);
    const [heeftDrempels, setHeeftDrempels] = useState(false);
    const [loading, setLoading] = useState(false);
    const [saving, setSaving] = useState(false);
    const [melding, setMelding] = useState<{ soort: 'ok' | 'warn' | 'err'; tekst: string } | null>(null);

    useEffect(() => {
        let actief = true;
        setLoading(true);
        setMelding(null);
        kompasAdminAPI.getIndicatorLabels(indicatorUuid)
            .then((res) => {
                if (!actief) return;
                const d = res.data;
                setEenheid(d.eenheid ?? null);
                setBron(d.bron ?? '');
                setHeeftDrempels(d.heeft_drempels);
                if (d.labels.length === 5) {
                    const map = new Map(d.labels.map((b) => [b.label, b]));
                    setBanden(LEEG_BANDEN.map((b) => map.get(b.label) ?? b));
                } else {
                    setBanden(LEEG_BANDEN);
                }
            })
            .catch(() => {
                if (actief) setMelding({ soort: 'err', tekst: 'Kon A–E drempels niet laden.' });
            })
            .finally(() => {
                if (actief) setLoading(false);
            });
        return () => {
            actief = false;
        };
    }, [indicatorUuid]);

    const lokaalAdvies = useMemo(() => {
        const waarschuwingen: string[] = [];
        for (const b of banden) {
            if (b.ondergrens !== null && b.bovengrens !== null && b.ondergrens >= b.bovengrens) {
                waarschuwingen.push(`Label ${b.label}: ondergrens moet kleiner zijn dan bovengrens.`);
            }
        }
        const gesorteerd = [...banden]
            .map((b) => ({
                label: b.label,
                o: b.ondergrens ?? Number.NEGATIVE_INFINITY,
                bv: b.bovengrens ?? Number.POSITIVE_INFINITY,
            }))
            .sort((x, y) => x.o - y.o || x.bv - y.bv);
        for (let i = 0; i < gesorteerd.length - 1; i++) {
            const c = gesorteerd[i];
            const nxt = gesorteerd[i + 1];
            if (c.bv > nxt.o) {
                waarschuwingen.push(`Overlap tussen ${c.label} en ${nxt.label}.`);
            } else if (c.bv < nxt.o) {
                waarschuwingen.push(`Gat tussen ${c.label} (${c.bv}) en ${nxt.label} (${nxt.o}).`);
            }
        }
        return waarschuwingen;
    }, [banden]);

    const updateGrens = (idx: number, veld: 'ondergrens' | 'bovengrens', waarde: string) => {
        const num = parseGrens(waarde);
        setBanden((prev) => prev.map((b, i) => (i === idx ? { ...b, [veld]: num } : b)));
    };

    const handleOpslaan = async () => {
        setSaving(true);
        setMelding(null);
        try {
            const res = await kompasAdminAPI.saveIndicatorLabels(indicatorUuid, {
                labels: banden,
                bron: bron.trim() || null,
            });
            setHeeftDrempels(true);
            const w = res.data.waarschuwingen;
            setMelding(
                w.length > 0
                    ? { soort: 'warn', tekst: `Opgeslagen met opmerking: ${w.join('; ')}` }
                    : { soort: 'ok', tekst: 'A–E drempels opgeslagen.' },
            );
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setMelding({ soort: 'err', tekst: detail || 'Opslaan mislukt.' });
        } finally {
            setSaving(false);
        }
    };

    const handleReset = async () => {
        setSaving(true);
        setMelding(null);
        try {
            await kompasAdminAPI.deleteIndicatorLabels(indicatorUuid);
            setHeeftDrempels(false);
            setBanden(LEEG_BANDEN);
            setBron('');
            setMelding({ soort: 'ok', tekst: 'Drempels verwijderd (kwintielen worden gebruikt).' });
        } catch {
            setMelding({ soort: 'err', tekst: 'Verwijderen mislukt.' });
        } finally {
            setSaving(false);
        }
    };

    if (loading) {
        return <p style={{ fontSize: '0.8rem', color: 'var(--color-text-muted)' }}>Drempels laden...</p>;
    }

    return (
        <div style={{ marginTop: '1rem', paddingTop: '1rem', borderTop: '1px solid var(--color-border)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.5rem' }}>
                <strong style={{ fontSize: '0.85rem' }}>
                    Labels A–E {eenheid ? `(${eenheid})` : ''}
                </strong>
                <span className="badge" style={{ fontSize: '0.7rem' }}>
                    {heeftDrempels ? 'Vaste drempels' : 'Kwintielen'}
                </span>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: '88px 1fr 1fr', gap: '0.35rem', alignItems: 'center', fontSize: '0.78rem' }}>
                <span style={{ color: 'var(--color-text-muted)' }}>Label</span>
                <span style={{ color: 'var(--color-text-muted)' }}>Van (≥)</span>
                <span style={{ color: 'var(--color-text-muted)' }}>Tot (&lt;)</span>
                {banden.map((b, idx) => (
                    <React.Fragment key={b.label}>
                        <label htmlFor={`drempel-${b.label}-onder`} style={{ fontWeight: 600 }}>
                            {b.label} · {LABEL_NAMEN[b.label]}
                        </label>
                        <input
                            id={`drempel-${b.label}-onder`}
                            type="number"
                            step="any"
                            className="form-control"
                            style={{ padding: '0.25rem 0.4rem', fontSize: '0.78rem' }}
                            placeholder="-∞"
                            value={b.ondergrens ?? ''}
                            onChange={(e) => updateGrens(idx, 'ondergrens', e.target.value)}
                            aria-label={`Label ${b.label} ondergrens`}
                        />
                        <input
                            id={`drempel-${b.label}-boven`}
                            type="number"
                            step="any"
                            className="form-control"
                            style={{ padding: '0.25rem 0.4rem', fontSize: '0.78rem' }}
                            placeholder="+∞"
                            value={b.bovengrens ?? ''}
                            onChange={(e) => updateGrens(idx, 'bovengrens', e.target.value)}
                            aria-label={`Label ${b.label} bovengrens`}
                        />
                    </React.Fragment>
                ))}
            </div>

            <div style={{ marginTop: '0.5rem' }}>
                <input
                    type="text"
                    className="form-control"
                    style={{ padding: '0.25rem 0.4rem', fontSize: '0.78rem' }}
                    placeholder="Bron (bijv. Monitoring KA SWF)"
                    value={bron}
                    onChange={(e) => setBron(e.target.value)}
                    aria-label="Drempelbron"
                />
            </div>

            {lokaalAdvies.length > 0 && (
                <p style={{ marginTop: '0.4rem', fontSize: '0.75rem', color: '#f59e0b' }}>
                    {lokaalAdvies[0]}
                </p>
            )}
            {melding && (
                <p style={{
                    marginTop: '0.4rem',
                    fontSize: '0.75rem',
                    color: melding.soort === 'err' ? '#ef4444' : melding.soort === 'warn' ? '#f59e0b' : '#22c55e',
                }}>
                    {melding.tekst}
                </p>
            )}

            <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.6rem' }}>
                <button type="button" className="btn btn-primary" style={{ fontSize: '0.78rem', padding: '0.35rem 0.65rem' }}
                    onClick={handleOpslaan} disabled={saving}>
                    {saving ? 'Opslaan...' : 'Drempels opslaan'}
                </button>
                {heeftDrempels && (
                    <button type="button" className="btn btn-secondary" style={{ fontSize: '0.78rem', padding: '0.35rem 0.65rem' }}
                        onClick={handleReset} disabled={saving}>
                        Kwintielen
                    </button>
                )}
            </div>
        </div>
    );
};
