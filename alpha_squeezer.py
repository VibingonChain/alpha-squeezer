#!/usr/bin/env python3
"""Alpha Squeezer v3 — YouTube → Bullet-Point Alpha summaries."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime
from urllib.parse import urlparse, parse_qs

import yt_dlp
from dotenv import load_dotenv

load_dotenv()

# ── Constants ────────────────────────────────────────────────────────────────

VERSION = "v3"
PROMPT_VERSION = "v3"
DEFAULT_MAX_DURATION = 180  # minutes
RATE_LIMIT_DELAY = 5  # seconds between API calls
TOKEN_ESTIMATE_DIVISOR = 4  # chars per token estimate
MAX_TOKENS_PER_CHUNK = 25_000

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "cache")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")

os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

AUDIO_MIME = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".webm": "audio/webm",
    ".ogg": "audio/ogg", ".wav": "audio/wav", ".opus": "audio/opus",
}

THREAD_PROMPT = """Convert this summary into a Twitter/X thread.

RULES:
- 5-8 numbered tweets: "1/ text"
- Each tweet MUST be under 280 characters
- Tweet 1 = hook (compelling, no hashtags)
- Tweet 2-3 = key claims
- Tweet 4-5 = numbers + actionables
- Final tweet = CTA/takeaway
- Blank line between tweets
- No hashtags anywhere

Summary to convert:

