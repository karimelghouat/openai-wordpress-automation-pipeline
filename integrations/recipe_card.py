import requests
import json
from core.logger import logger

class RecipeCardInjector:
    def __init__(self, brand_info):
        self.brand_info = brand_info
        self.website_url = brand_info.get("website_url", "").rstrip("/")
        self.password = brand_info.get("recipe_card_password", "")
        self.endpoint = f"{self.website_url}/recipe_card.php"

    def inject_recipe(self, post_id, attachment_id, recipe_data, wp_author_name='', wp_author_user='', wp_author_id=''):
        """
        Sends a POST request to recipe_card.php.
        """
        if not self.password:
            logger.error("Recipe card password missing in brand config.")
            return False

        if not post_id:
            logger.error("Cannot inject recipe card: Missing post_id.")
            return False

        payload = {
            "password": self.password,
            "post_id": post_id,
            "attachment_id": attachment_id if attachment_id else "",
            "json_data": recipe_data,
            "wp_author_name": wp_author_name,
            "wp_author_user": wp_author_user,
            "wp_author_id": wp_author_id
        }

        try:
            logger.info(f"Injecting Recipe Card into Post {post_id}...")
            headers = {'Content-Type': 'application/json'}
            res = requests.post(self.endpoint, json=payload, headers=headers, timeout=20)
            res.raise_for_status()

            # recipe_card.php always returns HTTP 200, even on application-level
            # failures (bad password, unknown post_id, invalid recipe data) — it
            # signals those via a JSON {"status": "error", ...} body instead, or
            # a plain-text "Auth failed" on bad credentials. HTTP status alone
            # can't tell success from failure here, so the body has to be checked.
            raw_text = res.text.strip()
            try:
                body = json.loads(raw_text)
            except json.JSONDecodeError:
                logger.error(f"Recipe Card injection failed for Post {post_id}: {raw_text}")
                return False

            if body.get("status") != "success":
                logger.error(f"Recipe Card injection failed for Post {post_id}: {raw_text}")
                return False

            logger.info(f"Recipe Card injection response: {raw_text}")
            return True

        except requests.exceptions.HTTPError as e:
            logger.error(f"HTTP error during Recipe Card injection: {e.response.text}")
            return False
        except Exception as e:
            logger.error(f"Failed to inject Recipe Card: {e}")
            return False
