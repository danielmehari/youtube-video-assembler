# YouTube Video Assembler

Cloud-based portrait video assembly using GitHub Actions, FFmpeg, and Google Drive.

## Expected Google Drive files

Each episode supports 1–24 numbered images (`EPISODE_ID_1.png` through `EPISODE_ID_N.png`; 15 scenes by default), plus either a single narration/SRT pair or per-scene voice tracks.

Example: `YT-1_1.png` ... `YT-1_15.png`, `YT-1_narration.wav`, and `YT-1_subtitles.srt`.

The workflow renders a 60-second, 1080x1920, 30 fps MP4, burns in SRT subtitles, and uploads the result to the same Drive folder as `EPISODE_ID_final.mp4`.

For reference-guided character generation and speech-synchronized captions, see [Character continuity and subtitle timing](docs/CHARACTER_CONTINUITY.md).

## One-time setup

1. Create a Google Cloud service account and enable the Google Drive API.
2. Create a JSON key for that service account.
3. Share the target Google Drive folder with the service account email as an Editor.
4. Open GitHub **Settings → Secrets and variables → Actions**.
5. Add a repository secret named `GDRIVE_SERVICE_ACCOUNT_JSON` containing the full JSON key.
6. Open **Actions → Assemble YouTube Short → Run workflow** and enter the episode ID (for example, `YT-1`).

Never commit service-account keys or paste them into source files.

## Notes

- GitHub-hosted runners have usage limits; this is not unlimited free compute.
- The workflow is manual-only and does not publish to YouTube.
- Images are fitted without cropping; unused space is padded.
- Render duration is fixed at 60 seconds (15 scenes × 4 seconds).