"""


# ── URL Handling ─────────────────────────────────────────────────────────────

def _extract_video_id(url: str) -> str:
    """Extract an 11-char YouTube video ID from a URL or raw ID."""
    if re.fullmatch(r"[\w-]{11}", url):
        return url

    parsed = urlparse(url)

    if parsed.hostname == "youtu.be":
        vid = parsed.path.lstrip("/")
        if vid:
            return vid.split("/")[0].split("?")[0][:11]

    if parsed.hostname in ("www.youtube.com", "youtube.com", "m.youtube.com"):
        if parsed.path == "/watch":
            qs = parse_qs(parsed.query)
            if "v" in qs:
                return qs["v"][0][:11]
        for prefix in ("/shorts/", "/embed/", "/v/"):
            if parsed.path.startswith(prefix):
                return parsed.path[len(prefix):].split("/")[0].split("?")[0][:11]

    raise ValueError(f"Could not extract video ID from: {url}")


def canonicalize_url(raw_input: str) -> tuple[str, str]:
    """Return (canonical_url, video_id) from any YouTube URL or raw ID."""
    video_id = _extract_video_id(raw_input.strip())
    return f"https://www.youtube.com/watch?v={video_id}", video_id


# ── Metadata ─────────────────────────────────────────────────────────────────

def get_video_metadata(canonical_url: str) -> dict:
    """Fetch video metadata via yt-dlp without downloading."""
    opts = {"quiet": True, "no_warnings": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(canonical_url, download=False)
    return {
        "title": info.get("title", "Unknown"),
        "channel": info.get("channel", info.get("uploader", "Unknown")),
        "duration_seconds": info.get("duration", 0),
        "video_id": info.get("id", ""),
    }


def check_duration(meta: dict, max_minutes: int) -> None:
    seconds = meta["duration_seconds"]
    if not seconds or seconds <= 0:
        raise ValueError(
            "Could not determine video duration. "
            "Use --max-duration to override if you want to proceed."
        )
    duration_min = seconds / 60
    if duration_min > max_minutes:
        raise ValueError(
            f"Video is {duration_min:.0f} min (max: {max_minutes}). "
            f"Use --max-duration to override."
        )


# ── Transcript ───────────────────────────────────────────────────────────────

def get_transcript_from_captions(video_id: str) -> list[dict] | None:
    """Try to fetch English captions. Returns None when captions are
    unavailable. Raises on infrastructure errors (blocked IP, network, etc.)."""
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api._errors import (
        CouldNotRetrieveTranscript, NoTranscriptFound,
    )

    try:
        ytt = YouTubeTranscriptApi()
        tl = ytt.list(video_id)
        try:
            t = tl.find_manually_created_transcript(["en"])
        except NoTranscriptFound:
            t = tl.find_generated_transcript(["en"])
        entries = t.fetch()
        return [{"text": e.text, "start": e.start} for e in entries]
    except CouldNotRetrieveTranscript as e:
        print(f"  [INFO] No captions available: {e}")
        return None


def download_audio(canonical_url: str) -> str:
    """Download audio track via yt-dlp, return path to the audio file."""
    tmp_dir = tempfile.mkdtemp(prefix="alpha_squeezer_")
    opts = {
        "format": "bestaudio/best",
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "64",
        }],
        "outtmpl": os.path.join(tmp_dir, "%(id)s.%(ext)s"),
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([canonical_url])
    return _select_audio_file(tmp_dir)


def _select_audio_file(directory: str) -> str:
    """Pick the best audio file from the download directory."""
    audio_files = [
        f for f in glob.glob(os.path.join(directory, "*"))
        if os.path.isfile(f) and not f.endswith(".part")
    ]
    if not audio_files:
        raise FileNotFoundError(f"No usable output in {directory}")
    mp3s = [f for f in audio_files if f.endswith(".mp3")]
    if mp3s:
        return mp3s[0]
    return max(audio_files, key=os.path.getsize)


def detect_mime_type(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    return AUDIO_MIME.get(ext, "audio/mpeg")


def transcribe_audio(audio_path: str, model) -> str:
    """Transcribe an audio file using Gemini."""
    import google.generativeai as genai

    file_size_mb = os.path.getsize(audio_path) / (1024 * 1024)
    mime_type = detect_mime_type(audio_path)

    if file_size_mb > 20:
        audio_file = genai.upload_file(audio_path, mime_type=mime_type)
        while audio_file.state.name == "PROCESSING":
            time.sleep(2)
            audio_file = genai.get_file(audio_file.name)
        source = audio_file
    else:
        with open(audio_path, "rb") as f:
            source = {"mime_type": mime_type, "data": f.read()}

    response = model.generate_content(
        ["Transcribe this audio verbatim. Output only the transcript.", source],
        request_options={"timeout": 300},
    )
    return response.text


def get_transcript(canonical_url: str, video_id: str, model) -> tuple:
    """Captions first, audio fallback. Returns (transcript_data, method)."""
    entries = get_transcript_from_captions(video_id)
    if entries:
        return entries, "captions"
    print("  [WARN] Downloading audio for transcription...")
    audio_path = download_audio(canonical_url)
    try:
        return transcribe_audio(audio_path, model), "audio"
    finally:
        shutil.rmtree(os.path.dirname(audio_path), ignore_errors=True)


# ── Cache ────────────────────────────────────────────────────────────────────

def _cache_path(video_id: str, suffix: str) -> str:
    return os.path.join(CACHE_DIR, f"{video_id}_{suffix}.json")


def cache_get(video_id: str, suffix: str) -> dict | None:
    """Load a cache entry. Returns None on miss or prompt-version mismatch."""
    path = _cache_path(video_id, suffix)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        data = json.load(f)
    if data.get("_prompt_version") != PROMPT_VERSION:
        return None
    return data


def cache_set(video_id: str, data: dict, suffix: str) -> None:
    """Write a cache entry with the current prompt version stamped."""
    out = {**data, "_prompt_version": PROMPT_VERSION}
    with open(_cache_path(video_id, suffix), "w") as f:
        json.dump(out, f, indent=2)


# ── Model ────────────────────────────────────────────────────────────────────

def init_model():
    import google.generativeai as genai

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        sys.exit("[ERROR] Missing GEMINI_API_KEY in .env")
    genai.configure(api_key=api_key)
    return genai.GenerativeModel("gemini-2.0-flash")


# ── Chunking & Formatting ───────────────────────────────────────────────────

def estimate_tokens(text: str) -> int:
    return len(text) // TOKEN_ESTIMATE_DIVISOR


def chunk_transcript(text: str, max_tokens: int = MAX_TOKENS_PER_CHUNK) -> list[str]:
    """Split transcript into overlapping chunks.

    Tries sentence boundaries first (for well-punctuated text like audio
    transcripts). Falls back to newline boundaries (for caption-style text
    that rarely has sentence-ending punctuation).
    """
    max_chars = max_tokens * TOKEN_ESTIMATE_DIVISOR
    if len(text) <= max_chars:
        return [text]

    # Try sentence splitting first; fall back to newlines for caption text
    sentences = re.split(r"(?<=[.!?])\s+", text)
    if len(sentences) <= 1:
        sentences = text.split("\n")
    # Last resort: hard split on character boundary
    if len(sentences) <= 1:
        return [text[i:i + max_chars] for i in range(0, len(text), max_chars)]

    chunks, current, current_len = [], [], 0

    for s in sentences:
        if current_len + len(s) > max_chars and current:
            chunks.append("\n".join(current) if "\n" in text[:100] else " ".join(current))
            overlap = current[-2:] if len(current) >= 2 else current[-1:]
            current = list(overlap)
            current_len = sum(len(x) for x in current)
        current.append(s)
        current_len += len(s)

    if current:
        chunks.append("\n".join(current) if "\n" in text[:100] else " ".join(current))
    return chunks


def format_transcript_for_llm(transcript_data, method: str) -> tuple[str, bool]:
    """Returns (formatted_text, has_timecodes)."""
    if method == "captions":
        lines = []
        for e in transcript_data:
            m, s = int(e["start"] // 60), int(e["start"] % 60)
            lines.append(f"[{m:02d}:{s:02d}] {e['text']}")
        return "\n".join(lines), True
    return transcript_data, False


def strip_timecodes(text: str) -> str:
    return re.sub(r"\[\d{2}:\d{2}\]\s*", "", text)


# ── Prompts ──────────────────────────────────────────────────────────────────

def build_notes_prompt(title: str, channel: str, url: str, has_timecodes: bool) -> str:
    if has_timecodes:
        tc_inst = """
