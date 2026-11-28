"""The CLI boundary must fail closed without leaking user diagnostics."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from unittest.mock import patch

from plotproof import cli
from plotproof.export import CheckError


def invoke(monkeypatch, capsys, module, *options):
    assert cli.main(['check', str(module), *options]) == 2
    captured = capsys.readouterr()
    assert captured.err == ''
    assert 'Traceback' not in captured.out
    return json.loads(captured.out)


def assert_error(payload, code, private='PRIVATE_USER_DETAIL'):
    assert payload['status'] == 'ERROR'
    assert payload['error']['code'] == code
    assert isinstance(payload['error']['message'], str) and payload['error']['message']
    assert private not in json.dumps(payload)
    assert 'Traceback' not in json.dumps(payload)


def test_missing_module_has_stable_input_error_and_safe_json_report(tmp_path, capsys):
    destination = tmp_path / 'missing.json'
    payload = invoke(None, capsys, tmp_path / 'absent.py', '--json', str(destination))
    assert_error(payload, 'INPUT_NOT_FOUND')
    assert json.loads(destination.read_text(encoding='utf-8')) == payload


def test_missing_factory_has_stable_factory_error(tmp_path, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('value = 1\n', encoding='utf-8')
    assert_error(invoke(None, capsys, module, '--factory', 'absent'), 'FACTORY_NOT_FOUND')


@pytest.mark.parametrize('phase', ['import', 'factory'])
@pytest.mark.parametrize('exception', ['RuntimeError("PRIVATE_USER_DETAIL")', 'SystemExit("PRIVATE_USER_DETAIL")'])
def test_user_exception_and_system_exit_are_structured(tmp_path, capsys, phase, exception):
    module = tmp_path / 'figure.py'
    module.write_text(
        'def figure():\n    raise %s\n' % exception if phase == 'factory' else
        'raise %s\n' % exception, encoding='utf-8')
    code = 'FACTORY_FAILED' if phase == 'factory' else 'IMPORT_FAILED'
    assert_error(invoke(None, capsys, module), code)


def test_module_attribute_lookup_exception_is_structured(tmp_path, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('def __getattr__(name):\n    raise ValueError("PRIVATE_USER_DETAIL")\n', encoding='utf-8')
    assert_error(invoke(None, capsys, module), 'IMPORT_FAILED')


def test_check_failure_has_stable_error(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    return object()\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: (_ for _ in ()).throw(
        CheckError('PRIVATE_USER_DETAIL')))
    assert_error(invoke(None, capsys, module), 'CHECK_FAILED')


def test_load_os_error_is_structured(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    monkeypatch.setattr(cli, '_load_figure', lambda *a: (_ for _ in ()).throw(PermissionError('PRIVATE_USER_DETAIL')))
    assert_error(invoke(None, capsys, module), 'INPUT_LOAD_FAILED')


def test_preflight_os_error_is_structured(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    monkeypatch.setattr(cli, '_preflight', lambda *a, **k: (_ for _ in ()).throw(PermissionError('PRIVATE_USER_DETAIL')))
    assert_error(invoke(None, capsys, module, '--json', str(tmp_path / 'report.json')), 'OUTPUT_FAILED')


def test_output_failure_has_stable_error(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    return object()\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: __import__('types').SimpleNamespace(state='PASS'))
    monkeypatch.setattr(cli, '_save', lambda *a, **k: (_ for _ in ()).throw(OSError('PRIVATE_USER_DETAIL')))
    assert_error(invoke(None, capsys, module, '--json', str(tmp_path / 'report.json')), 'OUTPUT_FAILED')


def test_serialization_error_is_published_to_safe_json(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    destination = tmp_path / 'report.json'
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: __import__('types').SimpleNamespace(state='PASS'))
    monkeypatch.setattr(cli, '_save', lambda *a, **k: (_ for _ in ()).throw(
        cli.OutputError('OUTPUT_SERIALIZATION_FAILED', 'Report serialization failed; no output was published.')))
    assert cli.main(['check', str(module), '--json', str(destination)]) == 2
    payload = json.loads(destination.read_text(encoding='utf-8'))
    assert payload['status'] == 'ERROR'
    assert payload['error']['code'] == 'OUTPUT_SERIALIZATION_FAILED'
    assert json.loads(capsys.readouterr().out) == payload


@pytest.mark.parametrize('value', ['0', '-1', '1.5', 'true'])
def test_invalid_budget_is_rejected_before_figure_loading(tmp_path, capsys, value):
    module = tmp_path / 'figure.py'
    module.write_text('raise RuntimeError("must not execute")\n', encoding='utf-8')
    assert_error(invoke(None, capsys, module, '--max-d3-work', value), 'INVALID_BUDGET')


def test_output_failure_does_not_hide_original_error(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('raise RuntimeError("PRIVATE_USER_DETAIL")\n', encoding='utf-8')
    monkeypatch.setattr(cli.os, 'fdopen', lambda *a, **k: (_ for _ in ()).throw(OSError('PRIVATE_USER_DETAIL')))
    assert_error(invoke(None, capsys, module, '--json', str(tmp_path / 'report.json')), 'IMPORT_FAILED')


def test_demo_preflight_os_error_is_structured(capsys, monkeypatch):
    monkeypatch.setattr(cli, '_preflight', lambda *a, **k: (_ for _ in ()).throw(PermissionError('PRIVATE_USER_DETAIL')))
    assert cli.main(['demo']) == 2
    captured = capsys.readouterr()
    assert captured.err == ''
    assert_error(json.loads(captured.out), 'OUTPUT_FAILED')


def test_error_report_exits_two_and_preserves_structured_evidence(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    error_report = __import__('types').SimpleNamespace(
        state='ERROR', to_dict=lambda: {'status': 'ERROR', 'error': {'code': 'CAPTURE', 'message': 'limited'}})
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: error_report)
    assert cli.main(['check', str(module)]) == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'ERROR'


def test_alias_refusal_does_not_overwrite_the_aliased_file(tmp_path, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    destination = tmp_path / 'report.json'
    destination.write_text('original evidence', encoding='utf-8')
    assert cli.main(['check', str(module), '--json', str(destination),
                     '--html', str(destination), '--force']) == 2
    assert destination.read_text(encoding='utf-8') == 'original evidence'
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'OUTPUT_ALIAS'


def test_broken_stdout_does_not_prevent_safe_error_file(tmp_path):
    destination = tmp_path / 'error.json'

    class BrokenStdout:
        def write(self, text):
            raise BrokenPipeError('injected stdout failure')

    with patch.object(cli.sys, 'stdout', BrokenStdout()):
        assert cli.main(['check', str(tmp_path / 'missing.py'), '--json', str(destination)]) == 2
    assert json.loads(destination.read_text(encoding='utf-8'))['error']['code'] == 'INPUT_NOT_FOUND'


def test_user_print_cannot_corrupt_or_leak_structured_error(tmp_path, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('print("PRIVATE_USER_DETAIL")\nraise RuntimeError("PRIVATE_USER_DETAIL")\n',
                      encoding='utf-8')
    payload = invoke(None, capsys, module)
    assert_error(payload, 'IMPORT_FAILED')


def test_low_level_stdout_write_cannot_corrupt_structured_error(tmp_path, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('import os\nos.write(1, b"PRIVATE_USER_DETAIL")\nraise RuntimeError("PRIVATE_USER_DETAIL")\n',
                      encoding='utf-8')
    payload = invoke(None, capsys, module)
    assert_error(payload, 'IMPORT_FAILED')


def test_subprocess_low_level_stdout_write_cannot_corrupt_error(tmp_path):
    module = tmp_path / 'figure.py'
    module.write_text('import os\nos.write(1, b"PRIVATE_USER_DETAIL")\nraise RuntimeError("PRIVATE_USER_DETAIL")\n',
                      encoding='utf-8')
    result = subprocess.run([sys.executable, '-m', 'plotproof', 'check', str(module)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace')
    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert_error(payload, 'IMPORT_FAILED')
    assert result.stderr == ''


def test_error_publication_rollback_names_reach_stdout(tmp_path, capsys, monkeypatch):
    json_path = tmp_path / 'report.json'
    html_path = tmp_path / 'report.html'
    json_path.write_text('old json', encoding='utf-8')
    html_path.write_text('old html', encoding='utf-8')
    replace = os.replace

    def fail_rollback(source, destination):
        if Path(destination) == html_path and not str(source).endswith('.plotproof-backup'):
            raise OSError('injected publication failure')
        if Path(destination) == json_path and str(source).endswith('.plotproof-backup'):
            raise OSError('injected rollback failure')
        return replace(source, destination)

    monkeypatch.setattr(cli.os, 'replace', fail_rollback)
    cli._emit_error('INPUT_NOT_FOUND', 'missing', str(json_path), str(html_path), force=True)
    payload = json.loads(capsys.readouterr().out)
    assert 'report.json.plotproof-backup' in payload['error']['recovery_backups']


def test_argparse_failure_is_structured(capsys):
    assert cli.main(['check']) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload['status'] == 'ERROR'
    assert payload['error']['code'] == 'INVALID_ARGUMENTS'


def test_system_exit_during_check_is_structured(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: (_ for _ in ()).throw(SystemExit(7)))
    assert_error(invoke(None, capsys, module), 'CHECK_FAILED')


def test_forced_precheck_error_updates_both_paired_outputs(tmp_path, capsys):
    json_path = tmp_path / 'report.json'
    html_path = tmp_path / 'report.html'
    json_path.write_text('{"state":"PASS"}', encoding='utf-8')
    html_path.write_text('<p>PASS</p>', encoding='utf-8')
    assert cli.main(['check', str(tmp_path / 'missing.py'), '--json', str(json_path),
                     '--html', str(html_path), '--force']) == 2
    assert json.loads(json_path.read_text(encoding='utf-8'))['status'] == 'ERROR'
    assert 'ERROR' in html_path.read_text(encoding='utf-8')
    assert 'PASS' not in html_path.read_text(encoding='utf-8')
    json.loads(capsys.readouterr().out)


def test_html_only_publication_failure_emits_only_error(tmp_path, capsys, monkeypatch):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: __import__('types').SimpleNamespace(
        state='PASS', to_dict=lambda: {'state': 'PASS'}))
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>PASS</p>')
    monkeypatch.setattr(cli, '_publish_texts', lambda *a, **k: (_ for _ in ()).throw(OSError('injected')))
    assert cli.main(['check', str(module), '--html', str(tmp_path / 'report.html')]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload['status'] == 'ERROR'
    assert payload['error']['code'] == 'OUTPUT_FAILED'


def test_demo_controls_must_be_clean_pass_and_clipped_fail(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, '_demo_figure', lambda deliberate: 'clipped' if deliberate else 'clean')
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>' + report.state + '</p>')
    states = {'clean': 'ERROR', 'clipped': 'FAIL'}
    monkeypatch.setattr(cli, 'check_figure', lambda fig, **kwargs: __import__('types').SimpleNamespace(
        state=states[fig], to_dict=lambda: {'state': states[fig]}))
    output = tmp_path / 'demo'
    assert cli.main(['demo', '--output', str(output)]) == 2
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'CHECK_FAILED'
    assert not output.exists()


def test_keyboard_interrupt_is_not_converted(tmp_path):
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    raise KeyboardInterrupt()\n', encoding='utf-8')
    with pytest.raises(KeyboardInterrupt):
        cli.main(['check', str(module)])
