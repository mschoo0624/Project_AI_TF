"""Prepare network assets once; ordinary builds only consume verified local files."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

DESKTOP = Path(__file__).resolve().parent
ROOT = DESKTOP.parent
ASSETS = DESKTOP / '.offline'
PREPARE = 'npm --prefix desktop run prepare-offline'


def embedding_model():
    sys.path.insert(0, str(ROOT / 'backend'))
    try:
        from RAG.legalrag.config import Config
        name = Config().embedding_model
        local = Path(name).expanduser()
        if not local.is_absolute():
            local = ROOT / 'backend' / 'RAG' / local
        return str(local.resolve()) if local.is_dir() else name
    finally:
        sys.path.pop(0)


def offline_environment():
    cache = ASSETS / 'huggingface' / 'hub'
    return {
        'PYTHONUTF8': '1',
        'HF_HOME': str(cache.parent),
        'HF_HUB_CACHE': str(cache),
        'HUGGINGFACE_HUB_CACHE': str(cache),
        'SENTENCE_TRANSFORMERS_HOME': str(cache),
        'HF_HUB_OFFLINE': '1',
        'TRANSFORMERS_OFFLINE': '1',
        'HF_HUB_DISABLE_TELEMETRY': '1',
        'DO_NOT_TRACK': '1',
        'npm_config_offline': 'true',
        'npm_config_audit': 'false',
        'npm_config_fund': 'false',
        'npm_config_update_notifier': 'false',
        'PIP_NO_INDEX': '1',
    }


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def model_files(model):
    base = Path(model) if Path(model).is_dir() else ASSETS / 'huggingface' / 'hub'
    return sorted(file for file in base.rglob('*')
                  if file.is_file() and '.locks' not in file.parts)


def check_model(model):
    manifest = ASSETS / 'model-manifest.json'
    if not manifest.is_file():
        raise RuntimeError(f'Offline model assets are missing. Run: {PREPARE}')
    info = json.loads(manifest.read_text(encoding='utf-8'))
    if info.get('model') != model or not info.get('files'):
        raise RuntimeError(f'Offline model assets do not match {model}. Run: {PREPARE}')
    base = Path(model).resolve() if info.get('localModel') else ASSETS.resolve()
    for name, checksum in info['files'].items():
        file = (base / name).resolve()
        if not file.is_relative_to(base):
            raise RuntimeError(f'Invalid offline asset path: {name}')
        if not file.is_file() or digest(file) != checksum:
            raise RuntimeError(f'Offline model file missing or changed: {name}. Run: {PREPARE}')
    return info


def check_assets():
    model = embedding_model()
    subprocess.run(['node', str(DESKTOP / 'electron-assets.cjs'), '--check', str(ASSETS / 'electron')],
                   cwd=DESKTOP, check=True)
    check_model(model)
    return model


def reuse_cached_model(model):
    """Copy a cached revision as real files, so preparation does not require downloading it again."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        source = Path(snapshot_download(model, local_files_only=True))
    except LocalEntryNotFoundError:
        return
    repo = ASSETS / 'huggingface' / 'hub' / source.parent.parent.name
    target = repo / 'snapshots' / source.name
    if source.resolve() == target.resolve():
        return
    shutil.copytree(source, target, dirs_exist_ok=True)
    absent = source.parent.parent / '.no_exist' / source.name
    if absent.is_dir():
        shutil.copytree(absent, repo / '.no_exist' / source.name, dirs_exist_ok=True)
    (repo / 'refs').mkdir(parents=True, exist_ok=True)
    (repo / 'refs' / 'main').write_text(source.name, encoding='utf-8')
    print(f'Reused cached model: {model} ({source.name})', flush=True)


def probe_model(download=False):
    # Imported only in the child after its cache/offline environment has been set.
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(embedding_model(), device='cpu', local_files_only=not download,
                                cache_folder=str(ASSETS / 'huggingface' / 'hub'))
    vector = model.encode(['예비군 훈련'], normalize_embeddings=True)
    if vector.ndim != 2 or vector.shape[0] != 1 or vector.shape[1] == 0:
        raise RuntimeError('Embedding model verification failed')
    print(f'Local embedding verified: {vector.shape[1]} dimensions', flush=True)


def prepare():
    from build import check_npm_dependencies
    check_npm_dependencies()
    subprocess.run(['node', str(DESKTOP / 'electron-assets.cjs'), '--prepare', str(ASSETS / 'electron')],
                   cwd=DESKTOP, check=True)
    model = embedding_model()
    try:
        check_model(model)
    except (RuntimeError, ValueError, OSError):
        if not Path(model).is_dir():
            reuse_cached_model(model)
    env = {**os.environ, **offline_environment()}
    probe = [sys.executable, str(Path(__file__).resolve()), '--probe']
    result = subprocess.run(probe, env=env, cwd=DESKTOP)
    if result.returncode:
        if Path(model).is_dir():
            raise RuntimeError(f'Local embedding model could not be loaded: {model}')
        print('Local model is incomplete; downloading required model files.', flush=True)
        subprocess.run(probe + ['--download'], cwd=DESKTOP, check=True,
                       env={**env, 'HF_HUB_OFFLINE': '0', 'TRANSFORMERS_OFFLINE': '0'})
        subprocess.run(probe, env=env, cwd=DESKTOP, check=True)
    local = Path(model).is_dir()
    base = Path(model) if local else ASSETS
    info = {'model': model, 'localModel': local,
            'files': {file.relative_to(base).as_posix(): digest(file) for file in model_files(model)}}
    (ASSETS / 'model-manifest.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
    print('Offline assets ready. Build with: npm --prefix desktop run build', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--download', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.probe:
        probe_model(args.download)
    else:
        prepare()
