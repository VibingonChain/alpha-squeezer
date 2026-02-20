"""Alpha Squeezer v3 — 40 test cases.

Run offline:    python3 -m pytest test_alpha_squeezer.py -v
Run all:        python3 -m pytest test_alpha_squeezer.py -v --run-network
"""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from alpha_squeezer import (
    VERSION, PROMPT_VERSION,
    canonicalize_url, check_duration,
    get_transcript_from_captions,
    _select_audio_file, detect_mime_type,
    chunk_transcript, estimate_tokens,
    build_notes_prompt, format_transcript_for_llm,
    validate_quotes, verify_timestamps, generate_evidence_map,
    validate_thread, slugify, output_filepath,
    cache_get, cache_set, _cache_path,
    get_video_metadata, strip_timecodes,
)

VID = "dQw4w9WgXcQ"
QUOTABLES_HEADER = "\U0001f4ac Quotables"


@pytest.fixture
def sample_captions():
    return [
        {"text": "the market is shifting towards layer two solutions", "start": 10.0},
        {"text": "we are seeing massive growth in DeFi protocols", "start": 90.0},
        {"text": "Bitcoin could hit one hundred thousand this cycle", "start": 300.0},
    ]


@pytest.fixture
def sample_transcript_text():
    return (
        "[00:10] the market is shifting towards layer two solutions\n"
        "[01:30] we are seeing massive growth in DeFi protocols\n"
        "[05:00] Bitcoin could hit one hundred thousand this cycle"
    )


# ── Tests 1-7: URL Handling ─────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10",
    "https://youtu.be/dQw4w9WgXcQ?t=5",
    "https://www.youtube.com/shorts/dQw4w9WgXcQ",
    "https://www.youtube.com/embed/dQw4w9WgXcQ",
    VID,
], ids=["watch", "youtu.be", "shorts", "embed", "raw_id"])
def test_01_05_url_extraction(url):
    _, vid = canonicalize_url(url)
    assert vid == VID


def test_06_vimeo_raises():
    with pytest.raises(ValueError, match="Could not extract"):
        canonicalize_url("https://vimeo.com/123456")


def test_07_raw_id_to_full_url():
    url, vid = canonicalize_url(VID)
    assert url == f"https://www.youtube.com/watch?v={VID}"
    assert vid == VID


# ── Test 8: Metadata (network) ──────────────────────────────────────────────

@pytest.mark.network
def test_08_metadata_dict():
    meta = get_video_metadata(f"https://www.youtube.com/watch?v={VID}")
    assert "title" in meta and "channel" in meta
    assert isinstance(meta["duration_seconds"], (int, float))


# ── Tests 9-10: Duration Guard ──────────────────────────────────────────────

def test_09_over_limit_raises():
    with pytest.raises(ValueError, match="max"):
        check_duration({"duration_seconds": 240 * 60}, 180)


def test_10_under_limit_passes():
    check_duration({"duration_seconds": 120 * 60}, 180)


def test_10b_zero_duration_raises():
    with pytest.raises(ValueError, match="Could not determine"):
        check_duration({"duration_seconds": 0}, 180)


# ── Tests 11-12: Captions (network) ─────────────────────────────────────────

@pytest.mark.network
def test_11_popular_video_has_captions():
    result = get_transcript_from_captions(VID)
    assert result is not None and len(result) > 0
    assert "text" in result[0] and "start" in result[0]


@pytest.mark.network
def test_12_no_captions_returns_none():
    assert get_transcript_from_captions("xxxxxxxxxxx") is None


# ── Tests 13-15: Audio File Selection ────────────────────────────────────────

def test_13_prefers_mp3_over_webm(tmp_path):
    (tmp_path / "v.webm").write_bytes(b"x" * 1000)
    (tmp_path / "v.mp3").write_bytes(b"x" * 500)
    assert _select_audio_file(str(tmp_path)).endswith(".mp3")


