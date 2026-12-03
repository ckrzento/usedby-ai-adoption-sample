import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import publish_release as pub

ROOT = Path(__file__).resolve().parents[2]


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.files, self.version, self.release_id = pub.validate(ROOT)

    def modified_release(self, name, mutate):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for path, body in self.files.items():
            (root / path).write_bytes(body)
        value = json.loads((root / name).read_bytes())
        mutate(value)
        (root / name).write_text(json.dumps(value))
        return root

    def test_incomplete_or_duplicate_release_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, body in self.files.items():
                (root / name).write_bytes(body)
            lines = self.files['data.jsonl'].splitlines()
            for invalid in (lines[:-1], lines[:-1] + [lines[0]]):
                (root / 'data.jsonl').write_bytes(b'\n'.join(invalid))
                with self.assertRaisesRegex(ValueError, '500_unique'):
                    pub.validate(root)

    def test_audit_and_hash_fail_closed(self):
        root = self.modified_release('source-checks.json', lambda a: a['checks'].pop())
        with self.assertRaises(ValueError):
            pub.validate(root)
        root = self.modified_release('manifest.json', lambda m: m.update(data_sha256='wrong'))
        with self.assertRaisesRegex(ValueError, 'hash_mismatch'):
            pub.validate(root)

    def test_source_review_required_for_every_retained_row(self):
        def remove(a):
            next(c for c in a['checks'] if c['decision'] == 'retain')['last_review'].pop('evidence_summary')
        with self.assertRaisesRegex(ValueError, 'missing_dated'):
            pub.validate(self.modified_release('source-checks.json', remove))

    def test_all_five_files_compared(self):
        for name in pub.FILES:
            changed = dict(self.files, **{name: self.files[name] + b'\n'})
            with self.assertRaisesRegex(ValueError, 'release_bytes_differ'):
                pub.require_equal(self.files, changed)

    @patch.dict('os.environ', {}, clear=True)
    def test_synced_release_needs_no_token_and_performs_no_writes(self):
        with patch.object(pub, 'remote_files', return_value=self.files), patch.object(pub, 'api') as api:
            pub.mirror_huggingface(ROOT)
            api.assert_not_called()

    @patch.dict('os.environ', {}, clear=True)
    def test_missing_secret_keeps_remote_untouched(self):
        with patch.object(pub, 'remote_files', side_effect=[self.files, {}]), patch.object(pub, 'api') as api:
            with self.assertRaisesRegex(RuntimeError, 'missing_HF_TOKEN'):
                pub.mirror_huggingface(ROOT)
            api.assert_not_called()

    @patch.dict('os.environ', {'HF_TOKEN': 'synthetic-test-token'})
    def test_resume_existing_pr_without_duplicate_creation(self):
        title = 'Mirror ' + self.version + ' [' + self.release_id[:20] + ']'
        with patch.object(pub, 'remote_files', side_effect=[self.files, {}, self.files, self.files, self.files, self.files]), \
             patch.object(pub, 'open_hf_prs', return_value=iter([{'num': 42, 'title': title}])), \
             patch.object(pub, 'api', side_effect=[{'sha': 'parent'}, {'sha': 'parent'}, {}]) as api:
            pub.mirror_huggingface(ROOT)
            self.assertEqual(api.call_count, 3)
            self.assertEqual(api.call_args.args[0], '/discussions/42/merge')

    @patch.dict('os.environ', {'HF_TOKEN': 'synthetic-test-token'})
    def test_divergent_pr_is_not_merged(self):
        title = 'Mirror ' + self.version + ' [' + self.release_id[:20] + ']'
        wrong = dict(self.files, **{'README.md': b'changed'})
        with patch.object(pub, 'remote_files', side_effect=[self.files, {}, wrong]), \
             patch.object(pub, 'open_hf_prs', return_value=iter([{'num': 42, 'title': title}])), \
             patch.object(pub, 'api', return_value={'sha': 'parent'}) as api:
            with self.assertRaisesRegex(ValueError, 'release_bytes_differ'):
                pub.mirror_huggingface(ROOT)
            self.assertEqual(api.call_count, 1)

    @patch.dict('os.environ', {'HF_TOKEN': 'synthetic-test-token'})
    def test_create_payload_has_only_exact_five_files_and_parent(self):
        with patch.object(pub, 'remote_files', side_effect=[self.files, {}, self.files, self.files, self.files, self.files]), \
             patch.object(pub, 'open_hf_prs', return_value=iter([])), \
             patch.object(pub, 'api', side_effect=[{'sha': 'parent'}, {'pullRequestUrl': 'https://huggingface.co/datasets/x/y/discussions/42'}, {'sha': 'parent'}, {}]) as api:
            pub.mirror_huggingface(ROOT)
            call = api.call_args_list[1]
            payload = [json.loads(line) for line in call.kwargs['body'].splitlines()]
            self.assertEqual(payload[0]['value']['parentCommit'], 'parent')
            self.assertEqual({x['value']['path'] for x in payload[1:]}, set(pub.FILES))
            for item in payload[1:]:
                self.assertEqual(pub.base64.b64decode(item['value']['content']), self.files[item['value']['path']])

    def test_old_workflow_cannot_overwrite_new_release(self):
        with patch.object(pub, 'remote_files', return_value=dict(self.files, **{'README.md': b'newer'})), patch.object(pub, 'api') as api:
            with self.assertRaisesRegex(ValueError, 'release_bytes_differ'):
                pub.mirror_huggingface(ROOT)
            api.assert_not_called()


if __name__ == '__main__':
    unittest.main()
