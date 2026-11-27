import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import io
import random
import re
from PIL import Image
from core.logger import logger
import base64

def sanitize_filename(filename):
    """Removes all non-ASCII characters, emojis, and special symbols. Keeps only alphanumeric, hyphens, and underscores."""
    filename = filename.replace(' ', '-')
    return re.sub(r'[^a-zA-Z0-9_\-]', '', filename)

class WordPressManager:
    def __init__(self, brand_info):
        self.brand_info = brand_info
        self.website_url = brand_info.get("website_url", "").rstrip("/")
        self.language = brand_info.get("__language", "English").lower()
        self.api_base = f"{self.website_url}/wp-json/wp/v2"
        
        # Configure robust session with automatic exponential backoff retries
        self.session = requests.Session()
        retries = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS", "POST"]
        )
        adapter = HTTPAdapter(max_retries=retries)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        
        # Add a standard browser User-Agent to bypass security plugins (like Wordfence) that block default python-requests
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        })

    def _get_random_author(self):
        """Picks a random author from the brand's list."""
        authors = self.brand_info.get("authors", [])
        if not authors:
            logger.error(f"No authors defined for {self.website_url}")
            return None
        return random.choice(authors)

    def _get_auth_headers(self, author):
        """Creates basic auth headers for WP REST API using application passwords."""
        username = author.get("user")
        # WordPress generates App Passwords with spaces for readability, but they often fail Basic Auth if not stripped.
        password = author.get("app_pass", "").replace(" ", "")
        credentials = f"{username}:{password}"
        encoded_credentials = base64.b64encode(credentials.encode('utf-8')).decode('utf-8')
        return {
            "Authorization": f"Basic {encoded_credentials}"
        }

    def _find_existing_media(self, expected_title, url_hash, author):
        """
        Searches the WordPress Media Library for an existing attachment by exact title or matching url_hash.
        Returns a dict with attachment_id, source_url, width, height if found, else None.
        This prevents re-uploading the same image if a post is retried or an old image is reused under a new title.
        """
        headers = self._get_auth_headers(author)
        url = f"{self.api_base}/media"
        # Search using the url_hash because the original image might have been titled "middle" instead of "conclusion"
        params = {"search": url_hash, "per_page": 5, "media_type": "image"}
        try:
            res = self.session.get(url, headers=headers, params=params, timeout=10)
            res.raise_for_status()
            results = res.json()
            if results:
                for media in results:
                    media_title = media.get("title", {}).get("rendered", "")
                    # If the hash matches or the exact title matches, it's the same image
                    if url_hash in media_title or media_title == expected_title:
                        details = media.get("media_details", {})
                        logger.info(f"Found existing media with hash '{url_hash}' in WP library. Reusing ID: {media.get('id')}")
                        return {
                            "attachment_id": media.get("id"),
                            "source_url": media.get("source_url"),
                            "width": details.get("width"),
                            "height": details.get("height"),
                        }
        except Exception as e:
            logger.warning(f"Could not search existing media (will proceed with upload): {e}")
        return None

    def process_and_upload_image(self, image_url, title, author=None):
        """
        Downloads image, converts to WebP (quality 80), and uploads to WP Media Library.
        If an image with the same filename already exists in the Media Library it is
        reused instead of re-uploaded, preventing duplicate-upload failures.
        Returns:
            dict: {"attachment_id": int, "source_url": str} or None on failure.
        """
        if not image_url:
            return None

        if not author:
            author = self._get_random_author()
            
        if not author:
            return None

        # --- Pre-flight: check if the image already exists in the WP media library ---
        import hashlib
        url_hash = hashlib.md5(image_url.encode('utf-8')).hexdigest()[:6]
        clean_title = sanitize_filename(title.lower())
        file_name = f"{clean_title}-{url_hash}.webp"
        expected_title = f"{clean_title}-{url_hash}"
        existing = self._find_existing_media(expected_title, url_hash, author)
        if existing:
            return existing
        # --------------------------------------------------------------------------

        # 1. Download image
        try:
            logger.info(f"Downloading image from: {image_url}")
            response = self.session.get(image_url, timeout=15)
            response.raise_for_status()
            image_data = response.content
        except Exception as e:
            logger.error(f"Failed to download image from {image_url}: {e}")
            return None

        # 2. Convert to WebP using Pillow
        try:
            image = Image.open(io.BytesIO(image_data))
            
            # Convert to RGB if it has transparency (RGBA/P) to avoid WebP saving issues if not handled well, 
            # though WebP supports transparency. Let's just pass it through or convert if needed.
            if image.mode in ("RGBA", "P"):
                image = image.convert("RGBA")
            else:
                image = image.convert("RGB")
                
            webp_io = io.BytesIO()
            image.save(webp_io, format="WEBP", quality=80)
            webp_data = webp_io.getvalue()
            logger.info("Successfully converted image to WebP format.")
        except Exception as e:
            logger.error(f"Failed to process image with Pillow: {e}")
            return None

        # 3. Upload to WordPress
        # Enforce ASCII strictly for HTTP header
        ascii_file_name = file_name.encode('ascii', 'ignore').decode('ascii')
        
        headers = self._get_auth_headers(author)
        headers["Content-Type"] = "image/webp"
        headers["Content-Disposition"] = f'attachment; filename="{ascii_file_name}"'

        url = f"{self.api_base}/media"
        try:
            logger.info(f"Uploading {file_name} to WordPress...")
            res = self.session.post(url, headers=headers, data=webp_data, timeout=30)
            res.raise_for_status()
            media_data = res.json()
            
            attachment_id = media_data.get("id")
            source_url = media_data.get("source_url")
            
            # Extract dimensions for CLS
            details = media_data.get("media_details", {})
            width = details.get("width")
            height = details.get("height")
            
            if attachment_id and source_url:
                logger.info(f"Successfully uploaded {file_name}. ID: {attachment_id} | {width}x{height}")
                return {
                    "attachment_id": attachment_id, 
                    "source_url": source_url,
                    "width": width,
                    "height": height
                }
            else:
                logger.error("Upload succeeded but WP returned unexpected response structure.")
                return None
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error during WordPress upload: {e.response.text}")
            return None
        except Exception as e:
            logger.error(f"Failed to upload image to WordPress: {e}")
            return None

    def generate_image_html(self, attachment_id, source_url, alt_text, width=None, height=None):
        """
        Generates a WordPress image block HTML with centering.
        Args:
            attachment_id (int): WP Media ID
            source_url (str): Public image URL
            alt_text (str): Image alt description
            width (int): Image width
            height (int): Image height
        Returns:
            str: Center-aligned HTML <figure> block
        """
        size_attrs = f' width="{width}" height="{height}"' if width and height else ""
        return f"<figure class='wp-block-image aligncenter'><img src='{source_url}' alt='{alt_text}' class='wp-image-{attachment_id}'{size_attrs} /></figure>\n"

    def get_localized_alt_text(self, base_title, image_type="featured"):
        """
        Generates SEO-friendly localized alt text for images based on brand language.
        """
        labels = {
            "german": {"featured": "Titelbild", "step": "Schritt-für-Schritt", "faq": "Zusammenfassung und FAQ"},
            "spanish": {"featured": "Imagen principal", "step": "Paso a paso", "faq": "Resumen y preguntas frecuentes"},
            "french": {"featured": "Image à la une", "step": "Étape par étape", "faq": "Résumé et FAQ"},
            "italian": {"featured": "Immagine in evidenza", "step": "Passo dopo passo", "faq": "Riepilogo e FAQ"},
            "english": {"featured": "Featured", "step": "Step-by-step", "faq": "Summary and FAQ"}
        }
        lang_dict = labels.get(self.language, labels["english"])
        label = lang_dict.get(image_type, image_type.capitalize())
        return f"{base_title} - {label}"

    def generate_body_image_html(self, attachment_id, source_url, alt_text, width=None, height=None):
        """
        Generates a body image with a Pin 'Save' button using Universal Design Standard.
        CRITICAL: Clean single-line string for CSS-based icon restoration with SEO alt and layout dimensions.
        """
        # Localization dictionary for the injected content
        translations = {
            "spanish": "Guardar",
            "german": "Speichern",
            "french": "Enregistrer",
            "italian": "Salva",
            "english": "Save"
        }
        btn_text = translations.get(self.language, "Save")
        size_attrs = f' width="{width}" height="{height}"' if width and height else ""
        
        btn_html = f'<a href="https://www.pinterest.com/pin/create/button/?url={{post_url}}&media={source_url}&description={{post_title}}" class="pin-save-btn" target="_blank" rel="nofollow"><span>{btn_text}</span></a>'
        img_html = f'<div class="body-pin-wrapper">{btn_html}<img src="{source_url}" alt="{alt_text}" class="wp-image-{attachment_id} no-pin"{size_attrs} loading="lazy" decoding="async" /></div>'
        return img_html

    def _ensure_tags_exist(self, tag_names, author=None):
        """
        Takes a list or comma-separated string of tag names, resolves existing tag IDs,
        creates missing tags via WP REST API, and returns a list of integer tag IDs.
        """
        if not tag_names:
            return []

        if isinstance(tag_names, str):
            tag_names = [t.strip().lstrip('#') for t in tag_names.split(',') if t.strip()]

        if not tag_names:
            return []

        if not author:
            author = self._get_random_author()
        if not author:
            return []

        headers = self._get_auth_headers(author)
        tag_ids = []

        for tag in tag_names:
            tag_clean = tag.strip()
            if not tag_clean or len(tag_clean) > 50:
                continue

            url = f"{self.api_base}/tags"
            try:
                params = {"search": tag_clean, "per_page": 5}
                res = self.session.get(url, headers=headers, params=params, timeout=10)
                res.raise_for_status()
                found_tags = res.json()

                matched_id = None
                for t in found_tags:
                    if t.get("name", "").strip().lower() == tag_clean.lower():
                        matched_id = t.get("id")
                        break

                if matched_id:
                    tag_ids.append(matched_id)
                else:
                    create_res = self.session.post(url, headers=headers, json={"name": tag_clean}, timeout=10)
                    if create_res.status_code in (200, 201):
                        new_tag = create_res.json()
                        tag_ids.append(new_tag.get("id"))
                    elif create_res.status_code == 400:
                        try:
                            existing_id = create_res.json().get("data", {}).get("term_id")
                            if existing_id:
                                tag_ids.append(existing_id)
                        except Exception:
                            pass
            except Exception as e:
                logger.debug(f"Could not resolve/create tag '{tag_clean}': {e}")

        return tag_ids

    def _ensure_category_exists(self, category_name, author=None):
        """
        Fetches the WordPress category ID for a given category name.
        If it doesn't exist, it creates it.
        """
        if not category_name:
            return None

        if not author:
            author = self._get_random_author()
            
        if not author:
            return None
        
        headers = self._get_auth_headers(author)
        
        try:
            # 1. Fetch all categories (up to 100) to avoid WP REST search encoding bugs with umlauts
            url = f"{self.api_base}/categories"
            params = {"per_page": 100}
            res = self.session.get(url, headers=headers, params=params, timeout=10)
            res.raise_for_status()
            
            categories = res.json()
            
            import unicodedata
            import re
            normalized_target = unicodedata.normalize('NFC', category_name).lower()
            
            # Predict WP's German slug transliteration to catch cases where name match fails
            target_slug = category_name.lower().replace('ü', 'ue').replace('ä', 'ae').replace('ö', 'oe').replace('ß', 'ss')
            target_slug = re.sub(r'[^a-z0-9]+', '-', target_slug).strip('-')
            
            for cat in categories:
                cat_name = cat.get("name", "")
                cat_slug = cat.get("slug", "")
                normalized_cat = unicodedata.normalize('NFC', cat_name).lower()
                
                if normalized_cat == normalized_target or cat_slug == target_slug:
                    logger.info(f"Found existing category '{category_name}' with ID: {cat.get('id')}")
                    return cat.get("id")
            
            # 2. If not found, create it
            logger.info(f"Category '{category_name}' not found. Creating it...")
            payload = {"name": category_name}
            res = self.session.post(url, headers=headers, json=payload, timeout=10)
            res.raise_for_status()
            new_cat = res.json()
            logger.info(f"Successfully created category '{category_name}' with ID: {new_cat.get('id')}")
            return new_cat.get("id")

        except Exception as e:
            logger.error(f"Error ensuring category exists on WordPress: {e}")
            return None

    def _find_existing_post_by_title(self, title, author):
        """
        Looks for an already-published post with this exact title. Guards
        against duplicate-publishing: the session's retry policy resends POST
        on 502/503/504/429, and if WordPress actually created the post but the
        success response was lost in transit, a blind retry would otherwise
        publish a second live copy of the same article.
        """
        headers = self._get_auth_headers(author)
        url = f"{self.api_base}/posts"
        params = {"search": title, "per_page": 5, "status": "publish,future,draft"}
        try:
            res = self.session.get(url, headers=headers, params=params, timeout=15)
            res.raise_for_status()
            for post in res.json():
                if post.get("title", {}).get("rendered", "").strip() == title.strip():
                    logger.warning(f"A post titled '{title}' already exists (ID {post.get('id')}) — reusing it instead of creating a duplicate.")
                    return {"post_id": post.get("id"), "link": post.get("link")}
        except Exception as e:
            logger.warning(f"Could not check for an existing post before creating (will proceed with creation): {e}")
        return None

    def create_post(self, ai_data, schedule_time=None, featured_media_id=None, author=None):
        """
        Creates a WP Post.
        Returns the new Post ID and its live URL.
        """
        if not author:
            author = self._get_random_author()

        if not author:
            return None

        headers = self._get_auth_headers(author)
        headers["Content-Type"] = "application/json"

        title = ai_data.get("article_title", "Untitled Recipe")
        content = ai_data.get("article_content", "")
        category_name = ai_data.get("selected_category", "")

        existing = self._find_existing_post_by_title(title, author)
        if existing:
            return existing

        post_data = {
            "title": title,
            "content": content,
            "status": "publish"
        }

        # SEO Excerpt & PinPress Meta Description
        pin_desc = ai_data.get("pin_description", "")
        if pin_desc:
            post_data["excerpt"] = pin_desc
            post_data["meta"] = {"_pinpress_meta_description": pin_desc}

        # SEO Tags / Keywords
        keywords = ai_data.get("pin_keywords", "")
        if keywords:
            tag_ids = self._ensure_tags_exist(keywords, author=author)
            if tag_ids:
                post_data["tags"] = tag_ids

        # Resolve category
        if category_name:
            cat_id = self._ensure_category_exists(category_name, author=author)
            if cat_id:
                post_data["categories"] = [cat_id]

        if featured_media_id:
            post_data["featured_media"] = featured_media_id

        if schedule_time and str(schedule_time).strip():
            post_data["status"] = "future"
            post_data["date"] = str(schedule_time).strip()

        url = f"{self.api_base}/posts"

        try:
            logger.info("Creating WordPress post...")
            res = self.session.post(url, headers=headers, json=post_data, timeout=30)
            res.raise_for_status()
            post_response = res.json()
            
            post_id = post_response.get("id")
            post_link = post_response.get("link")
            
            if post_id and post_link:
                logger.info(f"Successfully created WordPress post! ID: {post_id} | Link: {post_link}")
                return {"post_id": post_id, "link": post_link}
            else:
                logger.error("Post creation succeeded but WP returned unexpected response structure.")
                return None
                
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error during WordPress post creation: {e.response.text}")
            return None
        except Exception as e:
            logger.error(f"Failed to create WordPress post: {e}")
            return None

    def get_post_by_slug(self, slug, author=None):
        """
        Retrieves an existing WordPress post by its slug.
        Returns a dict with post_id and featured_media if found, else None.
        """
        if not author:
            author = self._get_random_author()
            
        if not author:
            return None

        headers = self._get_auth_headers(author)
        url = f"{self.api_base}/posts"
        params = {"slug": slug, "per_page": 1}

        try:
            res = self.session.get(url, headers=headers, params=params, timeout=15)
            res.raise_for_status()
            posts = res.json()
            if posts and len(posts) > 0:
                post = posts[0]
                return {
                    "post_id": post.get("id"),
                    "featured_media": post.get("featured_media"),
                    "content": post.get("content", {}).get("rendered", "")
                }
            return None
        except Exception as e:
            logger.error(f"Failed to fetch post by slug '{slug}': {e}")
            return None

    def get_post_media(self, post_id, author=None):
        """
        Retrieves all media attachments that belong to a specific post (post_parent).
        Returns a list of media IDs.
        """
        if not author:
            author = self._get_random_author()
            
        if not author:
            return []

        headers = self._get_auth_headers(author)
        url = f"{self.api_base}/media"
        params = {"parent": post_id, "per_page": 100}

        try:
            res = self.session.get(url, headers=headers, params=params, timeout=15)
            res.raise_for_status()
            results = res.json()
            return [media.get("id") for media in results if media.get("id")]
        except Exception as e:
            logger.warning(f"Failed to fetch media for post {post_id}: {e}")
            return []

    def update_post(self, post_id, ai_data, featured_media_id=None, author=None):
        """
        Updates an existing WP Post via PUT request.
        """
        if not author:
            author = self._get_random_author()
            
        if not author:
            return None

        headers = self._get_auth_headers(author)
        headers["Content-Type"] = "application/json"

        title = ai_data.get("article_title", "")
        content = ai_data.get("article_content", "")
        category_name = ai_data.get("selected_category", "")

        post_data = {
            "title": title,
            "content": content
        }

        # SEO Excerpt & PinPress Meta Description
        pin_desc = ai_data.get("pin_description", "")
        if pin_desc:
            post_data["excerpt"] = pin_desc
            post_data["meta"] = {"_pinpress_meta_description": pin_desc}

        # SEO Tags / Keywords
        keywords = ai_data.get("pin_keywords", "")
        if keywords:
            tag_ids = self._ensure_tags_exist(keywords, author=author)
            if tag_ids:
                post_data["tags"] = tag_ids

        # Resolve category
        if category_name:
            cat_id = self._ensure_category_exists(category_name, author=author)
            if cat_id:
                post_data["categories"] = [cat_id]

        if featured_media_id:
            post_data["featured_media"] = featured_media_id

        url = f"{self.api_base}/posts/{post_id}"

        try:
            logger.info(f"Updating existing WordPress post ID {post_id}...")
            res = self.session.put(url, headers=headers, json=post_data, timeout=30)
            res.raise_for_status()
            post_response = res.json()
            
            updated_id = post_response.get("id")
            updated_link = post_response.get("link")
            
            if updated_id:
                logger.info(f"Successfully updated WordPress post! ID: {updated_id} | Link: {updated_link}")
                return {"post_id": updated_id, "link": updated_link}
            else:
                logger.error("Post update succeeded but WP returned unexpected response structure.")
                return None
                
        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error during WordPress post update: {e.response.text}")
            return None
        except Exception as e:
            logger.error(f"Failed to update WordPress post: {e}")
            return None

    def delete_media(self, media_id, author=None):
        """
        Permanently deletes a media attachment from WordPress.
        """
        if not author:
            author = self._get_random_author()
            
        if not author:
            return False

        headers = self._get_auth_headers(author)
        url = f"{self.api_base}/media/{media_id}"
        params = {"force": "true"}

        try:
            logger.info(f"Permanently deleting unused WordPress media ID {media_id}...")
            res = self.session.delete(url, headers=headers, params=params, timeout=15)
            res.raise_for_status()
            logger.info(f"Successfully deleted media ID {media_id}.")
            return True
        except Exception as e:
            logger.error(f"Failed to delete media ID {media_id}: {e}")
            return False