def test_14_webm_only(tmp_path):
    (tmp_path / "v.webm").write_bytes(b"x" * 1000)
    assert _select_audio_file(str(tmp_path)).endswith(".webm")


def test_15_part_only_raises(tmp_path):
    (tmp_path / "v.part").write_bytes(b"x" * 2000)
    with pytest.raises(FileNotFoundError):
        _select_audio_file(str(tmp_path))


# ── Tests 16-18: MIME Detection ──────────────────────────────────────────────

@pytest.mark.parametrize("ext,expected", [
    (".mp3", "audio/mpeg"),
    (".webm", "audio/webm"),
    (".xyz", "audio/mpeg"),
], ids=["mp3", "webm", "unknown"])
def test_16_18_mime(ext, expected):
    assert detect_mime_type(f"audio{ext}") == expected


# ── Tests 19-20: Chunking ───────────────────────────────────────────────────

def test_19_small_text_single_chunk():
    assert len(chunk_transcript("Hello world. " * 100)) == 1


def test_20_large_text_multiple_chunks():
    chunks = chunk_transcript("This is a sentence. " * 30000)
    assert len(chunks) > 1
    assert all(isinstance(c, str) and c for c in chunks)


def test_20b_caption_text_without_punctuation_chunks():
    """Caption-style text has no sentence-ending punctuation — chunking must
    still split on newlines instead of sending everything in one shot."""
    lines = [f"[{i:02d}:{j:02d}] some caption text here number {i}"
             for i in range(200) for j in range(0, 60, 5)]
    text = "\n".join(lines)
    chunks = chunk_transcript(text, max_tokens=500)
    assert len(chunks) > 1, "Caption text without punctuation was not chunked"
    assert all(isinstance(c, str) and c for c in chunks)


# ── Tests 21-23: Notes Prompt ───────────────────────────────────────────────

def test_21_prompt_has_all_headings():
    prompt = build_notes_prompt("T", "C", "http://u", True)
    for h in ["Thesis", "Key Claims", "Numbers", "Actionables", "Surprising Take", "Quotables"]:
        assert h in prompt, f"Missing: {h}"


def test_22_captions_prompt_has_timecodes():
    prompt = build_notes_prompt("T", "C", "http://u", True)
    assert "TIMECODES" in prompt and "[MM:SS]" in prompt


def test_23_audio_prompt_no_timecodes():
    prompt = build_notes_prompt("T", "C", "http://u", False)
    assert "No timecodes" in prompt and "TIMECODES" not in prompt


# ── Tests 24-28: Quote Validation ────────────────────────────────────────────

TRANSCRIPT = "The market is shifting towards layer two solutions"


def test_24_valid_quote_not_tagged():
    summary = f'## {QUOTABLES_HEADER}\n- "The market is shifting towards layer two"'
    assert "(paraphrased)" not in validate_quotes(summary, TRANSCRIPT)


def test_25_fabricated_quote_tagged():
    summary = f'## {QUOTABLES_HEADER}\n- "Bitcoin hits one million next Tuesday"'
    assert "(paraphrased)" in validate_quotes(summary, TRANSCRIPT)


def test_26_unquoted_text_validated():
    summary = f"## {QUOTABLES_HEADER}\n- The market is shifting towards layer two"
    assert "(paraphrased)" not in validate_quotes(summary, TRANSCRIPT)


def test_27_quoted_text_validated():
    summary = f'## {QUOTABLES_HEADER}\n- "The market is shifting towards layer two"'
    assert "(paraphrased)" not in validate_quotes(summary, TRANSCRIPT)


def test_28_smart_quotes_normalized():
    summary = f"## {QUOTABLES_HEADER}\n- \u201cThe market is shifting towards layer two\u201d"
    assert "(paraphrased)" not in validate_quotes(summary, TRANSCRIPT)


# ── Tests 29-30: Timestamp Verification ──────────────────────────────────────

