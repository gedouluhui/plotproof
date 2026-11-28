"""The CLI boundary must fail closed without leaking user diagnostics."""
import json
from pathlib import Path

import pytest

from plotproof import cli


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
        cli.CheckError('PRIVATE_USER_DETAIL')))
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


def test_keyboard_interrupt_is_not_converted(tmp_path):
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    raise KeyboardInterrupt()\n', encoding='utf-8')
    with pytest.raises(KeyboardInterrupt):
        cli.main(['check', str(module)])