TIMECODES: Transcript has [MM:SS] timestamps.
- Include timestamps with Key Claims and Numbers: "[MM:SS] claim"
- Only use timestamps from the transcript. Do NOT invent timestamps."""
        quote_fmt = \
"""## \U0001f4ac Quotables
- Up to 3 notable lines. Format: - [MM:SS] "quote text"
- Only use timestamps present in transcript.
- Only include lines closely matching what was said. Fewer is better than fabricated."""
    else:
        tc_inst = """
NOTE: No timecodes available (audio path). Do NOT include [MM:SS] timestamps."""
        quote_fmt = \
"""## \U0001f4ac Quotables
- Up to 3 notable lines. Format: - "quote text"
- No timestamps. Only include lines closely matching what was said."""

    return f"""Analyze this transcript. Output EXACTLY this format:

## \U0001f3af Thesis
One sentence: core argument or announcement.

## \U0001f4cc Key Claims
- 3-5 key claims.
{tc_inst}

## \U0001f4ca Numbers
- Data points, percentages, amounts, dates. If none: "No specific numbers cited."

## \u26a1 Actionables
- What should a builder/investor DO with this?

## \U0001f525 Surprising Take
- Unexpected or contrarian statement. If none: "Nothing notably contrarian."

{quote_fmt}

