"""Output destinations are preflighted and published as one recoverable pair."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from plotproof import cli


def report(state='PASS'):
    return SimpleNamespace(state=state, to_dict=lambda: {'state': state})


def test_json_html_aliases_are_refused_even_with_force(tmp_path):
    destination = tmp_path / 'report.json'
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(destination), str(destination), force=True)
    assert caught.value.code == 'OUTPUT_ALIAS'


@pytest.mark.parametrize('alias', ['direct', 'symlink', 'hardlink'])
def test_output_cannot_alias_input_module(tmp_path, alias):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    destination = module
    if alias != 'direct':
        destination = tmp_path / ('alias.py' if alias == 'symlink' else 'hard.py')
        try:
            if alias == 'symlink':
                destination.symlink_to(module)
            else:
                os.link(module, destination)
        except OSError as error:
            pytest.skip('link creation unsupported: %s' % error)
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(destination), None, force=True, input_path=module)
    assert caught.value.code == 'INPUT_ALIAS'
    assert module.read_text(encoding='utf-8') == 'def figure(): pass\n'


def test_symlink_destination_is_refused_even_when_dangling(tmp_path):
    target = tmp_path / 'old.json'
    destination = tmp_path / 'report.json'
    try:
        destination.symlink_to(target)
    except OSError as error:
        pytest.skip('symlink creation unsupported: %s' % error)
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(destination), None, force=True)
    assert caught.value.code == 'OUTPUT_SYMLINK'
    assert not target.exists()


def test_existing_outputs_need_force_and_forced_replacement_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    json_path, html_path = tmp_path / 'report.json', tmp_path / 'report.html'
    json_path.write_text('old json', encoding='utf-8')
    html_path.write_text('old html', encoding='utf-8')
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(json_path), str(html_path))
    assert caught.value.code == 'OUTPUT_EXISTS'
    assert json_path.read_text(encoding='utf-8') == 'old json'
    assert html_path.read_text(encoding='utf-8') == 'old html'
    cli._save(report(), str(json_path), str(html_path), force=True)
    assert json.loads(json_path.read_text(encoding='utf-8')) == {'state': 'PASS'}
    assert html_path.read_text(encoding='utf-8') == '<p>new</p>\n'


@pytest.mark.parametrize('existing', [False, True])
def test_second_publication_failure_rolls_back_both_outputs(tmp_path, monkeypatch, existing):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    json_path, html_path = tmp_path / 'report.json', tmp_path / 'report.html'
    if existing:
        json_path.write_text('old json', encoding='utf-8')
        html_path.write_text('old html', encoding='utf-8')
    replace = os.replace
    def fail_second(source, destination):
        if Path(destination) == html_path:
            raise OSError('injected second publication failure')
        return replace(source, destination)
    monkeypatch.setattr(cli.os, 'replace', fail_second)
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(json_path), str(html_path), force=True)
    assert caught.value.code == 'OUTPUT_PUBLISH_FAILED'
    if existing:
        assert json_path.read_text(encoding='utf-8') == 'old json'
        assert html_path.read_text(encoding='utf-8') == 'old html'
        assert not json_path.with_name(json_path.name + '.plotproof-backup').exists()
        assert not html_path.with_name(html_path.name + '.plotproof-backup').exists()
    else:
        assert not json_path.exists() and not html_path.exists()


def test_backup_cleanup_failure_does_not_turn_successful_publication_into_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    destination = tmp_path / 'report.json'
    destination.write_text('old json', encoding='utf-8')
    original_unlink = Path.unlink
    def fail_backup_cleanup(path, *args, **kwargs):
        if path.name.endswith('.plotproof-backup'):
            raise OSError('injected cleanup failure')
        return original_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail_backup_cleanup)
    cli._save(report(), str(destination), None, force=True)
    assert json.loads(destination.read_text(encoding='utf-8')) == {'state': 'PASS'}
    assert (tmp_path / 'report.json.plotproof-backup').read_text(encoding='utf-8') == 'old json'


def test_render_time_destination_creation_is_not_overwritten(tmp_path, monkeypatch):
    destination = tmp_path / 'report.json'

    def create_destination(report):
        destination.write_text('concurrent', encoding='utf-8')
        return '<p>new</p>\n'

    monkeypatch.setattr(cli, 'render_html', create_destination)
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(destination), str(tmp_path / 'report.html'))
    assert caught.value.code == 'OUTPUT_CONFLICT'
    assert destination.read_text(encoding='utf-8') == 'concurrent'
    assert not (tmp_path / 'report.html').exists()


def test_partial_backup_copy_is_removed_on_failure(tmp_path, monkeypatch):
    destination = tmp_path / 'report.json'
    destination.write_text('old', encoding='utf-8')
    backup = destination.with_name(destination.name + '.plotproof-backup')

    def partial_copy(source, target):
        Path(target).write_text('partial', encoding='utf-8')
        raise OSError('injected copy failure')

    monkeypatch.setattr(cli.shutil, 'copy2', partial_copy)
    with pytest.raises(cli.OutputError):
        cli._save(report(), str(destination), None, force=True)
    assert destination.read_text(encoding='utf-8') == 'old'
    assert not backup.exists()


def test_factory_replacement_after_preflight_is_not_overwritten_with_force(tmp_path, monkeypatch):
    from test_export import figure

    destination = tmp_path / 'report.json'
    destination.write_text('old', encoding='utf-8')
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    return None\n', encoding='utf-8')

    def replace_during_factory(*args):
        destination.write_text('user replacement', encoding='utf-8')
        return figure()

    monkeypatch.setattr(cli, '_load_figure', replace_during_factory)
    monkeypatch.setattr(cli, 'check_figure', lambda *args, **kwargs: report())
    result = cli.main(['check', str(module), '--json', str(destination), '--force'])
    assert result == 2
    assert destination.read_text(encoding='utf-8') == 'user replacement'


def test_import_failure_error_output_preserves_post_preflight_replacement(tmp_path, monkeypatch):
    destination = tmp_path / 'report.json'
    destination.write_text('old', encoding='utf-8')
    module = tmp_path / 'figure.py'
    module.write_text('raise ImportError("user import")\n', encoding='utf-8')

    def replace_then_fail(*args):
        destination.write_text('user replacement', encoding='utf-8')
        raise ImportError('user import')

    monkeypatch.setattr(cli, '_load_figure', replace_then_fail)
    result = cli.main(['check', str(module), '--json', str(destination), '--force'])
    assert result == 2
    assert destination.read_text(encoding='utf-8') == 'user replacement'


def test_relative_demo_output_can_be_force_refreshed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(['demo', '--output', 'demo']) == 0
    assert cli.main(['demo', '--output', 'demo', '--force']) == 0


def test_rollback_attempts_second_restore_after_first_restore_fails(tmp_path, monkeypatch):
    first, second, third = (tmp_path / name for name in ('first.json', 'second.json', 'third.json'))
    for path in (first, second, third):
        path.write_text('old ' + path.name, encoding='utf-8')
    replace = os.replace
    def fail_first_restore(source, destination):
        if Path(destination) == second and str(source).endswith('.plotproof-backup'):
            raise OSError('injected first restore failure')
        if Path(destination) == third and str(source).endswith('.tmp'):
            raise OSError('injected third publication failure')
        return replace(source, destination)
    monkeypatch.setattr(cli.os, 'replace', fail_first_restore)
    with pytest.raises(cli.OutputError) as caught:
        cli._publish_texts([(path, 'new') for path in (first, second, third)])
    assert caught.value.code == 'OUTPUT_ROLLBACK_FAILED'
    assert first.read_text(encoding='utf-8') == 'old first.json'
    assert third.read_text(encoding='utf-8') == 'old third.json'
    assert caught.value.recovery_backups == ('second.json.plotproof-backup',)


def test_rollback_failure_retains_named_recovery_backups(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    json_path, html_path = tmp_path / 'report.json', tmp_path / 'report.html'
    json_path.write_text('old json', encoding='utf-8')
    html_path.write_text('old html', encoding='utf-8')
    replace = os.replace
    def fail_rollback(source, destination):
        if Path(destination) == json_path and str(source).endswith('.plotproof-backup'):
            raise OSError('injected rollback failure')
        if Path(destination) == html_path and not str(source).endswith('.plotproof-backup'):
            raise OSError('injected publication failure')
        return replace(source, destination)
    monkeypatch.setattr(cli.os, 'replace', fail_rollback)
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(json_path), str(html_path), force=True)
    assert caught.value.code == 'OUTPUT_ROLLBACK_FAILED'
    assert set(caught.value.recovery_backups) == {'report.json.plotproof-backup'}
    assert (tmp_path / 'report.json.plotproof-backup').read_text(encoding='utf-8') == 'old json'
    assert not (tmp_path / 'report.html.plotproof-backup').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows trailing-dot alias control')
def test_windows_trailing_dot_output_aliases_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    json_path = tmp_path / 'report.json'
    json_path.write_text('old json', encoding='utf-8')
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(json_path), str(json_path) + '.plotproof-backup.', force=True)
    assert caught.value.code == 'OUTPUT_AMBIGUOUS'
    assert json_path.read_text(encoding='utf-8') == 'old json'


def test_backup_name_collision_is_refused_before_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    json_path = tmp_path / 'report.json'
    html_path = tmp_path / 'report.json.plotproof-backup'
    json_path.write_text('old json', encoding='utf-8')
    with pytest.raises(cli.OutputError) as caught:
        cli._save(report(), str(json_path), str(html_path), force=True)
    assert caught.value.code == 'OUTPUT_BACKUP_EXISTS'
    assert json_path.read_text(encoding='utf-8') == 'old json'
    assert not html_path.exists()


def test_fdopen_failure_closes_descriptor_and_leaves_no_temporary(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    destination = tmp_path / 'report.json'

    def fail_fdopen(*args, **kwargs):
        raise OSError('injected fdopen failure')

    monkeypatch.setattr(cli.os, 'fdopen', fail_fdopen)
    with pytest.raises(cli.OutputError):
        cli._save(report(), str(destination), None)
    assert not destination.exists()
    assert not list(tmp_path.glob('*.tmp'))


def test_regular_file_parent_is_rejected_before_factory(tmp_path, capsys):
    parent = tmp_path / 'not-a-directory'
    parent.write_text('keep', encoding='utf-8')
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    raise RuntimeError("must not run")\n', encoding='utf-8')
    assert cli.main(['check', str(module), '--json', str(parent / 'report.json')]) == 2
    assert json.loads(capsys.readouterr().out)['status'] == 'ERROR'
    assert parent.read_text(encoding='utf-8') == 'keep'


def test_serialization_failure_publishes_nothing(tmp_path, monkeypatch):
    destination = tmp_path / 'report.json'
    broken = SimpleNamespace(to_dict=lambda: (_ for _ in ()).throw(ValueError('private')))
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    with pytest.raises(cli.OutputError) as caught:
        cli._save(broken, str(destination), str(tmp_path / 'report.html'))
    assert caught.value.code == 'OUTPUT_SERIALIZATION_FAILED'
    assert not destination.exists()


def test_cli_refuses_existing_report_before_running_factory(tmp_path, monkeypatch, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('def figure():\n    raise RuntimeError("must not run")\n', encoding='utf-8')
    destination = tmp_path / 'report.json'
    destination.write_text('old evidence', encoding='utf-8')
    assert cli.main(['check', str(module), '--json', str(destination)]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload['error']['code'] == 'OUTPUT_EXISTS'
    assert destination.read_text(encoding='utf-8') == 'old evidence'


def test_cli_forced_output_failure_does_not_replace_restored_evidence(tmp_path, monkeypatch, capsys):
    module = tmp_path / 'figure.py'
    module.write_text('def figure(): pass\n', encoding='utf-8')
    json_path, html_path = tmp_path / 'report.json', tmp_path / 'report.html'
    json_path.write_text('old json', encoding='utf-8')
    html_path.write_text('old html', encoding='utf-8')
    monkeypatch.setattr(cli, 'check_figure', lambda *a, **k: report())
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    replace = os.replace
    def fail_html(source, destination):
        if Path(destination) == html_path and not str(source).endswith('.plotproof-backup'):
            raise OSError('injected')
        return replace(source, destination)
    monkeypatch.setattr(cli.os, 'replace', fail_html)
    assert cli.main(['check', str(module), '--json', str(json_path),
                     '--html', str(html_path), '--force']) == 2
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'OUTPUT_PUBLISH_FAILED'
    assert json_path.read_text(encoding='utf-8') == 'old json'
    assert html_path.read_text(encoding='utf-8') == 'old html'


def test_demo_preflight_rejects_cross_report_hardlink_aliases(tmp_path):
    output = tmp_path / 'demo'
    output.mkdir()
    first = output / 'clean.json'
    first.write_text('old evidence', encoding='utf-8')
    try:
        os.link(first, output / 'clipped.html')
    except OSError as error:
        pytest.skip('hardlink creation unsupported: %s' % error)
    assert cli.main(['demo', '--output', str(output), '--force']) == 2
    assert first.read_text(encoding='utf-8') == 'old evidence'


def test_demo_refuses_old_evidence_without_force_and_replaces_with_force(tmp_path, monkeypatch):
    output = tmp_path / 'demo'
    output.mkdir()
    old = output / 'clean.json'
    old.write_text('old evidence', encoding='utf-8')
    monkeypatch.setattr(cli, 'render_html', lambda report: '<p>new</p>\n')
    monkeypatch.setattr(cli, 'check_figure', lambda fig, **kwargs: report('FAIL' if 'clipped' in str(fig) else 'PASS'))
    assert cli.main(['demo', '--output', str(output)]) == 2
    assert old.read_text(encoding='utf-8') == 'old evidence'
    monkeypatch.setattr(cli, '_demo_figure', lambda deliberate: 'clipped' if deliberate else 'clean')
    assert cli.main(['demo', '--output', str(output), '--force']) == 0
    assert json.loads(old.read_text(encoding='utf-8')) == {'state': 'PASS'}
