#!/usr/bin/env python3
"""Publish an already-reviewed release through PRs; never judge source evidence here."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

FILES = ('data.jsonl', 'manifest.json', 'README.md', 'CITATION.cff', 'source-checks.json')
GH = 'ckrzento/usedby-ai-adoption-sample'
HF = 'usedby/enterprise-ai-adoption-sample'
HF_API = 'https://huggingface.co/api/datasets/' + HF


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def validate(root):
    files = {name: (root / name).read_bytes() for name in FILES}
    if any(not body or len(body) > 10_000_000 for body in files.values()):
        raise ValueError('invalid_release_file_size')
    rows = [json.loads(line) for line in files['data.jsonl'].splitlines()]
    audit = json.loads(files['source-checks.json'])
    manifest = json.loads(files['manifest.json'])
    pairs = {(r['tool_slug'], r['company_slug']) for r in rows}
    if len(rows) != 500 or len(pairs) != 500 or len({r['claim_id'] for r in rows}) != 500:
        raise ValueError('release_requires_500_unique_relationships')
    if any(r['proof_level'] != 'CONFIRMED' or r['proof_stale'] or
           r['claim_url'] != 'https://www.usedby.ai/claims/' + r['claim_id'] for r in rows):
        raise ValueError('invalid_claim_status')
    retained = [c for c in audit['checks'] if c['decision'] == 'retain']
    if len(retained) != 500 or {(c['claim_id'], c['source_url']) for c in retained} != {
        (r['claim_id'], r['source_url']) for r in rows
    }:
        raise ValueError('audit_does_not_match_release')
    if any(c.get('last_review', {}).get('review_date') != audit['review_date'] or
           not c['last_review'].get('url') or not c['last_review'].get('evidence_summary')
           for c in retained):
        raise ValueError('missing_dated_evidence_decision')
    if manifest['sample_rows'] != 500 or audit['retained'] != 500 or audit['reviewed_rows'] != len(audit['checks']):
        raise ValueError('release_count_mismatch')
    if manifest['data_sha256'] != digest(files['data.jsonl']) or manifest['source_review']['sha256'] != digest(files['source-checks.json']):
        raise ValueError('release_hash_mismatch')
    version = re.search(r'^version: "([0-9.]+)"$', files['CITATION.cff'].decode(), re.M)
    date = re.search(r'^date-released: "([0-9-]+)"$', files['CITATION.cff'].decode(), re.M)
    if not version or not date or date[1] != audit['review_date']:
        raise ValueError('citation_review_date_mismatch')
    # Includes every file, not just data: audit-only repairs must propagate too.
    release_id = digest(b''.join(name.encode() + b'\0' + digest(files[name]).encode() for name in FILES))
    return files, version[1], release_id


def request(url, method='GET', body=None, token=None, content_type='application/json'):
    headers = {'User-Agent': 'usedby-reviewed-release/1', 'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if body is not None:
        headers['Content-Type'] = content_type
    for attempt in range(3):
        try:
            with urlopen(Request(url, data=body, headers=headers, method=method), timeout=45) as response:
                return response.read()
        except HTTPError as error:
            # Never blindly retry writes: reconcile remote state on the next run.
            if method == 'GET' and error.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f'http_{error.code}: {method} {url.split("?")[0]}') from None
        except (URLError, TimeoutError) as error:
            if method == 'GET' and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f'network_failure: {method} {url.split("?")[0]}; {type(error).__name__}') from None


def api(path='', **kwargs):
    return json.loads(request(HF_API + path, **kwargs))


def remote_files(platform, revision='main'):
    encoded = quote(revision, safe='')
    base = ('https://raw.githubusercontent.com/' + GH + '/' + encoded + '/' if platform == 'github'
            else 'https://huggingface.co/datasets/' + HF + '/resolve/' + encoded + '/')
    return {name: request(base + name) for name in FILES}


def require_equal(expected, actual):
    different = [name for name in FILES if expected[name] != actual[name]]
    if different:
        raise ValueError('release_bytes_differ: ' + ', '.join(different))


def gh(*args, cwd=None):
    result = subprocess.run(['gh', *args], cwd=cwd, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('github_cli_failed: ' + result.stderr.strip())
    return result.stdout.strip()


def git(*args, cwd):
    return subprocess.check_output(['git', *args], cwd=cwd, text=True).strip()


def publish_github(root):
    files, version, release_id = validate(root)
    if remote_files('github') == files:
        print('github_already_published: ' + release_id)
        return
    gh('auth', 'status')
    branch = 'release/' + version + '-' + release_id[:16]
    with tempfile.TemporaryDirectory(prefix='usedby-publish-') as directory:
        gh('repo', 'clone', GH, directory, '--', '--quiet')
        head = git('rev-parse', 'HEAD', cwd=directory)
        open_prs = json.loads(gh('pr', 'list', '--repo', GH, '--state', 'open', '--json', 'number,headRefName'))
        if any(pr['headRefName'] != branch for pr in open_prs):
            raise RuntimeError('other_open_pr: inspect overlap before publishing')
        exists = bool(git('ls-remote', '--heads', 'origin', branch, cwd=directory))
        if exists:
            git('fetch', 'origin', branch, cwd=directory)
            git('checkout', '-b', branch, 'FETCH_HEAD', cwd=directory)
            require_equal(files, {name: Path(directory, name).read_bytes() for name in FILES})
        else:
            git('checkout', '-b', branch, cwd=directory)
            for name, body in files.items():
                Path(directory, name).write_bytes(body)
            git('add', '--', *FILES, cwd=directory)
            staged = git('diff', '--cached', '--name-only', cwd=directory).splitlines()
            if not staged or not set(staged).issubset(FILES):
                raise RuntimeError('unexpected_staged_scope')
            print('github_staged_files: ' + ', '.join(staged))
            if git('branch', '--show-current', cwd=directory) != branch:
                raise RuntimeError('wrong_publish_branch')
            print('github_checkout: ' + git('rev-parse', '--show-toplevel', cwd=directory))
            git('-c', 'user.name=Usedby release publisher', '-c', 'user.email=contact@usedby.ai',
                'commit', '-m', 'chore: preserve verified adoption evidence', cwd=directory)
            # gh supplies credentials without storing a token in the checkout.
            git('-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
                'push', 'origin', 'HEAD:refs/heads/' + branch, cwd=directory)
        commit = git('rev-parse', 'HEAD', cwd=directory)
        prs = json.loads(gh('pr', 'list', '--repo', GH, '--head', branch, '--state', 'open', '--json', 'number,url'))
        if not prs:
            body = Path(directory, 'release-pr-body.txt')
            body.write_text(f'Publish reviewed release {version}: exactly 500 unique confirmed pairs.\n\n'
                            f'Release fingerprint: `{release_id}`. Audit decisions and both manifest hashes validated. '
                            'Hugging Face mirroring runs after merge and verifies all five files byte for byte.\n')
            print(gh('pr', 'create', '--repo', GH, '--head', branch, '--base', 'main',
                     '--title', 'chore: publish verified release ' + version, '--body-file', str(body)))
            prs = json.loads(gh('pr', 'list', '--repo', GH, '--head', branch, '--json', 'number,url'))
        pr = str(prs[0]['number'])
        # Checks may take a few seconds to appear after branch creation.
        for attempt in range(12):
            checks = json.loads(gh('pr', 'view', pr, '--repo', GH, '--json', 'statusCheckRollup'))['statusCheckRollup']
            if checks:
                break
            time.sleep(5)
        else:
            raise RuntimeError('github_checks_missing')
        gh('pr', 'checks', pr, '--repo', GH, '--watch', '--fail-fast', '--interval', '5')
        if git('ls-remote', 'origin', 'refs/heads/main', cwd=directory).split()[0] != head:
            raise RuntimeError('github_main_changed: review the updated base before merging')
        require_equal(files, remote_files('github', commit))
        gh('pr', 'merge', pr, '--repo', GH, '--squash', '--match-head-commit', commit)
        require_equal(files, remote_files('github'))
        print('github_published: ' + prs[0]['url'])


def open_hf_prs():
    page = 0
    while True:
        result = api('/discussions?type=pull_request&status=open&p=' + str(page))
        yield from result['discussions']
        if result['start'] + len(result['discussions']) >= result['count']:
            break
        page += 1


def mirror_huggingface(root, verify_only=False):
    files, version, release_id = validate(root)
    require_equal(files, remote_files('github'))  # Never publish a stale workflow checkout.
    current = remote_files('huggingface')
    if current == files:
        print('mirror_verified: all five main-branch files match; release=' + release_id)
        return
    if verify_only:
        require_equal(files, current)
    token = os.environ.get('HF_TOKEN')
    if not token:
        raise RuntimeError('missing_HF_TOKEN: configure the dataset-scoped repository secret')
    parent = api()['sha']
    title = 'Mirror ' + version + ' [' + release_id[:20] + ']'
    matching = [pr for pr in open_hf_prs() if pr['title'] == title]
    if len(matching) > 1:
        raise RuntimeError('duplicate_hf_prs: inspect before merging')
    if matching:
        number = matching[0]['num']
        print('huggingface_resume_pr: ' + str(number))
    else:
        # Regular git files only, bounded by validate(); no LFS/Xet rewriting.
        payload = [{'key': 'header', 'value': {'summary': title, 'description':
                    'Mirror validated GitHub main. Release SHA-256: ' + release_id, 'parentCommit': parent}}]
        payload.extend({'key': 'file', 'value': {'path': name, 'encoding': 'base64',
                       'content': base64.b64encode(files[name]).decode()}} for name in FILES)
        result = api('/commit/main?create_pr=1', method='POST', token=token,
                     content_type='application/x-ndjson', body=b''.join(json.dumps(x).encode() + b'\n' for x in payload))
        number = int(result['pullRequestUrl'].rstrip('/').split('/')[-1])
        print('huggingface_created_pr: ' + result['pullRequestUrl'])
    require_equal(files, remote_files('huggingface', 'refs/pr/' + str(number)))
    require_equal(files, remote_files('github'))
    if api()['sha'] != parent:
        raise RuntimeError('huggingface_main_changed: rerun to reconcile')
    api('/discussions/' + str(number) + '/merge', method='POST', token=token, body=b'{}')
    # Edge caches may briefly lag a successful merge.
    for attempt in range(6):
        if remote_files('huggingface') == files:
            require_equal(files, remote_files('github'))
            print('mirror_published_and_verified: https://huggingface.co/datasets/' + HF + '/discussions/' + str(number))
            return
        time.sleep(5)
    raise RuntimeError('mirror_verification_failed: preserve this exact release and rerun')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('validate', 'github', 'mirror', 'verify'))
    parser.add_argument('--release-dir', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    if args.mode == 'validate':
        _, version, release_id = validate(args.release_dir)
        print('release_validated: ' + version + ' ' + release_id)
    elif args.mode == 'github':
        publish_github(args.release_dir)
    else:
        mirror_huggingface(args.release_dir, verify_only=args.mode == 'verify')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit('publication_failed: ' + str(error))