def test_29_real_timestamp_kept(sample_transcript_text):
    assert "[01:30]" in verify_timestamps("- [01:30] claim", sample_transcript_text)


def test_30_invented_timestamp_stripped(sample_transcript_text):
    assert "[99:99]" not in verify_timestamps("- [99:99] fake", sample_transcript_text)


# ── Tests 31-32: Evidence Map ────────────────────────────────────────────────

def test_31_captions_evidence_present(sample_captions):
    summary = "- [00:10] claim one\n- [01:30] claim two"
    evidence = generate_evidence_map(summary, sample_captions)
    assert "\U0001f9fe Evidence" in evidence
    assert "[00:10]" in evidence and "[01:30]" in evidence


def test_32_audio_no_evidence():
    assert generate_evidence_map("- [00:10] claim", "raw text") == ""


# ── Tests 33-34: Thread Validation ───────────────────────────────────────────

def test_33_long_tweet_flagged():
    assert "needs trimming" in validate_thread("1/ " + "x" * 300 + "\n\n2/ ok")


def test_34_valid_tweets_pass():
    assert "needs trimming" not in validate_thread("1/ First\n\n2/ Second\n\n3/ Third")


# ── Tests 35-37: Cache ──────────────────────────────────────────────────────

def test_35_cache_hit():
    cache_set(VID, {"summary": "test"}, "test_hit")
    result = cache_get(VID, "test_hit")
    assert result is not None and result["summary"] == "test"
    os.remove(_cache_path(VID, "test_hit"))


def test_36_cache_miss():
    assert cache_get(VID, "nonexistent_xyz") is None


def test_37_version_mismatch_rejected():
    path = _cache_path(VID, "test_stale")
    with open(path, "w") as f:
        json.dump({"_prompt_version": "v0_old", "summary": "stale"}, f)
    assert cache_get(VID, "test_stale") is None
    os.remove(path)


# ── Tests 38-39: Slugify ────────────────────────────────────────────────────

def test_38_emoji_stripped():
    result = slugify("Test \U0001f680\U0001f525 Title")
    assert "\U0001f680" not in result and "Test" in result and "Title" in result


def test_39_truncated_at_50():
    assert len(slugify("A" * 100)) <= 50


# ── Tests: Previously Untested Functions ─────────────────────────────────────

def test_format_captions_produces_timecodes():
    captions = [
        {"text": "hello world", "start": 0.0},
        {"text": "second line", "start": 75.5},
    ]
    text, has_tc = format_transcript_for_llm(captions, "captions")
    assert has_tc is True
    assert "[00:00] hello world" in text
    assert "[01:15] second line" in text


def test_format_audio_returns_raw_string():
    raw = "this is raw audio text"
    text, has_tc = format_transcript_for_llm(raw, "audio")
    assert has_tc is False
    assert text == raw


def test_estimate_tokens_basic():
    assert estimate_tokens("a" * 100) == 25
    assert estimate_tokens("") == 0


def test_output_filepath_contains_components():
    meta = {"video_id": "abc123xyz99", "title": "My Great Video"}
    path = output_filepath(meta, "notes")
    assert "abc123xyz99" in path
    assert "My_Great_Video" in path
    assert path.endswith("_notes.md")
    assert "output" in path


def test_strip_timecodes_removes_timestamps():
    text = "[00:10] hello [01:30] world"
    assert strip_timecodes(text) == "hello world"


def test_strip_timecodes_preserves_plain_text():
    text = "no timestamps here"
    assert strip_timecodes(text) == text


# ── Test 40: Version ─────────────────────────────────────────────────────────

def test_40_version_string():
    assert VERSION == "v3"


def test_40b_cli_version():
    result = subprocess.run(
        ["python3", "alpha_squeezer.py", "--version"],
        capture_output=True, text=True,
    )
    assert "Alpha Squeezer v3" in result.stdout
