"""Create the pictures and/or the voice-over with the free Cloudflare worker, when the manifest asks for it.

manifest["images_source"] = "flux"        -> every scene picture is drawn by FLUX (Cloudflare)
manifest["voice_source"]  = "cloudflare"  -> every scene narration is spoken by Cloudflare Aura
Anything else: nothing to do. The result is written to manifest_final.json, which the next step
(assemble_video.py) uses. New files are also saved into the episode's Drive folder.
"""
import base64
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import requests

manifest = json.loads(os.environ["ASSETS_MANIFEST"])
out_path = Path("manifest_final.json")
images_source = manifest.get("images_source", "drive")
voice_source = manifest.get("voice_source", "drive")
if images_source != "flux" and voice_source != "cloudflare":
    out_path.write_text(json.dumps(manifest))
    print("Nothing to prepare: pictures and voice come from Google Drive.")
    sys.exit(0)

media_url = os.environ.get("MEDIA_WORKER_URL", "https://yt-story-flux-images.pipmiloimages.workers.dev").rstrip("/")
media_token = os.environ.get("FLUX_TOKEN", "").strip()
worker_bearer_token = os.environ.get("WORKER_BEARER_TOKEN", "").strip()
if not media_token:
    media_token = worker_bearer_token
if not media_token:
    raise RuntimeError("FLUX_TOKEN or WORKER_BEARER_TOKEN is missing. Add the required Cloudflare worker token in GitHub Actions secrets.")

episode_id = manifest["episode_id"]
category = str(manifest.get("category", "")).lower()
assets = dict(manifest["files"])
folder_id = manifest.get("output_folder_id") or os.environ["OUTPUT_DRIVE_FOLDER_ID"]
scene_count = int(manifest.get("scene_count", 15))
if scene_count < 1 or scene_count > 24:
    raise RuntimeError(f"scene_count must be between 1 and 24; got {scene_count}")

token_response = requests.post(
    "https://oauth2.googleapis.com/token",
    data={"client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
          "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"], "grant_type": "refresh_token"},
    timeout=60,
)
if not token_response.ok:
    raise RuntimeError(f"Google OAuth token refresh failed: HTTP {token_response.status_code}: {token_response.text}")
google_headers = {"Authorization": "Bearer " + token_response.json()["access_token"]}


def download_story():
    file_id = assets.get("story.json")
    if not file_id:
        raise RuntimeError("story.json is missing from the manifest.")
    response = requests.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true",
        headers=google_headers, timeout=120)
    response.raise_for_status()
    return json.loads(response.content.decode("utf-8"))


def upload_to_drive(name, mime_type, data):
    boundary = "media_" + uuid.uuid4().hex
    meta = json.dumps({"name": name, "mimeType": mime_type, "parents": [folder_id]}).encode("utf-8")
    body = (
        b"--" + boundary.encode() + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n" + meta
        + b"\r\n--" + boundary.encode() + b"\r\nContent-Type: " + mime_type.encode() + b"\r\n\r\n" + data
        + b"\r\n--" + boundary.encode() + b"--"
    )
    response = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&supportsAllDrives=true&fields=id",
        data=body,
        headers={**google_headers, "Content-Type": f"multipart/related; boundary={boundary}"},
        timeout=300)
    if not response.ok:
        raise RuntimeError(f"Drive upload of {name} failed: HTTP {response.status_code}: {response.text[:300]}")
    return response.json()["id"]


def ask_worker(path, payload, attempts=4):
    last_error = ""
    for attempt in range(attempts):
        try:
            response = requests.post(media_url + path, json=payload,
                                     headers={"Authorization": "Bearer " + media_token}, timeout=240)
            if response.ok:
                return response.json()
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
        except Exception as error:
            last_error = str(error)
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Cloudflare worker {path} failed after {attempts} tries: {last_error}")


def clean_picture_prompt(prompt):
    """FLUX draws any quoted words or 'text' it is told about, and it misspells them.
    Remove those and tell it explicitly that the picture has no writing."""
    text = str(prompt)
    # words in double quotes, or in single quotes that are not apostrophes
    text = re.sub(r'["\u201c][^"\u201d]{2,80}["\u201d]', "glowing abstract symbols", text)
    text = re.sub(r"(?<![A-Za-z])['\u2018][^'\u2019]{2,80}['\u2019](?![A-Za-z])", "glowing abstract symbols", text)
    # phrases that ask for writing on screens
    text = re.sub(r"\b(?:with )?the text\b", "with", text, flags=re.I)
    text = re.sub(r"\b(?:bright |stark )?white text\b|\bchat log\b|\bscrolls? rapidly\b|\bscrolling\b|\btyping\b|\btyped\b",
                  "glowing icons", text, flags=re.I)
    text = text.strip()[:1900]
    return text + " All screens show only icons, charts and glowing shapes. No text, no letters, no numbers and no words anywhere in the picture."


