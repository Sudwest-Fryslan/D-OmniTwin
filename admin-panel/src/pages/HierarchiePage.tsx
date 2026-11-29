import React, { useEffect, useRef, useState, useCallback } from 'react';
import { useQuery } from '@tanstack/react-query';
import * as d3 from 'd3';
import { hierarchyAPI, indicatorenAPI, kompasAdminAPI } from '../services/api';
import type { HierarchyNode, HierarchyResponse, Indicator, KompasClassificatie, KompasProfiel } from '../types';
import { ChevronRight, Database, Edit3, FileText, Layers, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { LabelDrempelEditor } from '../components/LabelDrempelEditor';

interface TreeNode extends d3.HierarchyNode<HierarchyNode> {
    x0?: number;
    y0?: number;
    _children?: TreeNode[];
}

export const HierarchiePage: React.FC = () => {
    const svgRef = useRef<SVGSVGElement>(null);
    const containerRef = useRef<HTMLDivElement>(null);
    const [selectedConfigId, setSelectedConfigId] = useState<number | null>(null);
    const [selectedNode, setSelectedNode] = useState<HierarchyNode | null>(null);
    const [selectedParentDbId, setSelectedParentDbId] = useState<number | null>(null);
    const [breadcrumbs, setBreadcrumbs] = useState<string[]>([]);
    const [dimensions, setDimensions] = useState({ width: 900, height: 600 });

    // Profiel-formulier
    const [profielFormMode, setProfielFormMode] = useState<'nieuw' | 'bewerk' | null>(null);
    const [profielNaam, setProfielNaam] = useState('');
    const [profielIcoon, setProfielIcoon] = useState('🌍');
    const [profielClassificatie, setProfielClassificatie] = useState<KompasClassificatie>('zscore');
    const [profielActief, setProfielActief] = useState(true);
    const [profielStandaard, setProfielStandaard] = useState(false);

    // Boom-mutaties
    const [knoopNaamEdit, setKnoopNaamEdit] = useState('');
    const [nieuwKindNaam, setNieuwKindNaam] = useState('');
    const [nieuwTitelNaam, setNieuwTitelNaam] = useState('');
    const [toonNieuwTitel, setToonNieuwTitel] = useState(false);

    // Indicator-koppeling
    const [indZoek, setIndZoek] = useState('');
    const [indResultaten, setIndResultaten] = useState<Indicator[]>([]);
    const [actieMelding, setActieMelding] = useState<{ err?: boolean; tekst: string } | null>(null);

    const { data: profielenData, refetch: refetchProfielen } = useQuery<{ configuraties: KompasProfiel[] }>({
        queryKey: ['kompas-profielen'],
        queryFn: async () => (await kompasAdminAPI.getProfielen()).data,
    });

    const profielen = React.useMemo(() => profielenData?.configuraties ?? [], [profielenData]);

    useEffect(() => {
        if (selectedConfigId === null && profielen.length > 0) {
            const std = profielen.find((p) => p.is_standaard) ?? profielen[0];
            setSelectedConfigId(std.id);
        }
    }, [profielen, selectedConfigId]);

    const actiefProfiel = profielen.find((p) => p.id === selectedConfigId) ?? null;

    const { data, isLoading, error, refetch } = useQuery<HierarchyResponse>({
        queryKey: ['hierarchy', selectedConfigId],
        queryFn: async () => (await hierarchyAPI.getTree(selectedConfigId ?? undefined)).data,
        enabled: selectedConfigId !== null,
    });

    useEffect(() => {
        const updateDimensions = () => {
            if (containerRef.current) {
                const { width, height } = containerRef.current.getBoundingClientRect();
                setDimensions({ width: Math.max(400, width - 40), height: Math.max(500, height - 140) });
            }
        };
        updateDimensions();
        window.addEventListener('resize', updateDimensions);
        return () => window.removeEventListener('resize', updateDimensions);
    }, []);

    useEffect(() => {
        setKnoopNaamEdit(selectedNode?.naam ?? '');
        setNieuwKindNaam('');
    }, [selectedNode]);

    useEffect(() => {
        if (selectedNode?.type !== 'onderdeel') {
            setIndResultaten([]);
            return;
        }
        const timer = setTimeout(() => {
            indicatorenAPI.getAll({ search: indZoek.trim() || undefined, limit: 12 })
                .then((res) => setIndResultaten(res.data.indicatoren ?? []))
                .catch(() => setIndResultaten([]));
        }, 200);
        return () => clearTimeout(timer);
    }, [indZoek, selectedNode?.type]);

    const herlaadAlles = async () => {
        await Promise.all([refetchProfielen(), refetch()]);
    };

    const openProfielForm = (mode: 'nieuw' | 'bewerk') => {
        setActieMelding(null);
        if (mode === 'bewerk' && actiefProfiel) {
            setProfielNaam(actiefProfiel.naam);
            setProfielIcoon(actiefProfiel.icoon || '🌍');
            setProfielClassificatie(actiefProfiel.classificatie);
            setProfielActief(actiefProfiel.is_actief);
            setProfielStandaard(actiefProfiel.is_standaard);
        } else {
            setProfielNaam('');
            setProfielIcoon('🧭');
            setProfielClassificatie('zscore');
            setProfielActief(true);
            setProfielStandaard(false);
        }
        setProfielFormMode(mode);
    };

    const slaProfielOp = async (e: React.FormEvent) => {
        e.preventDefault();
        setActieMelding(null);
        try {
            if (profielFormMode === 'nieuw') {
                const res = await kompasAdminAPI.createProfiel({
                    naam: profielNaam,
                    icoon: profielIcoon,
                    classificatie: profielClassificatie,
                    is_actief: profielActief,
                    is_standaard: profielStandaard,
                });
                setSelectedConfigId(res.data.id);
                setSelectedNode(null);
                setActieMelding({ tekst: `Profiel "${res.data.naam}" aangemaakt.` });
            } else if (profielFormMode === 'bewerk' && selectedConfigId !== null) {
                await kompasAdminAPI.updateProfiel(selectedConfigId, {
                    naam: profielNaam,
                    icoon: profielIcoon,
                    classificatie: profielClassificatie,
                    is_actief: profielActief,
                    is_standaard: profielStandaard,
                });
                setActieMelding({ tekst: 'Profiel bijgewerkt.' });
            }
            setProfielFormMode(null);
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Profiel opslaan mislukt.' });
        }
    };

    const voegTitelToe = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!selectedConfigId || !nieuwTitelNaam.trim()) return;
        setActieMelding(null);
        try {
            await kompasAdminAPI.addTitel(selectedConfigId, { naam: nieuwTitelNaam.trim() });
            setNieuwTitelNaam('');
            setToonNieuwTitel(false);
            setActieMelding({ tekst: 'Kwadrant/titel toegevoegd.' });
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Toevoegen mislukt.' });
        }
    };

    const hernoemKnoop = async () => {
        if (!selectedNode?.db_id || !knoopNaamEdit.trim()) return;
        if (selectedNode.type !== 'titel' && selectedNode.type !== 'thema' && selectedNode.type !== 'onderdeel') return;
        setActieMelding(null);
        try {
            await kompasAdminAPI.updateKnoop(selectedNode.type, selectedNode.db_id, { naam: knoopNaamEdit.trim() });
            setSelectedNode({ ...selectedNode, naam: knoopNaamEdit.trim() });
            setActieMelding({ tekst: 'Naam opgeslagen.' });
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Hernoemen mislukt.' });
        }
    };

    const voegKindToe = async (e: React.FormEvent) => {
        e.preventDefault();
        if (!selectedNode?.db_id || !nieuwKindNaam.trim()) return;
        setActieMelding(null);
        try {
            if (selectedNode.type === 'titel') {
                await kompasAdminAPI.addThema(selectedNode.db_id, { naam: nieuwKindNaam.trim() });
            } else if (selectedNode.type === 'thema') {
                await kompasAdminAPI.addOnderdeel(selectedNode.db_id, { naam: nieuwKindNaam.trim() });
            }
            setNieuwKindNaam('');
            setActieMelding({ tekst: 'Item toegevoegd.' });
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Toevoegen mislukt.' });
        }
    };

    const verwijderKnoop = async () => {
        if (!selectedNode?.db_id) return;
        if (selectedNode.type !== 'titel' && selectedNode.type !== 'thema' && selectedNode.type !== 'onderdeel') return;
        setActieMelding(null);
        try {
            await kompasAdminAPI.deleteKnoop(selectedNode.type, selectedNode.db_id);
            setSelectedNode(null);
            setActieMelding({ tekst: 'Item verwijderd.' });
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Verwijderen mislukt.' });
        }
    };

    const koppelIndicator = async (indicatorUuid: string) => {
        if (!selectedNode?.db_id || selectedNode.type !== 'onderdeel') return;
        setActieMelding(null);
        try {
            const res = await kompasAdminAPI.koppelIndicator(selectedNode.db_id, { indicator_uuid: indicatorUuid });
            setActieMelding({ tekst: `Indicator "${res.data.naam}" gekoppeld.` });
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Koppelen mislukt.' });
        }
    };

    const ontkoppelIndicator = async () => {
        if (!selectedNode?.uuid || !selectedParentDbId) return;
        setActieMelding(null);
        try {
            await kompasAdminAPI.ontkoppelIndicator(selectedParentDbId, selectedNode.uuid);
            setSelectedNode(null);
            setActieMelding({ tekst: 'Indicator ontkoppeld.' });
            await herlaadAlles();
        } catch (err: unknown) {
            const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            setActieMelding({ err: true, tekst: detail || 'Ontkoppelen mislukt.' });
        }
    };

    const selectNodeFromD3 = (d: TreeNode) => {
        if (d.data.id === 'root') return;
        setSelectedNode(d.data);
        setSelectedParentDbId(d.parent?.data.db_id ?? null);
        const path: string[] = [];
        let current: TreeNode | null = d;
        while (current) {
            if (current.data.id !== 'root') {
                path.unshift(current.data.naam);
            }
            current = current.parent as TreeNode | null;
        }
        setBreadcrumbs(path);
    };

    const renderTree = useCallback(() => {
        if (!data?.tree || !svgRef.current) return;

        const svg = d3.select(svgRef.current);
        svg.selectAll('*').remove();

        const margin = { top: 20, right: 120, bottom: 20, left: 150 };
        const width = dimensions.width - margin.left - margin.right;
        const height = dimensions.height - margin.top - margin.bottom;

        const rootData: HierarchyNode = {
            id: 'root',
            naam: actiefProfiel?.naam || 'Kompas Hiërarchie',
            type: 'titel',
            children: data.tree,
        };

        const root = d3.hierarchy<HierarchyNode>(rootData) as TreeNode;
        root.x0 = height / 2;
        root.y0 = 0;

        const collapse = (d: TreeNode) => {
            if (d.children && d.depth > 1) {
                d._children = d.children as TreeNode[];
                d.children = undefined;
                d._children.forEach(collapse);
            } else if (d.children) {
                d.children.forEach((child) => collapse(child as TreeNode));
            }
        };
        root.children?.forEach((child) => collapse(child as TreeNode));

        const treeLayout = d3.tree<HierarchyNode>().size([height, width]);
        const g = svg.append('g').attr('transform', `translate(${margin.left},${margin.top})`);

        const zoom = d3.zoom<SVGSVGElement, unknown>()
            .scaleExtent([0.3, 3])
            .on('zoom', (event) => {
                g.attr('transform', `translate(${margin.left + event.transform.x},${margin.top + event.transform.y}) scale(${event.transform.k})`);
            });
        svg.call(zoom);

        const update = (source: TreeNode) => {
            const heeftSvgAnim = typeof SVGSVGElement !== 'undefined' && typeof svgRef.current?.createSVGTransform === 'function';
            const duration = heeftSvgAnim ? 250 : 0;
            const treeData = treeLayout(root);
            const nodes = treeData.descendants() as TreeNode[];
            const links = treeData.links();

            nodes.forEach((d) => { d.y = d.depth * 180; });

            const node = g.selectAll<SVGGElement, TreeNode>('g.node').data(nodes, (d) => d.data.id);

            const nodeEnter = node.enter().append('g')
                .attr('class', 'node')
                .attr('transform', () => `translate(${source.y0 || 0},${source.x0 || 0})`)
                .style('cursor', 'pointer')
                .on('click', (event, d) => {
                    event.stopPropagation();
                    selectNodeFromD3(d);
                    if (d.children) {
                        d._children = d.children as TreeNode[];
                        d.children = undefined;
                    } else if (d._children) {
                        d.children = d._children;
                        d._children = undefined;
                    }
                    update(d);
                })
                .on('contextmenu', (event, d) => {
                    event.preventDefault();
                    selectNodeFromD3(d);
                });

            nodeEnter.append('circle')
                .attr('r', 6)
                .style('fill', (d) => (d._children ? 'var(--color-primary)' : '#fff'))
                .style('stroke', (d) => {
                    if (d.data.type === 'indicator') return '#3b82f6';
                    if (d.data.type === 'onderdeel') return '#22c55e';
                    if (d.data.type === 'thema') return '#eab308';
                    return '#8b5cf6';
                })
                .style('stroke-width', '2.5px');

            nodeEnter.append('text')
                .attr('dy', '.35em')
                .attr('x', (d) => (d.children || d._children ? -12 : 12))
                .attr('text-anchor', (d) => (d.children || d._children ? 'end' : 'start'))
                .text((d) => (d.data.naam.length > 35 ? d.data.naam.slice(0, 32) + '...' : d.data.naam))
                .style('fill', 'var(--color-text-primary)')
                .style('font-size', '12px');

            const nodeUpdate = nodeEnter.merge(node);
            if (duration > 0) {
                nodeUpdate.transition().duration(duration).attr('transform', (d) => `translate(${d.y},${d.x})`);
            } else {
                nodeUpdate.attr('transform', (d) => `translate(${d.y},${d.x})`);
            }
            nodeUpdate.select('circle').attr('r', 6).style('fill', (d) => (d._children ? 'var(--color-primary)' : '#fff'));

            if (duration > 0) {
                node.exit().transition().duration(duration).attr('transform', () => `translate(${source.y},${source.x})`).remove();
            } else {
                node.exit().remove();
            }

            const link = g.selectAll<SVGPathElement, d3.HierarchyLink<HierarchyNode>>('path.link')
                .data(links, (d) => d.target.data.id);

            const linkEnter = link.enter().insert('path', 'g')
                .attr('class', 'link')
                .attr('d', () => {
                    const o = { x: source.x0 || 0, y: source.y0 || 0 };
                    return diagonal({ source: o, target: o });
                })
                .style('fill', 'none')
                .style('stroke', 'var(--color-border)')
                .style('stroke-width', '1.5px');

            const linkMerged = linkEnter.merge(link);
            if (duration > 0) {
                linkMerged.transition().duration(duration)
                    .attr('d', (d) => diagonal({ source: { x: d.source.x || 0, y: d.source.y || 0 }, target: { x: d.target.x || 0, y: d.target.y || 0 } }));
                link.exit().transition().duration(duration)
                    .attr('d', () => diagonal({ source: { x: source.x || 0, y: source.y || 0 }, target: { x: source.x || 0, y: source.y || 0 } }))
                    .remove();
            } else {
                linkMerged.attr('d', (d) => diagonal({ source: { x: d.source.x || 0, y: d.source.y || 0 }, target: { x: d.target.x || 0, y: d.target.y || 0 } }));
                link.exit().remove();
            }

            nodes.forEach((d) => {
                d.x0 = d.x;
                d.y0 = d.y;
            });
        };

        const diagonal = (d: { source: { x: number; y: number }; target: { x: number; y: number } }) =>
            `M${d.source.y},${d.source.x} C${(d.source.y + d.target.y) / 2},${d.source.x} ${(d.source.y + d.target.y) / 2},${d.target.x} ${d.target.y},${d.target.x}`;

        update(root);
    }, [data, dimensions, actiefProfiel?.naam]);

    useEffect(() => {
        renderTree();
    }, [renderTree]);

    const getTypeIcon = (type: string) => {
        switch (type) {
            case 'thema': return <Layers size={16} />;
            case 'onderdeel': return <Database size={16} />;
            case 'indicator': return <FileText size={16} />;
            default: return <Layers size={16} />;
        }
    };

    if (selectedConfigId === null && profielen.length === 0) {
        return (
            <div className="card" style={{ textAlign: 'center', padding: '3rem' }}>
                <RefreshCw size={32} className="spin" style={{ color: 'var(--color-primary)' }} />
                <p style={{ marginTop: '1rem', color: 'var(--color-text-secondary)' }}>Hiërarchie laden...</p>
            </div>
        );
    }

    if (error) {
        return (
            <div className="card" style={{ textAlign: 'center', padding: '2rem' }}>
                <p style={{ color: 'var(--color-error)' }}>Fout bij laden hiërarchie</p>
                <button className="btn btn-primary" onClick={() => refetch()} style={{ marginTop: '1rem' }}>
                    <RefreshCw size={16} /> Opnieuw proberen
                </button>
            </div>
        );
    }

    return (
        <div style={{ display: 'flex', gap: '1rem', height: 'calc(100vh - 140px)' }}>
            {/* Tree Visualization */}
            <div className="card" style={{ flex: 2, overflow: 'hidden' }} ref={containerRef}>
                <div className="card-header" style={{ flexWrap: 'wrap', gap: '0.5rem' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
                        <h3 className="card-title" style={{ margin: 0 }}>Kompasbeheer</h3>
                        <select
                            aria-label="Kompasprofiel"
                            className="form-control"
                            style={{ width: 'auto', minWidth: '210px', padding: '0.35rem 0.6rem', fontSize: '0.85rem' }}
                            value={selectedConfigId ?? ''}
                            onChange={(e) => {
                                setSelectedConfigId(Number(e.target.value));
                                setSelectedNode(null);
                                setBreadcrumbs([]);
                            }}
                        >
                            {profielen.map((p) => (
                                <option key={p.id} value={p.id}>
                                    {p.icoon} {p.naam} ({p.classificatie}){p.is_standaard ? ' · Standaard' : ''}{!p.is_actief ? ' · Inactief' : ''}
                                </option>
                            ))}
                        </select>
                    </div>
                    <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                        <button type="button" className="btn btn-secondary" onClick={() => openProfielForm('nieuw')} style={{ fontSize: '0.8rem' }}>
                            <Plus size={14} /> Nieuw profiel
                        </button>
                        {actiefProfiel && (
                            <button type="button" className="btn btn-secondary" onClick={() => openProfielForm('bewerk')} style={{ fontSize: '0.8rem' }}>
                                <Edit3 size={14} /> Profiel bewerken
                            </button>
                        )}
                        <button type="button" className="btn btn-secondary" onClick={() => setToonNieuwTitel((v) => !v)} style={{ fontSize: '0.8rem' }}>
                            <Plus size={14} /> Kwadrant
                        </button>
                        <button type="button" className="btn btn-secondary" onClick={() => herlaadAlles()} title="Ververs" aria-label="Hiërarchie verversen">
                            <RefreshCw size={16} />
                        </button>
                    </div>
                </div>

                {profielFormMode && (
                    <form onSubmit={slaProfielOp} style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'center', padding: '0.75rem', marginBottom: '0.75rem', background: 'var(--color-surface-light)', borderRadius: 'var(--radius-md)', fontSize: '0.82rem' }}>
                        <input type="text" className="form-control" style={{ width: '180px', padding: '0.3rem 0.5rem' }}
                            placeholder="Profielnaam" aria-label="Profielnaam" required
                            value={profielNaam} onChange={(e) => setProfielNaam(e.target.value)} />
                        <input type="text" className="form-control" style={{ width: '56px', padding: '0.3rem 0.5rem' }}
                            aria-label="Profielicoon" value={profielIcoon} onChange={(e) => setProfielIcoon(e.target.value)} />
                        <select className="form-control" style={{ width: '130px', padding: '0.3rem 0.5rem' }}
                            aria-label="Classificatie" value={profielClassificatie}
                            onChange={(e) => setProfielClassificatie(e.target.value as KompasClassificatie)}>
                            <option value="zscore">Z-score</option>
                            <option value="percentiel_8">Percentiel 1–8</option>
                            <option value="label_ae">Labels A–E</option>
                        </select>
                        <label style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                            <input type="checkbox" checked={profielActief} onChange={(e) => setProfielActief(e.target.checked)} /> Actief
                        </label>
                        <label style={{ display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                            <input type="checkbox" checked={profielStandaard} onChange={(e) => setProfielStandaard(e.target.checked)} /> Standaard
                        </label>
                        <button type="submit" className="btn btn-primary" style={{ padding: '0.3rem 0.7rem', fontSize: '0.8rem' }}>Opslaan</button>
                        <button type="button" className="btn btn-secondary" onClick={() => setProfielFormMode(null)} style={{ padding: '0.3rem 0.7rem', fontSize: '0.8rem' }}>Annuleer</button>
                    </form>
                )}

                {toonNieuwTitel && (
                    <form onSubmit={voegTitelToe} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', padding: '0.6rem', marginBottom: '0.75rem', background: 'var(--color-surface-light)', borderRadius: 'var(--radius-md)' }}>
                        <input type="text" className="form-control" style={{ maxWidth: '240px', padding: '0.3rem 0.5rem' }}
                            placeholder="Naam nieuw kwadrant / titel" aria-label="Nieuw kwadrant" required
                            value={nieuwTitelNaam} onChange={(e) => setNieuwTitelNaam(e.target.value)} />
                        <button type="submit" className="btn btn-primary" style={{ padding: '0.3rem 0.7rem', fontSize: '0.8rem' }}>Toevoegen</button>
                    </form>
                )}

                {breadcrumbs.length > 0 && (
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', padding: '0.4rem 0.8rem', background: 'var(--color-surface-light)', borderRadius: 'var(--radius-md)', marginBottom: '0.6rem', fontSize: '0.82rem' }}>
                        {breadcrumbs.map((crumb, i) => (
                            <React.Fragment key={i}>
                                {i > 0 && <ChevronRight size={14} style={{ color: 'var(--color-text-muted)' }} />}
                                <span style={{ color: i === breadcrumbs.length - 1 ? 'var(--color-primary)' : 'var(--color-text-secondary)' }}>{crumb}</span>
                            </React.Fragment>
                        ))}
                    </div>
                )}

                {data?.stats && (
                    <div style={{ display: 'flex', gap: '1rem', marginBottom: '0.5rem', fontSize: '0.75rem', color: 'var(--color-text-secondary)' }}>
                        <span><strong style={{ color: '#eab308' }}>{data.stats.themas}</strong> Thema's</span>
                        <span><strong style={{ color: '#22c55e' }}>{data.stats.onderdelen}</strong> Onderdelen</span>
                        <span><strong style={{ color: '#3b82f6' }}>{data.stats.indicatoren}</strong> Indicatoren</span>
                    </div>
                )}

                <p style={{ fontSize: '0.75rem', color: 'var(--color-text-muted)', marginBottom: '0.5rem' }}>
                    💡 Klik om te selecteren en uit/in te klappen • Scroll om te zoomen
                </p>

                <div style={{ background: 'var(--color-background)', borderRadius: 'var(--radius-md)', overflow: 'hidden' }}>
                    <svg ref={svgRef} width={dimensions.width} height={dimensions.height} style={{ display: 'block' }} />
                </div>
            </div>

            {/* Detail & Beheer Paneel */}
            <div className="card" style={{ flex: 1, maxWidth: '390px', overflowY: 'auto' }}>
                <h3 className="card-title" style={{ marginBottom: '0.75rem' }}>Details & Bewerken</h3>

                {actieMelding && (
                    <p style={{ fontSize: '0.8rem', marginBottom: '0.75rem', color: actieMelding.err ? '#ef4444' : '#22c55e' }}>
                        {actieMelding.tekst}
                    </p>
                )}

                {selectedNode ? (
                    <div>
                        <div style={{
                            display: 'inline-flex', alignItems: 'center', gap: '0.5rem', padding: '0.25rem 0.75rem',
                            background: selectedNode.type === 'indicator' ? 'rgba(59, 130, 246, 0.2)' :
                                selectedNode.type === 'onderdeel' ? 'rgba(34, 197, 94, 0.2)' : 'rgba(234, 179, 8, 0.2)',
                            color: selectedNode.type === 'indicator' ? '#3b82f6' :
                                selectedNode.type === 'onderdeel' ? '#22c55e' : '#eab308',
                            borderRadius: 'var(--radius-sm)', fontSize: '0.75rem', textTransform: 'uppercase', marginBottom: '0.75rem',
                        }}>
                            {getTypeIcon(selectedNode.type)}
                            {selectedNode.type}
                        </div>

                        <h4 style={{ marginBottom: '0.75rem', wordBreak: 'break-word' }}>{selectedNode.naam}</h4>

                        {(selectedNode.type === 'titel' || selectedNode.type === 'thema' || selectedNode.type === 'onderdeel') && selectedNode.db_id && (
                            <div style={{ marginBottom: '1rem', paddingBottom: '0.75rem', borderBottom: '1px solid var(--color-border)' }}>
                                <div style={{ display: 'flex', gap: '0.4rem', marginBottom: '0.5rem' }}>
                                    <input type="text" className="form-control" style={{ padding: '0.3rem 0.5rem', fontSize: '0.82rem' }}
                                        aria-label="Knoopnaam" value={knoopNaamEdit} onChange={(e) => setKnoopNaamEdit(e.target.value)} />
                                    <button type="button" className="btn btn-primary" style={{ fontSize: '0.78rem', padding: '0.3rem 0.6rem' }} onClick={hernoemKnoop}>
                                        Opslaan
                                    </button>
                                </div>

                                {(selectedNode.type === 'titel' || selectedNode.type === 'thema') && (
                                    <form onSubmit={voegKindToe} style={{ display: 'flex', gap: '0.4rem', marginTop: '0.5rem' }}>
                                        <input type="text" className="form-control" style={{ padding: '0.3rem 0.5rem', fontSize: '0.82rem' }}
                                            placeholder={selectedNode.type === 'titel' ? 'Nieuw thema...' : 'Nieuw onderdeel...'}
                                            aria-label="Nieuw sub-item"
                                            value={nieuwKindNaam} onChange={(e) => setNieuwKindNaam(e.target.value)} />
                                        <button type="submit" className="btn btn-secondary" style={{ fontSize: '0.78rem', padding: '0.3rem 0.6rem' }}>
                                            <Plus size={14} />
                                        </button>
                                    </form>
                                )}

                                {(selectedNode.children?.length ?? 0) === 0 && (
                                    <button type="button" className="btn btn-secondary" onClick={verwijderKnoop}
                                        style={{ marginTop: '0.6rem', fontSize: '0.78rem', color: '#ef4444' }}>
                                        <Trash2 size={14} /> Leeg item verwijderen
                                    </button>
                                )}
                            </div>
                        )}

                        {selectedNode.type === 'onderdeel' && selectedNode.db_id && (
                            <div style={{ marginBottom: '1rem' }}>
                                <strong style={{ fontSize: '0.82rem', display: 'block', marginBottom: '0.4rem' }}>Indicator koppelen</strong>
                                <input type="text" className="form-control" style={{ padding: '0.3rem 0.5rem', fontSize: '0.82rem', marginBottom: '0.4rem' }}
                                    placeholder="Zoek indicator..." aria-label="Zoek indicator om te koppelen"
                                    value={indZoek} onChange={(e) => setIndZoek(e.target.value)} />
                                <div style={{ maxHeight: '180px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                                    {indResultaten.map((ind) => (
                                        <div key={ind.uuid} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.4rem', fontSize: '0.78rem', padding: '0.25rem 0.4rem', background: 'var(--color-surface-light)', borderRadius: 'var(--radius-sm)' }}>
                                            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={ind.naam}>{ind.naam}</span>
                                            <button type="button" className="btn btn-secondary" style={{ padding: '0.15rem 0.45rem', fontSize: '0.72rem' }}
                                                onClick={() => koppelIndicator(ind.uuid)}>
                                                + Koppel
                                            </button>
                                        </div>
                                    ))}
                                </div>
                            </div>
                        )}

                        {selectedNode.uuid && (
                            <div style={{ fontSize: '0.82rem' }}>
                                <div style={{ marginBottom: '0.5rem' }}>
                                    <span style={{ color: 'var(--color-text-secondary)' }}>UUID:</span>
                                    <code style={{ marginLeft: '0.5rem', background: 'var(--color-surface-light)', padding: '0.125rem 0.4rem', borderRadius: 'var(--radius-sm)', fontSize: '0.7rem', wordBreak: 'break-all' }}>
                                        {selectedNode.uuid}
                                    </code>
                                </div>
                                {selectedParentDbId && (
                                    <button type="button" className="btn btn-secondary" onClick={ontkoppelIndicator}
                                        style={{ fontSize: '0.78rem', color: '#ef4444', marginBottom: '0.5rem' }}>
                                        <Trash2 size={14} /> Ontkoppel van onderdeel
                                    </button>
                                )}
                                <LabelDrempelEditor indicatorUuid={selectedNode.uuid} />
                            </div>
                        )}
                    </div>
                ) : (
                    <p style={{ color: 'var(--color-text-muted)', fontSize: '0.875rem' }}>
                        Klik op een kwadrant, thema, onderdeel of indicator in de boom om te bewerken of drempels in te stellen.
                    </p>
                )}
            </div>

            <style>{`
                @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
                .spin { animation: spin 1s linear infinite; }
            `}</style>
        </div>
    );
};
