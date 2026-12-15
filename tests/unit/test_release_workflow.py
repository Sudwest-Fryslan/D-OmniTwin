"""Unit tests voor release- en CI-workflows (#575)."""

from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
RELEASE_YML = WORKFLOWS_DIR / "release.yml"

_INLINE_PY_RE = re.compile(r"python3?\s+-c\s+(['\"])(.*?)\1", re.DOTALL)


def _extraheer_inline_python(run_script: str) -> list[str]:
    """Haal inline `python3 -c '...'` / `\"...\"` scripts uit een workflow-runblok."""
    blokken = []
    for match in _INLINE_PY_RE.finditer(run_script):
        code = textwrap.dedent(match.group(2)).strip()
        if code:
            blokken.append(code)
    return blokken


def test_alle_workflow_yaml_en_inline_python_compileren():
    """Alle workflow-YAML-bestanden en inline python-blokken (incl. SBOM-samenvatting) zijn syntactisch geldig."""
    workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
    assert workflow_files, "Geen workflow-bestanden gevonden"

    release_samenvatting_gecompileerd = False
    for wf_pad in workflow_files:
        data = yaml.safe_load(wf_pad.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and "jobs" in data, f"Ongeldige workflow-structuur in {wf_pad.name}"
        for job_naam, job in data["jobs"].items():
            for stap in job.get("steps", []):
                run_cmd = stap.get("run")
                if not isinstance(run_cmd, str):
                    continue
                for idx, code in enumerate(_extraheer_inline_python(run_cmd)):
                    compile(code, f"{wf_pad.name}:{job_naam}:{stap.get('name', idx)}", "exec")
                    if wf_pad.name == "release.yml" and job_naam == "sbom" and stap.get("name") == "Samenvatting":
                        release_samenvatting_gecompileerd = True

    assert release_samenvatting_gecompileerd, "Samenvatting-stap in release.yml niet gevonden of niet gecompileerd"


def test_release_workflow_gebruikt_geen_gh_en_heeft_alleen_sbom_guard():
    """Workflows vertrouwen niet op een lokale `gh` CLI; release.yml gebruikt github-script@v9 en heeft alleen_sbom."""
    for wf_pad in sorted(WORKFLOWS_DIR.glob("*.yml")):
        data = yaml.safe_load(wf_pad.read_text(encoding="utf-8"))
        for job_naam, job in data["jobs"].items():
            for stap in job.get("steps", []):
                run_cmd = stap.get("run") or ""
                assert not re.search(r"(^|[;&|\s])gh\s+", run_cmd, re.MULTILINE), (
                    f"{wf_pad.name}:{job_naam} roept `gh` CLI aan (niet gegarandeerd op self-hosted runners)"
                )

    rel = yaml.safe_load(RELEASE_YML.read_text(encoding="utf-8"))
    # PyYAML laadt `on:` soms als boolean True
    triggers = rel.get("on") or rel.get(True)
    dispatch_inputs = triggers["workflow_dispatch"]["inputs"]
    assert "alleen_sbom" in dispatch_inputs
    assert dispatch_inputs["alleen_sbom"]["type"] == "boolean"
    assert dispatch_inputs["alleen_sbom"]["default"] is False

    publiceer_if = rel["jobs"]["publiceer"].get("if", "")
    assert "alleen_sbom" in publiceer_if

    upload_stappen = [s for s in rel["jobs"]["sbom"]["steps"] if s.get("name") == "Upload SBOM als release-asset"]
    assert len(upload_stappen) == 1
    assert upload_stappen[0]["uses"] == "actions/github-script@v9"


def test_samenvatting_script_verwerkt_sbom_json(tmp_path, monkeypatch, capsys):
    """Het exacte Samenvatting-script uit release.yml draait foutloos op echte CycloneDX- en SPDX-JSON."""
    rel = yaml.safe_load(RELEASE_YML.read_text(encoding="utf-8"))
    samenvatting_stap = next(s for s in rel["jobs"]["sbom"]["steps"] if s.get("name") == "Samenvatting")
    blokken = _extraheer_inline_python(samenvatting_stap["run"])
    assert len(blokken) == 1

    tag = "v0.7.0-test"
    (tmp_path / f"d-omnitwin-{tag}-sbom.cdx.json").write_text(
        json.dumps({"bomFormat": "CycloneDX", "components": [{"name": "a"}, {"name": "b"}]}),
        encoding="utf-8",
    )
    (tmp_path / f"d-omnitwin-{tag}-sbom.spdx.json").write_text(
        json.dumps({"spdxVersion": "SPDX-2.3", "packages": [{"name": "a"}, {"name": "b"}, {"name": "c"}]}),
        encoding="utf-8",
    )

    monkeypatch.setenv("TAG", tag)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))

    exec(compile(blokken[0], "release_samenvatting", "exec"), {})
    out = capsys.readouterr().out
    assert "### SBOM gepubliceerd" in out
    assert f"d-omnitwin-{tag}-sbom.cdx.json (2 componenten)" in out
    assert f"d-omnitwin-{tag}-sbom.spdx.json (3 pakketten)" in out