---
Source: {title}
Channel: {channel}
URL: {url}
Extracted via: Alpha Squeezer {VERSION} by @VibingOnChain
"""


# ── Summarization ────────────────────────────────────────────────────────────

def generate_notes(transcript_text: str, has_timecodes: bool,
                   title: str, channel: str, url: str, model) -> str:
    """Generate Notes summary, chunking if needed."""
    prompt = build_notes_prompt(title, channel, url, has_timecodes)
    chunks = chunk_transcript(transcript_text)

    if len(chunks) == 1:
        return model.generate_content([prompt, transcript_text]).text

    print(f"  Splitting into {len(chunks)} chunks...")
    extracts = []
    for i, chunk in enumerate(chunks):
        print(f"  Processing chunk {i + 1}/{len(chunks)}...")
        try:
            r = model.generate_content([
                "Extract from this transcript section:\n"
                "- Key claims (with timestamps if present)\n"
                "- Numbers/data points\n"
                "- Notable quotes (verbatim, with timestamps)\n"
                "- Surprising statements\n"
                "Output as bullets. Do NOT invent timestamps.\n\n" + chunk
            ])
            extracts.append(r.text)
        except Exception as e:
            print(f"  [WARN] Chunk {i + 1} failed: {e}")
        if i < len(chunks) - 1:
            time.sleep(RATE_LIMIT_DELAY)

    if not extracts:
        raise RuntimeError("All chunks failed.")

    time.sleep(RATE_LIMIT_DELAY)
    merged = "\n---\n".join(extracts)
    return model.generate_content([
        prompt,
        f"Merged highlights from {len(extracts)} sections. "
        f"Combine into one summary. Only use timestamps from extracts.\n\n"
        + merged,
    ]).text


def convert_notes_to_thread(notes: str, model) -> str:
    return model.generate_content([THREAD_PROMPT + notes]).text


# ── Post-Processing ─────────────────────────────────────────────────────────

def _normalize_for_matching(text: str) -> str:
    """Lowercase, strip smart quotes and punctuation, collapse whitespace."""
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = re.sub(r"[,;:!?\.\-\"\'\(\)]", "", text)
    return " ".join(text.lower().split())


def _extract_quote_text(line: str) -> str | None:
    """Pull raw quote text from a Quotables bullet line."""
    text = line.strip().lstrip("-").strip()
    text = re.sub(r"^\[\d{2}:\d{2}\]\s*", "", text)
    # Normalize smart quotes to straight quotes before extraction
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    elif '"' in text:
        match = re.search(r'"([^"]+)"', text)
        if match:
            text = match.group(1)
    text = re.sub(r"\s*\(paraphrased\)\s*", "", text)
    return text.strip() or None


def validate_quotes(summary: str, raw_transcript: str) -> str:
    """Tag quotes not found in transcript as (paraphrased)."""
    norm_transcript = _normalize_for_matching(strip_timecodes(raw_transcript))
    lines = summary.split("\n")
    out = []
    in_q = False

    for line in lines:
        if "\U0001f4ac Quotables" in line:
            in_q = True
            out.append(line)
            continue
        if in_q and line.startswith("##"):
            in_q = False

        if in_q and line.strip().startswith("-"):
            qt = _extract_quote_text(line)
            if qt and len(qt.split()) >= 3:
                nq = _normalize_for_matching(qt)
                if nq not in norm_transcript:
                    words = nq.split()
                    half = " ".join(words[:max(3, len(words) // 2)])
                    if half not in norm_transcript:
                        if "(paraphrased)" not in line:
                            line = line.rstrip() + " (paraphrased)"
        out.append(line)
    return "\n".join(out)


def verify_timestamps(summary: str, transcript_text: str) -> str:
    """Strip [MM:SS] timestamps from summary that aren't in the transcript."""
    valid = set(re.findall(r"\[\d{2}:\d{2}\]", transcript_text))

    def replacer(match):
        ts = match.group(0)[:7]
        return match.group(0) if ts in valid else ""

    lines = summary.split("\n")
    verified = []
    for line in lines:
        if re.search(r"\[\d{2}:\d{2}\]", line):
            line = re.sub(r"\[\d{2}:\d{2}\]\s*", replacer, line)
            line = re.sub(r"\s{2,}", " ", line).strip()
            if line.startswith("- "):
                line = "- " + line[2:].strip()
        verified.append(line)
    return "\n".join(verified)


