"""Build a Windows demo folder. Source databases are opened read-only and backed up."""
from pathlib import Path
from datetime import datetime
import argparse
import json
import os
import shutil
import subprocess
import sys
from PIL import Image, ImageOps

from offline_assets import check_assets, offline_environment

from build_environment import ROOT, DESKTOP, check_npm_dependencies
from build_resources import (copy_backend_files, copy_pdf_templates, copy_rule_pdfs,
                             copy_seed_attachments, referenced_public_files, snapshot,
                             DATABASE_PROFILES, selected_database, prepare_databases,
                             validate_seed_attachments)


def run(args, cwd):
    subprocess.run([str(x) for x in args], cwd=cwd, check=True,
                   env={**os.environ, **offline_environment(),
                        'VITE_API_BASE_URL': '/api', 'VITE_CLASSIFIER_API_BASE_URL': '/classifier-api',
                        'VITE_RAG_API_BASE_URL': '/rag-api'})


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db-profile', choices=DATABASE_PROFILES, action='append',
                        help='Initial database to package (default: debug). Select exactly one.')
    args = parser.parse_args(argv)
    if args.db_profile and len(args.db_profile) != 1:
        parser.error('--db-profile may be supplied only once')
    args.db_profile = args.db_profile[0] if args.db_profile else 'debug'
    return args


def main(argv=None):
    args = parse_args(argv)
    if sys.platform != 'win32':
        raise SystemExit('This build targets the existing Windows development PC.')
    backend = ROOT / 'backend'
    source_db = selected_database(backend, args.db_profile)
    check_npm_dependencies(ROOT)
    # Never download during a build, including when the legal index needs regeneration.
    os.environ['RAG_EMBEDDING_MODEL'] = check_assets()
    # Fail before packaging if legal data cannot be generated. Unchanged vectors are reused.
    run([sys.executable, '-m', 'scripts.preprocess'], backend / 'RAG')
    run([sys.executable, '-m', 'scripts.build_index', '--if-needed'], backend / 'RAG')
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    stage = DESKTOP / '.stage' / stamp
    app = stage / 'app'
    resources = stage / 'resources'
    app.mkdir(parents=True)
    resources.mkdir()
    shutil.copy2(DESKTOP / 'loading.html', resources / 'loading.html')
    shutil.copy2(ROOT / 'frontend/src/assets/background.png', resources / 'background.png')
    shutil.copy2(ROOT / 'frontend/src/assets/appicon.png', resources / 'appicon.png')
    # Windows needs a multi-resolution ICO; preserve the source artwork's aspect ratio.
    with Image.open(ROOT / 'frontend/src/assets/appicon.png') as original:
        icon = ImageOps.pad(original.convert('RGBA'), (256, 256),
                            method=Image.Resampling.LANCZOS, color=(0, 0, 0, 0))
        icon.save(resources / 'app.ico', sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    for name in ('main.cjs', 'gateway.cjs'):
        shutil.copy2(DESKTOP / name, app / name)
    (app / 'package.json').write_text(json.dumps({'name': 'onbitnuri-demo', 'version': '1.0.0', 'main': 'main.cjs'}), encoding='utf-8')
    run(['npm.cmd', 'run', 'build', '--', '--mode', 'desktop', '--outDir', resources / 'frontend'], ROOT / 'frontend')
    public = ROOT / 'frontend/public'
    included = referenced_public_files(public, resources / 'frontend')
    included_set = set(included)
    excluded = [p.relative_to(public).as_posix() for p in public.rglob('*') if p.is_file() and p.relative_to(public).as_posix() not in included_set]
    target = resources / 'backend'
    copy_pdf_templates(target)
    copy_backend_files(backend, target)
    copy_rule_pdfs(backend, target)
    seed = resources / 'seed'
    snapshot(source_db, seed / 'business.sqlite3')
    copy_seed_attachments(backend, seed)
    prepare_databases(backend, seed, resources / 'templates/worklogs.sqlite3', profile=args.db_profile)
    validate_seed_attachments(seed)
    config = {'python': str(backend / '.venv/Scripts/python.exe'), 'ollama': shutil.which('ollama'),
              'classifierModel': 'qwen3:4b-instruct', 'chatModel': 'qwen2.5:7b'}
    local = DESKTOP / 'runtime.local.json'
    if local.exists():
        config.update(json.loads(local.read_text(encoding='utf-8')))
    config['databaseProfile'] = args.db_profile
    config['embeddingModel'] = json.loads((backend / 'RAG/data/index/index_info.json').read_text(encoding='utf-8'))['embedding_model']
    if not config['ollama'] or not Path(config['python']).is_file():
        raise RuntimeError('Python/Ollama not installed; set desktop/runtime.local.json')
    (resources / 'runtime.json').write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    for folder in ('processed', 'index'):
        (target / 'RAG/data' / folder).mkdir(parents=True, exist_ok=True)
    warnings = []
    for name in ('processed/laws.jsonl', 'index/embeddings.npy', 'index/index_info.json'):
        if not (target / 'RAG/data' / name).exists():
            raise RuntimeError(f'RAG data missing: resources/backend/RAG/data/{name}')
    manifest = {'builtAt': stamp, 'offlineBuild': True,
                'databaseProfile': args.db_profile, 'databaseSource': source_db.relative_to(ROOT).as_posix(),
                'databaseStartupMode': 'validate',
                'initialState': 'prepared business database snapshot (includes classifier submissions)',
                'includedPublicFiles': included, 'excludedPublicFiles': excluded, 'warnings': warnings}
    (resources / 'build-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    out = ROOT / 'dist-desktop' / stamp
    run(['node', DESKTOP / 'package.cjs', app, resources, out], DESKTOP)
    folder = out / 'Onbitnuri-win32-x64'
    shutil.copy2(DESKTOP / 'RUN.txt', folder / 'RUN.txt')
    shutil.make_archive(str(out / 'Onbitnuri-demo'), 'zip', out, folder.name)
    print(json.dumps({'folder': str(folder), 'zip': str(out / 'Onbitnuri-demo.zip'), **manifest}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
