import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('desktop_build', Path(__file__).with_name('build.py'))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class BuildTests(unittest.TestCase):
    def test_missing_offline_assets_stop_before_preprocessing_or_packaging(self):
        with patch.object(build.sys, 'platform', 'win32'), \
                patch.object(build, 'check_npm_dependencies'), \
                patch.object(build, 'check_assets', side_effect=RuntimeError('offline assets missing')), \
                patch.object(build, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'offline assets missing'):
                build.main()
            run.assert_not_called()

    def test_missing_npm_dependencies_fail_before_preparing_rag(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(build.sys, 'platform', 'win32'), \
                patch.object(build, 'ROOT', Path(folder)), \
                patch.object(build, 'run') as run:
            with self.assertRaises(RuntimeError) as raised:
                build.main()
            self.assertIn('npm --prefix desktop ci --include=dev', str(raised.exception))
            self.assertIn('npm --prefix frontend ci --include=dev', str(raised.exception))
            run.assert_not_called()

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

    def test_formation_card_template_is_packaged_for_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'backend'
            build.copy_formation_card_template(target)
            source = build.ROOT / 'frontend/src/assets/[별지 제8호서식] 예비군 편성카드(예비군법 시행규칙).pdf'
            self.assertEqual((target / 'user/app/formation_card/templates/formation-card.pdf').read_bytes(), source.read_bytes())

    def test_prosecution_template_is_packaged_for_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'backend'
            build.copy_prosecution_template(target)
            source = build.ROOT / 'frontend/src/assets/[별지 6] 예비군법 위반자 고발장(예비군 조직·편성과 운영에 관한 훈령).pdf'
            self.assertEqual((target / 'user/app/services/templates/prosecution.pdf').read_bytes(), source.read_bytes())

    def test_worklog_template_is_packaged_for_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'backend'
            build.copy_worklog_template(target)
            source = build.ROOT / 'frontend/public/pdfs/양식/일일 업무일지 양식.pdf'
            self.assertEqual((target / 'user/app/worklog/templates/daily.pdf').read_bytes(), source.read_bytes())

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