story = download_story()
scenes = story.get("scenes", [])[:scene_count]
if len(scenes) < scene_count:
    raise RuntimeError(f"Expected {scene_count} scenes in story.json; found {len(scenes)}.")

# Reuse the same character-reference technique already used by the dedicated
# Oliver scene-generation workflow. References are downloaded from Drive and
# sent to the reference-capable Pip & Milo FLUX worker for every scene.
reference_ids = (
    manifest.get("character_reference_file_ids")
    or manifest.get("reference_image_file_ids")
    or story.get("character_reference_file_ids")
    or []
)
if isinstance(reference_ids, str):
    reference_ids = [reference_ids]
if not reference_ids:
    reference_ids = [
        value for key, value in assets.items()
        if str(key).lower().startswith(("character_reference", "reference_image"))
    ]
reference_ids = [
    item.get("file_id") or item.get("id") if isinstance(item, dict) else item
    for item in reference_ids
]
reference_ids = [str(item).strip() for item in reference_ids if str(item).strip()]
if len(reference_ids) > 3:
    raise RuntimeError("Use no more than 3 character-reference images per episode.")

def download_reference_data_url(file_id):
    metadata_response = requests.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}?fields=mimeType,size&supportsAllDrives=true",
        headers=google_headers, timeout=60)
    metadata_response.raise_for_status()
    metadata = metadata_response.json()
    mime_type = str(metadata.get("mimeType") or "image/jpeg")
    if not mime_type.startswith("image/"):
        raise RuntimeError(f"Character reference {file_id} is not an image ({mime_type}).")
    declared_size = int(metadata.get("size") or 0)
    if declared_size > 5 * 1024 * 1024:
        raise RuntimeError(f"Character reference {file_id} exceeds the 5 MB limit.")
    image_response = requests.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&supportsAllDrives=true",
        headers=google_headers, timeout=120)
    image_response.raise_for_status()
    image_bytes = image_response.content
    if not image_bytes or len(image_bytes) > 5 * 1024 * 1024:
        raise RuntimeError(f"Character reference {file_id} is empty or exceeds 5 MB.")
    return f"data:{mime_type};base64," + base64.b64encode(image_bytes).decode("ascii")

reference_data_urls = [download_reference_data_url(file_id) for file_id in reference_ids]
character_profile = str(
    manifest.get("character_profile") or story.get("character_profile") or ""
).strip().lower().replace("-", "_").replace(" ", "_")
story_identity = (episode_id + " " + str(story.get("title") or "")).lower()
if not character_profile and "pip" in story_identity and "milo" in story_identity:
    character_profile = "pip_milo"

pip_milo_bible = (
    "PIP (PIP-01): tiny emperor penguin chick; fluffy light silver-grey down; "
    "white oval cheek patches; oversized amber eyes; small orange beak; visibly "
    "shorter and smaller than Milo; timid expressive face; NO white head tuft. "
    "MILO (MILO-01): young emperor penguin chick; slightly taller than Pip; "
    "darker charcoal-grey down; bright blue eyes; distinctive small white feather "
    "tuft on top of head; playful confident expression. "
    "MAMA WREN (MAMA-01): adult emperor penguin; tall graceful body; black-and-white "
    "plumage; orange neck patch; gentle green eyes. Never swap these identities."
)
character_bible = manifest.get("character_bible") or story.get("character_bible") or ""
if isinstance(character_bible, dict):
    character_bible = "\n".join(f"{key}: {value}" for key, value in character_bible.items())
character_bible = str(character_bible).strip()
if character_profile == "pip_milo" and not character_bible:
    character_bible = pip_milo_bible

if images_source == "flux" and character_profile == "pip_milo" and not reference_data_urls:
    raise RuntimeError(
        "Pip & Milo image generation requires a character reference image. "
        "Upload a character sheet to Google Drive and add its file ID to "
        "character_reference_file_ids in the assets manifest."
    )

if reference_data_urls and images_source == "flux":
    if not worker_bearer_token:
        raise RuntimeError(
            "WORKER_BEARER_TOKEN is required when character references are enabled. "
            "Add the existing CLOUDFLARE_TOKEN secret to the assemble workflow."
        )
    media_url = (
        manifest.get("reference_media_worker_url")
        or os.environ.get("REFERENCE_MEDIA_WORKER_URL")
        or "https://pip-milo-flux-mcp.pipmiloimages.workers.dev"
    ).rstrip("/")
    media_token = worker_bearer_token

