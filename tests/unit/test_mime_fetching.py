"""MIME detection: in-process (QMimeDatabase), cached, no helper processes."""
from unittest.mock import patch

from core.application_manager import ApplicationManager


def test_get_mime_type_caches_results(tmp_path):
    target = tmp_path / 'script.py'
    target.write_text('print("hi")')
    mgr = ApplicationManager()
    with patch.object(mgr, '_detect_mime', wraps=mgr._detect_mime) as detect:
        assert mgr.get_mime_type(str(target)) == 'text/x-python'
        assert mgr.get_mime_type(str(target)) == 'text/x-python'
    assert detect.call_count == 1, 'second lookup should come from the cache'


def test_cache_invalidated_when_file_changes(tmp_path):
    import os
    target = tmp_path / 'data'
    target.write_text('plain words')
    mgr = ApplicationManager()
    first = mgr.get_mime_type(str(target))
    target.write_bytes(b'%PDF-1.4\n%binary')
    os.utime(target, ns=(1, 10**18))
    assert first == 'text/plain'
    assert mgr.get_mime_type(str(target)) == 'application/pdf'


def test_no_subprocess_is_spawned_for_mime_detection(tmp_path):
    target = tmp_path / 'notes.py'
    target.write_text('#!/usr/bin/env python')

    def boom(*_args, **_kwargs):
        raise AssertionError('MIME detection must not spawn processes')

    with patch('core.application_manager.subprocess.run', side_effect=boom):
        mgr = ApplicationManager()
        assert mgr.get_mime_type(str(target)) == 'text/x-python'
        assert mgr.get_mime_type(str(target), skip_system_query=True) == 'text/x-python'


def test_skip_system_query_matches_by_name_only(tmp_path):
    # Content says PDF, name says text: name-only matching must not read content.
    target = tmp_path / 'readme.txt'
    target.write_bytes(b'%PDF-1.4\n')
    assert ApplicationManager().get_mime_type(str(target), skip_system_query=True) == 'text/plain'


def test_mime_comment_is_human_readable():
    assert ApplicationManager().mime_comment('image/png').lower() != 'image/png'
