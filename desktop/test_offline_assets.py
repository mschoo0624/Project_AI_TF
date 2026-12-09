import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('offline_assets', Path(__file__).with_name('offline_assets.py'))
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


class OfflineAssetsTests(unittest.TestCase):
    def test_missing_assets_fail_with_preparation_command(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(assets, 'ASSETS', Path(folder)):
            with self.assertRaisesRegex(RuntimeError, 'npm --prefix desktop run prepare-offline'):
                assets.check_model('BAAI/bge-m3')

    def test_model_version_and_every_file_must_match(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(assets, 'ASSETS', Path(folder)):
            root = Path(folder)
            weights = root / 'weights.bin'
            weights.write_bytes(b'model weights')
            info = {'model': 'BAAI/bge-m3', 'files': {'weights.bin': assets.digest(weights)}}
            (root / 'model-manifest.json').write_text(json.dumps(info), encoding='utf-8')
            self.assertEqual(assets.check_model('BAAI/bge-m3'), info)
            with self.assertRaisesRegex(RuntimeError, 'do not match'):
                assets.check_model('another/model')
            weights.write_bytes(b'partial download')
            with self.assertRaisesRegex(RuntimeError, 'missing or changed'):
                assets.check_model('BAAI/bge-m3')
            weights.unlink()
            with self.assertRaisesRegex(RuntimeError, 'missing or changed'):
                assets.check_model('BAAI/bge-m3')

    def test_manifest_cannot_reference_files_outside_assets(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(assets, 'ASSETS', Path(folder)):
            info = {'model': 'test/model', 'files': {'../elsewhere': 'checksum'}}
            (Path(folder) / 'model-manifest.json').write_text(json.dumps(info), encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'Invalid offline asset path'):
                assets.check_model('test/model')

    def test_existing_local_model_folder_is_verified_without_hub_downloads(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / 'local-model'
            cache = Path(folder) / 'assets'
            local.mkdir()
            cache.mkdir()
            weights = local / 'model.safetensors'
            weights.write_bytes(b'local weights')
            info = {'model': str(local), 'localModel': True,
                    'files': {'model.safetensors': assets.digest(weights)}}
            (cache / 'model-manifest.json').write_text(json.dumps(info), encoding='utf-8')
            with patch.object(assets, 'ASSETS', cache):
                self.assertEqual(assets.check_model(str(local)), info)
                self.assertEqual(assets.model_files(str(local)), [weights])
                weights.unlink()
                with self.assertRaisesRegex(RuntimeError, 'missing or changed'):
                    assets.check_model(str(local))

    def test_build_environment_uses_project_cache_and_disables_remote_lookup(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(assets, 'ASSETS', Path(folder)):
            env = assets.offline_environment()
            self.assertEqual(env['HF_HUB_OFFLINE'], '1')
            self.assertEqual(env['TRANSFORMERS_OFFLINE'], '1')
            self.assertEqual(env['npm_config_offline'], 'true')
            self.assertEqual(env['PIP_NO_INDEX'], '1')
            cache = str(Path(folder) / 'huggingface' / 'hub')
            for key in ('HF_HUB_CACHE', 'HUGGINGFACE_HUB_CACHE', 'SENTENCE_TRANSFORMERS_HOME'):
                self.assertEqual(env[key], cache)


if __name__ == '__main__':
    unittest.main()