def test_vendor_mappen_hebben_geldige_package_json():
    """Elke gevendorde map onder static/vendor/ bevat een package.json dat past bij de mapnaam (#575)."""
    vendor_dir = ROOT / "static" / "vendor"
    mappen = sorted(p for p in vendor_dir.iterdir() if p.is_dir() and "@" in p.name)
    assert len(mappen) >= 7, f"Minder vendormappen dan verwacht: {[m.name for m in mappen]}"

    for map_pad in mappen:
        kortnaam, mapversie = map_pad.name.rsplit("@", 1)
        pkg_pad = map_pad / "package.json"
        assert pkg_pad.is_file(), f"package.json ontbreekt in {map_pad.relative_to(ROOT)}"
        meta = json.loads(pkg_pad.read_text(encoding="utf-8"))
        assert set(meta.keys()) == {"name", "version", "license"}, (
            f"Alleen name/version/license toegestaan in {pkg_pad.relative_to(ROOT)}, gevonden: {sorted(meta.keys())}"
        )
        assert meta.get("version") == mapversie, f"Versie in {pkg_pad.name} wijkt af van {map_pad.name}"
        assert meta.get("license"), f"Licentie ontbreekt in {pkg_pad.relative_to(ROOT)}"
        naam = meta.get("name", "")
        assert naam == kortnaam or naam.endswith(f"/{kortnaam}"), (
            f"Pakketnaam '{naam}' in {pkg_pad} past niet bij '{kortnaam}'"
        )


def test_spectral_gepind_en_lokale_ruleset():
    """Spectral-tag is overal gelijk gepind en .spectral.yaml gebruikt de lokale ADR 2.1 ruleset (#575)."""
    patroon = re.compile(r"stoplight/spectral:([0-9]+\.[0-9]+\.[0-9]+)")
    locaties = [
        WORKFLOWS_DIR / "ci.yml",
        ROOT / "AGENTS.md",
        ROOT / "docs" / "api" / "laden" / "README.md",
    ]
    gevonden_tags = set()
    for pad in locaties:
        tekst = pad.read_text(encoding="utf-8")
        assert "stoplight/spectral:6 " not in tekst, f"Ongepinde stoplight/spectral:6 gevonden in {pad.name}"
        matches = patroon.findall(tekst)
        assert matches, f"Geen gepinde stoplight/spectral:<x.y.z> tag gevonden in {pad.name}"
        gevonden_tags.update(matches)
    assert len(gevonden_tags) == 1, f"Uiteenlopende Spectral-versies: {gevonden_tags}"

    spectral_cfg = yaml.safe_load((ROOT / "docs" / "api" / ".spectral.yaml").read_text(encoding="utf-8"))
    extends = spectral_cfg["extends"]
    if isinstance(extends, str):
        extends = [extends]
    assert extends == ["./adr-2.1-ruleset.yaml"]
    ruleset_pad = ROOT / "docs" / "api" / "adr-2.1-ruleset.yaml"
    assert ruleset_pad.is_file()
    ruleset_data = yaml.safe_load(ruleset_pad.read_text(encoding="utf-8"))
    assert ruleset_data.get("extends") == "spectral:oas"
