"""Build a ready-to-post pack (title, description, hashtags, tags, first comment, links, checklist)
for the finished video and send it to the owner's Gmail through the ActivePieces 'Part 3' webhook.

Needs the GitHub secrets AP_WEBHOOK_URL and AP_WEBHOOK_TOKEN. Without them this step does nothing.
It never makes the render fail: the workflow runs it with continue-on-error.
"""
import html
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

webhook = os.environ.get("AP_WEBHOOK_URL", "").strip()
webhook_token = os.environ.get("AP_WEBHOOK_TOKEN", "").strip()
if not webhook or not webhook_token:
    print("AP_WEBHOOK_URL / AP_WEBHOOK_TOKEN are not set: the ready-to-post email is skipped.")
    sys.exit(0)

manifest = json.loads(Path("manifest_final.json").read_text())
log_text = Path("render.log").read_text(errors="ignore") if Path("render.log").exists() else ""
status = None
for line in reversed(log_text.splitlines()):
    if '"drive_file_id"' in line and line.strip().startswith("{"):
        try:
            status = json.loads(line)
            break
        except ValueError:
            continue
if not status or not status.get("drive_file_id"):
    raise RuntimeError("Could not find the finished video in the render log.")

episode_id = manifest["episode_id"]
category = str(manifest.get("category", "general")).lower()
assets = manifest["files"]
video_id = status["drive_file_id"]
folder_id = manifest.get("output_folder_id") or ""

# ---- story details -------------------------------------------------------------------------
token = requests.post(
    "https://oauth2.googleapis.com/token",
    data={"client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
          "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"], "grant_type": "refresh_token"},
    timeout=60,
).json()["access_token"]
story = {}
if assets.get("story.json"):
    response = requests.get(
        f"https://www.googleapis.com/drive/v3/files/{assets['story.json']}?alt=media&supportsAllDrives=true",
        headers={"Authorization": "Bearer " + token}, timeout=120)
    if response.ok:
        story = json.loads(response.content.decode("utf-8"))

# ---- channel and wording by story type -----------------------------------------------------
CHANNELS = {
    "animal_story": "Animal Stories channel",
    "emotional_story": "Emotional Stories channel",
    "crime_story": "Crime Mystery channel",
    "ai_news": "AI News channel",
}
HASHTAGS = {
    "animal_story": ["#Shorts", "#AnimalStory", "#CuteAnimals", "#Storytime", "#AIStory"],
    "emotional_story": ["#Shorts", "#EmotionalStory", "#Heartwarming", "#Storytime", "#AIStory"],
    "crime_story": ["#Shorts", "#MysteryStory", "#Thriller", "#DarkStory", "#AIStory"],
    "ai_news": ["#Shorts", "#AINews", "#ArtificialIntelligence", "#AI", "#TechNews"],
}
BASE_TAGS = {
    "animal_story": ["animal story", "animal stories for kids", "cute animals", "bedtime story", "short story", "ai story"],
    "emotional_story": ["emotional story", "heartwarming story", "short story", "story time", "ai story", "moral story"],
    "crime_story": ["mystery story", "crime story", "thriller", "short mystery", "detective story", "ai story"],
    "ai_news": ["ai news", "artificial intelligence", "ai agents", "tech news", "ai explained", "latest ai"],
}
FIRST_COMMENT = {
    "animal_story": "Would you have been as brave as our little hero? Tell us below! \U0001F447",
    "emotional_story": "Has a promise ever changed your life? Share your story below \U0001F447",
    "crime_story": "Who do you think is really guilty? Drop your theory below \U0001F447",
    "ai_news": "What should AI do next? And which AI story should we cover next? Tell us below \U0001F447",
}
EMOJI = {"animal_story": "\U0001F43E", "emotional_story": "\U0001F494", "crime_story": "\U0001F50D", "ai_news": "\U0001F916"}

channel = manifest.get("channel_name") or CHANNELS.get(category, "your channel")
title = str(story.get("title") or episode_id).strip()
full_title = f"{EMOJI.get(category, '')} {title}".strip()[:95]
summary = str(story.get("description") or "").strip()
summary = re.sub(r"\s*Source:.*$", "", summary, flags=re.S).strip()   # the source is added on its own line below
hashtags = HASHTAGS.get(category, ["#Shorts", "#AIStory"])
source_url = story.get("source_url") or ""
source_title = story.get("source_title") or ""

