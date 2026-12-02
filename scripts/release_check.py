"""Clean locked install, offline tests, archive audit and installed CLI smoke.

Package downloads are permitted during setup; tests and CLI processes inherit
the loopback-only guard. No publish, tag, push or provider operation exists here.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

from check_artifacts import check_distribution


ROOT = Path(__file__).resolve().parents[1]


def run(command, *, cwd=ROOT, env=None, capture=False):
    print("+", " ".join(map(str, command)), flush=True)
    try:
        return subprocess.run(list(map(str, command)), cwd=cwd, env=env, check=True,
                              text=True, capture_output=capture, timeout=600)
    except subprocess.CalledProcessError as error:
        if capture:
            print(error.stdout, end='')
            print(error.stderr, end='', file=sys.stderr)
        raise


def metadata_check():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
    lock = tomllib.loads((ROOT / 'uv.lock').read_text())
    package = next(p for p in lock['package'] if p['name'] == project['name'])
    assert package['version'] == project['version'], 'Lock version differs'
    assert f"Current package version: `{project['version']}`." in (ROOT / 'README.md').read_text()
    assert set(project['dependencies']) == set((ROOT / 'requirements.txt').read_text().splitlines())
    assert project['requires-python'] == lock['requires-python']
    return project['version']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', default='3.12')
    parser.add_argument('--offline', action='store_true', help='Use cached setup/build dependencies only')
    parser.add_argument('--evidence', type=Path, help='Write JSON evidence to a new private/CI artifact path')
    args = parser.parse_args()
    version = metadata_check()
    env = dict(os.environ, UV_CACHE_DIR=str(ROOT / '.uv-cache'), UV_LINK_MODE='copy',
               PYTHONDONTWRITEBYTECODE='1')
    env.pop('PYTHONPATH', None)
    if args.offline:
        env['UV_OFFLINE'] = '1'
    # Keep installed imports on the local temporary filesystem. External-volume
    # package reads can exceed existing subprocess deadlines despite no deadlock.
    with tempfile.TemporaryDirectory(prefix='aioproxy-release-') as temporary:
        work = Path(temporary)
        environment = work / 'environment'
        env['UV_PROJECT_ENVIRONMENT'] = str(environment)
        python = environment / 'bin' / 'python'
        cli = environment / 'bin' / 'aioproxy'
        run(['uv', 'sync', '--locked', '--no-editable', '--python', args.python], env=env)
        suite = run([python, '-B', ROOT / 'scripts/offline_suite.py'], env=env, capture=True)
        print(suite.stdout, end='')
        print(suite.stderr, end='', file=sys.stderr)
        test_count = int(re.search(r'Ran (\d+) tests?', suite.stderr).group(1))
        run(['uv', 'build', '--out-dir', work / 'dist'], env=env)
        distributions = sorted(path for path in (work / 'dist').iterdir()
                               if path.name.endswith(('.whl', '.tar.gz')))
        assert len(distributions) == 2 and {p.suffix for p in distributions} == {'.whl', '.gz'}
        artifacts = []
        for path in distributions:
            members = check_distribution(path, source_root=ROOT)
            artifacts.append({'name': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                              'checked_members': members})
        guarded = dict(env, PYTHONPATH=str(ROOT / 'scripts/offline_guard'))
        smoke = work / 'smoke'
        smoke.mkdir()
        for path in distributions:
            run(['uv', 'pip', 'install', '--python', python, '--no-deps', '--reinstall', path], env=env)
            run(['uv', 'pip', 'check', '--python', python], env=env)
            imported = run([python, '-B', '-c',
                            'import aioproxycheck; from importlib.metadata import version; '
                            'print(aioproxycheck.__file__); print(version("aioproxy-check"))'],
                           cwd=smoke, env=guarded, capture=True).stdout.splitlines()
            assert Path(imported[0]).resolve().is_relative_to(environment.resolve()), 'Smoke imported checkout instead of distribution'
            assert imported[1] == version
            for prefix in ([cli], [python, '-B', '-m', 'aioproxycheck']):
                assert run([*prefix, '--version'], cwd=smoke, env=guarded, capture=True).stdout.strip() == version
                for command in (['--help'], ['discover', '--help'], ['report', '--help'], ['compare', '--help'],
                                ['enrich', '--help'], ['import-curl', '--help']):
                    run([*prefix, *command], cwd=smoke, env=guarded, capture=True)
            assert not list(smoke.iterdir()), 'CLI smoke created output'
            run([python, '-B', '-m', 'unittest', 'discover', '-s', ROOT / 'tests',
                 '-p', 'test_offline_acceptance.py'], cwd=smoke, env=guarded)
        installed = json.loads(run([python, '-B', '-c',
            'import json,platform; from importlib.metadata import distributions; '
            'print(json.dumps(dict(python=platform.python_version(), '
            'dependencies={d.metadata["Name"]:d.version for d in distributions()})))'],
            env=guarded, capture=True).stdout)
    evidence = {'application_version': version,
                'commit': run(['git', 'rev-parse', 'HEAD'], capture=True).stdout.strip(),
                'working_tree_clean': not run(['git', 'status', '--porcelain'], capture=True).stdout.strip(),
                'offline_test_count': test_count,
                'checks': ['clean locked install', 'loopback-only full suite', 'archive allowlist and credential scan',
                           'wheel and sdist install', 'dependency consistency', 'installed CLI smoke',
                           'installed two-service interruption/resume/three-run acceptance'],
                'environment': installed, 'distributions': artifacts,
                'limits': ['No live provider/proxy/geo verification or publication.',
                           'Socket guard covers Python test processes; it is not an OS network sandbox.',
                           'Credential scan detects known patterns and bounds archive contents; it is not a secret proof.']}
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        with args.evidence.open('x', encoding='utf-8') as stream:
            json.dump(evidence, stream, indent=2, sort_keys=True)
            stream.write('\n')
    print(json.dumps(evidence, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
