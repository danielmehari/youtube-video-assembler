# Character continuity and speech-synchronized captions

The main assembler can now handle up to 24 scenes (15 remains the default). For recurring characters, use reference-guided image generation instead of asking the image model to recreate characters from text alone.

## Pip & Milo setup

Upload a clean character sheet to the same Google Drive account/folder accessible to the workflow. Ideally, the sheet shows Pip and Milo clearly as separate full-body characters, with their defining colors, eyes, size difference, and Milo's white head tuft visible. Keep the file under 5 MB.

Add these fields to the JSON manifest passed to **Assemble YouTube Short**:

```json
{
  "episode_id": "Pips_Big_Leap",
  "scene_count": 18,
  "category": "animal_story",
  "images_source": "flux",
  "voice_source": "cloudflare",
  "character_profile": "pip_milo",
  "character_reference_file_ids": ["GOOGLE_DRIVE_CHARACTER_SHEET_FILE_ID"],
  "visual_style": "Canva-inspired 2D children's storybook cartoon, soft watercolor texture, clean outlines, warm cinematic lighting, vertical 9:16",
  "files": {
    "story.json": "GOOGLE_DRIVE_STORY_JSON_FILE_ID"
  }
}
```

The repository's existing `CLOUDFLARE_TOKEN` Actions secret is passed to the reference-capable `pip-milo-flux-mcp` worker. The reference file ID must be readable by the same Google account used by the workflow. Do not put an image's base64 data in the manifest.

## Story JSON scene fields

Keep `narration_line` and `image_prompt` for every scene. Add the optional continuity fields shown below:

```json
{
  "title": "Pip's Big Leap",
  "character_profile": "pip_milo",
  "scenes": [
    {
      "narration_line": "Pip watched the waves from the snowy shore.",
      "image_prompt": "Pip stands at the edge of the Antarctic shore, looking nervously at the ocean.",
      "characters_present": ["Pip"],
      "character_positions": {
        "Pip": "screen-left"
      },
      "continuity_notes": "Keep Pip's light silver-grey down, amber eyes, white cheek patches, and small orange beak identical to the reference sheet."
    },
    {
      "narration_line": "Milo called to Pip from the drifting ice.",
      "image_prompt": "Pip stands on the shore at left while Milo is visible on a small drifting ice floe at right.",
      "characters_present": ["Pip", "Milo"],
      "character_positions": {
        "Pip": "screen-left",
        "Milo": "screen-right"
      },
      "continuity_notes": "Continue the screen direction from the previous scene. Do not mirror the image."
    }
  ]
}
```

For a two-character shot where no explicit positions are supplied, the Pip & Milo profile defaults to Pip on screen-left and Milo on screen-right. A scene's explicit `character_positions` overrides that default. Do not ask the image model to reverse the positions unless the story explicitly shows the characters moving across the frame.

The Pip & Milo character profile locks these defining traits:
- Pip: tiny light silver-grey penguin chick, white oval cheek patches, amber eyes, small orange beak, shorter than Milo, no white head tuft.
- Milo: slightly taller charcoal-grey penguin chick, bright blue eyes, small white head tuft.
- Mama Wren: adult black-and-white penguin, orange neck patch, gentle green eyes.

If `images_source` is `flux` and the Pip & Milo profile is selected, the workflow now stops with a clear error if no character reference image is provided. That avoids silently generating another set of inconsistent characters.

## Subtitle timing and exports

The renderer now creates word timestamps from the exact narration audio used in the final MP4. It does not stretch the source SRT to the audio length and does not spread words evenly across subtitle cue durations. If word-level recognition fails, the render stops instead of producing a video with guessed subtitle times.

The active spoken word is highlighted red and receives a brief pop/scale effect. The render uploads these companion files alongside the MP4:
- `EPISODE_ID_subtitles.srt`
- `EPISODE_ID_subtitles.ass`
- `EPISODE_ID_word_timestamps.json`
- `EPISODE_ID_alignment_report.json`

The JSON report compares the audio-derived transcript with the source subtitle/story text. Review a low match ratio: it can mean the narration differs from the script or the speech recognizer needs another pass. Word timestamps are audio-derived estimates, not a human-reviewed transcript.
