import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

spec = importlib.util.spec_from_file_location('desktop_build', Path(__file__).with_name('build.py'))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class BuildTests(unittest.TestCase):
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
