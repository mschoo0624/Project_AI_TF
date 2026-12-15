"""Collect runtime resources and snapshot data without changing development databases."""
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
import json
import os
import shutil
import sqlite3
import subprocess
import sys

from build_environment import ROOT, DESKTOP

DATABASE_PROFILES = {'debug': 'project_ai_tf.db', 'demo': 'project_ai_tf_demo.db'}

PDF_TEMPLATES = {
    'frontend/public/pdfs/양식/일일 업무일지 양식.pdf': 'user/app/worklog/templates/daily.pdf',
    'frontend/src/assets/[별지 6] 예비군법 위반자 고발장(예비군 조직·편성과 운영에 관한 훈령).pdf':
        'user/app/services/templates/prosecution.pdf',
    'frontend/src/assets/[별지 제8호서식] 예비군 편성카드(예비군법 시행규칙).pdf':
        'user/app/formation_card/templates/formation-card.pdf',
}


def copy_pdf_templates(target):
    for source, relative in PDF_TEMPLATES.items():
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / source, destination)


def selected_database(backend, profile):
    source = backend / DATABASE_PROFILES[profile]
    if not source.is_file():
        raise RuntimeError(f'{profile} database missing: {source}. No other database will be substituted.')
    return source


def rule_pdf_paths(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'path' and isinstance(child, str) and child.endswith('.pdf'):
                yield child
            else:
                yield from rule_pdf_paths(child)
    elif isinstance(value, list):
        for child in value:
            yield from rule_pdf_paths(child)


def copy_rule_pdfs(backend, target):
    # Provision PDFs are runtime resources referenced by the rule catalog.
    spec = backend / 'classifier_agent/specifications'
    rules = json.loads((spec / 'verification_rules.json').read_text(encoding='utf-8'))
    backend = backend.resolve()
    for name in set(rule_pdf_paths(rules)):
        source = (spec / name).resolve()
        if not source.is_relative_to(backend):
            raise RuntimeError(f'Rule PDF outside backend: {name}')
        dest = target / source.relative_to(backend)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)


def snapshot(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError(f'Invalid database: {source}')


def prepare_databases(backend, seed, worklog_template, *, profile):
    """Prepare only staged files; startup never migrates a packaged database."""
    business = (seed / 'business.sqlite3').resolve(strict=True)
    worklog_template = worklog_template.resolve()
    env = {**os.environ, 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'DB_STARTUP_MODE': 'initialize',
           'DB_PATH': str(business), 'DATABASE_URL': 'sqlite:///' + business.as_posix(),
           'CLASSIFIER_DB_PATH': str(business), 'WORKLOG_DB_PATH': str(business),
           'CLASSIFIER_DATA_DIR': str((seed / 'classifier').resolve()),
           'DB_REPAIR_LEGACY_DATA': '0' if profile == 'demo' else '1'}
    subprocess.run([
        sys.executable, '-m', 'user.app.database_setup', '--db', str(business),
        '--db-profile', profile,
        '--worklog-template', str(worklog_template),
        '--classifier-data-dir', str((seed / 'classifier').resolve()),
        '--repair-legacy-data', env['DB_REPAIR_LEGACY_DATA'],
    ], cwd=backend, env=env, check=True)


def referenced_public_files(public, built):
    """Inspect emitted assets, not unused source files. Dynamic URLs need an explicit list."""
    text = '\n'.join(p.read_text(encoding='utf-8') for p in built.rglob('*')
                     if p.suffix in {'.html', '.js', '.css', '.json', '.svg'})
    manifest = json.loads((DESKTOP / 'public-assets.json').read_text(encoding='utf-8'))
    selected = set(manifest['include'])
    for file in public.rglob('*'):
        if not file.is_file():
            continue
        relative = file.relative_to(public).as_posix()
        if any(value in text for value in ('/' + relative, '/' + quote(relative),
                                          json.dumps('/' + relative, ensure_ascii=True)[1:-1])):
            selected.add(relative)
    for relative in selected:
        file = (public / relative).resolve()
        if not file.is_relative_to(public.resolve()) or not file.is_file():
            raise RuntimeError(f'Invalid public asset: {relative}')
        target = built / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, target)
    return sorted(selected)


def copy_backend_files(backend, target):
    # Package allowlist: no legacy agent, evaluation runs, source DBs, venvs or caches.
    patterns = {
        'user': ['**/*.py', 'app/copilot/report_template.txt'],
        'classifier_agent': ['*.py', 'specifications/*.json'],
        'prediction_agent': ['*.py', 'data/*.csv', 'data/*.jsonl', 'dataset/*.csv'],
        'RAG': ['legalrag/*.py', 'ui/**/*', 'data/raw/*',
                'data/processed/laws.jsonl', 'data/index/embeddings.npy', 'data/index/index_info.json'],
    }
    for folder, globs in patterns.items():
        for pattern in globs:
            for source in (backend / folder).glob(pattern):
                if source.is_file() and '__pycache__' not in source.parts:
                    dest = target / source.relative_to(backend)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, dest)


def _referenced_attachments(seed):
    stores = (
        ('submissions', 'id', 'classifier', '.pdf', 'Submission original PDF'),
        ('travel_attachment', 'stored_name', 'travel_files', '', 'Travel attachment'),
    )
    with closing(sqlite3.connect((seed / 'business.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, column, folder, suffix, label in stores:
            names = [row[0] for row in db.execute(f'SELECT {column} FROM {table}')] if table in tables else []
            for name in names:
                if (not isinstance(name, str) or not name or name in {'.', '..'}
                        or any(char in name for char in ('/', '\\', ':')) or Path(name).name != name):
                    raise RuntimeError(f'Unsafe {label.lower()} filename')
                yield folder, name + suffix, label


def copy_seed_attachments(backend, seed):
    """Collect referenced originals after preparation restores verified example PDFs."""
    sources = {'classifier': backend / 'classifier_agent/data',
               'travel_files': Path(os.getenv('TRAVEL_FILES_DIR', str(backend / 'travel_files')))}
    for folder in sources:
        (seed / folder).mkdir(parents=True, exist_ok=True)
    for folder, filename, label in _referenced_attachments(seed):
        destination = (seed / folder / filename).resolve()
        if not destination.is_relative_to(seed.resolve()):
            raise RuntimeError(f'Unsafe {label.lower()} path')
        if folder == 'classifier' and destination.is_file():
            continue
        source_dir = sources[folder].expanduser().resolve()
        source = (source_dir / filename).resolve()
        if not source.is_relative_to(source_dir):
            raise RuntimeError(f'Unsafe {label.lower()} path')
        if not source.is_file():
            raise RuntimeError(f'{label} missing: {filename}')
        shutil.copy2(source, destination)


def validate_seed_attachments(seed):
    """Include records added during preparation in the final resource check."""
    for folder, filename, label in _referenced_attachments(seed):
        destination = (seed / folder / filename).resolve()
        if not destination.is_relative_to(seed.resolve()) or not destination.is_file():
            raise RuntimeError(f'Prepared {label.lower()} missing: {filename}')

