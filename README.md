# Automated OpenAI to WordPress REST API Publishing Pipeline

A production-tested **Python** automation framework for publishing structured AI-generated articles, WebP-optimized media, localized SEO metadata, and schema cards directly to WordPress via the **WordPress REST API (`/wp-json/wp/v2`)** and **Google Sheets API**.

## ✨ Architecture & Engineering Highlights

1. **Resilient WordPress REST API Client (`integrations/wordpress.py`)**
   - **Exponential Backoff Retries:** Configured with `urllib3.util.retry.Retry` (`429, 500, 502, 503, 504`) and Wordfence-compatible headers for zero-drop publishing.
   - **Idempotent Duplicate-Post Guard (`_find_existing_post_by_title`):** Prevents duplicate live posts if a `502/504` gateway timeout occurs after WordPress has already committed the post.
   - **Automatic Pillow WebP Conversion & MD5 Media Deduplication (`process_and_upload_image`):** Converts images in-memory to `WEBP (quality=80)`, computes a 6-char MD5 `url_hash`, queries the WP Media Library before uploading to prevent duplicate attachments, and extracts `width × height` dimensions to eliminate Cumulative Layout Shift (CLS).
   - **Unicode `NFC` Category & Tag Resolution (`_ensure_category_exists`):** Automatically resolves or creates WordPress categories and tags with full support for international characters and German umlaut (`ü/ä/ö/ß`) slug transliteration.
   - **Multi-Author Round-Robin Load Distribution:** Distributes posts across multiple WordPress author Application Passwords.

2. **Two-Way Google Sheets State Machine (`core/google_sheets.py`)**
   - Tracks row-level lifecycle states (`Pending` → `Processing` → `Publishing` → `Published`) with live write-backs of published WordPress URLs and timestamps.

## 📁 Repository Structure

```text
├── core/
│   ├── google_sheets.py          # Two-way Google Sheets API queue & state manager
│   └── logger.py                 # Colorized console + rotating 10MB file logger
├── integrations/
│   ├── wordpress.py              # Full WordPress REST API client, WebP optimizer & media deduplicator
│   └── recipe_card.py            # Structured JSON schema / recipe card endpoint injector
└── requirements.txt
```

## 🚀 Quick Usage Example

```python
from integrations.wordpress import WordPressManager

brand_config = {
    "website_url": "https://your-wordpress-site.com",
    "__language": "english",
    "authors": [
        {"user": "editor", "app_pass": "xxxx xxxx xxxx xxxx xxxx xxxx"}
    ]
}

wp = WordPressManager(brand_config)

# 1. Convert remote/AI image to WebP and upload (with automatic MD5 deduplication)
media = wp.process_and_upload_image("https://example.com/image.png", "ultimate-python-guide")

# 2. Publish structured post with auto-created categories, tags & featured media
post = wp.create_post(
    ai_data={
        "article_title": "The Ultimate Guide to Python REST API Automation",
        "article_content": "<h2>Introduction</h2><p>Clean HTML content...</p>",
        "selected_category": "Tutorials",
        "pin_keywords": "python, automation, rest api",
        "pin_description": "Learn how to automate WordPress publishing with Python."
    },
    featured_media_id=media["attachment_id"] if media else None
)
print(post)
```

---
*Engineered by [Karim El Ghouat](https://github.com/karimelghouat) — Available for custom OpenAI & WordPress automation projects on [Fiverr](https://www.fiverr.com/karim_el_ghouat).*
