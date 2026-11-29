"""Test-owned release snapshot for bounded CLI source-check callbacks."""
import hashlib
import json
from pathlib import Path


def synthetic_release_check(case_root, entry):
    """Bind the two exercised parent scripts in a disposable project (no install manifest)."""
    installed = Path(entry.__file__).resolve().parents[1]
    project = case_root / 'synthetic-release'
    scripts = project / 'scripts'
    scripts.mkdir(parents=True)
    files = []
    for name in ('analyze_mainland_bounded.py', 'session_token_pipe.py'):
        relative = 'scripts/' + name
        payload = (installed / relative).read_bytes()
        (project / relative).write_bytes(payload)
        files.append({'root': 'project', 'relative': relative,
                      'sha256': hashlib.sha256(payload).hexdigest()})
    manifest_file = case_root / 'synthetic-manifest.json'
    with manifest_file.open('x', encoding='utf-8') as handle:
        json.dump({'contract': 'bounded-mainland-release-v1',
                   'deployment_root': str(project), 'files': files}, handle)
    manifest = entry.read_json(manifest_file)

    def verify():
        entry.verify_release(manifest, source=project)
        # Keep the snapshot tied to the source actually used by this test.
        for item in files:
            assert hashlib.sha256((installed / item['relative']).read_bytes()).hexdigest() == item['sha256']

    return verify
