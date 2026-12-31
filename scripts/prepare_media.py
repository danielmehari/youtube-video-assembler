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
if not media_token:
    raise RuntimeError("FLUX_TOKEN is missing. Add it in GitHub: Settings > Secrets and variables > Actions.")

episode_id = manifest["episode_id"]
category = str(manifest.get("category", "")).lower()
assets = dict(manifest["files"])
folder_id = manifest.get("output_folder_id") or os.environ["OUTPUT_DRIVE_FOLDER_ID"]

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
scenes = story.get("scenes", [])[:15]
if len(scenes) < 15:
    raise RuntimeError(f"Expected 15 scenes in story.json; found {len(scenes)}.")

if images_source == "flux":
    for number, scene in enumerate(scenes, start=1):
        prompt = clean_picture_prompt(scene["image_prompt"])[:2040]
        data = ask_worker("/generate", {"prompt": prompt, "width": 720, "height": 1280})
        extension = "jpg" if data.get("mime_type") == "image/jpeg" else "png"
        picture = base64.b64decode(data["image_base64"])
        name = f"{episode_id}_{number}.{extension}"
        assets[name] = upload_to_drive(name, data.get("mime_type", "image/png"), picture)
        print(f"Scene {number}: picture made ({len(picture) // 1024} KB).")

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