visual_style = str(manifest.get("visual_style") or story.get("visual_style") or "").strip()

def prompt_text(value):
    if isinstance(value, dict):
        return "; ".join(f"{key}: {val}" for key, val in value.items())
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value)
    return str(value or "").strip()

if images_source == "flux":
    for number, scene in enumerate(scenes, start=1):
        base_prompt = clean_picture_prompt(scene.get("image_prompt", ""))
        if not base_prompt:
            raise RuntimeError(f"Scene {number} has no image_prompt in story.json.")
        prompt_parts = [base_prompt]
        if visual_style:
            prompt_parts.append("FIXED VISUAL STYLE: " + visual_style)
        if character_bible:
            prompt_parts.append("FIXED CHARACTER BIBLE (never redesign or swap identities): " + character_bible)
        if reference_data_urls:
            prompt_parts.append(
                "REFERENCE LOCK: Use the supplied character reference image(s) as the authoritative "
                "design for every recurring character. Match species, silhouette, colors, face, eye "
                "color, clothing/accessories, and relative size exactly. Do not invent alternate versions."
            )
        present = scene.get("characters_present") or []
        if isinstance(present, str):
            present = [present]
        present_text = " ".join(str(item) for item in present).lower()
        scene_text = (base_prompt + " " + present_text).lower()
        positions = scene.get("character_positions") or scene.get("screen_positions") or {}
        if not positions and character_profile == "pip_milo" and "pip" in scene_text and "milo" in scene_text:
            positions = {"Pip": "screen-left", "Milo": "screen-right"}
        position_text = prompt_text(positions)
        if position_text:
            prompt_parts.append(
                "SCREEN-POSITION LOCK: " + position_text +
                ". Preserve this left/right arrangement and spatial direction across adjacent scenes. "
                "Do not mirror or horizontally flip the image. Only change positions when the scene "
                "explicitly describes a visible movement that requires it."
            )
        continuity_notes = prompt_text(
            scene.get("continuity_notes") or scene.get("continuity") or scene.get("previous_scene_continuity")
        )
        if continuity_notes:
            prompt_parts.append("SCENE-TO-SCENE CONTINUITY: " + continuity_notes)
        prompt_parts.append(
            "Keep all recurring characters visually identical to the reference. "
            "Preserve screen direction; no accidental left/right swaps; no mirrored composition; "
            "vertical 9:16 children's 2D storybook illustration; no text or watermark."
        )
        prompt = "\n\n".join(prompt_parts)[:3800]
        print(f"Starting Scene {number}/{scene_count} with {len(reference_data_urls)} character reference(s).", flush=True)
        payload = {"prompt": prompt, "width": 576 if reference_data_urls else 720,
                   "height": 1024 if reference_data_urls else 1280}
        if reference_data_urls:
            payload["reference_images"] = reference_data_urls
        data = ask_worker("/generate", payload)

        image_data_url = data.get("image_data_url")
        if isinstance(image_data_url, str) and image_data_url.startswith("data:image/") and "," in image_data_url:
            header, encoded = image_data_url.split(",", 1)
            image_mime = header[5:].split(";", 1)[0]
            picture = base64.b64decode(encoded, validate=True)
            mime_type = image_mime
        elif isinstance(data.get("image_base64"), str):
            picture = base64.b64decode(data["image_base64"], validate=True)
            mime_type = str(data.get("mime_type") or "image/png")
        else:
            raise RuntimeError(f"Scene {number}: worker returned no valid image data.")
        if not picture:
            raise RuntimeError(f"Scene {number}: worker returned an empty image.")
        extension = "jpg" if mime_type == "image/jpeg" else "png"
        name = f"{episode_id}_{number}.{extension}"
        assets[name] = upload_to_drive(name, mime_type, picture)
        print(
            f"Scene {number}: picture made ({len(picture) // 1024} KB); "
            f"reference_images_used={data.get('reference_images_used')}",
            flush=True,
        )

if voice_source == "cloudflare":
    speaker = str(manifest.get("voice_speaker") or ("asteria" if "news" in category else "orion"))
    for number, scene in enumerate(scenes, start=1):
        data = ask_worker("/tts", {"text": str(scene["narration_line"]).strip(), "speaker": speaker})
        voice = base64.b64decode(data["audio_base64"])
        name = f"{episode_id}_scene_{number}.mp3"
        assets[f"scene_{number}.mp3"] = upload_to_drive(name, "audio/mpeg", voice)
        assets.pop(f"scene_{number}.wav", None)
        print(f"Scene {number}: voice made ({len(voice) // 1024} KB, speaker {speaker}).")

manifest["files"] = assets
out_path.write_text(json.dumps(manifest))
print("Media prepared; manifest_final.json written.")
