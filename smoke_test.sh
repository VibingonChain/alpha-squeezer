#!/bin/bash
set -e
echo "Alpha Squeezer Smoke Tests"
echo ""

echo "1. URLs..."
python3 -c "
from alpha_squeezer import canonicalize_url
tests = [
    ('https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10', 'dQw4w9WgXcQ'),
    ('dQw4w9WgXcQ', 'dQw4w9WgXcQ'),
    ('https://youtu.be/dQw4w9WgXcQ?t=5', 'dQw4w9WgXcQ'),
    ('https://www.youtube.com/shorts/dQw4w9WgXcQ', 'dQw4w9WgXcQ'),
    ('https://www.youtube.com/embed/dQw4w9WgXcQ', 'dQw4w9WgXcQ'),
]
for url, expected in tests:
    _, vid = canonicalize_url(url)
    assert vid == expected, f'{url} -> {vid} (expected {expected})'
try:
    canonicalize_url('https://vimeo.com/123')
    assert False
except ValueError: pass
print('  URLs OK')
"

echo "2. Audio selection..."
python3 -c "
import tempfile, os
from alpha_squeezer import _select_audio_file
d = tempfile.mkdtemp()
with open(os.path.join(d,'v.webm'),'wb') as f: f.write(b'x'*1000)
with open(os.path.join(d,'v.mp3'),'wb') as f: f.write(b'x'*500)
with open(os.path.join(d,'v.part'),'wb') as f: f.write(b'x'*2000)
assert _select_audio_file(d).endswith('.mp3')
os.remove(os.path.join(d,'v.mp3'))
assert _select_audio_file(d).endswith('.webm')
print('  Audio OK')
"

echo "3. MIME..."
python3 -c "
from alpha_squeezer import detect_mime_type
assert detect_mime_type('a.mp3')=='audio/mpeg'
assert detect_mime_type('a.webm')=='audio/webm'
assert detect_mime_type('a.xyz')=='audio/mpeg'
print('  MIME OK')
"

echo "4. Quotes..."
python3 -c "
from alpha_squeezer import validate_quotes
t = 'The market is shifting towards layer two solutions'
good = '## \U0001f4ac Quotables\n- [01:23] \"The market is shifting towards layer two\"\n'
assert '(paraphrased)' not in validate_quotes(good, t)
bad = '## \U0001f4ac Quotables\n- [01:23] \"Bitcoin hits million Tuesday\"\n'
assert '(paraphrased)' in validate_quotes(bad, t)
unq = '## \U0001f4ac Quotables\n- The market is shifting towards layer two\n'
assert '(paraphrased)' not in validate_quotes(unq, t)
print('  Quotes OK')
"

echo "5. Timestamps..."
python3 -c "
from alpha_squeezer import verify_timestamps
t = '[00:15] Hello\n[01:30] Claim\n[05:00] Point'
assert '[01:30]' in verify_timestamps('- [01:30] claim', t)
assert '[99:99]' not in verify_timestamps('- [99:99] fake', t)
print('  Timestamps OK')
"

echo "6. Slugify..."
python3 -c "
from alpha_squeezer import slugify
assert '\U0001f680' not in slugify('Test \U0001f680 Title')
assert len(slugify('A'*100)) <= 50
print('  Slugify OK')
"

echo ""
echo "All smoke tests passed!"
