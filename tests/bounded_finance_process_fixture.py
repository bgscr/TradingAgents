"""In-process financial coordinator double for bounded parent tests."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def install_finance_process(tmp_path, monkeypatch, module):
    """Simulate the coordinator process only. Run both financial operations on the real store."""
    import subprocess

    import session_token_pipe
    from accept_financial_statements import load_shared_binding
    from diagnostic_runtime import SharedStatementStorage

    from tests.test_financial_acceptance_scope import fake_https, sample_rows
    from tradingagents import statement_acceptance

    def popen(command, *, cwd, env, stdin, close_fds):
        assert command[:5] == [
            sys.executable, '-I', '-S', '-B', str(ROOT / 'scripts/accept_financial_statements.py'),
        ]
        assert cwd == ROOT and stdin == subprocess.PIPE and close_fds
        assert '--session-token-stdin' in command and '--authorize-live' in command
        assert '--authorize-initialization-probes' in command and '--allow-optional-financial-gaps' in command
        assert '--use-project-env' not in command and '--full-ticket-stdin' not in command
        assert 'public-synthetic-only' not in command and 'public-synthetic-only' not in env.values()

        def option(name):
            assert command.count(name) == 1
            return command[command.index(name) + 1]

        output = Path(option('--output'))
        assert output.parent.parent == tmp_path / 'sessions' and output.name == 'refresh'
        binding_path = Path(option('--shared-binding'))
        assert binding_path == output.parent / 'shared-binding.json'
        request = {key: option('--' + key.replace('_', '-'))
                   for key in ('ticker', 'destination', 'account', 'as_of')}
        assert request['destination'] == module.DESTINATION
        binding = load_shared_binding(binding_path, **request)
        request.update(shared_binding=binding, shared_storage=SharedStatementStorage(binding['storage']),
                       allow_optional_gaps=True)

        def communicate(*, input):
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, 'rb') as reader:
                with os.fdopen(write_fd, 'wb') as writer:
                    writer.write(input)
                token = session_token_pipe.read_session_token(reader, output.parent.name)
            assert token == 'public-synthetic-only'
            with monkeypatch.context() as wire:
                calls = fake_https(wire, sample_rows)
                live = statement_acceptance.acquire(output, **request, token=token)
                assert live['status'] == 'acquired', live.get('failure', {}).get('error_code')
                assert [c['api_name'] for c in calls] == live['endpoints']
                count = len(calls)
                reuse = statement_acceptance.reuse(output, **request)
                assert reuse['status'] == 'reused' and len(calls) == count
            assert live['views'] == reuse['views'] and len(live['views']) == 6
            # Synthetic role identifiers exercise the parent receipt reader. No OS worker ran.
            documents = {
                'live': dict(live, pid='simulated-acquisition'),
                'reuse': dict(reuse, pid='simulated-reuse'),
                'contract': {'request': {'shared_binding': binding}, 'allow_optional_financial_gaps': True},
                'result': {'passed': True, 'status': 'passed', 'same_six_views_and_timestamps': True},
            }
            output.mkdir(exist_ok=True)
            for name, doc in documents.items():
                with (output / (name + '.json')).open('x', encoding='utf-8') as stream:
                    json.dump(doc, stream)
            process.returncode = 0

        process = SimpleNamespace(stdin=None, returncode=None, communicate=communicate, wait=lambda: 1)
        return process

    # Replace this caller's subprocess dependency alone. Other Popen users retain the offline guard.
    monkeypatch.setattr(session_token_pipe, 'subprocess', SimpleNamespace(
        Popen=popen, PIPE=subprocess.PIPE, CompletedProcess=subprocess.CompletedProcess))
