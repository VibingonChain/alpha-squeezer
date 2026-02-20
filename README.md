# Alpha Squeezer

YouTube → Bullet-Point Alpha. Extract actionable insights from crypto YouTube videos in seconds.

Alpha Squeezer downloads a YouTube video's transcript (captions or audio fallback), sends it through Google Gemini, and outputs structured markdown + HTML summaries — complete with timestamped key claims, data points, actionables, and quotables.

## Features

- **Captions-first, audio fallback** — uses YouTube captions when available, otherwise downloads and transcribes audio via Gemini
- **Chunked processing** — handles videos up to 3 hours by splitting transcripts into overlapping chunks
- **Two output modes** — detailed Notes or a ready-to-post Twitter/X Thread (or both)
- **Timestamp verification** — strips hallucinated timestamps and tags unverifiable quotes as `(paraphrased)`
- **Evidence map** — maps cited timestamps back to transcript snippets
- **Local caching** — skips redundant API calls on re-runs
- **Dual output** — every summary is saved as both Markdown and styled HTML

## Setup

```bash
# Clone the repo
git clone https://github.com/VibingonChain/alpha-squeezer.git
cd alpha-squeezer

# Install dependencies
pip install -r requirements.txt

# Configure API key
cp env.example .env
# Edit .env and add your Gemini API key
```

## Usage

```bash
# Generate notes (default)
python alpha_squeezer.py "https://www.youtube.com/watch?v=VIDEO_ID"

# Generate a Twitter/X thread
python alpha_squeezer.py "https://www.youtube.com/watch?v=VIDEO_ID" -m thread

# Generate both notes and thread
python alpha_squeezer.py "https://www.youtube.com/watch?v=VIDEO_ID" -m both

# Skip cache for fresh results
python alpha_squeezer.py "https://www.youtube.com/watch?v=VIDEO_ID" --no-cache

# Override max duration (default: 180 min)
python alpha_squeezer.py "https://www.youtube.com/watch?v=VIDEO_ID" --max-duration 240
```

Outputs are saved to the `output/` directory as `.md` and `.html` files.

## Requirements

- Python 3.10+
- FFmpeg (for audio download fallback)
- [Gemini API key](https://ai.google.dev/)

## License

MIT
