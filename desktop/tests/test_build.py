import sqlite3
import tempfile
import unittest
import io
import json
import os
import shutil
import subprocess
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import build
import build_resources


class BuildTests(unittest.TestCase):
    def test_missing_offline_assets_stop_before_preprocessing_or_packaging(self):
        with patch.object(build.sys, 'platform', 'win32'), \
                patch.object(build, 'check_npm_dependencies'), \
                patch.object(build, 'check_assets', side_effect=RuntimeError('offline assets missing')), \
                patch.object(build, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'offline assets missing'):
                build.main([])
            run.assert_not_called()

    def test_missing_npm_dependencies_fail_before_preparing_rag(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(build.sys, 'platform', 'win32'), \
                patch.object(build, 'ROOT', Path(folder)), \
                patch.object(build, 'run') as run:
            database = Path(folder) / 'backend/project_ai_tf.db'
            database.parent.mkdir()
            database.touch()
            with self.assertRaises(RuntimeError) as raised:
                build.main([])
            self.assertIn('npm --prefix desktop ci --include=dev', str(raised.exception))
            self.assertIn('npm --prefix frontend ci --include=dev', str(raised.exception))
            run.assert_not_called()

    def test_database_profile_defaults_and_explicit_selection(self):
        self.assertEqual(build.parse_args([]).db_profile, 'debug')
        for profile in ('debug', 'demo'):
            self.assertEqual(build.parse_args(['--db-profile', profile]).db_profile, profile)

    def test_unknown_or_multiple_database_profiles_are_rejected(self):
        for args in (['--db-profile', 'other'], ['--db-profile'],
                     ['--db-profile', 'debug', '--db-profile', 'demo'],
                     ['--db-profile', 'demo', '--db-profile', 'demo']):
            with self.subTest(args=args), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    build.parse_args(args)
                self.assertEqual(raised.exception.code, 2)

    def test_missing_selected_database_fails_before_dependencies_without_fallback(self):
        for profile in ('debug', 'demo'):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                backend = root / 'backend'
                backend.mkdir()
                other = 'demo' if profile == 'debug' else 'debug'
                (backend / build.DATABASE_PROFILES[other]).touch()
                with patch.object(build.sys, 'platform', 'win32'), patch.object(build, 'ROOT', root), \
                        patch.object(build, 'check_npm_dependencies') as dependencies, \
                        patch.object(build, 'check_assets') as assets, patch.object(build, 'run') as run:
                    with self.assertRaisesRegex(RuntimeError, f'{profile} database missing'):
                        build.main(['--db-profile', profile])
                    dependencies.assert_not_called()
                    assets.assert_not_called()
                    run.assert_not_called()

    def test_build_packages_only_selected_database_and_its_attachments(self):
        for args, profile in (([], 'debug'), (['--db-profile', 'demo'], 'demo')):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                backend, desktop = root / 'backend', root / 'desktop'
                backend.mkdir()
                desktop.mkdir()
                classifier = backend / 'classifier_agent/data'
                classifier.mkdir(parents=True)
                source_bytes = {}
                for name, filename in build.DATABASE_PROFILES.items():
                    source = backend / filename
                    with closing(sqlite3.connect(source)) as db:
                        db.execute('CREATE TABLE submissions (id TEXT)')
                        db.execute('INSERT INTO submissions VALUES (?)', (name,))
                        db.commit()
                    source_bytes[filename] = source.read_bytes()
                    (classifier / f'{name}.pdf').write_bytes(name.encode())
                python = backend / '.venv/Scripts/python.exe'
                python.parent.mkdir(parents=True)
                python.touch()
                for relative, content in {
                    'RAG/data/processed/laws.jsonl': '{}',
                    'RAG/data/index/index_info.json': '{"embedding_model":"local-model"}',
                    'RAG/data/index/embeddings.npy': 'index',
                }.items():
                    file = backend / relative
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text(content, encoding='utf-8')
                for name in ('loading.html', 'main.cjs', 'gateway.cjs', 'RUN.txt'):
                    (desktop / name).write_text(name, encoding='utf-8')
                (desktop / 'runtime.local.json').write_text(
                    json.dumps({'databaseProfile': 'demo' if profile == 'debug' else 'debug'}), encoding='utf-8')
                asset_folder = root / 'frontend/src/assets'
                asset_folder.mkdir(parents=True)
                (asset_folder / 'background.png').write_bytes(b'background')
                with build.Image.new('RGBA', (256, 256)) as icon:
                    icon.save(asset_folder / 'appicon.png')

                def run(command, cwd):
                    if command[0] == 'npm.cmd':
                        Path(command[-1]).mkdir()
                    elif command[0] == 'node':
                        resources, output = Path(command[3]), Path(command[4])
                        shutil.copytree(resources, output / 'Onbitnuri-win32-x64/resources')

                def prepare(backend_path, seed, worklog_template, *, profile):
                    self.assertEqual(backend_path, backend)
                    self.assertFalse((seed / f'classifier/{profile}.pdf').exists())
                    with closing(sqlite3.connect(seed / 'business.sqlite3')) as db:
                        if profile == 'demo':
                            db.execute("INSERT INTO submissions VALUES ('new-example')")
                        db.execute('CREATE TABLE prepared (value TEXT)')
                        db.execute("INSERT INTO prepared VALUES ('ready')")
                        db.commit()
                    if profile == 'demo':
                        (seed / 'classifier').mkdir()
                        (seed / 'classifier/new-example.pdf').write_bytes(b'new PDF')
                    worklog_template.parent.mkdir(parents=True)
                    with closing(sqlite3.connect(worklog_template)) as db:
                        db.execute('CREATE TABLE worklog_day (date TEXT)')

                with patch.object(build.sys, 'platform', 'win32'), patch.object(build, 'ROOT', root), \
                        patch.object(build, 'DESKTOP', desktop), patch.dict(build.os.environ, {}), \
                        patch.object(build, 'check_npm_dependencies'), \
                        patch.object(build, 'check_assets', return_value='local-model'), \
                        patch.object(build, 'run', side_effect=run), \
                        patch.object(build, 'prepare_databases', side_effect=prepare), \
                        patch.object(build, 'copy_pdf_templates'), patch.object(build, 'copy_rule_pdfs'), \
                        patch.object(build, 'referenced_public_files', return_value=[]), \
                        patch.object(build.shutil, 'which', return_value='ollama.exe'), \
                        redirect_stdout(io.StringIO()):
                    build.main(args)

                resources = next((root / 'dist-desktop').glob('*/Onbitnuri-win32-x64/resources'))
                manifest = json.loads((resources / 'build-manifest.json').read_text(encoding='utf-8'))
                self.assertEqual(manifest['databaseProfile'], profile)
                self.assertEqual(manifest['databaseStartupMode'], 'validate')
                self.assertEqual(manifest['databaseSource'], 'backend/' + build.DATABASE_PROFILES[profile])
                runtime = json.loads((resources / 'runtime.json').read_text(encoding='utf-8'))
                self.assertEqual(runtime['databaseProfile'], profile)
                db_files = [p.relative_to(resources).as_posix() for p in resources.rglob('*')
                            if p.is_file() and p.suffix in {'.db', '.sqlite', '.sqlite3'}]
                self.assertCountEqual(db_files, ['seed/business.sqlite3', 'templates/worklogs.sqlite3'])
                expected = ['demo', 'new-example'] if profile == 'demo' else ['debug']
                with closing(sqlite3.connect(resources / 'seed/business.sqlite3')) as db:
                    self.assertEqual(db.execute('SELECT id FROM submissions').fetchall(), [(key,) for key in expected])
                    self.assertEqual(db.execute('SELECT value FROM prepared').fetchone()[0], 'ready')
                self.assertCountEqual([p.name for p in (resources / 'seed/classifier').iterdir()],
                                      [f'{key}.pdf' for key in expected])
                for filename, original in source_bytes.items():
                    self.assertEqual((backend / filename).read_bytes(), original)

    def test_preparation_uses_explicit_staging_paths_instead_of_parent_database_settings(self):
        for profile in ('debug', 'demo'):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                seed = root / 'seed'
                seed.mkdir()
                staged = seed / 'business.sqlite3'
                staged.touch()
                archive = root / 'templates/worklogs.sqlite3'
                with patch.dict(os.environ, {'DB_STARTUP_MODE': 'validate',
                        'DB_PATH': 'source.db', 'DATABASE_URL': 'sqlite:///source.db',
                        'CLASSIFIER_DB_PATH': 'source.db', 'WORKLOG_DB_PATH': 'old-archive.db'}), \
                        patch.object(build_resources.subprocess, 'run') as run:
                    build.prepare_databases(root / 'backend', seed, archive, profile=profile)
                command = run.call_args.args[0]
                options = run.call_args.kwargs
                self.assertEqual(command[1:3], ['-m', 'user.app.database_setup'])
                self.assertEqual(command[command.index('--db') + 1], str(staged.resolve()))
                self.assertEqual(command[command.index('--db-profile') + 1], profile)
                self.assertEqual(command[command.index('--worklog-template') + 1], str(archive.resolve()))
                self.assertEqual(command[command.index('--classifier-data-dir') + 1], str((seed / 'classifier').resolve()))
                self.assertEqual(options['cwd'], root / 'backend')
                self.assertTrue(options['check'])
                env = options['env']
                self.assertEqual(env['DB_STARTUP_MODE'], 'initialize')
                self.assertEqual(env['DB_REPAIR_LEGACY_DATA'], '0' if profile == 'demo' else '1')
                self.assertEqual(env['DB_PATH'], str(staged.resolve()))
                self.assertEqual(env['DATABASE_URL'], 'sqlite:///' + staged.resolve().as_posix())
                self.assertEqual(env['CLASSIFIER_DB_PATH'], env['DB_PATH'])
                self.assertEqual(env['WORKLOG_DB_PATH'], env['DB_PATH'])

    def test_database_preparation_errors_are_not_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            seed = Path(folder) / 'seed'
            seed.mkdir()
            (seed / 'business.sqlite3').touch()
            with patch.object(build_resources.subprocess, 'run',
                              side_effect=subprocess.CalledProcessError(1, 'prepare')):
                with self.assertRaises(subprocess.CalledProcessError):
                    build.prepare_databases(Path(folder), seed, Path(folder) / 'archive.db', profile='demo')

    def test_prepared_seed_requires_files_for_newly_added_submissions(self):
        with tempfile.TemporaryDirectory() as folder:
            seed = Path(folder)
            with closing(sqlite3.connect(seed / 'business.sqlite3')) as db:
                db.execute('CREATE TABLE submissions (id TEXT)')
                db.execute("INSERT INTO submissions VALUES ('new-example')")
                db.commit()
            with self.assertRaisesRegex(RuntimeError, 'Prepared submission original pdf missing'):
                build.validate_seed_attachments(seed)
            (seed / 'classifier').mkdir()
            (seed / 'classifier/new-example.pdf').write_bytes(b'PDF')
            build.validate_seed_attachments(seed)

    def test_copilot_report_template_is_packaged_for_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source'
            target = Path(folder) / 'target'
            template = source / 'user/app/copilot/report_template.txt'
            template.parent.mkdir(parents=True)
            template.write_text('Report: {total}', encoding='utf-8')
            (template.parent / 'unrelated.txt').write_text('not a runtime asset', encoding='utf-8')
            build.copy_backend_files(source, target)
            self.assertEqual((target / template.relative_to(source)).read_bytes(), template.read_bytes())
            self.assertFalse((target / 'user/app/copilot/unrelated.txt').exists())

    def test_seed_copies_only_db_referenced_attachments(self):
        with tempfile.TemporaryDirectory() as folder:
            backend, seed = Path(folder) / 'backend', Path(folder) / 'seed'
            seed.mkdir()
            classifier, travel = backend / 'classifier_agent/data', backend / 'travel_files'
            classifier.mkdir(parents=True)
            travel.mkdir()
            (classifier / 'submission.pdf').write_bytes(b'submission PDF')
            (classifier / 'unreferenced.pdf').write_bytes(b'unreferenced PDF')
            (travel / 'attachment.pdf').write_bytes(b'travel PDF')
            (travel / 'unreferenced.pdf').write_bytes(b'unreferenced PDF')
            with closing(sqlite3.connect(seed / 'business.sqlite3')) as db:
                db.execute('CREATE TABLE submissions (id TEXT)')
                db.execute("INSERT INTO submissions VALUES ('submission')")
                db.execute('CREATE TABLE travel_attachment (stored_name TEXT)')
                db.execute("INSERT INTO travel_attachment VALUES ('attachment.pdf')")
                db.commit()
            with patch.dict(build.os.environ, {'TRAVEL_FILES_DIR': str(travel)}):
                build.copy_seed_attachments(backend, seed)
            self.assertEqual((seed / 'classifier/submission.pdf').read_bytes(), b'submission PDF')
            self.assertEqual((seed / 'travel_files/attachment.pdf').read_bytes(), b'travel PDF')
            self.assertFalse((seed / 'classifier/unreferenced.pdf').exists())
            self.assertFalse((seed / 'travel_files/unreferenced.pdf').exists())

    def test_missing_or_unsafe_travel_attachment_stops_build(self):
        for name in ('missing.pdf', '../outside.pdf', '..\\outside.pdf', 'C:\\outside.pdf', 'file.pdf:stream'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                backend, seed = Path(folder) / 'backend', Path(folder) / 'seed'
                seed.mkdir()
                with closing(sqlite3.connect(seed / 'business.sqlite3')) as db:
                    db.execute('CREATE TABLE travel_attachment (stored_name TEXT)')
                    db.execute('INSERT INTO travel_attachment VALUES (?)', (name,))
                    db.commit()
                with patch.dict(build.os.environ, {'TRAVEL_FILES_DIR': str(backend / 'travel_files')}):
                    with self.assertRaisesRegex(RuntimeError, 'Travel attachment missing|Unsafe travel attachment'):
                        build.copy_seed_attachments(backend, seed)

    def test_prepared_example_original_is_retained_without_development_upload_folder(self):
        for development_original in (False, True):
            with self.subTest(development_original=development_original), tempfile.TemporaryDirectory() as folder:
                backend, seed = Path(folder) / 'backend', Path(folder) / 'seed'
                (seed / 'classifier').mkdir(parents=True)
                original = seed / 'classifier/example.pdf'
                original.write_bytes(b'verified prepared original')
                with closing(sqlite3.connect(seed / 'business.sqlite3')) as db:
                    db.execute('CREATE TABLE submissions (id TEXT)')
                    db.execute("INSERT INTO submissions VALUES ('example')")
                    db.commit()
                if development_original:
                    uploads = backend / 'classifier_agent/data'
                    uploads.mkdir(parents=True)
                    (uploads / 'example.pdf').write_bytes(b'other development original')
                build.copy_seed_attachments(backend, seed)
                build.validate_seed_attachments(seed)
                self.assertEqual(original.read_bytes(), b'verified prepared original')

    def test_missing_non_example_submission_still_stops_build(self):
        with tempfile.TemporaryDirectory() as folder:
            backend, seed = Path(folder) / 'backend', Path(folder) / 'seed'
            seed.mkdir()
            with closing(sqlite3.connect(seed / 'business.sqlite3')) as db:
                db.execute('CREATE TABLE submissions (id TEXT)')
                db.execute("INSERT INTO submissions VALUES ('ordinary-upload')")
                db.commit()
            with self.assertRaisesRegex(RuntimeError, 'Submission original PDF missing'):
                build.copy_seed_attachments(backend, seed)

    def test_pdf_templates_are_packaged_for_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'backend'
            build.copy_pdf_templates(target)
            templates = {
                'frontend/src/assets/[별지 제8호서식] 예비군 편성카드(예비군법 시행규칙).pdf':
                    'user/app/formation_card/templates/formation-card.pdf',
                'frontend/src/assets/[별지 6] 예비군법 위반자 고발장(예비군 조직·편성과 운영에 관한 훈령).pdf':
                    'user/app/services/templates/prosecution.pdf',
                'frontend/public/pdfs/양식/일일 업무일지 양식.pdf': 'user/app/worklog/templates/daily.pdf',
            }
            for source, relative in templates.items():
                with self.subTest(source=source):
                    self.assertEqual((target / relative).read_bytes(), (build.ROOT / source).read_bytes())

    def test_snapshot_keeps_committed_wal_and_does_not_change_source(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.db'
            target = Path(folder) / 'seed.db'
            with closing(sqlite3.connect(source)) as db:
                db.execute('PRAGMA journal_mode=WAL')
                db.execute('CREATE TABLE sample (value TEXT)')
                db.execute("INSERT INTO sample VALUES ('original')")
                db.commit()
                build.snapshot(source, target)
                with closing(sqlite3.connect(target)) as copy:
                    self.assertEqual(copy.execute('SELECT value FROM sample').fetchone()[0], 'original')
                    copy.execute("UPDATE sample SET value='demo change'")
                    copy.commit()
                self.assertEqual(db.execute('SELECT value FROM sample').fetchone()[0], 'original')

    def test_unreferenced_public_assets_are_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            public, built = Path(folder) / 'public', Path(folder) / 'built'
            public.mkdir(); built.mkdir()
            (public / 'used.png').write_bytes(b'image')
            (public / 'unused.png').write_bytes(b'unused')
            (public / 'unused.pdf').write_bytes(b'pdf')
            (built / 'app.js').write_text('const src="/used.png";', encoding='utf-8')
            self.assertEqual(build.referenced_public_files(public, built), ['used.png'])
            self.assertTrue((built / 'used.png').exists())
            self.assertFalse((built / 'unused.png').exists())
            self.assertFalse((built / 'unused.pdf').exists())


if __name__ == '__main__':
    unittest.main()
