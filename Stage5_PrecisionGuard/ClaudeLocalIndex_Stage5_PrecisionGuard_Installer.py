# -*- coding: utf-8 -*-
"""Stage 5 PrecisionGuard v1 installer: conservative graph/formula auditing.

Only replaces precision_regions.py, using a SHA-256 exact version guard and
an atomic write with backup/rollback. Offline --check has no production writes.
Does not run Qwen, PaddleOCR, watcher, export, or any cloud deployment.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import py_compile
import shutil
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

EXPECTED_SOURCE_SHA256 = '7082cdb7537812fb2bcb01d53cf0285639f4e804ab607e1d7d61e56ed15e488b'
EXPECTED_PATCH_SHA256 = 'eca392fe466734d2c9bfb9765a983ca8ba0e5d7cf3cd6aefcb71edb0e233c0af'
DEFAULT_SOURCE_ROOT = Path(r'C:\MCP\local-file-reader')
DEFAULT_BACKUP_ROOT = Path(r'C:\MCP\ClaudeLocalIndex_Backups')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify(root, patched, test_script):
    import importlib.util
    source = root / 'precision_regions.py'
    parser = root / 'structured_index.py'
    for path in (source, parser, patched, test_script):
        if not path.is_file():
            raise RuntimeError('MISSING_FILE: ' + str(path))
    current = sha(source)
    if current != EXPECTED_SOURCE_SHA256:
        raise RuntimeError('SOURCE_SHA256_MISMATCH: refused to change source. Actual: ' + current)
    if sha(patched) != EXPECTED_PATCH_SHA256:
        raise RuntimeError('PATCH_SHA256_MISMATCH: refused unverified package')
    print('SOURCE_SHA256: MATCH (' + current + ')')
    print('PATCH_SHA256: MATCH')
    # Pure syntax check without writing into the production source tree.
    compile(patched.read_text(encoding='utf-8'), str(patched), 'exec')
    print('PATCH_COMPILATION: PASS')
    spec = importlib.util.spec_from_file_location('stage5_offline_tests_runner', test_script)
    if spec is None or spec.loader is None:
        raise RuntimeError('Cannot import offline tests')
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    outcome = suite.run(patched, parser)
    if outcome.get('result') != 'PASS':
        raise RuntimeError('OFFLINE_TESTS_FAILED')
    print('STAGE5_OFFLINE_TESTS: PASS')
    print('TESTED: ' + '; '.join(outcome['tests']))
    print('STRUCTURED_INDEX_PARSER: COMPATIBLE')
    print('CLOUD_EXPORT: UNCHANGED')
    print('VISION_UPGRADE: UNCHANGED')
    print('VISUAL_VERIFY: UNCHANGED')
    print('WATCHER_AND_CLOUD_MCP: UNCHANGED')
    return source


def install(source, patched, backup_root):
    backup = backup_root / ('stage5_precision_guard_' + datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:6])
    backup.mkdir(parents=True, exist_ok=False)
    original = backup / 'precision_regions.py'
    shutil.copy2(source, original)
    if sha(original) != EXPECTED_SOURCE_SHA256:
        raise RuntimeError('BACKUP_VERIFICATION_FAILED')
    print('BACKUP:', backup)
    staging = source.with_name(source.name + '.stage5_' + uuid.uuid4().hex + '.tmp')
    patched_ok = False
    try:
        shutil.copyfile(patched, staging)
        if sha(staging) != EXPECTED_PATCH_SHA256:
            raise RuntimeError('STAGING_HASH_MISMATCH')
        if sha(source) != EXPECTED_SOURCE_SHA256:
            raise RuntimeError('SOURCE_CHANGED_DURING_INSTALL: refusing update')
        os.replace(staging, source)
        if sha(source) != EXPECTED_PATCH_SHA256:
            raise RuntimeError('INSTALLED_HASH_MISMATCH')
        compile(source.read_text(encoding='utf-8'), str(source), 'exec')
        patched_ok = True
    finally:
        if staging.exists():
            staging.unlink()
        if not patched_ok:
            rollback = source.with_name(source.name + '.rollback_' + uuid.uuid4().hex + '.tmp')
            shutil.copyfile(original, rollback)
            os.replace(rollback, source)
            print('ROLLBACK: ORIGINAL SOURCE RESTORED; BACKUP PRESERVED')
    print('PATCHED:', source)
    print('INSTALLATION: PASS')
    print('REAL_MODEL_VALIDATION: NOT YET DONE')
    print('GOOGLE_DRIVE: UNCHANGED')
    print('WATCHER: NOT STARTED OR RESTARTED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--check', action='store_true')
    group.add_argument('--install', action='store_true')
    parser.add_argument('--root', type=Path, default=DEFAULT_SOURCE_ROOT)
    parser.add_argument('--backup-root', type=Path, default=DEFAULT_BACKUP_ROOT)
    args = parser.parse_args()
    folder = Path(__file__).resolve().parent
    try:
        source = verify(args.root, folder/'precision_regions.py', folder/'stage5_offline_tests.py')
        if args.check:
            print('STAGE5_CHECK: PASS. NO PRODUCTION FILES CHANGED.')
        else:
            install(source, folder/'precision_regions.py', args.backup_root)
    except Exception as exc:
        print('STAGE5_FAILED:', str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
