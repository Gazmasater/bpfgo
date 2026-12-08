"""Validate already reviewed artifacts; this script does not perform visual review."""
import datetime
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import unquote
from stage12_summarize import ROOT, BASE


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    assert not (BASE / 'artifact-manifest.json').exists(), 'Do not write after sealing'
    target = BASE / 'final-qa.json'
    assert not target.exists(), 'Preserve an existing final review'
    review = read(BASE / 'figure-review-records.json')
    images = review['images']
    figures = BASE / 'analysis/figures'
    assert len(images) == len({row['name'] for row in images}) == 16
    assert {row['name'] for row in images} == {p.stem for p in figures.glob('*.png')}
    assert {row['name'] for row in images} == {p.stem for p in figures.glob('*.svg')}
    for row in images:
        png = figures / (row['name'] + '.png')
        svg = figures / (row['name'] + '.svg')
        assert sha(png) == row['sha256'], 'Reviewed PNG changed: ' + row['name']
        assert ET.parse(svg).getroot().tag.endswith('svg')
        row['svg_sha256'] = sha(svg)
    integrity = read(BASE / 'analysis/integrity.json')
    assert integrity['passed'] and not integrity['mismatches']
    assert not read(BASE / 'analysis/study-summary-method.json')['pending_uniform_reanalysis']
    assert read(BASE / 'analysis/summary.json')['completed_analyzed'] == 91
    environment = read(BASE / 'final-environment/summary.json')
    for key in ('original_lab_specs_unchanged', 'same_kind_node_container',
                'original_lab_smoke_pass', 'all_nodes_ready', 'stage12_namespace_deleted'):
        assert environment[key], key
    assert environment['stage12_active_workloads'] == 0
    code = read(BASE / 'analysis/final-code-validation.json')
    assert code['after_resource_audit_fix']['tests']['exit_code'] == 0
    assert code['after_resource_audit_fix']['tests']['tests'] == 25
    assert code['last_plot_only_correction']['exit_code'] == 0
    documents = [ROOT / 'STAGE12_REPORT.md', ROOT / 'docs/stage12-baseline-protocol.md',
                 ROOT / 'docs/stage12-measurement-semantics.md', ROOT / 'docs/stage12-run-notes.md']
    links = []
    self_references = []
    for document in documents:
        body = document.read_text(encoding='utf-8-sig')
        for label, destination in re.findall(r'\[([^\]]*)\]\(([^\s)]+)\)', body):
            if destination.startswith(('https://', 'http://', '#')):
                continue
            path = (document.parent / unquote(destination.split('#', 1)[0])).resolve()
            if path == target.resolve():
                self_references.append(str(document.relative_to(ROOT)))
            else:
                assert path.exists(), str(document) + ': missing ' + destination
            links.append(dict(document=str(document.relative_to(ROOT)), label=label, target=destination))
    assert self_references, 'Report must link the review being created'
    result = dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  report_complete=True, figures_reviewed=True, links_checked=True,
                  report_scope='Completed investigation with explicit negative/unknown causal and recovery results; not all scientific hypotheses resolved.',
                  visual_review=review, png_svg_pairs=16, local_links=links,
                  self_links_created_by_this_write=self_references,
                  external_links='Primary sources consulted during study; no new final availability assertion.',
                  documents_sha256={str(path.relative_to(ROOT)): sha(path) for path in documents},
                  integrity_checks=integrity['checks_performed'],
                  completed_analyzed=91, pending_uniform_reanalysis=[],
                  environment_summary_sha256=sha(BASE / 'final-environment/summary.json'),
                  code_validation_sha256=sha(BASE / 'analysis/final-code-validation.json'),
                  final_step='Run stage12_seal.py after this file. No artifact writes after successful sealing.')
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    assert all((ROOT / entry['document']).parent.joinpath(unquote(entry['target'].split('#', 1)[0])).resolve().exists() for entry in links)
    print(json.dumps(dict(path=str(target), png_svg_pairs=16, local_links=len(links), passed=True)), flush=True)


if __name__ == '__main__':
    main()