description_lines = [summary] if summary else []
description_lines.append("A new short story every week. Subscribe so you do not miss the next one!")
if category == "ai_news" and source_url:
    description_lines.append(f"Source: {source_title} {source_url}".strip())
description_lines.append("This video was made with AI tools (pictures and voice).")
description_lines.append(" ".join(hashtags[:5]))
description = "\n\n".join(description_lines)

title_words = [w.lower() for w in re.findall(r"[A-Za-z']{4,}", title)]
tags = list(dict.fromkeys(BASE_TAGS.get(category, []) + title_words))[:15]
tags_line = ", ".join(tags)[:480]

checklist = [
    "Upload the video to the correct channel (see the channel name above).",
    "Paste the title, description and tags from this email.",
    "Turn ON the 'altered or synthetic content' disclosure (pictures and voice are made by AI).",
    "Choose the audience answer honestly: animal stories may be 'made for kids', the others are not.",
    "Pin the first comment after publishing.",
]
if category == "ai_news":
    checklist.append("AI NEWS: open the source link and double-check every fact before posting.")
if category in ("animal_story", "emotional_story"):
    checklist.append("The ElevenLabs free plan does not allow commercial use: upgrade before turning on monetization.")


def block(text):
    return "<pre style=\"white-space:pre-wrap;background:#f4f4f6;border:1px solid #ddd;padding:10px;border-radius:6px;font-family:Arial,sans-serif;font-size:14px\">" + html.escape(text) + "</pre>"


video_link = f"https://drive.google.com/file/d/{video_id}/view"
download_link = f"https://drive.google.com/uc?export=download&id={video_id}"
folder_link = f"https://drive.google.com/drive/folders/{folder_id}" if folder_id else ""
cover_id = next((assets[k] for k in (f"{episode_id}_1.jpg", f"{episode_id}_1.png", f"{episode_id}_1.jpeg") if k in assets), "")
cover_link = f"https://drive.google.com/file/d/{cover_id}/view" if cover_id else ""

body = f"""<div style="font-family:Arial,sans-serif;max-width:720px">
<h2>\U0001F3AC Ready to post</h2>
<p><b>Channel:</b> {html.escape(channel)}<br><b>Story type:</b> {html.escape(category)}<br><b>Episode:</b> {html.escape(episode_id)}</p>
<p>\u25B6\uFE0F <a href="{video_link}">Open the video</a> &nbsp;|&nbsp; \u2B07\uFE0F <a href="{download_link}">Download</a>
{(' &nbsp;|&nbsp; \U0001F4C1 <a href="' + folder_link + '">Episode folder</a>') if folder_link else ''}
{(' &nbsp;|&nbsp; \U0001F5BC <a href="' + cover_link + '">Cover picture (scene 1)</a>') if cover_link else ''}</p>
<h3>Title</h3>{block(full_title)}
<h3>Description</h3>{block(description)}
<h3>Hashtags</h3>{block(' '.join(hashtags))}
<h3>Tags (YouTube tag box)</h3>{block(tags_line)}
<h3>First comment (pin it)</h3>{block(FIRST_COMMENT.get(category, ''))}
<h3>Before you publish</h3><ul>{''.join('<li>' + html.escape(item) + '</li>' for item in checklist)}</ul>
<p style="color:#888;font-size:12px">Sent automatically by your story studio.</p>
</div>"""

payload = {"subject": f"\U0001F3AC Ready to post: {channel}: {title[:60]}", "html": body}
last_error = ""
for attempt in range(3):
    try:
        response = requests.post(webhook, json=payload, headers={"x-pack-token": webhook_token}, timeout=60)
        if response.ok:
            print("Ready-to-post email requested.")
            sys.exit(0)
        last_error = f"HTTP {response.status_code}: {response.text[:200]}"
    except Exception as error:
        last_error = str(error)
    time.sleep(5)
raise RuntimeError("Could not reach the email flow: " + last_error)
