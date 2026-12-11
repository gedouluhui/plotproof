"""Command line entry points: ``plotproof demo`` and ``plotproof check``."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from html import escape
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path, PureWindowsPath

from .export import CheckReport, check_figure, render_html
from .rules import DEFAULT_MAX_D3_WORK, validate_max_d3_work

_EXAMPLES = """examples:
  plotproof demo --output plotproof-demo
  plotproof check figure.py --output report.html
"""


class StructuredParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid command line')


@contextmanager
def _quiet_user_output():
    sys.stdout.flush()
    sys.stderr.flush()
    saved_stdout = os.dup(1)
    saved_stderr = os.dup(2)
    try:
        with open(os.devnull, 'w', encoding='utf-8') as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
            try:
                with redirect_stdout(sink), redirect_stderr(sink):
                    yield
            finally:
                sys.stdout.flush()
                sys.stderr.flush()
                os.dup2(saved_stdout, 1)
                os.dup2(saved_stderr, 2)
    finally:
        os.close(saved_stdout)
        os.close(saved_stderr)


class OutputError(ValueError):
    """A safe publication contract failed; details never contain user paths."""

    def __init__(self, code: str, message: str, recovery_backups: tuple[str, ...] = ()):
        self.code = code
        self.message = message
        self.recovery_backups = recovery_backups
        super().__init__(message)


def _error_payload(code: str, message: str, recovery_backups=()) -> dict:
    error: dict[str, object] = {'code': code, 'message': message}
    if recovery_backups:
        error['recovery_backups'] = list(recovery_backups)
    return {'status': 'ERROR', 'error': error}


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _preflight(json_path: str | None, html_path: str | None, *,
               force: bool = False, input_path: str | Path | None = None) -> tuple[Path | None, Path | None]:
    destinations: list[Path | None] = []
    source = Path(input_path).resolve() if input_path is not None else None
    for raw in (json_path, html_path):
        if not raw:
            destinations.append(None)
            continue
        path = Path(raw)
        if os.name == 'nt':
            for part in path.parts:
                if part == path.anchor:
                    continue
                if part.endswith(('.', ' ')) or ':' in part or PureWindowsPath(part).is_reserved():
                    raise OutputError('OUTPUT_AMBIGUOUS', 'Output paths contain ambiguous or reserved Windows components.')
        resolved = path.resolve()
        if source is not None and (resolved == source or _same_file(resolved, source)):
            raise OutputError('INPUT_ALIAS', 'An output destination aliases the input module.')
        if path.is_symlink():
            raise OutputError('OUTPUT_SYMLINK', 'Output destinations must not be symbolic links.')
        if resolved.exists() and not resolved.is_file():
            raise OutputError('OUTPUT_NOT_FILE', 'Output destinations must be regular files.')
        destinations.append(resolved)
    for target in destinations:
        if target is None:
            continue
        if target.parent.exists() and not target.parent.is_dir():
            raise OutputError('OUTPUT_PARENT', 'Output parent must be a directory.')
        backup = target.with_name(target.name + '.plotproof-backup')
        if backup in destinations or backup == source or backup.exists() or backup.is_symlink():
            raise OutputError('OUTPUT_BACKUP_EXISTS', 'A named recovery backup already exists or collides with an output.')
    first, second = destinations
    if first is not None and second is not None:
        if first == second or _same_file(first, second):
            raise OutputError('OUTPUT_ALIAS', 'JSON and HTML destinations must be different files.')
    if not force and any(path is not None and path.exists() for path in destinations):
        raise OutputError('OUTPUT_EXISTS', 'Output already exists; use --force to replace it explicitly.')
    return destinations[0], destinations[1]


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except BaseException:
        # Recovery/cleanup must not turn committed reports into a failed run.
        pass


def _output_identity(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OutputError('OUTPUT_CONFLICT', 'Output destination changed to a non-regular file.')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _expected_identities(items):
    return {path: _output_identity(path) for path, _ in items}


def _publish_texts(items: list[tuple[Path, str]], expected=None) -> None:
    """Publish in order with named backups and best-effort ordinary-failure rollback.

    This is not crash atomicity: a process/power loss between replacements can
    leave a mixed pair. Backups are named ``<target>.plotproof-backup``.
    """
    staged: list[tuple[Path, Path]] = []
    backups: dict[Path, Path] = {}
    published: list[Path] = []
    try:
        for path, text in items:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=path.parent)
            pending: int | None = fd
            temporary = Path(name)
            staged.append((path, temporary))
            try:
                handle = os.fdopen(fd, 'w', encoding='utf-8', newline='\n')
                pending = None
                with handle:
                    handle.write(text)
            finally:
                if pending is not None:
                    os.close(pending)
        for path, _ in staged:
            if expected is not None and _output_identity(path) != expected.get(path):
                raise OutputError('OUTPUT_CONFLICT', 'Output destination changed after preflight.')
            if path.exists():
                backup = path.with_name(path.name + '.plotproof-backup')
                if backup.exists() or backup.is_symlink():
                    raise OutputError('OUTPUT_BACKUP_EXISTS', 'A named recovery backup already exists.')
                try:
                    shutil.copy2(path, backup)
                except BaseException:
                    _remove_quietly(backup)
                    raise
                backups[path] = backup
        for path, temporary in staged:
            os.replace(temporary, path)
            published.append(path)
    except Exception as error:
        for path in list(backups):
            if path not in published:
                _remove_quietly(backups.pop(path))
        rollback_failed = []
        for path in reversed(published):
            try:
                if path in backups:
                    os.replace(backups[path], path)
                    backups.pop(path, None)
                else:
                    path.unlink(missing_ok=True)
            except Exception:
                rollback_failed.append(path)
        if rollback_failed:
            remaining = tuple(backup.name for backup in backups.values() if backup.exists())
            remaining += tuple(path.name for path in rollback_failed
                               if path not in backups and path.exists())
            raise OutputError('OUTPUT_ROLLBACK_FAILED',
                              'Publication and rollback failed; recover from the named backups or partial outputs.',
                              remaining) from None
        for backup in backups.values():
            _remove_quietly(backup)
        if isinstance(error, OutputError):
            raise
        raise OutputError('OUTPUT_PUBLISH_FAILED', 'Report publication failed; previous outputs were restored.') from None
    finally:
        for _, temporary in staged:
            _remove_quietly(temporary)
    for backup in backups.values():
        _remove_quietly(backup)


def _save(report: CheckReport, json_path: str | None, html_path: str | None, *,
          force: bool = False, input_path: str | Path | None = None, expected=None) -> None:
    json_target, html_target = _preflight(json_path, html_path, force=force, input_path=input_path)
    if expected is None:
        expected = _expected_identities([(path, '') for path in (json_target, html_target) if path is not None])
    try:
        payload = json.dumps(report.to_dict(), indent=2, sort_keys=True, allow_nan=False) + '\n'
        html = render_html(report) if html_target is not None else None
    except Exception:
        raise OutputError('OUTPUT_SERIALIZATION_FAILED', 'Report serialization failed; no output was published.') from None
    items: list[tuple[Path, str]] = []
    if json_target is not None:
        items.append((json_target, payload))
    if html_target is not None and html is not None:
        items.append((html_target, html))
    _publish_texts(items, expected)
    if json_target is None:
        sys.stdout.write(payload)


def _load_figure(module_path: str, factory: str):
    path = Path(module_path).resolve()
    if not path.is_file():
        raise FileNotFoundError
    spec = spec_from_file_location('plotproof_user_figure', path)
    if spec is None or spec.loader is None:
        raise ImportError
    module = module_from_spec(spec)
    try:
        with _quiet_user_output():
            spec.loader.exec_module(module)
    except SystemExit:
        raise
    except Exception:
        raise ImportError from None
    try:
        with _quiet_user_output():
            build = getattr(module, factory, None)
    except SystemExit:
        raise
    except Exception:
        raise ImportError from None
    if not callable(build):
        raise LookupError
    try:
        with _quiet_user_output():
            return build()
    except SystemExit:
        raise RuntimeError from None
    except Exception:
        raise RuntimeError from None


def _error_html(payload):
    error = payload['error']
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>PlotProof error</title>'
            '<h1>ERROR</h1><p><code>' + escape(error['code']) + '</code> ' +
            escape(error['message']) + '</p></html>\n')


def _emit_error(code: str, message: str, json_path: str | None, html_path: str | None = None, *,
                force: bool = False, input_path: str | Path | None = None,
                recovery_backups=(), expected=None) -> None:
    payload = _error_payload(code, message, recovery_backups)
    text = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + '\n'
    if json_path or html_path:
        try:
            json_target, html_target = _preflight(json_path, html_path, force=force, input_path=input_path)
            items = []
            if json_target is not None:
                items.append((json_target, text))
            if html_target is not None:
                items.append((html_target, _error_html(payload)))
            _publish_texts(items, _expected_identities(items) if expected is None else expected)
        except OutputError as publication_error:
            if publication_error.recovery_backups:
                payload = _error_payload(code, message, publication_error.recovery_backups)
                text = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + '\n'
        except Exception:
            pass
    try:
        sys.stdout.write(text)
    except OSError:
        pass


def _demo_figure(deliberate: bool):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(4, 3), dpi=100, layout='constrained')
    ax.bar(['alpha', 'beta', 'gamma'], [3, 5, 2])
    ax.set_xlabel('Category')
    ax.set_ylabel('Count', rotation=0)
    ax.set_title('PlotProof demo' if not deliberate else 'PlotProof demo (clipped)')
    if deliberate:
        # A real defect: the label starts inside the page and runs past the
        # right edge, so most of its characters are painted outside.
        fig.text(0.96, 0.55, 'This annotation runs past the edge', ha='left', va='center')
    return fig


def _check_command(args) -> int:
    try:
        args.max_d3_work = int(args.max_d3_work)
        validate_max_d3_work(args.max_d3_work)
        json_target, html_target = _preflight(args.json_path, args.html_path,
                                              force=args.force, input_path=args.module)
        expected = _expected_identities([(path, '') for path in (json_target, html_target)
                                         if path is not None])
    except OutputError as error:
        _emit_error(error.code, error.message, None)
        return 2
    except ValueError:
        _emit_error('INVALID_BUDGET', '--max-d3-work must be a positive integer.', None)
        return 2
    except OSError:
        _emit_error('OUTPUT_FAILED', 'Output destinations could not be preflighted.', None)
        return 2

    def emit(code, message, recovery=()):
        _emit_error(code, message, args.json_path, args.html_path,
                    force=args.force, input_path=args.module,
                    recovery_backups=recovery, expected=expected)

    try:
        fig = _load_figure(args.module, args.factory)
    except FileNotFoundError:
        emit('INPUT_NOT_FOUND', 'The input module does not exist.')
        return 2
    except OSError:
        emit('INPUT_LOAD_FAILED', 'The input module could not be read.')
        return 2
    except LookupError:
        emit('FACTORY_NOT_FOUND', 'The input module has no callable with the requested factory name.')
        return 2
    except ImportError:
        emit('IMPORT_FAILED', 'The input module could not be imported.')
        return 2
    except SystemExit:
        emit('IMPORT_FAILED', 'The input module exited during import.')
        return 2
    except RuntimeError:
        emit('FACTORY_FAILED', 'The figure factory failed.')
        return 2
    try:
        with _quiet_user_output():
            report = check_figure(fig, max_d3_work=args.max_d3_work)
    except SystemExit:
        emit('CHECK_FAILED', 'Figure checking failed.')
        return 2
    except Exception:
        emit('CHECK_FAILED', 'Figure checking failed.')
        return 2
    try:
        _save(report, args.json_path, args.html_path, force=args.force,
              input_path=args.module, expected=expected)
    except OutputError as error:
        if error.code == 'OUTPUT_SERIALIZATION_FAILED':
            emit(error.code, error.message, error.recovery_backups)
        else:
            _emit_error(error.code, error.message, None,
                        recovery_backups=error.recovery_backups)
        return 2
    except Exception:
        _emit_error('OUTPUT_FAILED', 'Report publication failed.', None)
        return 2
    if report.state == 'FAIL':
        return 1
    return 2 if report.state == 'ERROR' else 0


def _demo_command(args) -> int:
    output = Path(args.output).resolve()
    destinations: list[Path] = []
    try:
        for name in ('clean', 'clipped'):
            pair = _preflight(str(output / (name + '.json')),
                              str(output / (name + '.html')), force=args.force)
            destinations.extend(path for path in pair if path is not None)
        for index, path in enumerate(destinations):
            if any(path == other or _same_file(path, other) for other in destinations[index + 1:]):
                raise OutputError('OUTPUT_ALIAS', 'Demo report destinations must be different files.')
    except OutputError as error:
        _emit_error(error.code, error.message, None)
        return 2
    except OSError:
        _emit_error('OUTPUT_FAILED', 'Demo destinations could not be preflighted.', None)
        return 2
    expected = _expected_identities([(path, '') for path in destinations])
    try:
        reports = [(name, check_figure(_demo_figure(deliberate)))
                   for name, deliberate in (('clean', False), ('clipped', True))]
    except SystemExit:
        _emit_error('CHECK_FAILED', 'Demo figure checking failed.', None)
        return 2
    except Exception:
        _emit_error('CHECK_FAILED', 'Demo figure checking failed.', None)
        return 2
    if reports[0][1].state != 'PASS' or reports[1][1].state != 'FAIL':
        _emit_error('CHECK_FAILED', 'Demo clean/clipped controls did not produce their required states.', None)
        return 2
    try:
        # Stage both controls before publishing either, so serialization cannot
        # leave half of the demo evidence behind.
        staged = []
        for name, report in reports:
            staged.append((output / (name + '.json'),
                           json.dumps(report.to_dict(), indent=2, sort_keys=True, allow_nan=False) + '\n'))
            staged.append((output / (name + '.html'), render_html(report)))
        _publish_texts(staged, expected)
    except OutputError as error:
        _emit_error(error.code, error.message, None,
                    recovery_backups=error.recovery_backups)
        return 2
    except Exception:
        _emit_error('OUTPUT_FAILED', 'Demo report publication failed.', None)
        return 2
    for name, report in reports:
        print(f'{name}: {report.state}')
    return 0


def main(argv=None) -> int:
    parser = StructuredParser(prog='plotproof',
                                     description='Source-assisted export evidence for Matplotlib figures.',
                                     epilog=_EXAMPLES,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    demo = sub.add_parser('demo', help='run a clean and a deliberately clipped sample')
    demo.add_argument('--output', default='plotproof-demo', help='directory for reports')
    demo.add_argument('--force', action='store_true', help='replace existing demo reports explicitly')
    check = sub.add_parser('check', help='check a figure built by a Python file')
    check.add_argument('module', help='path to a .py file exposing figure()')
    check.add_argument('--factory', default='figure', help='callable returning a Figure (default: figure)')
    check.add_argument('--json', dest='json_path', default=None)
    check.add_argument('--html', dest='html_path', default=None)
    check.add_argument('--force', action='store_true', help='replace existing reports explicitly')
    check.add_argument('--max-d3-work', default=DEFAULT_MAX_D3_WORK,
                       help='positive declared D3 operation budget (default: %(default)s)')
    try:
        args = parser.parse_args(argv)
    except ValueError:
        _emit_error('INVALID_ARGUMENTS', 'The command line is invalid.', None)
        return 2
    except SystemExit as exc:
        return int(exc.code or 0)
    return _demo_command(args) if args.command == 'demo' else _check_command(args)
