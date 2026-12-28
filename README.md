# Interview Transcriber

A skill for Claude that turns a folder of recorded interviews into checked transcripts and conclusions with timestamped quotes. Transcription runs on your own Mac.

## Why not just run Whisper?

I built this after recording a set of interviews whose audio was very quiet, with one empty stereo channel. Speech models can skip or invent text on audio like that. The script:

- **finds empty channels** and leaves them out of the mix
- **boosts quiet speech** and evens out loud and quiet speakers
- **votes on the language** over several parts of the recording
- **flags suspicious text**: repeated sentences, long gaps, typical invented phrases
- **skips finished files**, so you can add recordings over time

The skill then has Claude review the flagged parts and write conclusions in which every claim points to a file and timestamp.

## Requirements

- Mac with Apple Silicon
- [uv](https://docs.astral.sh/uv/) and ffmpeg: `brew install uv ffmpeg`
- About 3 GB of disk space for the speech model, downloaded on first run

## Install for Claude Code

```bash
git clone https://github.com/ExLyD1/interview-transcriber ~/.claude/skills/interview-transcriber
```

Then ask: *"Transcribe the interviews in ~/Desktop/interviews and write conclusions."*

## Use without Claude

```bash
uv run scripts/transcribe.py ~/Desktop/interviews
```

| Option | Meaning |
|---|---|
| `--only TEXT` | Only files whose name contains this text |
| `--language uk` | Force a language instead of detecting it |
| `--model REPO` | Another MLX Whisper model, e.g. `mlx-community/whisper-large-v3-turbo` |
| `--force` | Redo finished files (overwrites manual edits) |

Transcripts are saved in `transcripts/` inside your folder. Your recordings are never changed.

## Privacy

Audio and video stay on your computer. If you ask Claude for conclusions, it reads the transcript text. Get people's consent before recording them.

## Limits

- No speaker labels
- Accuracy depends on the audio, so check important quotes against the recording

## Credits

Uses [mlx-whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper) and OpenAI's Whisper model. Built with AI coding tools.

## License

MIT