def generate_evidence_map(summary: str, transcript_data: list[dict]) -> str:
    """Map cited timestamps to transcript snippets. Returns empty for audio."""
    if not isinstance(transcript_data, list):
        return ""

    ts_lookup = {}
    for e in transcript_data:
        m, s = int(e["start"] // 60), int(e["start"] % 60)
        ts_lookup[f"[{m:02d}:{s:02d}]"] = e["text"]

    cited = list(dict.fromkeys(re.findall(r"\[\d{2}:\d{2}\]", summary)))
    if not cited:
        return ""

    lines = ["\n## \U0001f9fe Evidence"]
    for ts in cited:
        snippet = ts_lookup.get(ts)
        if snippet:
            if len(snippet) > 120:
                snippet = snippet[:117] + "..."
            lines.append(f'- {ts} "{snippet}"')

    return "\n".join(lines) + "\n" if len(lines) > 1 else ""


# ── Output ───────────────────────────────────────────────────────────────────

def slugify(text: str, max_length: int = 50) -> str:
    slug = re.sub(r"[^\w\s-]", "", text)
    slug = re.sub(r"\s+", "_", slug.strip())
    return slug[:max_length].rstrip("_")


def output_filepath(meta: dict, mode: str) -> str:
    date = datetime.now().strftime("%Y%m%d")
    return os.path.join(
        OUTPUT_DIR, f"{date}_{meta['video_id']}_{slugify(meta['title'])}_{mode}.md",
    )


def markdown_to_html(md_text: str, title: str = "Alpha Squeezer") -> str:
    """Convert markdown to styled HTML without external dependencies."""
    html = md_text

    # Headers
    html = re.sub(r"^## (.+)$", r"<h2>\1</h2>", html, flags=re.MULTILINE)
    html = re.sub(r"^# (.+)$", r"<h1>\1</h1>", html, flags=re.MULTILINE)

    # Bold and italic
    html = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", html)
    html = re.sub(r"\*(.+?)\*", r"<em>\1</em>", html)

    # Bullet lists: group consecutive "- " lines into <ul>
    lines = html.split("\n")
    result, in_list = [], False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- "):
            if not in_list:
                result.append("<ul>")
                in_list = True
            result.append(f"  <li>{stripped[2:]}</li>")
        else:
            if in_list:
                result.append("</ul>")
                in_list = False
            result.append(line)
    if in_list:
        result.append("</ul>")
    html = "\n".join(result)

    # Horizontal rules
    html = re.sub(r"^---+$", "<hr>", html, flags=re.MULTILINE)

    # Paragraphs for remaining plain text (non-tag lines with content)
    final_lines = []
    for line in html.split("\n"):
        stripped = line.strip()
        if stripped and not stripped.startswith("<"):
            final_lines.append(f"<p>{stripped}</p>")
        else:
            final_lines.append(line)

    body = "\n".join(final_lines)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    max-width: 720px;
    margin: 40px auto;
    padding: 0 20px;
    background: #0d1117;
    color: #e6edf3;
    line-height: 1.7;
  }}
  h1 {{ color: #58a6ff; border-bottom: 1px solid #30363d; padding-bottom: 8px; }}
  h2 {{ color: #79c0ff; margin-top: 28px; }}
  ul {{ padding-left: 24px; }}
  li {{ margin-bottom: 6px; }}
  hr {{ border: none; border-top: 1px solid #30363d; margin: 24px 0; }}
  p {{ margin: 8px 0; }}
  strong {{ color: #f0f6fc; }}
  .meta {{ color: #8b949e; font-size: 0.85em; margin-top: 32px; }}
</style>
</head>
<body>
{body}
</body>
</html>"""


def save_html(md_path: str, md_content: str, title: str) -> str:
    """Write an HTML version alongside the markdown file. Returns HTML path."""
    html_path = md_path.replace(".md", ".html")
    html_content = markdown_to_html(md_content, title)
    with open(html_path, "w") as f:
        f.write(html_content)
    return html_path


def validate_thread(thread_text: str) -> str:
    """Flag tweets over 280 chars."""
    out = []
    for block in thread_text.strip().split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if len(block) > 280:
            block += f"\n[{len(block)} chars — needs trimming]"
        out.append(block)
    return "\n\n".join(out)


def generate_outputs(transcript_text, has_timecodes, raw_for_validation,
                     transcript_data, meta, url, model, mode,
                     no_cache=False) -> list[str]:
    """Run full output pipeline: Notes (always generated) + Thread (if requested)."""
    saved = []
    vid = meta["video_id"]

    # Step 1: Notes
    cs_notes = f"summary_notes_{PROMPT_VERSION}"
    cached = None if no_cache else cache_get(vid, cs_notes)

    if cached:
        print("  [CACHE] Notes from cache")
        notes = cached["summary"]
    else:
        notes = generate_notes(
            transcript_text, has_timecodes,
            meta["title"], meta["channel"], url, model,
        )
        notes = validate_quotes(notes, raw_for_validation)
        if has_timecodes:
            notes = verify_timestamps(notes, transcript_text)
            evidence = generate_evidence_map(notes, transcript_data)
            if evidence:
                notes = notes.rstrip() + "\n" + evidence
        cache_set(vid, {"summary": notes}, cs_notes)

    if mode in ("notes", "both"):
        path = output_filepath(meta, "notes")
        with open(path, "w") as f:
            f.write(notes)
        html_path = save_html(path, notes, f"{meta['title']} — Notes")
        saved.append(path)
        saved.append(html_path)
        print(f"  Notes saved: {path}")
        print(f"  HTML saved:  {html_path}")

    # Step 2: Thread (derived from notes)
    if mode in ("thread", "both"):
        cs_thread = f"summary_thread_{PROMPT_VERSION}"
        cached_t = None if no_cache else cache_get(vid, cs_thread)

        if cached_t:
            print("  [CACHE] Thread from cache")
            thread = cached_t["summary"]
        else:
            print("  Notes -> Thread...")
            time.sleep(RATE_LIMIT_DELAY)
            thread = convert_notes_to_thread(notes, model)
            thread = validate_thread(thread)
            cache_set(vid, {"summary": thread}, cs_thread)

        path = output_filepath(meta, "thread")
        with open(path, "w") as f:
            f.write(thread)
        html_path = save_html(path, thread, f"{meta['title']} — Thread")
        saved.append(path)
        saved.append(html_path)
        print(f"  Thread saved: {path}")
        print(f"  HTML saved:   {html_path}")

    return saved


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description=f"Alpha Squeezer {VERSION} — YouTube -> Bullet-Point Alpha",
    )
    parser.add_argument("url", help="YouTube URL or video ID")
    parser.add_argument("-m", "--mode", choices=["notes", "thread", "both"], default="notes")
    parser.add_argument("--max-duration", type=int, default=DEFAULT_MAX_DURATION)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=f"Alpha Squeezer {VERSION}")
    args = parser.parse_args()

    print(f"Alpha Squeezer {VERSION}")
    print(f"   Input: {args.url}")
    print(f"   Mode:  {args.mode}\n")

    model = init_model()

    try:
        canonical_url, video_id = canonicalize_url(args.url)
    except ValueError as e:
        sys.exit(f"[ERROR] {e}")

    if args.verbose:
        print(f"   Canonical: {canonical_url}")
    print(f"   Video ID: {video_id}")

    cached = None if args.no_cache else cache_get(video_id, "transcript")

    if cached:
        print("   [CACHE] Transcript from cache")
        transcript_data = cached["data"]
        method = cached["method"]
        meta = cached["meta"]
    else:
        print("Fetching metadata...")
        meta = get_video_metadata(canonical_url)
        print(f"   Title   : {meta['title']}")
        print(f"   Channel : {meta['channel']}")
        print(f"   Duration: {meta['duration_seconds'] // 60} min\n")

        try:
            check_duration(meta, args.max_duration)
        except ValueError as e:
            sys.exit(f"[ERROR] {e}")

        print("Extracting transcript...")
        transcript_data, method = get_transcript(canonical_url, video_id, model)
        cache_set(video_id, {"data": transcript_data, "method": method, "meta": meta}, "transcript")

    transcript_text, has_timecodes = format_transcript_for_llm(transcript_data, method)
    raw_for_validation = (
        " ".join(e["text"] for e in transcript_data) if method == "captions"
        else transcript_data
    )

    token_est = estimate_tokens(transcript_text)
    print(f"   Source: {method} | {len(transcript_text):,} chars | ~{token_est:,} tokens")
    print(f"   Timecodes: {'yes' if has_timecodes else 'no'}\n")

    print("Generating alpha...")
    saved = generate_outputs(
        transcript_text, has_timecodes, raw_for_validation,
        transcript_data, meta, canonical_url, model, args.mode, args.no_cache,
    )

    print(f"\n{'=' * 50}")
    print(f"Done | ~{token_est:,} tokens")
    for p in saved:
        print(f"   {p}")

    if saved:
        with open(saved[0]) as f:
            preview = f.read()[:600]
        print(f"\n--- Preview ---\n\n{preview}")
        if len(preview) >= 600:
            print("...\n")
    else:
        print("\n  [WARN] No output files were saved.")


if __name__ == "__main__":
    main()
